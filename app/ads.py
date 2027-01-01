"""Store-scoped advertising snapshots. Rates are computed after aggregating raw counts."""
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from sqlalchemy import ForeignKey, Numeric, BigInteger, UniqueConstraint, select, insert, delete
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Product, Listing, ImportDetails
from .desk_index import products, chunks
from .sales import key, MSK
from .economics import inputs, charges, prices


class AdConnection(Base):
    __tablename__ = "ad_connections"
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    token: Mapped[str | None]
    client: Mapped[str | None]
    auto: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None]


class AdBatch(Base):
    __tablename__ = "ad_batches"
    __table_args__ = (UniqueConstraint("store_id","market","source","start","end"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"))
    market: Mapped[str]
    start: Mapped[date]
    end: Mapped[date]
    source: Mapped[str]
    loaded: Mapped[int]


class AdCampaign(Base):
    __tablename__ = "ad_campaigns"
    __table_args__ = (UniqueConstraint("batch_id","campaign_id","article"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("ad_batches.id", ondelete="CASCADE"))
    market: Mapped[str]
    campaign_id: Mapped[str]
    name: Mapped[str]
    article: Mapped[str]
    kind: Mapped[str]
    spend: Mapped[D] = mapped_column(Numeric(18,2))
    views: Mapped[int] = mapped_column(BigInteger)
    clicks: Mapped[int] = mapped_column(BigInteger)
    carts: Mapped[int] = mapped_column(BigInteger)
    orders: Mapped[int] = mapped_column(BigInteger)
    revenue: Mapped[D] = mapped_column(Numeric(18,2))


class AdNotice(Base):
    __tablename__ = "ad_notices"
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    campaign_id: Mapped[str] = mapped_column(primary_key=True)
    article: Mapped[str] = mapped_column(primary_key=True)
    sent: Mapped[int]
    spend: Mapped[D] = mapped_column(Numeric(18,2))
    drr: Mapped[D | None] = mapped_column(Numeric(24,4))


NUMBERS = ("views","clicks","carts","orders","spend","revenue")
FIELDS = ("campaign_id","name","article","kind",*NUMBERS)
TIPS = {
    "loss": ("Слив бюджета", "Реклама сжигает всю прибыль! Срочно снизьте ставку или отключите неэффективные ключи."),
    "ctr": ("Низкий CTR", "Карточку видят, но не кликают — обновите главное фото или инфографику."),
    "conversion": ("Мало заказов", "Кликают охотно, но не покупают — проверьте цену в Симуляторе и свежие отзывы."),
    "good": ("Эффективная", "Реклама окупается с запасом маржи."),
    "unknown": ("Нет маржи", "Сверьте артикул и заполните цену и расходы в каталоге."),
    "empty": ("Мало данных", "Для оценки нужны показы, переходы и продажи."),
    "even": ("Без запаса", "ДРР равен марже. Снизьте стоимость привлечения заказа."),
}


def week():
    today = datetime.now(MSK).date()
    return today - timedelta(days=6), today


def save(db, sid, market, start, end, source, rows):
    where = dict(store_id=sid, market=market, source=source, start=start, end=end)
    if source == "demo":
        db.execute(delete(AdBatch).filter_by(store_id=sid, source=source))
    else:
        db.execute(delete(AdBatch).filter_by(**where))
    batch = AdBatch(**where, loaded=int(datetime.now(MSK).timestamp()))
    db.add(batch)
    db.flush()
    for part in chunks(rows):
        db.execute(insert(AdCampaign.__table__), [
            dict(**r, store_id=sid, batch_id=batch.id, market=market) for r in part])
    return batch


def history(db, sid, demo=False, market=None):
    q = select(AdBatch).filter_by(store_id=sid)
    q = q.where(AdBatch.source=="demo" if demo else AdBatch.source!="demo")
    if market:
        q = q.where(AdBatch.market==market)
    return db.scalars(q.order_by(AdBatch.end.desc(), AdBatch.loaded.desc(), AdBatch.id.desc()))


def rates(row):
    def ratio(a, b, scale=100):
        return D(a)*scale/b if b else None
    return dict(ctr=ratio(row["clicks"],row["views"]), cpc=ratio(row["spend"],row["clicks"],1),
                cart_cr=ratio(row["carts"],row["clicks"]), order_cr=ratio(row["orders"],row["clicks"]),
                cpo=ratio(row["spend"],row["orders"],1), drr=ratio(row["spend"],row["revenue"]))


def diagnose(row, margin):
    r = rates(row)
    if row["spend"] and (not row["revenue"] or (margin is not None and r["drr"] > margin)):
        status = "loss"
    elif r["ctr"] is not None and r["ctr"] < D("2.5"):
        status = "ctr"
    elif r["ctr"] is not None and r["order_cr"] is not None and r["order_cr"] < 2:
        status = "conversion"
    elif not row["revenue"] or not row["orders"] or not row["clicks"] or not row["views"]:
        status = "empty"
    elif margin is None:
        status = "unknown"
    elif r["drr"] >= margin:
        status = "even" if r["drr"] == margin else "loss"
    else:
        status = "good"
    label, tip = TIPS[status]
    if status=="loss" and not row["revenue"]:
        tip = "Есть расход, но нет выручки. Проверьте ставки и отключите неэффективные ключи."
    return dict(**row, **r, margin=margin, status=status, label=label, tip=tip)


def match(db, sid, market, codes):
    # Seller's article wins over secondary identifiers. Skip ambiguous aliases.
    direct, other = {}, {}
    q = (select(Product.id, Product.sku, Listing.external_id, ImportDetails.aliases)
         .outerjoin(Listing).outerjoin(ImportDetails)
         .where(Product.store_id==sid, Product.market==market))
    for pid, sku, external, aliases in db.execute(q.execution_options(yield_per=2000)):
        for lookup, labels in ((direct,[sku]), (other,[external, *(aliases or [])])):
            for raw in labels:
                if raw and (k:=key(raw)) in codes and lookup.setdefault(k,pid)!=pid:
                    lookup[k]=None
    return {**other,**direct}


def evaluate(db, batch):
    q = select(AdCampaign).filter_by(store_id=batch.store_id, market=batch.market, batch_id=batch.id)
    data = [{k:getattr(r,k) for k in FIELDS} for r in db.scalars(q.execution_options(yield_per=2000))]
    links, margins = {}, {}
    if batch.source!="demo" and data:
        links = match(db, batch.store_id, batch.market, {key(r["article"]) for r in data})
        for part in chunks(set(links.values())-{None}):
            for p, offer in db.execute(products(batch.store_id).where(Product.id.in_(part))):
                x = inputs(p, D(15), offer)
                current = prices(p, offer, x)[0]
                if current and None not in x.values():
                    margins[p.id] = charges(x, current)["margin"]
    for row in data:
        margin = D(25) if batch.source=="demo" else margins.get(links.get(key(row["article"])))
        yield diagnose(row, margin)


def warnings(db, sid, stamp, skip):
    due, seen = [], set()
    for batch in history(db,sid):
        if batch.market in seen or batch.market in skip or batch.end < week()[0]:
            continue
        seen.add(batch.market)
        previous = {(n.campaign_id,n.article):n for n in db.scalars(
            select(AdNotice).filter_by(store_id=sid, market=batch.market))}
        for r in evaluate(db, batch):
            old = previous.get((r["campaign_id"], r["article"]))
            if r["status"]!="loss":
                if old and r["margin"] is not None and r["revenue"]:
                    db.delete(old)
                continue
            if old and stamp-old.sent < 86400:
                spike = (old.drr is not None and r["spend"] > old.spend and
                         (r["drr"] is None or r["drr"] >= old.drr + 10))
                if not spike:
                    continue
            due.append((batch.market,r,batch.start,batch.end))
    if not due:
        return "", []
    due.sort(key=lambda pair: pair[1]["spend"], reverse=True)
    lines = [f"🔴 Реклама · слив бюджета · {len(due)} поз."]
    notices = []
    for m, r, start, end in due:
        notices.append(dict(store_id=sid, market=m, campaign_id=r["campaign_id"],
                            article=r["article"], sent=stamp, spend=r["spend"], drr=r["drr"]))
        if len(notices) <= 6:
            rate = f"ДРР {r['drr']:.2f}%" if r["drr"] is not None else "нет выручки"
            margin = f" · маржа {r['margin']:.2f}%" if r["margin"] is not None else ""
            lines.append(f"{m} · {start:%d.%m}–{end:%d.%m} · {r['name'][:72]} № {r['campaign_id'][:32]} · {r['article']} · {r['spend']:.2f} ₽ · {rate}{margin}")
    lines.append("Проверьте ставки и ключи в разделе «Реклама».")
    return "\n".join(lines), notices


def sent(db, notices):
    from sqlalchemy.dialects import sqlite, postgresql
    dialect = sqlite if db.get_bind().dialect.name=="sqlite" else postgresql
    stmt = dialect.insert(AdNotice.__table__)
    stmt = stmt.on_conflict_do_update(index_elements=["store_id","market","campaign_id","article"],
                set_={k:stmt.excluded[k] for k in ("sent","spend","drr")})
    for part in chunks(notices):
        db.execute(stmt, part)


def refresh(db, store, market, start, end):
    from .ad_feed import fetch
    conn = db.get(AdConnection, (store.id,market))
    db.commit()
    rows = fetch(store, market, conn, start, end)
    if conn:
        conn.error = None
    batch = save(db,store.id,market,start,end,"api",rows)
    db.commit()
    return batch


def auto_refresh(db, store):
    from .remote import RemoteError
    failed = []
    for m in ("WB","Ozon"):
        conn = db.get(AdConnection, (store.id,m))
        if not conn or not conn.auto or not store.accepts(m):
            continue
        try:
            refresh(db, store, m, *week())
        except RemoteError as exc:
            db.rollback()
            conn.error = str(exc)
            db.commit()
            failed.append(m)
    return failed
