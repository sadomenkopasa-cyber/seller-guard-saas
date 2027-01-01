"""Run with streamlit run streamlit_app.py. The browser only sees /seller/."""
import asyncio
from contextlib import asynccontextmanager
import errno
import os
import socket
import threading

import httpx
import streamlit as st
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
import uvicorn


def configure():
    # The FastAPI modules create their engine and load signing keys on import.
    try:
        for key in ("DATABASE_URL", "SECRET_KEY", "ENCRYPTION_KEY", "REVIEW_SIGNING_KEY",
                    "SELLERGUARD_PRODUCTION", "TELEGRAM_BOT_TOKEN", "OPENAI_API_KEY",
                    "ADMIN_TELEGRAM_CHAT_ID", "SELLERGUARD_WORKER"):
            if key in st.secrets:
                os.environ[key] = str(st.secrets[key])
    except FileNotFoundError:
        pass  # Local Streamlit can use the same environment or .env as run.py.


@asynccontextmanager
async def lifespan(application):
    configure()
    from app.main import app as fastapi

    # A single server per Streamlit process, independent of reruns and user tabs.
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8000))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            # Never forward credentials to another process occupying port 8000.
            sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            fastapi, host="127.0.0.1", port=port, log_config=None, access_log=False,
            forwarded_allow_ips="127.0.0.1", lifespan="on", ws="none"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]},
                                  name="seller-uvicorn", daemon=True)
        worker.start()
        try:
            async with asyncio.timeout(90):
                while not server.started:
                    if not worker.is_alive():
                        raise RuntimeError("SellerGuard не запустился. Проверьте подключение к БД и Secrets.")
                    await asyncio.sleep(.05)
            yield {"port": port, "worker": worker}
        finally:
            server.should_exit = True
            await asyncio.to_thread(worker.join, 8)


async def seller(request: Request):
    """Same-origin gateway. Never forward the Streamlit session or share a cookie jar."""
    path = request.path_params["path"]
    if path and not path.startswith(("api/", "static/")):
        return Response(status_code=404)
    if not app.state["worker"].is_alive():
        return Response(status_code=503)
    url = httpx.URL(scheme="http", host="127.0.0.1", port=app.state["port"],
                    path="/"+path, query=request.scope["query_string"])
    allowed = ("authorization", "content-type", "content-length", "x-sellerguard",
               "x-store-id", "x-sellerguard-auth", "sec-fetch-site", "if-none-match")
    headers = {k: request.headers[k] for k in allowed if k in request.headers}
    if request.client:
        headers["x-forwarded-for"] = request.client.host
    headers["accept-encoding"] = "identity"
    cookie = request.cookies.get("sg_session")
    cookies = {"sg_session": cookie} if cookie and cookie.isascii() and ";" not in cookie else {}
    try:
        async with httpx.AsyncClient(trust_env=False, cookies=cookies,
                                     timeout=httpx.Timeout(600, connect=5)) as client:
            response = await client.request(request.method, url, headers=headers,
                content=request.stream() if request.method not in ("GET","HEAD") else None)
    except httpx.RequestError:
        return Response('{"detail":"Сервер SellerGuard недоступен"}', status_code=502,
                        media_type="application/json")
    headers = {k: v for k, v in response.headers.items() if k not in
               ("connection","transfer-encoding","content-length","content-encoding","server","date")}
    if not path:
        # Relax the standalone frame restriction only on the embedded entry page.
        headers["x-frame-options"] = "SAMEORIGIN"
        headers["content-security-policy"] = headers.get("content-security-policy","").replace(
            "frame-ancestors 'none'", "frame-ancestors 'self'")
    return Response(response.content, status_code=response.status_code, headers=headers)


def dashboard():
    st.set_page_config(page_title="SellerGuard", layout="wide", initial_sidebar_state="collapsed")
    st.html("""
        <style>
        [data-testid="stHeader"], [data-testid="stToolbar"], footer {display:none!important}
        [data-testid="stMainBlockContainer"] {max-width:none!important;padding:0!important}
        [data-testid="stMain"] [data-testid="stVerticalBlock"] {gap:0}
        iframe[src="/seller/"] {display:block;border:0;width:100%;height:100vh;height:100dvh}
        </style>
    """)
    # A relative URL stays on the public HTTPS host even on another device.
    st.iframe("/seller/", width="stretch", height=960)


app = st.App(dashboard, lifespan=lifespan, routes=[
    Route("/seller/{path:path}", seller, methods=["GET","HEAD","POST","PUT","PATCH","DELETE","OPTIONS"])
])
