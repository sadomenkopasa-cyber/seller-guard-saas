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
        page.wait_for_selector("#subscription")
        assert page.request.post(url+"api/billing/demo", headers={"X-SellerGuard":"1"},
                                 data={"plan":"business","period":"month","currency":"RUB"}).ok
        page.click("a[href='#alerts']")
        page.click("#sales-demo")
        page.wait_for_selector(".owner-card")
        print(page.locator(".owner-card strong").all_text_contents())
        assert page.locator("#send-week").is_disabled()
        assert page.locator("#sales-list tr.negative").count()==4
        page.screenshot(path=root/"data"/"sales-desktop.png")
        page.check("#sales-negative")
        page.wait_for_selector(".report-pages:has-text('4 строк')")
        page.set_viewport_size({"width":375,"height":812})
        page.screenshot(path=root/"data"/"sales-phone.png")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.click("#real")
        page.click("#sales-file")
        f=page.request.get(url+"api/sales/template.csv").body()
        page.set_input_files("dialog input[type=file]",{"name":"week.csv","mimeType":"text/csv","buffer":f})
        page.click("dialog .primary")
        page.wait_for_selector(".owner-card:has-text('2 130')")
        page.click("#send-week")
        page.wait_for_selector("dialog:has-text('TELEGRAM_BOT_TOKEN')")
        page.click("#close")
        page.reload(wait_until="networkidle")
        page.wait_for_selector(".owner-card")
        assert not errors,errors
        print("Sales browser checks passed")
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
