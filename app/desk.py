"""Account-scoped desk, simulations, transactional bulk changes and export."""
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Response, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func, delete, update, insert
from . import stock as warehouse
from .desk_index import AuditRow, ensure_index, products, status, predicates, chunks
from .catalog import ItemOut

from .auth import CurrentStore as Account, DB
from .campaign import inventory, line, policy
from .catalog import Money, Percent
from .db import AutoPrice, CampaignLine, ImportDetails, Policy, Product, Terms, Watch
from .economics import evaluate, inputs
from .importer import fill
from .workbook import corrected_file
from .plans import count_products

router = APIRouter(prefix="/api/desk")


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Mode(Schema):
    strict: bool
    limit: Percent


class Parameters(Schema):
    target: Percent = Field(lt=100)
    tax: Percent
    basis: Literal["seller", "buyer"]
    buyout: Percent = Field(gt=0)
    acquiring: Percent
    ads: Percent
    packaging: Money


class Scenario(Parameters):
    price: Money = Field(gt=0)
    discount: Percent = Field(lt=100)
    promo: Percent = Field(lt=100)
    spp: Percent
    cost: Money
    storage: Money
    commission: Percent
    logistics: Money
    returns: Money


class Preview(Mode):
    values: Scenario


class Selection(Schema):
    scope: Literal["catalog","campaign"]
    market: Literal["WB","Ozon",""] = ""
    q: str = ""
    stock: warehouse.Level = ""
    category: Literal["total","good","bad","missing"] = "total"


class Bulk(Schema):
    selection: Selection | None = None
    ids: list[int] | None = Field(default=None, min_length=1)
    fields: set[Literal["tax", "target", "basis", "buyout", "acquiring", "ads", "packaging"]] = Field(min_length=1)
    values: Parameters


def conditions(db, uid, mode, selection, summarize=False):
    base = predicates(uid, mode, selection.scope, selection.market, selection.q)
    totals, rates = None, {}
    if summarize or selection.stock:
        totals, rates = warehouse.selection(db, uid, mode, base, selection.stock,
                                           selection.category, selection.market)
    return base, totals, rates


def filtered(query, mode, selection, base):
    order = AuditRow.position if selection.scope == "campaign" else AuditRow.product_id.desc()
    if selection.category != "total":
        query = query.where(status(mode) == selection.category)
    return query.where(*base).order_by(order, AuditRow.product_id)


