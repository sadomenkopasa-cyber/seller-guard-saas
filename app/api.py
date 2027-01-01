import os
import time
from typing import Annotated, Literal
from decimal import Decimal

from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Response, UploadFile, Form, Body
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import assistant, plans
from .outbound import mask
from .sheet_guard import csv_template
from .auth import CurrentStore as Account, DB
from .campaign import audit_campaign
from .catalog import COLUMNS, Item, ItemOut, EditItem, demo_items
from .exports import inspect_file, read
from .importer import complete, fill, save_import
from .db import Product, secret, Watch, Incident, bot_token

router = APIRouter(prefix="/api")
cipher = Fernet(secret("INTEGRATION_KEY"))


def commit(db, user=None, added=0):
    try:
        if added:
            db.flush()
            plans.check_growth(db, user, added)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Артикул уже существует на этой площадке")


def owned(user):
    return select(Product).where(Product.store_id == user.id)


def find(db, user, product_id):
    product = db.scalar(owned(user).where(Product.id == product_id))
    if not product:
        raise HTTPException(404, "Товар не найден")
    return product


@router.get("/campaign")
def campaign(user: Account, db: DB):
    return audit_campaign(db, user)


@router.get("/products", response_model=list[ItemOut])
def products(user: Account, db: DB):
    return db.scalars(owned(user).order_by(Product.id.desc())).all()


@router.post("/products", response_model=ItemOut, status_code=201)
def create(body: Item, user: Account, db: DB):
    user.require_market(body.market)
    product = Product(store_id=user.id, **body.model_dump())
    db.add(product)
    commit(db, user, 1)
    return product


@router.put("/products/{product_id}", response_model=ItemOut)
def edit(product_id: int, body: EditItem, user: Account, db: DB):
    product = find(db, user, product_id)
    user.require_market(body.market)
    if product.live:
        if product.live.external_id and (body.market, body.sku) != (product.market, product.sku):
            raise HTTPException(422, "Артикул и площадку связанного товара менять нельзя")
        if body.cost > 0:
            product.live.needs_cost = False
    if product.terms and (product.price != body.price or
                          (body.details and product.details and body.details.discount != product.details.discount)):
        product.terms.scenario_base = product.terms.scenario_discount = None
    if product.auto_price and (product.price != body.price or
            (body.details and "promo" in body.details.model_fields_set and
             body.details.promo != (product.details.promo if product.details else None))):
        db.delete(product.auto_price)
    values = body.model_dump(exclude={"details"})
    if product.details:
        extra = body.details.model_dump(exclude_unset=True) if body.details else {}
        fill(product, {**values, **extra}, product.details.missing, False)
    for k, v in values.items():
        setattr(product, k, v)
    commit(db)
    return product


@router.delete("/products/{product_id}")
def remove(product_id: int, user: Account, db: DB):
    product = find(db, user, product_id)
    for incident in db.scalars(select(Incident).filter_by(product_id=product.id, resolved=None)):
        incident.resolved = int(time.time())
    db.delete(product)
    commit(db)
    return {"ok": True}


@router.post("/products/demo")
def demo(user: Account, db: DB):
    existing = {(p.market, p.sku) for p in db.scalars(owned(user))}
    items = []
    for item in demo_items():
        if user.marketplace != "Оба":
            item.market = user.marketplace
        if (item.market, item.sku) not in existing:
            items.append(Product(store_id=user.id, **item.model_dump()))
    db.add_all(reversed(items))
    commit(db, user, len(items))
    return {"added": len(items)}


@router.get("/template.csv")
def template(user: Account):
    template = csv_template([[*COLUMNS.values(), "Остаток, шт.", "Средние продажи в день, шт."], ["WB", "WB-01", "Рюкзак", 1190, 6, 125, 87, 3490, 18, 14, 3]])
    return Response(template,
                    media_type="text/csv", headers={"Content-Disposition": "attachment; filename=products.csv"})


Market = Literal["WB", "Ozon"]


@router.post("/products/import/inspect")
def inspect_upload(file: UploadFile, user: Account,
                   kind: Literal["goods", "prices", "fees", "single"] = Form(...)):
    return inspect_file(file, kind)


def import_summary(result, warnings):
    if warnings:
        result["warnings"] = warnings
        result["skipped"] = sum(w["skipped"] for w in warnings)
    return result


