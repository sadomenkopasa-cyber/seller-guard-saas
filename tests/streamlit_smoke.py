"""Run with the project's Python interpreter. No browser, real secrets or external DB."""
from pathlib import Path
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from cryptography.fernet import Fernet


def verify_frame(port, expected_error=None):
    # Exercise the actual Streamlit script, not just its static HTML shell.
    from websockets.sync.client import connect
    from streamlit.proto.BackMsg_pb2 import BackMsg
    from streamlit.proto.ForwardMsg_pb2 import ForwardMsg

    url=f"ws://127.0.0.1:{port}/_stcore/stream"
    with connect(url,subprotocols=["streamlit"],proxy=None,open_timeout=8,close_timeout=2) as ws:
        cmd=BackMsg()
        cmd.rerun_script.query_string=""
        ws.send(cmd.SerializeToString())
        for _ in range(50):
            msg=ForwardMsg.FromString(ws.recv(timeout=10))
            if msg.HasField("delta"):
                element=msg.delta.new_element
                if element.HasField("exception"):
                    raise AssertionError(element.exception.message)
                if element.HasField("alert") and expected_error:
                    assert expected_error in element.alert.body, element.alert.body
                    assert "private-test-value" not in element.alert.body
                    return
                if element.HasField("iframe"):
                    assert not expected_error, "Unexpected iframe after startup failure"
                    assert element.iframe.src=="/seller/" and element.iframe.scrolling
                    return
            if msg.HasField("script_finished"):
                break
        raise AssertionError("Streamlit did not render the dashboard iframe")


def verify(c):
    root = c.get("/")
    assert root.status_code == 200 and "streamlit" in root.text.lower()
    page = c.get("/seller/")
    assert 'src="./static/app.js' in page.text, (page.status_code, page.text[:150])
    assert page.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in page.headers["content-security-policy"]
    assert c.get("/seller/static/app.js").status_code == 200
    assert c.get("/seller/static/session.js").status_code == 200
    assert c.get("/seller/static/cyrillic.woff2").status_code == 200
    assert c.get("/seller/api/products").status_code == 401
    assert c.get("/seller/openapi.json").status_code == 404
    credentials = {"email":"streamlit@example.com","password":"testing-1234567"}
    c.headers.update({"X-SellerGuard":"1","X-SellerGuard-Auth":"bearer"})
    for step in ("register","login"):
        response=c.post("/seller/api/auth/"+step,json=credentials)
        assert response.is_success,(step,response.status_code,response.text[:150])
        assert "secure" in response.headers["set-cookie"].lower()
        token=response.json()["access_token"]
        c.cookies.clear()
        c.headers["authorization"]="Bearer "+token
        assert c.get("/seller/api/auth/me").json()["email"]==credentials["email"]
        assert c.get("/seller/api/stores").json()["items"]
        if step=="register":
            sample=c.get("/seller/api/template.csv")
            assert sample.status_code==200 and "attachment" in sample.headers["content-disposition"]
            result=c.post("/seller/api/products/import",files={"file":("demo.csv",sample.content)})
            assert result.is_success, result.status_code
        assert c.get("/seller/api/desk?scope=catalog").json()["found"]==1
        report=c.get("/seller/api/desk/export.xlsx?scope=catalog")
        assert report.status_code==200 and report.content.startswith(b"PK")
        assert c.post("/seller/api/auth/logout").is_success
        assert c.get("/seller/api/stores").status_code==401
        del c.headers["authorization"]
    print("Streamlit + FastAPI: iframe, production keys, cookie-free JWT, import, export, logout OK")


def smoke(failure=None):
    source=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as work:
        folder=Path(work)
        for sub in ("app","frontend"):
            shutil.copytree(source/sub,folder/sub,ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(source/"streamlit_app.py",folder/"streamlit_app.py")
        (folder/".streamlit").mkdir()
        settings={k:Fernet.generate_key().decode() for k in ("SECRET_KEY","ENCRYPTION_KEY","REVIEW_SIGNING_KEY")}
        settings.update(SELLERGUARD_PRODUCTION="1",SELLERGUARD_WORKER="0",
                        DATABASE_URL="sqlite:///"+(folder/"ui.db").as_posix())
        if failure=="ENCRYPTION_KEY":
            settings["ENCRYPTION_KEY"]="private-test-value"
        if failure=="OperationalError":
            settings["DATABASE_URL"]="sqlite:///"+(folder/"private-test-value"/"db.sqlite").as_posix()
        (folder/".streamlit"/"secrets.toml").write_text(
            "".join(f"{k} = {json.dumps(v)}\n" for k,v in settings.items()),encoding="utf-8")
        env=dict(os.environ,SELLERGUARD_DATA=str(folder/"data"),PYTHONDONTWRITEBYTECODE="1")
        for key in (*settings,"JWT_SECRET","INTEGRATION_KEY"):
            env.pop(key,None)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        log=folder/"server.log"
        with log.open("wb") as stream:
            proc=subprocess.Popen([sys.executable,"-m","streamlit","run","streamlit_app.py",
                "--server.address=127.0.0.1",f"--server.port={port}","--server.headless=true",
                "--browser.gatherUsageStats=false"],cwd=folder,env=env,stdout=stream,stderr=stream)
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}",trust_env=False,timeout=12) as client:
                    for _ in range(150):
                        if proc.poll() is not None:
                            raise RuntimeError("Streamlit exited")
                        try:
                            if client.get("/_stcore/health").status_code==200:
                                break
                        except httpx.ConnectError:
                            pass
                        time.sleep(.1)
                    verify_frame(port, failure)
                    if failure:
                        assert client.get("/seller/").status_code==503
                        print("Visible startup error OK:",failure)
                        return
                    verify(client)
                    assert (folder/"ui.db").exists()
            except Exception:
                print(log.read_text(encoding="utf-8",errors="replace")[-2600:])
                raise
            finally:
                proc.terminate()
                proc.wait(timeout=10)


if __name__=="__main__":
    smoke()
    smoke("ENCRYPTION_KEY")
    smoke("OperationalError")
