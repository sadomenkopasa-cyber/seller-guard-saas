"""Browser regression test. Start a test server with its own ephemeral SQLite database."""
from pathlib import Path
import tempfile
import os
import subprocess
import time
import urllib.request
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
url = "http://127.0.0.1:8137/"
python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
errors = []


def screenshot(page, name):
    page.evaluate("document.fonts.ready")
    page.screenshot(path=root / "data" / (name + ".png"), animations="disabled")


def real_campaign(browser):
    folder = root / "test_wb"
    if not folder.is_dir():
        return
    page = browser.new_page(viewport={"width":1440,"height":920})
    page.set_default_timeout(15000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url, wait_until="networkidle")
    page.locator(".actions button").click()
    page.fill("input[name=email]", "real-wb@example.com")
    page.fill("input[name=password]", "seller-test-password")
    page.click("dialog .primary")
    page.wait_for_selector("#subscription")
    assert page.request.post(url+"api/billing/demo", headers={"X-SellerGuard":"1"},
                             data={"plan":"business","period":"month","currency":"RUB"}).ok
    page.click("#upload")
    for slot, pattern in [("goods","Весь ассортимент*"), ("prices","Шаблон*"), ("fees","Стоимость логистики*")]:
        page.set_input_files(f"input[name={slot}]", str(next(folder.glob(pattern+".xlsx"))))
    page.wait_for_selector("select[name=fees_sku]")
    assert page.locator(".needs-sku").count()==0
    page.click("dialog .primary")
    page.wait_for_selector("#finish")
    print("WB import", page.locator(".import-stats b").all_text_contents())
    assert page.locator(".import-stats b").all_text_contents()[:2]==["1679","0"]
    assert page.locator("#fill-grid input").count()==8
    page.click("#finish")
    assert page.locator(".promo-card strong").all_text_contents()==["433","301","124","8"]
    page.wait_for_selector("#simulation [data-res=profit]:has-text('37,84')")
    screenshot(page,"wb-dashboard")
    page.click("#strict")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    assert page.locator(".promo-card strong").all_text_contents()==["433","24","401","8"]
    page.fill("#limit","100")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    assert page.locator(".promo-card strong").all_text_contents()==["433","301","124","8"]
    page.fill("#limit","15")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    page.click("#soft")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    page.wait_for_timeout(400)
    page.click("[data-filter=good]")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    assert "301" in page.inner_text("#export-info")
    with page.expect_download() as downloading:
        page.click("#download")
    assert downloading.value.suggested_filename=="SellerGuard.xlsx"
    from zipfile import ZipFile
    from xml.etree import ElementTree
    with ZipFile(downloading.value.path()) as xlsx:
        sheet = ElementTree.fromstring(xlsx.read("xl/worksheets/sheet2.xml"))
        upload = ElementTree.fromstring(xlsx.read("xl/worksheets/sheet1.xml"))
        assert len(upload.findall(".//{*}row")) == 302  # header + filtered products
        assert len(sheet.findall(".//{*}row")) == 303  # plus totals
        print("Verified 301 profitable products in downloaded workbook")
    page.click("[data-filter=total]")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    page.click("[data-filter=missing]")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    assert page.locator("#rows tbody tr").count()==8
    page.click("[data-filter=bad]")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    assert page.locator("#count").inner_text().endswith("124")
    page.click("[data-filter=total]")
    page.wait_for_selector("#rows[aria-busy]",state="detached")
    page.set_viewport_size({"width":390,"height":850})
    screenshot(page,"wb-mobile")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator(".product-name").first.click()
    page.wait_for_selector("#detail.open [data-res=profit]:has-text('37,84')")
    assert page.evaluate("document.querySelector('#detail').scrollWidth <= document.querySelector('#detail').clientWidth")
    page.locator("#breakdown").scroll_into_view_if_needed()
    screenshot(page,"wb-phone-detail")
    page.click("#close-panel")
    page.set_viewport_size({"width":1440,"height":920})
    page.locator(".product-name").first.click()
    page.wait_for_selector("#simulation")
    page.wait_for_selector("#simulation [data-res=profit]:has-text('37,84')")
    assert "37,84" in page.locator("#simulation [data-res=profit]").inner_text()
    assert "5,06" in page.locator("#simulation [data-res=margin]").inner_text()
    page.locator(".split").scroll_into_view_if_needed()
    page.evaluate("document.querySelector('.split').scrollIntoView({behavior:'instant'})")
    screenshot(page,"wb-split")
    page.locator("#simulation input[data-for=promo]").press("Home")
    assert page.input_value("#simulation input[name=promo]")=="0"
    page.click("#undo")
    page.wait_for_selector("#simulation [data-res=profit]:has-text('37,84')")
    assert page.locator("#breakdown > div").count()==8
    page.click("#theme")
    page.locator("#breakdown").scroll_into_view_if_needed()
    screenshot(page,"wb-detail")
    page.click("#theme")
    page.click("#tabs a[href='#products']")
    page.reload(wait_until="networkidle")
    assert page.locator(".promo-card strong").all_text_contents()==["433","301","124","8"]
    print("Real WB browser checks passed")
    page.close()


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        page.set_default_timeout(3800)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: print(m.text) if m.type == "error" else None)
        page.on("response", lambda r: print(r.url, r.status) if r.status >= 400 else None)
        page.goto(url, wait_until="networkidle")
        screenshot(page, "desktop")
        page.set_viewport_size({"width":390, "height":844})
        screenshot(page, "mobile")
        page.locator(".actions button").click()
        page.fill("input[name=email]", "seller@example.com")
        page.fill("input[name=password]", "seller-test-password")
        page.click("dialog .primary")
        page.wait_for_selector("#subscription")
        assert page.request.post(url+"api/billing/demo", headers={"X-SellerGuard":"1"},
                                 data={"plan":"business","period":"month","currency":"RUB"}).ok
        page.click("#seed")
        page.wait_for_selector("tbody tr")
        assert page.locator("tbody tr").count() == 15
        screenshot(page,"catalog-mobile")
        page.set_viewport_size({"width":1366,"height":870})
        page.click("#theme")
        screenshot(page, "catalog")
        page.locator("button[data-do=calc]").first.click()
        page.wait_for_selector("#simulation")
        screenshot(page, "calculator")
        page.fill("#simulation input[name=promo]", "97")
        page.wait_for_selector("#simulation .verdict.v-loss")
        page.fill("#simulation input[name=promo]", "10")
        page.fill("#simulation input[name=price]", "4500")
        page.click("#simulation .btn")
        page.wait_for_selector("#toast:text('Параметры товара')")
        assert float(page.input_value("#simulation input[name=price]")) == 4500
        page.locator("tbody tr input[type=checkbox]").nth(1).check()
        page.fill("#bulk input[name=packaging]", "31.1")
        page.click("#subset")
        page.wait_for_selector("#toast:text('Пересчитано товаров · 1')")
        assert page.input_value("#simulation input[name=packaging]")=="0"
        page.locator("tbody tr .product-name").nth(1).click()
        assert page.input_value("#simulation input[name=packaging]")=="31.1"
        page.fill("#bulk input[name=target]", "55")
        page.click("#all")
        page.wait_for_selector("#toast:text('Пересчитано товаров · 15')")
        page.click("#tabs a[href='#settings']")
        page.fill("input[name=telegram]", "-10012345")
        page.fill("input[name=wb_key]", "fake-test-token")
        page.check("input[name=readonly_confirmed]")
        page.click(".settings .primary")
        page.wait_for_selector("input[name=remove_wb_key]")
        page.reload(wait_until="networkidle")
        assert page.input_value("input[name=telegram]") == "-10012345"
        page.click("#tabs a[href='#products']")
        page.click("#sync")
        page.click("[data-job='sync/Ozon']")
        page.wait_for_selector("#error:text('Сохраните')")
        page.click("#close")
        page.click("#tabs a[href='#settings']")
        page.select_option("select[name=hours]", "2")
        page.check("input[name=remove_wb_key]")
        page.click(".settings .primary")
        page.wait_for_selector("input[name=remove_wb_key]",state="detached")
        page.click("[data-job='telegram/test']")
        page.wait_for_selector("#toast:text('TELEGRAM_BOT_TOKEN')")
        page.click("[data-job=audit]")
        page.wait_for_selector(".watch-info:has-text('Проверено')")
        page.click("#tabs a[href='#alerts']")
        page.wait_for_selector(".incident")
        screenshot(page,"alerts")
        page.click("#sales-file")
        sales=page.request.get(url+"api/sales/template.csv").body()
        page.set_input_files("dialog input[type=file]",{"name":"week.csv","mimeType":"text/csv","buffer":sales})
        page.click("dialog .primary")
        page.wait_for_selector(".owner-card")
        page.click("#send-week")
        page.wait_for_selector("dialog:has-text('Выручка')")
        page.click("#close")
        page.set_viewport_size({"width":360,"height":800})
        screenshot(page,"alerts-mobile")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.click("#tabs a[href='#settings']")
        page.wait_for_selector("input[name=telegram]")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.set_viewport_size({"width":1366,"height":870})
        page.click("#tabs a[href='#products']")
        page.click("#add")
        for key,value in dict(sku="F-002", name="Чашка", cost="12.50", logistics="10").items():
            page.fill(f"dialog input[name={key}]", value)
        page.click("dialog .primary")
        page.wait_for_selector(".product-name:text('Чашка')")
        page.click("#logout")
        page.wait_for_selector(".login")
        page.click(".login")
        page.fill("input[name=email]", "seller@example.com")
        page.fill("input[name=password]", "seller-test-password")
        page.click("dialog .primary")
        page.wait_for_selector("tbody tr")
        assert page.locator("tbody tr").count() == 16
        page.click("#upload")
        page.wait_for_selector("[data-slot=goods]")
        screenshot(page,"import-tabs")
        page.set_viewport_size({"width":375,"height":812})
        screenshot(page,"import-small")
        assert page.evaluate("document.querySelector('dialog').scrollWidth <= document.querySelector('dialog').clientWidth")
        page.set_viewport_size({"width":1366,"height":870})
        page.click(".market-picker label:last-child span")
        files = {
            "goods":"Продажи\n\nВнутренний номер;Название;Категория;Закупка;Выкуп;Налог\nZZ 01;Кружка;Посуда;;85;6\n\nZZ01;Кружка;Посуда;;85;6\n;Итого;;918;;",
            "prices":"Отчёт WB\n\n\nID товара;Текущая цена;Скидка продавца;Плановая скидка\nZZ01;900;10;17,5",
            "fees":"Тарифы\nСправочник\n\n\nПредмет;КВВ;Логистика;Возврат\nпосуда;16;70;20"
        }
        for kind, content in files.items():
            zone = page.locator(f"[data-slot={kind}]")
            zone.evaluate("""(node, data) => {
              const dt=new DataTransfer()
              dt.items.add(new File([data],node.dataset.slot+'.csv',{type:'text/csv'}))
              node.dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true}))
            }""", content)
        assert page.locator(".drop-item.ready").count()==3
        page.wait_for_selector("[data-slot=goods] .needs-sku select")
        page.wait_for_selector("select[name=fees_sku]")
        assert page.locator(".column-preview select").count() == 3
        assert page.locator(".needs-sku").count()==1
        screenshot(page,"header-choice")
        page.set_viewport_size({"width":375,"height":812})
        assert page.evaluate("document.querySelector('dialog').scrollWidth <= document.querySelector('dialog').clientWidth")
        screenshot(page,"header-mobile")
        page.click("dialog .primary")
        page.wait_for_selector("#error:has-text('Выберите столбец')")
        page.select_option("select[name=goods_sku]", "0")
        assert page.locator(".drop-item.ready").count()==3
        page.set_viewport_size({"width":1366,"height":870})
        page.click("dialog .primary")
        page.wait_for_selector("#fill-grid")
        page.wait_for_selector(".skip-notice:has-text('строк · 2')")
        screenshot(page,"import-results")
        assert page.locator(".import-stats b").all_text_contents()==["1","0","1","1"]
        page.click("#finish")
        page.click("#incomplete")
        page.fill("#fill-grid input[data-key=cost]","399,90")
        page.click("dialog .primary")
        page.wait_for_selector("dialog .gain")
        page.click("#finish")
        page.fill(".search input","ZZ01")
        page.wait_for_selector("#rows[aria-busy]",state="detached")
        page.locator("button.product-name").first.click()
        page.wait_for_selector("#simulation")
        assert page.input_value("#simulation input[name=promo]")=="17.5"
        page.click("#tabs a[href='#products']")
        page.click("#upload")
        page.click("[data-tab=single]")
        sample = page.request.get(url + "api/template.csv").body()
        page.set_input_files("input[name=file]", {"name": "sample.csv", "mimeType": "text/csv", "buffer": sample})
        page.click("dialog .primary")
        page.click("#finish")
        page.wait_for_selector("td small:text-is('WB-01')")
        page.fill(".search input", "WB-01")
        page.wait_for_selector("#rows[aria-busy]",state="detached")
        page.click("button[data-do=edit]")
        page.fill("dialog input[name=name]", "Рюкзак синий")
        page.click("dialog .primary")
        page.wait_for_selector(".product-name:text-is('Рюкзак синий')")
        page.fill(".search input", "WB-01")
        page.wait_for_selector("#rows[aria-busy]",state="detached")
        page.click("button[data-do=remove]")
        page.click("dialog .danger")
        page.wait_for_selector("td small:text-is('WB-01')",state="detached")
        page.set_viewport_size({"width":360,"height":800})
        page.fill(".search input","")
        page.wait_for_selector("#rows[aria-busy]",state="detached")
        page.locator("button.product-name").first.click()
        page.fill("#simulation input[name=commission]", "")
        assert page.locator("#simulation [data-res=profit]").inner_text() == "—"
        page.fill("#simulation input[name=commission]", "18")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        real_campaign(browser)
        assert not errors, errors
        print("Browser checks passed")
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, SELLERGUARD_DEMO_PAYMENTS="1", TELEGRAM_BOT_TOKEN="", SELLERGUARD_DATA=d, DATABASE_URL=f"sqlite:///{Path(d)/'ui.db'}")
        proc = subprocess.Popen([python, "-m", "uvicorn", "app.main:app", "--port", "8137",
                                 "--log-level", "warning"], env=env, cwd=root)
        try:
            for i in range(25):
                if proc.poll() is not None:
                    raise RuntimeError("Test server exited")
                try:
                    urllib.request.urlopen(url,timeout=.5).close()
                    break
                except OSError:
                    time.sleep(.2)
            run()
        finally:
            print("Page errors:", errors)
            proc.terminate()
            proc.wait()