@router.post("/products/import")
def upload(file: UploadFile, user: Account, db: DB, market: Market | None = Form(None),
           file_sku: int | None = Form(None)):
    warnings = []
    rows = read(file, "single", market, file_sku, warnings)
    result = save_import(db, user, rows)
    commit(db, user, result["added"])
    if market is None:
        result = {k: result[k] for k in ("added", "updated")}
    return import_summary(result, warnings)


@router.post("/products/import/batch")
def batch(goods: UploadFile, prices: UploadFile, fees: UploadFile,
          user: Account, db: DB, market: Market = Form(...),
          goods_sku: int | None = Form(None), prices_sku: int | None = Form(None),
          fees_sku: int | None = Form(None)):
    warnings = []
    if sum(f.size or 0 for f in (goods, prices, fees)) > 100 * 1024**2:
        raise HTTPException(413, "На пакет допускается до 100 МБ")
    result = save_import(db, user, read(goods, "goods", market, goods_sku, warnings),
                         read(prices, "prices", market, prices_sku, warnings),
                         read(fees, "fees", market, fees_sku, warnings))
    commit(db, user, result["added"])
    return import_summary(result, warnings)


@router.patch("/products/import/complete")
def fill_missing(user: Account, db: DB,
                 changes: dict[int, dict[str, str]] = Body(..., min_length=1)):
    result = complete(db, user, changes)
    commit(db)
    return result


Token = Annotated[str, Field(min_length=1, max_length=8192, pattern=r"^[!-~]+$")]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    openai_key: Token | None = None
    openai_base_url: str | None = Field(None,max_length=512)
    wb_reply_key: Token | None = None
    ozon_reply_key: Token | None = None
    reply_confirmed: bool = False
    wb_key: Token | None = None
    ozon_key: Token | None = None
    ozon_client: str | None = Field(None, pattern=r"^[0-9]{1,24}$")
    telegram: str | None = Field(None, pattern=r"^-?[1-9][0-9]{0,19}$")
    readonly_confirmed: bool = False
    threshold: Decimal = Field(default=15, ge=0, lt=100, decimal_places=2)
    hours: Literal[0, 1, 2, 4, 6, 8, 12, 24] = 4
    weekly: bool = True


@router.get("/settings")
def settings(user: Account, db: DB):
    w = db.get(Watch, user.id)
    active = plans.effective(user) != "free"
    from . import reviews
    return {"wb_mask":mask(cipher,user.wb_key), "ozon_mask":mask(cipher,user.ozon_key),
            **reviews.settings(db,user.id), **assistant.settings(db,user.id),"wb_saved": bool(user.wb_key), "ozon_saved": bool(user.ozon_key),
            "ozon_client": user.ozon_client, "telegram": user.telegram,
            "threshold": w.threshold, "hours": w.hours if active else 0, "weekly": active and w.weekly,
            "next_audit": w.next_audit if active and w.hours else None, "next_report": w.next_report if active and w.weekly else None,
            "last_audit": w.last_audit, "last_report": w.last_report,
            "audit_status": w.audit_status, "report_status": w.report_status,
            "worker": os.getenv("SELLERGUARD_WORKER", "1") != "0",
            "bot": bool(bot_token())}


@router.patch("/settings")
def update_settings(body: Settings, user: Account, db: DB):
    if ("hours" in body.model_fields_set and body.hours) or ("weekly" in body.model_fields_set and body.weekly):
        plans.paid(user)
        if body.hours == 1 and plans.effective(user) != "business":
            plans.denied("Проверка каждый час доступна на тарифе «Бизнес».", "business")
    if body.wb_key or body.wb_reply_key:
        user.require_market("WB")
    if body.ozon_key or body.ozon_reply_key or body.ozon_client:
        user.require_market("Ozon")
    if (body.wb_key or body.ozon_key) and not body.readonly_confirmed:
        raise HTTPException(422, "Подтвердите, что ключи имеют доступ только на чтение")
    w = db.get(Watch, user.id)
    if "hours" in body.model_fields_set and body.hours != w.hours:
        w.next_audit = int(time.time()) + body.hours * 3600
    from . import reviews
    reviews.configure(db,user.id,body)
    assistant.configure(db,user.id,body.model_dump(exclude_unset=True),cipher)
    for field, value in body.model_dump(exclude_unset=True, include={"wb_key","ozon_key","ozon_client","telegram","hours","threshold","weekly"}).items():
        if field in {"hours", "threshold", "weekly"}:
            setattr(w, field, value)
            continue
        if field in ("wb_key", "ozon_key") and value:
            value = cipher.encrypt(value.encode()).decode()
        setattr(user, field, value)
    db.commit()
    return settings(user, db)
