"""Streamlit entry point. The browser only connects to the HTTPS Quick Tunnel."""
import streamlit as st

st.set_page_config(page_title="SellerGuard", layout="wide", initial_sidebar_state="collapsed")
steps = ("1. Подключение к базе данных...", "2. Запуск FastAPI...", "3. Поднятие защищённого канала...")
placeholder = st.empty()
status = placeholder.status("Запуск SellerGuard...", expanded=True)
status.write(steps[0])

# Send the first UI delta before importing the server and HTTP client.
import atexit
from collections import deque
import errno
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

import httpx
from starlette.datastructures import MutableHeaders
import uvicorn

RELEASE = "2026.12.2"
SHA256 = "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"
DOWNLOAD = f"https://github.com/cloudflare/cloudflared/releases/download/{RELEASE}/cloudflared-linux-amd64"
PUBLIC_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com(?=[\s/|]|$)")


class LaunchError(Exception):
    """Only messages safe for public display."""


def binary():
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "amd64"):
        executable = shutil.which("cloudflared")
        if not executable:
            raise LaunchError("Установите cloudflared для этой платформы и добавьте его в PATH.")
        return executable
    target = Path("/tmp/cloudflared")
    if (target.is_file() and not target.is_symlink() and target.stat().st_uid == os.getuid()
            and target.stat().st_size < 60_000_000 and os.access(target, os.X_OK)
            and hashlib.sha256(target.read_bytes()).hexdigest() == SHA256):
        return str(target)
    # httpx timeout bounds each read. Also limit the entire transfer, including redirects.
    finished = threading.Event()
    failures = []
    deadline = time.monotonic() + 10

    def download():
        try:
            download_binary(target, deadline)
        except Exception as exc:
            failures.append(exc)
        finally:
            finished.set()

    threading.Thread(target=download, name="seller-download", daemon=True).start()
    if not finished.wait(10) or (failures and isinstance(failures[0], httpx.TimeoutException)):
        raise LaunchError("Не удалось скачать cloudflared за 10 секунд.")
    if failures:
        raise failures[0]
    return str(target)


