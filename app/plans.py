"""Entitlements are checked on use, including between scheduler ticks."""
import os
import time

from fastapi import HTTPException
from sqlalchemy import func, inspect, select, text
from sqlalchemy.dialects import sqlite, postgresql
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, User, Product, Store, production

PLANS = {
    "free": dict(name="Старт", stores=1, products=25, ai=10, RUB=0, BYN=0),
    "pro": dict(name="Профи", stores=3, products=1000, ai=100, RUB=1490, BYN=50),
    "business": dict(name="Бизнес", stores=None, products=50000, ai=500, RUB=3490, BYN=115),
}


class Bootstrap(Base):
    __tablename__ = "admin_bootstrap"
    id: Mapped[int] = mapped_column(primary_key=True)


def first_admin(db, user):
    if user is None or production():
        return
    dialect = sqlite if db.get_bind().dialect.name == "sqlite" else postgresql
    claim = dialect.insert(Bootstrap).values(id=1).on_conflict_do_nothing()
    if db.scalar(claim.returning(Bootstrap.id)):
        user.is_admin = True


def migrate(engine):
    from sqlalchemy.orm import Session
    with engine.begin() as conn:
        columns = {c["name"] for c in inspect(conn).get_columns("users")}
        migrations = {
            "plan_code": "ALTER TABLE users ADD COLUMN plan_code VARCHAR(16) NOT NULL DEFAULT 'free'",
            "plan_expires_at": "ALTER TABLE users ADD COLUMN plan_expires_at BIGINT",
            "is_admin": "ALTER TABLE users ADD COLUMN is_admin BOOLEAN NOT NULL DEFAULT FALSE",
            "plan_demo": "ALTER TABLE users ADD COLUMN plan_demo BOOLEAN NOT NULL DEFAULT FALSE",
        }
        for name, statement in migrations.items():
            if name not in columns:
                conn.execute(text(statement))
    with Session(engine) as db:
        first_admin(db, db.scalar(select(User).order_by(User.id).limit(1)))
        db.commit()


def demo_enabled():
    return not production() and os.getenv("SELLERGUARD_DEMO_PAYMENTS") == "1"


def effective(user):
    if isinstance(user, Store):
        user = user.owner
    if (user.plan_code in PLANS and (user.plan_expires_at or 0) > time.time()
            and (not user.plan_demo or demo_enabled())):
        return user.plan_code
    return "free"


def denied(message, plan="pro"):
    raise HTTPException(402, dict(message=message, plan=plan))


def paid(user):
    if effective(user) == "free":
        denied("Автопроверки, API площадок и отчёты в Telegram доступны с тарифа «Профи».")


def count_products(db, uid):
    return db.scalar(select(func.count()).select_from(Product).join(Store).where(Store.user_id == uid))


def check_growth(db, user, added):
    if not added:
        return
    # Called after flush, inside the same transaction. Serialize counts on PostgreSQL.
    user = user.owner
    db.refresh(user, with_for_update=True)
    total = count_products(db, user.id)
    plan = PLANS[effective(user)]
    if total > plan["products"]:
        denied(f'На тарифе «{plan["name"]}» доступно {plan["products"]} товаров. '
               f'Получилось бы {total}. Каталог не изменён.',
               "pro" if total <= 1000 else "business" if total <= 50000 else None)
