"""Stock inputs and a store-scoped, on-demand forecast. No stale derived columns."""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal as D
from typing import Literal
import json

from sqlalchemy import ForeignKey, Numeric, select, func, or_, update
from sqlalchemy.dialects import sqlite, postgresql
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Product, Listing, ImportDetails
from .desk_index import AuditRow, chunks
from .economics import cents, reduced
from .sales import SalesReport as Fact, Snapshot, key, MSK

Level = Literal["", "low", "normal", "excess", "unknown"]


class Stock(Base):
    __tablename__ = "stock_inputs"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    quantity: Mapped[int | None]
    daily: Mapped[D | None] = mapped_column(Numeric(14, 4))
    notified: Mapped[int | None]


def write(db, records):
    """Update only supplied columns. Imports, manual edits and alert stamps are independent."""
    groups = defaultdict(list)
    for record in records:
        fields = tuple(sorted(record.keys() - {"product_id"}))
        if fields:
            groups[fields].append(record)
    dialect = sqlite if db.get_bind().dialect.name == "sqlite" else postgresql
    stmt = dialect.insert(Stock.__table__)
    for fields, rows in groups.items():
        upsert = stmt.on_conflict_do_update(index_elements=["product_id"],
            set_={field: stmt.excluded[field] for field in fields})
        for part in chunks(rows):
            db.execute(upsert, part)


def synced(db, ids):
    for part in chunks(ids):
        db.execute(update(Stock).where(Stock.product_id.in_(part)).values(quantity=None))


def demand(db, sid, market=""):
    # Prefer the freshest interval per SKU and the shorter one on ties.
    # Never add overlapping weekly and monthly reports.
    today = datetime.now(MSK).date()
    q = (select(Fact.market, Fact.article, Fact.orders_count, Fact.buyouts_count,
                Fact.period_start, Fact.period_end)
         .join(Snapshot, Snapshot.id == Fact.snapshot_id)
         .where(Fact.store_id == sid, Snapshot.store_id == sid, Snapshot.demo.is_(False),
                Fact.period_start >= today - timedelta(days=30), Fact.period_end <= today)
         .order_by(Fact.period_end.desc(), Fact.period_start.desc()))
    if market:
        q = q.where(Fact.market == market)
    rates = {}
    for m, sku, orders, sales, start, end in db.execute(q.execution_options(yield_per=2000)):
        span = (end - start).days + 1
        if 7 <= span <= 30:
            rates.setdefault((m, key(sku)), (orders or sales, span, end))
    return rates


def estimate(quantity, daily, price, cost, rate=None):
    period = None
    if daily is not None:
        count, span = daily, 1
    elif rate:
        count, span, end = rate
        period = dict(days=span, end=end)
    else:
        count, span = None, 1
    days = lost = frozen = None
    level = "unknown"
    if quantity is not None and count is not None:
        units = D(quantity) * span
        if count > 0:
            days = units / count
            level = "low" if units < count * 5 else "normal" if units <= count * 60 else "excess"
        elif quantity > 0:
            level = "excess"
        if level == "excess" and cost is not None:
            frozen = cents(cost * quantity)
    if count is not None and price is not None:
        lost = cents(price * count * 7 / span)
    return dict(quantity=quantity, manual=daily, daily=D(count)/span if count is not None else None,
                period=period, days=days, level=level, lost=lost, frozen=frozen)


