import os
import secrets
from decimal import Decimal
from dotenv import dotenv_values
from pathlib import Path

from sqlalchemy import JSON, ForeignKey, Numeric, String, UniqueConstraint, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker, relationship

ROOT = Path(__file__).resolve().parents[1]
for setting, value in dotenv_values(ROOT / ".env").items():
    if setting != "TELEGRAM_BOT_TOKEN" and value is not None:
        os.environ.setdefault(setting, value)


def production():
    return os.getenv("SELLERGUARD_PRODUCTION", "0").lower() in {"1", "true", "yes"}


def bot_token():
    # Allow local token setup and rotation without restarting the server.
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if token is None:
        token = dotenv_values(ROOT / ".env", encoding="utf-8-sig").get("TELEGRAM_BOT_TOKEN")
    return (token or "").strip()


DATA = Path(os.getenv("SELLERGUARD_DATA", ROOT / "data")).resolve()
DATA.mkdir(exist_ok=True, parents=True)


def database_url():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{DATA / 'seller.db'}"
    scheme, separator, rest = url.partition("://")
    if separator and scheme.lower() in {"postgres", "postgresql", "postgresql+psycopg2"}:
        # Keep percent-encoded credentials and provider options such as sslmode intact.
        return "postgresql+psycopg://" + rest
    return url


URL = database_url()
engine = create_engine(URL, hide_parameters=True, pool_pre_ping=True, connect_args=(
    {"check_same_thread": False, "timeout": 10} if URL.startswith("sqlite") else {"connect_timeout": 10} if URL.startswith("postgresql") else {}
))
SessionLocal = sessionmaker(engine, expire_on_commit=False)


if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")


def session():
    with SessionLocal() as db:
        yield db


# Preserve existing key names and local secret files when upgrading installations.
CLOUD_SECRETS = {"JWT_SECRET": "SECRET_KEY", "INTEGRATION_KEY": "ENCRYPTION_KEY"}


def secret(name):
    alias = CLOUD_SECRETS.get(name)
    if value := os.getenv(name) or (alias and os.getenv(alias)):
        return value
    if production():
        raise RuntimeError(f"В production требуется переменная {alias or name}")
    path = DATA / name
    if not path.exists():
        try:
            with path.open("x", encoding="ascii") as f:
                path.chmod(0o600)
                f.write(secrets.token_urlsafe(32) + "=")
        except FileExistsError:
            pass
    return path.read_text(encoding="ascii").strip()


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str]
    plan_code: Mapped[str] = mapped_column(String(16), server_default="free")
    plan_expires_at: Mapped[int | None]
    is_admin: Mapped[bool] = mapped_column(default=False)
    plan_demo: Mapped[bool] = mapped_column(default=False)


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (UniqueConstraint("user_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    owner: Mapped[User] = relationship()
    name: Mapped[str] = mapped_column(String(100), default="Основной магазин")
    marketplace: Mapped[str] = mapped_column(String(8), default="Оба")
    wb_key: Mapped[str | None]
    ozon_key: Mapped[str | None]
    ozon_client: Mapped[str | None]
    telegram: Mapped[str | None]

    def accepts(self, market):
        return self.marketplace in ("Оба", market)

    def require_market(self, market):
        if not self.accepts(market):
            from fastapi import HTTPException
            raise HTTPException(422, "Выберите площадку текущего магазина: " + self.marketplace)


class Login(Base):
    __tablename__ = "logins"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires: Mapped[int]


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("store_id", "market", "sku"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"))
    market: Mapped[str] = mapped_column(String(4))
    sku: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    tax: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    logistics: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    buyout: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    commission: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))

    auto_price: Mapped["AutoPrice | None"] = relationship(lazy="selectin", passive_deletes="all")
    live: Mapped["Listing | None"] = relationship(lazy="selectin", passive_deletes="all")


    terms: Mapped["Terms | None"] = relationship(lazy="selectin", passive_deletes="all")

    details: Mapped["ImportDetails | None"] = relationship(lazy="selectin", passive_deletes="all")


class ImportDetails(Base):
    __tablename__ = "import_details"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    category: Mapped[str | None]
    subject: Mapped[str | None]
    discount: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    promo: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    returns: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    current: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    missing: Mapped[list[str]] = mapped_column(JSON, default=list)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)


class Listing(Base):
    """External snapshot, separate from seller-supplied inputs."""
    __tablename__ = "listings"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    external_id: Mapped[str | None]
    current: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    discount: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    stock: Mapped[int | None]
    tariff: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    synced: Mapped[int | None]
    needs_cost: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)
    last_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    last_discount: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))


class Watch(Base):
    __tablename__ = "watch"
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True)
    threshold: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=15)
    hours: Mapped[int] = mapped_column(default=4)
    weekly: Mapped[bool] = mapped_column(default=True)
    next_audit: Mapped[int]
    next_report: Mapped[int]
    last_audit: Mapped[int | None]
    last_report: Mapped[int | None]
    audit_status: Mapped[str | None]
    report_status: Mapped[str | None]


class SyncLog(Base):
    __tablename__ = "sync_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), index=True)
    market: Mapped[str]
    at: Mapped[int]
    ok: Mapped[bool]
    message: Mapped[str]


class Incident(Base):
    __tablename__ = "incidents"
    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    market: Mapped[str]
    sku: Mapped[str]
    name: Mapped[str]
    reason: Mapped[str]
    price: Mapped[str]
    margin: Mapped[str | None]
    profit: Mapped[str | None]
    safe: Mapped[str | None]
    opened: Mapped[int]
    checked: Mapped[int]
    resolved: Mapped[int | None]
    sent: Mapped[int | None]
    delivery: Mapped[str | None]


class CampaignLine(Base):
    """Last batch per store. Keep submitted prices separate from live listing prices."""
    __tablename__ = "campaign_lines"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), index=True)
    position: Mapped[int]
    sku: Mapped[str]
    nm_id: Mapped[str | None]
    plan_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    offer_base: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    promo: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    coupon: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    source: Mapped[str]


class Terms(Base):
    __tablename__ = "product_terms"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    target: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    spp: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=0)
    ads: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=0)
    acquiring: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("1.5"))
    packaging: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    storage: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    basis: Mapped[str] = mapped_column(default="seller")
    # Keep hypothetical edit separate from both the offer cap and a synced price.
    scenario_base: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    scenario_discount: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))


class Policy(Base):
    __tablename__ = "audit_policy"
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True)
    strict: Mapped[bool] = mapped_column(default=False)
    limit: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=15)


class TemplateData(Base):
    __tablename__ = "template_data"
    product_id: Mapped[int] = mapped_column(ForeignKey("campaign_lines.product_id", ondelete="CASCADE"), primary_key=True)
    brand: Mapped[str | None]
    barcode: Mapped[str | None]
    supplier: Mapped[str | None]



class AutoPrice(Base):
    """Promotion-only override. Original offer, normal price and discount remain intact."""
    __tablename__ = "auto_prices"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), index=True)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    promo: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    base: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    previous: Mapped[list[str] | None] = mapped_column(JSON)
    batch: Mapped[str | None] = mapped_column(index=True)