def download_binary(target, deadline):
    with tempfile.NamedTemporaryFile(dir="/tmp", delete=False) as out:
        temp = Path(out.name)
    try:
        digest = hashlib.sha256()
        with httpx.stream("GET", DOWNLOAD, follow_redirects=True, timeout=10) as response, temp.open("wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                if time.monotonic() >= deadline:
                    raise LaunchError("Не удалось скачать cloudflared за 10 секунд.")
                if out.tell()+len(chunk) > 60_000_000:
                    raise LaunchError("Неверный размер cloudflared.")
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != SHA256:
            raise LaunchError("Контрольная сумма cloudflared не совпала. Запуск отменён.")
        temp.chmod(0o700)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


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

    def __init__(self, origin):
        self.stage = 1
        self.started_at = time.monotonic()
        self.events = deque(maxlen=20)
        self.done = threading.Event()
        self.failure = None
        self.origin = origin
        self.process = None
        self.url = None
        self.port = 8000
        self.error = None
        self.server = None
        self.stopping = threading.Event()
        self.worker = threading.Thread(target=self.run, name="seller-uvicorn", daemon=True)

    def record(self, message):
        self.events.append(f"{time.monotonic() - self.started_at:.2f} с  {message}")

    def start(self):
        try:
            self.record("Проверка соединения с БД")
            self.worker.start()
            if error := self.check():
                raise LaunchError(error)
            self.stage = 3
            self.record("FastAPI GET / → HTTP 200. Проверка cloudflared")
            self.tunnel()
        except LaunchError as exc:
            self.failure = str(exc)
        except httpx.HTTPStatusError as exc:
            self.failure = f"Скачивание cloudflared завершилось с HTTP {exc.response.status_code}."
        except Exception as exc:
            self.failure = f"{type(exc).__name__} на этапе {self.stage}. Проверьте журнал Streamlit."
        finally:
            if self.failure:
                self.record(self.failure)
            self.done.set()
            if self.failure:
                self.close()

    def run(self):
        try:
            from app.db import engine
            with engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
            if self.stopping.is_set():
                return
            self.stage = 2
            self.record("БД отвечает. Запуск FastAPI")
            from app.main import app as fastapi

            async def wrapped(scope, receive, send):
                # Uvicorn handles lifespan failures internally. Capture the reason first.
                if scope["type"] != "lifespan":
                    if scope.get("path") != "/":
                        return await fastapi(scope, receive, send)

                    async def embedded(message):
                        if message["type"] == "http.response.start":
                            headers = MutableHeaders(scope=message)
                            del headers["x-frame-options"]
                            headers["content-security-policy"] = headers["content-security-policy"].replace(
                                "frame-ancestors 'none'", "frame-ancestors " + self.origin)
                        await send(message)

                    return await fastapi(scope, receive, embedded)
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
        deadline = time.monotonic() + 10
        connected = False
        with httpx.Client(trust_env=False, timeout=2) as client:
            while not self.stopping.is_set():
                if self.stage == 2 and not connected:
                    connected = True
                    deadline = time.monotonic() + timeout
                if time.monotonic() >= deadline:
                    if not connected:
                        return "База данных не ответила за 10 секунд. Проверьте DATABASE_URL и доступность БД."
                    break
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


    def tunnel(self):
        # Never pass the database password or signing keys to the child process.
        env = {k: os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","SSL_CERT_FILE") if k in os.environ}
        self.process = subprocess.Popen(
            [binary(), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", env=env)
        self.record("cloudflared запущен. Ожидание ссылки и регистрации")
        ready = threading.Event()
        registered = threading.Event()

        def watch():
            # Drain stderr for the entire process lifetime so the pipe cannot fill.
            for line in self.process.stdout:
                if not self.url and (match := PUBLIC_URL.search(line)):
                    self.url = match.group()
                    self.record("Получен адрес Quick Tunnel")
                # Only expose diagnostic markers, never raw subprocess output.
                for marker in ("ERR", "WRN", "timeout", "connection refused", "no such host",
                               "failed to request quick tunnel", "failed to dial", "429", "TLS handshake"):
                    if marker.lower() in line.lower().split() or (" " in marker and marker in line.lower()):
                        self.record("cloudflared · " + marker)
                if "Registered tunnel connection" in line:
                    self.record("Туннель зарегистрирован")
                    registered.set()
                if registered.is_set() and self.url:
                    ready.set()
            ready.set()

        threading.Thread(target=watch, daemon=True, name="seller-cloudflared").start()
        if not ready.wait(15):
            raise LaunchError("Cloudflare не подключился за 15 секунд. "
                              "Проверьте доступность Quick Tunnels и исходящих соединений на порт 7844.")
        if not registered.is_set() or not self.alive():
            self.record(f"cloudflared завершился, код {self.process.poll()}")
            raise LaunchError("Cloudflare завершил работу до подключения. "
                              "Проверьте доступность Quick Tunnels и исходящих соединений на порт 7844.")

    def alive(self):
        return bool(self.url and self.worker.is_alive() and self.process.poll() is None)

    def close(self):
        if self.stopping.is_set():
            return
        self.stopping.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.server:
            self.server.should_exit = True
        if self.worker.ident is not None:
            self.worker.join(timeout=5)


def release(service):
    atexit.unregister(service.close)
    service.close()


@st.cache_resource(show_spinner=False, validate=lambda service: not service.done.is_set() or service.alive(), on_release=release)
def launch(_origin):
    configure()
    os.environ["SELLERGUARD_PRODUCTION"] = "1"
    service = Backend(_origin)
    threading.Thread(target=service.start, name="seller-startup", daemon=True).start()
    atexit.register(service.close)
    return service


def dashboard():
    # A cloud proxy can rewrite Host to an internal address.
    browser_host = urlsplit(st.context.url or "").hostname or ""
    host = urlsplit("//" + st.context.headers.get("Host", "")).hostname or browser_host
    if not host.endswith(".streamlit.app") and browser_host.endswith(".streamlit.app"):
        host = browser_host
    if re.fullmatch(r"[a-z0-9-]+\.streamlit\.app", host):
        origin = "https://" + host
    elif host in ("localhost","127.0.0.1"):
        origin = "http://" + host + ":*"
    else:
        origin = "'none'"
    service = None
    try:
        service = launch(origin)
        shown = 1
        while True:
            finished = service.done.wait(.1)
            while shown < service.stage:
                status.write(steps[shown])
                shown += 1
            if finished:
                break
        if service.failure:
            raise LaunchError(service.failure)
    except Exception as exc:
        message = str(exc) if isinstance(exc, LaunchError) else startup_message(exc)
        status.update(label="Ошибка запуска SellerGuard", state="error", expanded=True)
        st.error("Не удалось открыть SellerGuard. " + message)
        st.code("\n".join(service.events.copy()) if service else "Настройка окружения · " + message)
        st.button("Повторить запуск")
        return
    placeholder.empty()
    st.html("""
        <style>
        [data-testid="stHeader"], [data-testid="stToolbar"], footer {display:none!important}
        [data-testid="stMainBlockContainer"] {max-width:none!important;padding:0!important}
        [data-testid="stMain"] [data-testid="stVerticalBlock"] {gap:0}
        [data-testid="stLinkButton"] {padding:6px 12px;text-align:right}
        iframe[src*=".trycloudflare.com"] {display:block;border:0;width:100%;height:calc(100dvh - 54px)}
        </style>
    """)
    st.link_button("Открыть в новой вкладке на весь экран", service.url)
    st.components.v1.iframe(service.url, height=960, scrolling=True)


dashboard()