def forecast(db, sid, rates, *, market="", filters=None, category=None, skip=(), page=None):
    q = (select(Product.id, Product.market, Product.sku, Product.cost, Product.price,
                Listing.external_id, Listing.stock, Listing.needs_cost, Listing.current, Listing.discount,
                ImportDetails.current, ImportDetails.discount, ImportDetails.missing,
                Stock.quantity, Stock.daily, Stock.notified)
         .select_from(Product).outerjoin(Listing).outerjoin(ImportDetails).outerjoin(Stock)
         .where(Product.store_id == sid))
    if page is not None:
        q = q.where(Product.id.in_(page))
    else:
        q = q.where(or_(Listing.stock.is_not(None), Stock.quantity.is_not(None)))
        if filters is not None:
            q = q.join(AuditRow, AuditRow.product_id == Product.id).where(*filters).add_columns(category)
        else:
            q = q.where(or_(Listing.active.is_(True), Listing.product_id.is_(None)))
    if market:
        q = q.where(Product.market == market)
    if skip:
        q = q.where(Product.market.not_in(skip))
    for (pid, m, sku, cost, base, external, stock, needs, current, discount, imported, off,
         missing, qty, manual, notified, *status) in db.execute(q.execution_options(yield_per=2000)):
        if not external:
            current, discount = imported, off
        price = current or (reduced(base, discount or 0) if base else None)
        if needs or "cost" in (missing or []):
            cost = None
        info = estimate(qty if qty is not None else stock, manual, price, cost,
                        rates.get((m, key(sku))) if rates else None)
        info["override"] = qty
        yield pid, m, sku, info, notified, status


def ids_filter(db, ids):
    # A single JSON array avoids SQLite's bound parameter limit for large stores.
    if db.get_bind().dialect.name == "sqlite" and len(ids) > 900:
        keys = func.json_each(json.dumps(ids)).table_valued("value")
        return AuditRow.product_id.in_(select(keys.c.value))
    return AuditRow.product_id.in_(ids)


def selection(db, sid, mode, filters, level="", category="total", market=""):
    from .desk_index import status
    totals = dict(low=0, normal=0, excess=0, unknown=0, lost=D(0), frozen=D(0),
                  unpriced=0, uncosted=0)
    rates = demand(db, sid, market)
    ids = []
    # Unknown quantities are counted by subtraction, without reading the whole catalog.
    size = select(func.count(AuditRow.product_id)).where(*filters)
    if category != "total":
        size = size.where(status(mode) == category)
    totals["unknown"] = db.scalar(size)
    for pid, _, _, info, _, (group,) in forecast(db, sid, rates, market=market, filters=filters, category=status(mode)):
        state = info["level"]
        if category == "total" or category == group:
            totals["unknown"] -= 1
            totals[state] += 1
            if state == "low":
                totals["lost"] += info["lost"] or 0
                totals["unpriced"] += int(info["lost"] is None)
            if state == "excess":
                totals["frozen"] += info["frozen"] or 0
                totals["uncosted"] += int(info["frozen"] is None)
        if state != "unknown" and level in (state, "unknown"):
            ids.append(pid)
    if level:
        condition = ids_filter(db, ids)
        filters.append(~condition if level == "unknown" else condition)
    return totals, rates


def warnings(db, sid, market="", stamp=None, skip=()):
    due, recovered, low = [], [], []
    for pid, m, sku, info, notified, _ in forecast(db, sid, demand(db, sid, market), market=market, skip=skip):
        if info["level"] == "low":
            if stamp is None or not notified or stamp - notified >= 86400:
                low.append((info["days"], m, sku, info))
                due.append(pid)
        elif stamp is not None and notified and info["level"] != "unknown":
            recovered.append(pid)
    if recovered:
        write(db, (dict(product_id=i, notified=None) for i in recovered))
    if not low:
        return "", []
    lost = sum(i["lost"] or 0 for _, _, _, i in low)
    missing = sum(i["lost"] is None for _, _, _, i in low)
    risk = f"{lost:,.2f} ₽".replace(",", " ") if missing < len(low) else "нет оценки"
    lines = [f"🔴 Дефицит · запас < 5 дней · {len(low)} поз. Нужна срочная поставка.",
             f"Риск за 7 дней без товара · {risk}" +
             (f" · без цены {missing}" if missing else "")]
    for days, m, sku, info in sorted(low, key=lambda x:x[:3])[:6]:
        lines.append(f"{m} · {sku[:70]} · {info['quantity']} шт. · {days:.2f} дн.")
    if len(low) > 6:
        lines.append(f"Ещё {len(low)-6} поз. в фильтре «Дефицит» на пульте.")
    return "\n".join(lines), due
