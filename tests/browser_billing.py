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
        page.wait_for_selector("#admin-link")
        page.click("#subscription")
        page.click("#my-plans [data-period=year]")
        assert "14" in page.inner_text("#my-plans .featured .plan-price")
        page.click("#my-plans [data-order=pro]")
        page.click("dialog .primary")
        page.wait_for_selector("#my-plans .plan-note")
        page.click("#admin-link")
        page.click("[data-admin$=reject]")
        page.wait_for_selector("[data-admin$=reject]",state="detached")
        page.click("#tabs a[href='#settings']")
        page.select_option("[name=hours]","4")
        page.click("form.settings .primary")
        page.wait_for_selector("dialog:has-text('Профи')")
        page.click("dialog .primary")
        page.fill("#promo-form input","PRO30")
        page.click("#promo-form button")
        page.wait_for_selector("#subscription:has-text('Профи')")
        page.set_viewport_size({"width":375,"height":812})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors,errors
        print("Billing browser checks passed")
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
