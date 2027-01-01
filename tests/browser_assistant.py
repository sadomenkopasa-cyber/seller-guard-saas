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
        page.click("[data-view=ai]")
        page.fill(".assistant [name=features]","Мягкие лямки, 20 л")
        page.fill(".assistant [name=keywords]","для города, для учёбы")
        page.click("[data-kind=seo] .primary")
        page.wait_for_selector("[data-kind=seo] .ai-result button")
        page.click("[data-kind=seo] .ai-result button")
        page.wait_for_selector("#toast:has-text('скопирован')")
        page.click("[data-tool=review]")
        page.fill("[name=review]","Не подошёл размер")
        page.select_option("[name=rating]","negative")
        page.click("[data-kind=review] .primary")
        page.wait_for_selector("[data-kind=review] .ai-result button")
        page.click("[data-tool=feed]")
        page.click("[data-sample]")
        assert page.locator(".review-item").count()==5
        page.locator("[data-generate]").first.click()
        page.locator("[data-copy]").first.click()
        assert page.locator("[data-send]").count()==0
        page.click("[data-view=sim]")
        page.wait_for_selector("#simulation")
        page.click("#tabs a[href='#settings']")
        page.wait_for_selector(".settings [name=openai_key]")
        page.wait_for_selector(".access-guide")
        page.click(".reply-settings summary")
        page.wait_for_selector("input[name=wb_reply_key]")
        assert "3" in page.locator(".settings [data-ai-count]").inner_text()
        page.set_viewport_size({"width":375,"height":812})
        page.click("#tabs a[href='#products']")
        page.locator(".product-name").first.click()
        page.click("[data-view=ai]")
        page.click("[data-tool=review]")
        page.click("[data-tool=feed]")
        page.click("[data-sample]")
        assert page.evaluate("document.querySelector('#detail').scrollWidth<=document.querySelector('#detail').clientWidth")
        assert not errors,errors
        print("Assistant browser checks passed")
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, OPENAI_API_KEY="", TELEGRAM_BOT_TOKEN="", SELLERGUARD_DATA=d, DATABASE_URL=f"sqlite:///{Path(d)/'ui.db'}")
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
            time.sleep(.35)