@router.get("")
def desk(user: Account, db: DB, page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=100),
         scope: Literal["catalog","campaign","auto"]="catalog", q: str="", market: str="",
         category: Literal["total","good","bad","missing"]="total", promo_only: bool | None = None, stock: warehouse.Level = ""):
    uid = user.id
    default = db.get(Watch, uid).threshold
    ensure_index(db, uid, default)
    mode = policy(db, uid)
    a = AuditRow
    total, campaigns = db.execute(select(func.count(a.product_id),func.count(a.position))
                                  .where(a.store_id == uid)).one()
    if promo_only is not None:
        scope = "campaign" if promo_only else "catalog"
    if scope == "auto":
        scope = "campaign" if campaigns else "catalog"
    selection = Selection(scope=scope, market=market, q=q, category=category, stock=stock)
    base, stock_summary, rates = conditions(db, uid, mode, selection, True)
    group = status(mode)
    counts = dict(total=0,good=0,bad=0,missing=0,incomplete=0)
    for k,n in db.execute(select(group,func.count()).where(*base).group_by(group)):
        counts[k] = n
        counts["total"] += n
    found = counts[category]
    page = min(page,max(1,(found+size-1)//size))
    keys = list(db.scalars(filtered(select(a.product_id), mode, selection, base).limit(size).offset((page-1)*size)))
    rows = {p.id:(p,o) for p,o in db.execute(products(uid).where(Product.id.in_(keys)))}
    projections = {pid: info for pid, _, _, info, _, _ in warehouse.forecast(db, uid, rates, page=keys)}
    lines, items = [], []
    for key in keys:
        if key not in rows:
            continue
        p, offer = rows[key]
        values = inputs(p,default,offer)
        lines.append(dict(**line(p,offer,values,mode),values=values, stock=projections.get(key)))
        items.append(ItemOut.model_validate(p).model_dump(mode="json"))
    undo = db.scalar(select(AutoPrice.batch).filter_by(store_id=uid).where(AutoPrice.batch.is_not(None)).limit(1))
    return dict(stock_summary=stock_summary, account_total=count_products(db, user.user_id),undo=undo, **mode,threshold=default,lines=lines,items=items,page=page,size=size,found=found,
                counts=counts,total=total,campaigns=campaigns,scope=scope)


@router.put("/mode")
def save_mode(body: Mode, user: Account, db: DB):
    db.merge(Policy(store_id=user.id, **body.model_dump()))
    db.commit()
    return body


def apply_parameters(p, values):
    if not p.terms:
        p.terms = Terms()
    for key, value in values.items():
        if key in ("tax", "buyout"):
            setattr(p, key, value)
            if p.details:
                p.details.missing = [k for k in p.details.missing if k != key]
        else:
            setattr(p.terms, key, value)


@router.patch("/bulk")
def bulk(body: Bulk, user: Account, db: DB):
    uid = user.id
    if body.ids and body.selection:
        raise HTTPException(422,"Укажите один способ выбора товаров")
    if body.selection:
        ensure_index(db, uid, db.get(Watch, uid).threshold)
        mode = policy(db, uid)
        base, _, _ = conditions(db, uid, mode, body.selection)
        keys = list(db.scalars(filtered(select(AuditRow.product_id), mode, body.selection, base)))
    elif body.ids:
        keys = []
        for part in chunks(set(body.ids)):
            keys.extend(db.scalars(select(Product.id).where(Product.store_id==uid, Product.id.in_(part))))
    else:
        keys = list(db.scalars(select(Product.id).where(Product.store_id==uid)))
    if not keys or (body.ids and len(keys)!=len(set(body.ids))):
        raise HTTPException(404,"Состав каталога изменился. Обновите страницу.")
    changes = body.values.model_dump(include=body.fields)
    if not body.selection and not body.ids and "target" in changes:
        db.get(Watch,uid).threshold = changes["target"]
        changes["target"] = None
    basic = {k:changes.pop(k) for k in ("tax","buyout") if k in changes}
    for part in chunks(keys):
        if basic:
            db.execute(update(Product.__table__).where(Product.id.in_(part)).values(**basic))
            gaps = [dict(product_id=i,missing=[k for k in missing if k not in basic])
                    for i,missing in db.execute(select(ImportDetails.product_id,ImportDetails.missing)
                    .where(ImportDetails.product_id.in_(part))) if basic.keys() & set(missing)]
            if gaps:
                db.execute(update(ImportDetails),gaps)
        if changes:
            existing = set(db.scalars(select(Terms.product_id).where(Terms.product_id.in_(part))))
            if existing:
                db.execute(update(Terms.__table__).where(Terms.product_id.in_(existing)).values(**changes))
            new = [dict(product_id=i,**changes) for i in part if i not in existing]
            if new:
                db.execute(insert(Terms.__table__),new)
        db.execute(delete(AuditRow).where(AuditRow.product_id.in_(part)))
    db.commit()
    return {"updated":len(keys)}


def lookup(db, uid, pid):
    row = db.execute(select(Product, CampaignLine).outerjoin(CampaignLine, (
        (CampaignLine.product_id == Product.id) & (CampaignLine.store_id == uid)
    )).where(Product.store_id == uid, Product.id == pid)).first()
    if row is None:
        raise HTTPException(404, "Товар не найден")
    return row


@router.post("/{pid}/preview")
def preview(pid: int, body: Preview, user: Account, db: DB):
    p, offer = lookup(db, user.id, pid)
    return evaluate(p, offer, body.values.model_dump(), body.strict, body.limit, detail=True)


class StockEdit(Schema):
    quantity: int | None = Field(default=None, ge=0, le=999999999, strict=True)
    daily: Decimal | None = Field(default=None, ge=0, le=999999999, decimal_places=4)


@router.patch("/{pid}/stock")
def set_stock(pid: int, body: StockEdit, user: Account, db: DB):
    lookup(db, user.id, pid)
    warehouse.write(db, [dict(product_id=pid, **body.model_dump(exclude_unset=True))])
    db.commit()
    return {"updated": 1}


class CellEdit(Schema):
    field: Literal["cost", "logistics", "promo"]
    value: Money


@router.patch("/{pid}/cell")
def edit_cell(pid: int, body: CellEdit, user: Account, db: DB):
    p, offer = lookup(db, user.id, pid)
    if body.field == "promo" and p.auto_price:
        db.delete(p.auto_price)
        p.auto_price = None
    if body.field == "promo" and body.value >= 100:
        raise HTTPException(422, "Скидка должна быть меньше 100%.")
    if not p.details:
        p.details = ImportDetails(missing=[], aliases=[])
    # Update only this input, preserving all other gaps and scenario overrides.
    fill(p, {body.field: body.value}, p.details.missing, False)
    values = inputs(p, db.get(Watch, user.id).threshold, offer)
    result = line(p, offer, values, policy(db, user.id), detail=True)
    if body.field == "promo" and values["price"] and not result["price"]:
        raise HTTPException(422, "Скидка даёт нулевую цену. Уменьшите её.")
    db.commit()
    return result


@router.put("/{pid}")
def save(pid: int, body: Scenario, user: Account, db: DB):
    p, offer = lookup(db, user.id, pid)
    old = inputs(p, db.get(Watch, user.id).threshold, offer)
    values = body.model_dump()
    if evaluate(p, offer, values)["status"] == "incomplete":
        raise HTTPException(422, "Проверьте цены после скидок. Они должны быть положительными.")
    if not p.details:
        p.details = ImportDetails(missing=[], aliases=[])
    changes = {k: values[k] for k in ("cost", "logistics", "commission", "returns", "promo")}
    if p.auto_price:
        if body.price != old["price"] or body.promo != old["promo"]:
            db.delete(p.auto_price)
        else:
            changes.pop("promo")
    apply_parameters(p, {k: values[k] for k in (*Parameters.model_fields, "spp", "storage")
                         if k != "target" or old[k] != values[k]})
    if body.price != old["price"] or body.discount != old["discount"]:
        if p.live and p.live.external_id:
            p.terms.scenario_base, p.terms.scenario_discount = body.price, body.discount
        else:
            changes.update(price=body.price, discount=body.discount)
            if offer:
                p.terms.scenario_base = body.price if body.price != old["price"] else p.terms.scenario_base
    elif p.details.discount is None and not (p.live and p.live.external_id):
        changes.update(discount=body.discount, current=p.details.current)
    fill(p, changes, p.details.missing, False)
    db.commit()
    return {"updated": 1}


@router.get("/export.xlsx")
def download(user: Account, db: DB, scope: Literal["campaign", "catalog"] = "campaign",
             category: Literal["total", "good", "bad", "missing"] = "total",
             market: str = "", q: str = "", promo_only: bool | None = None, stock: warehouse.Level = ""):
    uid = user.id
    if promo_only is not None:
        scope = "campaign" if promo_only else "catalog"
    selection = Selection(scope=scope, market=market, q=q, category=category, stock=stock)
    default = db.get(Watch, uid).threshold
    ensure_index(db, uid, default)
    mode = policy(db, uid)
    base, _, _ = conditions(db, uid, mode, selection)
    query = filtered(products(uid).join(AuditRow, Product.id == AuditRow.product_id), mode, selection, base)
    if db.execute(query.limit(1)).first() is None:
        raise HTTPException(404, "Нет товаров по выбранным условиям")
    content = corrected_file(db, db.execute(query.execution_options(yield_per=2000)), default, mode, scope, uid)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=SellerGuard.xlsx"})
