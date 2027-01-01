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


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        page.set_default_timeout(3800)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: print(m.text) if m.type == "error" else None)
        page.on("response", lambda r: print(r.url, r.status) if r.status >= 400 else None)
        page.goto(url, wait_until="networkidle")
        page.locator(".actions button").click()
        page.fill("input[name=email]", "seller@example.com")
        page.fill("input[name=password]", "seller-test-password")
        page.click("dialog .primary")
        page.click("#seed")
        page.wait_for_selector("tbody tr")
        assert page.locator("tbody tr").count() == 15
        page.wait_for_selector("#simulation .ask")
        def check(tab):
            tab.wait_for_function("""()=>{
              const el=document.querySelector('body > #desk-hint:last-child')
              if(!el)return false
              const s=getComputedStyle(el), r=el.getBoundingClientRect()
              return el.textContent.length>12 && s.visibility==='visible' && s.opacity==='1'
                && s.position==='fixed' && s.zIndex==='99999' && s.pointerEvents==='none'
                && r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight
            }""")
        page.wait_for_selector('[data-tip=safe]')
        assert page.locator('#desk-hint').count()==1
        assert page.locator('.ask').evaluate_all("nodes=>nodes.every(n=>n.dataset.tooltip?.length>12 && !n.hasAttribute('title'))")
        for item in page.locator('.ask:visible').all():
            item.scroll_into_view_if_needed()
            page.mouse.move(1,1)
            item.hover()
            try:
                check(page)
            except Exception:
                print("Failed",item.get_attribute("data-tip"),item.bounding_box(),page.locator('#desk-hint').evaluate("n=>[n.getAttribute('aria-hidden'),getComputedStyle(n).opacity,n.getBoundingClientRect().toJSON()]"))
                raise
            assert page.locator('#desk-hint').text_content()==item.get_attribute('data-tooltip')
        page.mouse.move(1,1)
        page.wait_for_selector('#desk-hint',state='hidden')
        page.locator('tbody tr .product-name').nth(1).click()
        tip=page.locator('#simulation [data-tip=promo]')
        tip.click()
        check(page)
        page.keyboard.press('Escape')
        page.wait_for_selector('#desk-hint',state='hidden')
        tip.focus()
        page.keyboard.press('Enter')
        check(page)
        phone=browser.new_page(viewport={"width":360,"height":740},is_mobile=True,
                               has_touch=True,storage_state=page.context.storage_state())
        phone.set_default_timeout(4500)
        phone.on("pageerror",lambda e: errors.append(str(e)))
        phone.goto(url)
        phone.locator('[data-tip=mode]').tap()
        check(phone)
        phone.locator('.desk-head h1').tap()
        phone.wait_for_selector('#desk-hint',state='hidden')
        phone.locator('.product-name').first.tap()
        phone.locator('#simulation [data-tip=safe]').tap()
        check(phone)
        phone.locator('#simulation [data-tip=safe]').tap()
        phone.wait_for_selector('#desk-hint',state='hidden')
        assert not errors,errors
        print("Tooltip checks passed",page.locator('.ask').count())
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, TELEGRAM_BOT_TOKEN="", SELLERGUARD_DATA=d, DATABASE_URL=f"sqlite:///{Path(d)/'ui.db'}")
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
