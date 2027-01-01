"""Run with streamlit run streamlit_app.py. The browser only sees /seller/."""
import asyncio
from contextlib import asynccontextmanager
import errno
import os
import socket
import threading
import time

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


def startup_message(exc):
    # The dashboard can be public. Never display raw DB URLs, credentials or tracebacks.
    message = str(exc)
    if "Fernet" in message or "base64" in message.lower():
        return "ENCRYPTION_KEY должен быть ключом Fernet (32 байта в кодировке Base64)."
    if isinstance(exc, RuntimeError) and message.startswith((
        "В production требуется переменная ", "Нужны три разных ключа", "JWT_SECRET должен"
    )):
        return message
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return f"Не удалось импортировать модуль {exc.name or 'приложения'}. Проверьте requirements.txt."
    if type(exc).__module__.startswith(("sqlalchemy", "psycopg")):
        reason = "Проверьте DATABASE_URL и доступность базы данных."
        for marker, hint in (
            ("password authentication failed", "База данных отклонила логин или пароль."),
            ("connection refused", "База данных отклонила подключение."),
            ("timeout", "Превышено время подключения к базе данных."),
            ("resolve host", "Не удалось определить адрес сервера базы данных."),
            ("permission denied", "Недостаточно прав для работы со схемой базы данных."),
        ):
            if marker in message.lower():
                reason = hint
                break
        return f"{type(exc).__name__} · {reason}"
    return f"{type(exc).__name__} при запуске FastAPI. Подробности в журнале Streamlit."


class Backend:
    """One loopback server per Streamlit process, shared across reruns and tabs."""

    def __init__(self):
        self.port = 8000
        self.error = None
        self.server = None
        self.stopping = threading.Event()
        self.worker = threading.Thread(target=self.run, name="seller-uvicorn", daemon=True)

    def run(self):
        try:
            configure()
            from app.main import app as fastapi

            async def wrapped(scope, receive, send):
                # Uvicorn handles lifespan failures internally. Capture the reason first.
                if scope["type"] != "lifespan":
                    return await fastapi(scope, receive, send)
                try:
                    await fastapi(scope, receive, send)
                except Exception as exc:
                    self.error = startup_message(exc)
                    raise

            with socket.socket() as sock:
                try:
                    sock.bind(("127.0.0.1", self.port))
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE:
                        raise
                    # Do not proxy credentials to an unrelated local process.
                    sock.bind(("127.0.0.1", 0))
                self.port = sock.getsockname()[1]
                self.server = uvicorn.Server(uvicorn.Config(
                    wrapped, host="127.0.0.1", port=self.port, log_config=None, access_log=False,
                    forwarded_allow_ips="127.0.0.1", lifespan="on", ws="none"))
                if not self.stopping.is_set():
                    self.server.run(sockets=[sock])
        except (Exception, SystemExit) as exc:
            self.error = self.error or startup_message(exc)
        finally:
            if not self.stopping.is_set() and not self.error:
                self.error = "Сервер FastAPI остановился. Проверьте журнал Streamlit."

    def check(self, timeout=30):
        deadline = time.monotonic() + timeout
        with httpx.Client(trust_env=False, timeout=2) as client:
            while time.monotonic() < deadline:
                if self.error:
                    return self.error
                if self.server and self.server.started and self.worker.is_alive():
                    try:
                        response = client.get(f"http://127.0.0.1:{self.port}/")
                    except httpx.RequestError:
                        pass
                    else:
                        if response.status_code != 200:
                            return f"Главная страница FastAPI вернула HTTP {response.status_code}."
                        if b"SellerGuard" not in response.content:
                            return "FastAPI вернул неожиданную главную страницу."
                        return None
                time.sleep(.15)
        return "FastAPI не ответил за 30 секунд. Проверьте доступность базы данных и повторите проверку."


@asynccontextmanager
async def lifespan(application):
    backend = Backend()
    backend.worker.start()
    try:
        # Keep Streamlit available even while FastAPI is connecting to PostgreSQL.
        yield {"backend": backend}
    finally:
        backend.stopping.set()
        if backend.server:
            backend.server.should_exit = True
        await asyncio.to_thread(backend.worker.join, 8)


async def seller(request: Request):
    """Same-origin gateway. Never forward the Streamlit session or share a cookie jar."""
    path = request.path_params["path"]
    if path and not path.startswith(("api/", "static/")):
        return Response(status_code=404)
    backend = app.state["backend"]
    if backend.error or not backend.server or not backend.server.started or not backend.worker.is_alive():
        return Response(status_code=503)
    url = httpx.URL(scheme="http", host="127.0.0.1", port=backend.port,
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
    with st.spinner("Проверяем подключение к SellerGuard…"):
        error = app.state["backend"].check()
    if error:
        st.error("Не удалось открыть SellerGuard. " + error)
        st.button("Повторить проверку")
        return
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
