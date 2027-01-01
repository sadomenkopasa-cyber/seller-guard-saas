from contextlib import asynccontextmanager
import asyncio
import logging
from starlette.datastructures import Headers, MutableHeaders
from starlette.formparsers import MultiPartException

from fastapi import FastAPI, Request, Depends
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import api, auth, jobs, desk, owner, assistant, billing, plans, reviews, stores, pricing, ad_api
from .catalog import COLUMNS
from .db import Base, ROOT, engine, production, secret

FRONT = ROOT / "frontend"


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    plans.migrate(engine)
    stores.migrate(engine)
    with jobs.background():
        yield
    engine.dispose()


def validate_secrets():
    if not production():
        return
    keys = [auth.KEY, reviews.SIGNING_KEY, secret("INTEGRATION_KEY")]
    if any(len(k) < 32 for k in keys) or len(set(keys)) != 3:
        raise RuntimeError("Нужны три разных ключа для JWT, отзывов и интеграций")


class Guard:
    def __init__(self, app):
        self.app = app
        self.inspections = asyncio.Semaphore(3)  # The batch form previews three files together.
        self.imports = asyncio.Semaphore(2)
        self.passwords = asyncio.Semaphore(4)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path = scope["path"]
        started = exceeded = False
        received = 0

        async def secured(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                h = MutableHeaders(scope=message)
                h["X-Content-Type-Options"] = "nosniff"
                h["X-Frame-Options"] = "DENY"
                h["Referrer-Policy"] = "no-referrer"
                h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                h["Content-Security-Policy"] = (
                    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
                )
                if production():
                    h["Strict-Transport-Security"] = "max-age=31536000"
                if path.startswith("/api/"):
                    h["Cache-Control"] = "no-store"
            await send(message)

        async def error(code, detail):
            await JSONResponse({"detail": detail}, code)(scope, receive, secured)

        upload = path.startswith(("/api/products/import", "/api/sales/import", "/api/ads/import"))
        limit = 100 * 1024**2 if upload else 5_100_000
        if path.startswith(("/api/auth/", "/api/billing/", "/api/ai/", "/api/reviews/")):
            limit = 128 * 1024
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            if headers.get("x-sellerguard") != "1" or headers.get("sec-fetch-site") == "cross-site":
                return await error(403, "Недопустимый запрос")
        length = headers.get("content-length", "0")
        if not length.isdecimal() or len(length) > 16:
            return await error(400, "Некорректный размер запроса")
        if int(length) > limit:
            return await error(413, "Превышен размер запроса. Для импорта максимум 100 МБ")

        async def bounded():
            nonlocal received, exceeded
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                exceeded = True
                raise MultiPartException("Превышен размер запроса")
            return message

        async def respond(message):
            if not exceeded:
                await secured(message)

        gate = None
        if path == "/api/products/import/inspect":
            gate = self.inspections
        elif upload:
            gate = self.imports
        elif path in ("/api/auth/login", "/api/auth/register"):
            gate = self.passwords
        try:
            if gate:
                if gate.locked():
                    return await error(429, "Сервер занят. Повторите через несколько секунд.")
                async with gate:
                    await self.app(scope, bounded, respond)
            else:
                await self.app(scope, bounded, respond)
        except Exception as exc:
            if started:
                raise
            if not exceeded:
                logging.getLogger("uvicorn.error").error("Request failed (%s)", type(exc).__name__)
                return await error(500, "Ошибка обработки запроса")
        if exceeded:
            await error(413, "Превышен размер запроса")


validate_secrets()
for name in ("httpx", "httpcore", "httpcore.http11", "httpcore.connection"):
    logging.getLogger(name).setLevel(logging.WARNING)
app = FastAPI(title="SellerGuard", lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None if production() else "/openapi.json")
app.add_middleware(Guard)
app.include_router(auth.router)
app.include_router(billing.public)
for module in (stores, pricing, reviews, billing, api, jobs, desk, owner, assistant, ad_api):
    app.include_router(module.router, dependencies=[Depends(auth.current_user)])
app.mount("/static", StaticFiles(directory=FRONT / "static"), name="static")


@app.exception_handler(RequestValidationError)
async def validation(request, exc):
    field = (exc.errors()[0]["loc"] or ["body"])[-1]
    names = {**COLUMNS, "password": "Пароль (8–128 символов)", "email": "Email",
             "hours": "Интервал аудита", "threshold": "Минимальный порог маржинальности",
             "telegram": "Telegram Chat ID", "ozon_client": "Ozon Client ID"}
    return JSONResponse({"detail": f"Проверьте поле «{names.get(field, 'значение')}»"}, 422)


@app.get("/")
def index():
    return FileResponse(FRONT / "index.html")
