"""Fixed-window budgets shared by all workers via SQLite/PostgreSQL."""
import hashlib
import hmac
import time

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.dialects import sqlite, postgresql
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, SessionLocal, secret

# seconds, IP budget, account budget
BUDGETS = {
    "login": (600, 40, 10),
    "register": (3600, 10, 4),
    "promo": (600, 30, 5),
    "payment": (3600, 30, 5),
    "ai": (60, 60, 15),
    "telegram": (600, 40, 5),
    "write": (60, 60, 15),
    "sync": (60, 60, 15),
    "upload": (60, 100, 40),
    "export": (60, 40, 12),
}
ROUTES = {
    "/api/ads/import": "upload", "/api/ads/demo": "write",
    "/api/ads/sync/{market}": "sync", "/api/ads/connection/{market}": "write",
    "/api/billing/promo": "promo", "/api/billing/request": "payment",
    "/api/billing/demo": "payment", "/api/report": "telegram",
    "/api/telegram/test": "telegram", "/api/audit": "sync",
    "/api/sync/{market}": "sync", "/api/sales/sync/{market}": "sync",
    "/api/reviews/{market}": "sync", "/api/reviews/{market}/send": "write",
    "/api/reviews/{market}/generate": "ai", "/api/ai/{pid}/seo": "ai",
    "/api/ai/{pid}/review": "ai", "/api/products/import": "upload",
    "/api/products/import/batch": "upload", "/api/products/import/inspect": "upload",
    "/api/sales/import": "upload", "/api/desk/export.xlsx": "export",
}
SALT = secret("JWT_SECRET").encode()


class Window(Base):
    __tablename__ = "request_budgets"
    key: Mapped[str] = mapped_column(primary_key=True)
    until: Mapped[int] = mapped_column(index=True)
    hits: Mapped[int]


def consume(request, group, identity):
    seconds, ip_limit, user_limit = BUDGETS[group]
    now = int(time.time())
    until = (now // seconds + 1) * seconds
    ip = request.client.host if request.client else "unknown"
    with SessionLocal() as db:
        dialect = sqlite if db.get_bind().dialect.name == "sqlite" else postgresql
        db.execute(delete(Window).where(Window.until <= now))
        for kind, subject, limit in (("ip", ip, ip_limit), ("user", identity, user_limit)):
            raw = f"budget:{group}:{kind}:{subject}:{until}".encode()
            key = hmac.new(SALT, raw, hashlib.sha256).hexdigest()
            stmt = dialect.insert(Window).values(key=key, until=until, hits=1)
            accepted = db.scalar(stmt.on_conflict_do_update(
                index_elements=[Window.key], set_={"hits": Window.hits + 1},
                where=Window.hits < limit).returning(Window.hits))
            if accepted is None:
                db.commit()
                raise HTTPException(429, f"Лимит запросов. Повторите через {until-now} с.",
                                    headers={"Retry-After": str(until-now)})
        db.commit()
