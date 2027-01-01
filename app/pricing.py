"""Persistent local promotion overrides with one-level undo per store."""
from decimal import Decimal as D, ROUND_FLOOR
import secrets

from fastapi import APIRouter, HTTPException
from sqlalchemy import select, update, delete, insert

from .auth import CurrentStore, DB
from .campaign import policy
from .db import AutoPrice, Watch, Store, Product
from .desk_index import AuditRow, chunks, ensure_index, products, status
from .economics import evaluate, inputs, adjusted

router = APIRouter(prefix="/api/desk/safe-prices")


def discount(base, price, whole):
    # The exact safe price takes precedence over a rounded display discount.
    return max(D(0), (100*(base-price)/base).quantize(D(1) if whole else D(".01"), rounding=ROUND_FLOOR))


def lock_store(db, sid):
    if db.get_bind().dialect.name=="sqlite":
        db.execute(update(Store).where(Store.id==sid).values(name=Store.name))
    else:
        db.execute(select(Store.id).where(Store.id==sid).with_for_update())


@router.post("")
def apply_prices(user: CurrentStore, db: DB):
    sid = user.id
    default = db.get(Watch,sid).threshold
    ensure_index(db,sid,default)
    lock_store(db, sid)
    mode = policy(db,sid)
    ids = list(db.scalars(select(AuditRow.product_id).where(AuditRow.store_id==sid,status(mode)=="bad")))
    token = secrets.token_hex(16)
    updated = skipped = outside = 0
    for part in chunks(ids):
        new, changes = [], []
        for p, offer in db.execute(products(sid).where(Product.id.in_(part)).with_for_update(of=Product)):
            x = inputs(p, default, offer)
            r = evaluate(p, offer, x, **mode, detail=True)
            if r["status"] != "bad":
                continue
            safe = r["safe"]
            if safe is None:
                skipped += 1
                continue
            if r["whole"] and safe > offer.plan_price:
                outside += 1
            prev = adjusted(p,x)
            previous = [str(prev.price),str(prev.promo),str(prev.base)] if prev else None
            record = dict(product_id=p.id, store_id=sid, price=safe, base=x["price"],
                          promo=discount(x["price"],safe,r["whole"]), previous=previous, batch=token)
            (changes if p.auto_price else new).append(record)
        if new or changes:
            if updated == 0:
                db.execute(update(AutoPrice).where(AutoPrice.store_id==sid, AutoPrice.batch.is_not(None))
                           .values(batch=None, previous=None))
            if new:
                db.execute(insert(AutoPrice.__table__),new)
            if changes:
                db.execute(update(AutoPrice),changes)
            updated += len(new)+len(changes)
            db.execute(delete(AuditRow).where(AuditRow.store_id==sid, AuditRow.product_id.in_(part)))
    db.commit()
    return dict(updated=updated, skipped=skipped, outside=outside, undo=token if updated else None)


@router.post("/{token}/undo")
def undo(token:str, user:CurrentStore, db:DB):
    sid=user.id
    lock_store(db,sid)
    rows=db.execute(select(AutoPrice.product_id,AutoPrice.previous).filter_by(store_id=sid,batch=token)).all()
    if not rows:
        raise HTTPException(409,"Эта операция уже отменена или заменена новой.")
    for part in chunks(rows):
        restore, remove = [], []
        for pid, previous in part:
            if previous:
                price,promo,base=map(D,previous)
                restore.append(dict(product_id=pid,price=price,promo=promo,base=base,previous=None,batch=None))
            else:
                remove.append(pid)
        if restore:
            db.execute(update(AutoPrice),restore)
        if remove:
            db.execute(delete(AutoPrice).where(AutoPrice.store_id==sid, AutoPrice.product_id.in_(remove)))
        db.execute(delete(AuditRow).where(AuditRow.store_id==sid,AuditRow.product_id.in_([r[0] for r in part])))
    db.commit()
    return {"updated":len(rows)}
