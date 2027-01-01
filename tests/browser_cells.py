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
        page.wait_for_selector("#seed")
        for i in range(3):
            assert page.request.post(url+"api/products",headers={"X-SellerGuard":"1"},
                  data=dict(name="Чашка "+str(i),market="WB",sku="C"+str(i),cost=200,price=1000,
                            logistics=50,tax=5,buyout=100,commission=15)).ok
        page.reload(wait_until="networkidle")
        def selected(i):
            page.wait_for_selector(f".detail-head h2:text-is('Чашка {i}')")
        selected(2)
        page.locator(".product-name").last.click()
        selected(0)
        page.fill(".search input","Чашка")
        selected(2)
        page.locator(".product-name").last.click()
        selected(0)
        page.click("[data-filter=good]")
        selected(2)
        page.click("[data-filter=total]")
        page.wait_for_selector("[data-filter=total][aria-pressed=true]")
        def field(name):
            return page.locator(f"[data-cell={name}]").first
        field("cost").fill("900,50")
        field("cost").press("Enter")
        page.wait_for_selector('#simulation [name=cost][value="900.5"]')
        page.wait_for_selector("[data-filter=bad] strong:text-is('1')")
        field("promo").fill("20")
        field("logistics").click()
        field("logistics").fill("75")
        page.wait_for_selector('#simulation [name=promo][value="20"]')
        assert field("logistics").input_value()=="75"
        field("logistics").press("Enter")
        page.wait_for_selector('#simulation [name=logistics][value="75"]')
        field("cost").fill("100")
        field("cost").press("Escape")
        assert field("cost").input_value()=="900.5"
        page.reload(wait_until="networkidle")
        assert field("logistics").input_value()=="75"
        assert field("promo").input_value()=="20"
        page.locator("#rows").screenshot(path=root/"data"/"cells-test.png")
        page.set_viewport_size({"width":375,"height":812})
        page.locator("#rows").screenshot(path=root/"data"/"cells-test-mobile.png")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not errors,errors
        print("Cell checks passed")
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
            time.sleep(.5)
