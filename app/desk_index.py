"""Indexed projection for the desk. A missing row is rebuilt from the authoritative product."""
from math import ceil
from itertools import islice
from sqlalchemy import Index, ForeignKey, select, delete, event, case, and_
from sqlalchemy.orm import Mapped, mapped_column, Session, joinedload

from .db import Base, Product, ImportDetails, Listing, Terms, Watch, CampaignLine
from .economics import evaluate, inputs

SIZE = 2000


class AuditRow(Base):
    __tablename__ = "desk_index"
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id",ondelete="CASCADE"), index=True)
    sku: Mapped[str] = mapped_column(index=True)
    market: Mapped[str]
    search: Mapped[str]
    position: Mapped[int | None]
    status: Mapped[str]
    drop_bp: Mapped[int]
    gaps: Mapped[bool]
    __table_args__ = (Index("ix_desk_status", "store_id", "status", "drop_bp"),
                      Index("ix_desk_position", "store_id", "position"))


def chunks(items):
    iterator = iter(items)
    while part := list(islice(iterator, SIZE)):
        yield part


def project(p, offer, threshold):
    r = evaluate(p, offer, inputs(p, threshold, offer))
    codes = [p.sku, p.name]
    if offer:
        codes.extend([offer.sku, offer.nm_id or ""])
    return dict(product_id=p.id, store_id=p.store_id, sku=p.sku, market=p.market,
                search=" ".join(codes).casefold(), position=offer.position if offer else None,
                status=r["status"], gaps=bool(p.details and p.details.missing),
                drop_bp=ceil(min(r["drop"], 101)*100) if "drop" in r else 0)


@event.listens_for(Session, "before_flush")
def invalidate(db, *_):
    ids = set()
    for obj in db.dirty | db.new | db.deleted:
        if isinstance(obj, Watch):
            from sqlalchemy import inspect
            if inspect(obj).attrs.threshold.history.has_changes():
                db.execute(delete(AuditRow).where(AuditRow.store_id == obj.store_id))
        elif isinstance(obj, Product):
            if obj.id:
                ids.add(obj.id)
        elif isinstance(obj, (Terms, ImportDetails, CampaignLine, Listing)):
            if obj.product_id:
                ids.add(obj.product_id)
    for part in chunks(ids):
        db.execute(delete(AuditRow).where(AuditRow.product_id.in_(part)))


def products(uid):
    return (select(Product, CampaignLine).outerjoin(CampaignLine, Product.id == CampaignLine.product_id)
            .where(Product.store_id == uid).options(joinedload(Product.details),
              joinedload(Product.auto_price), joinedload(Product.live), joinedload(Product.terms)))


def ensure_index(db, uid, threshold):
    # Keyset batches keep the ORM identity map bounded, including after an upgrade.
    from sqlalchemy.dialects import sqlite, postgresql
    dialect = sqlite if db.get_bind().dialect.name == "sqlite" else postgresql
    stmt = dialect.insert(AuditRow.__table__).on_conflict_do_nothing(index_elements=["product_id"])
    query = products(uid).outerjoin(AuditRow, Product.id == AuditRow.product_id).where(
        AuditRow.product_id.is_(None)).order_by(Product.id)
    last = 0
    while True:
        rows = db.execute(query.where(Product.id > last).limit(SIZE)).all()
        if not rows:
            break
        db.execute(stmt, [project(p, o, threshold) for p, o in rows])
        last = rows[-1][0].id
    if last:
        db.commit()


def status(mode):
    a = AuditRow
    if not mode["strict"]:
        return a.status
    return case((and_(a.status == "good", a.drop_bp > int(mode["limit"] * 100)), "bad"), else_=a.status)


def predicates(uid, mode, scope, market="", q="", category="total"):
    a = AuditRow
    filters = [a.store_id == uid]
    if scope == "campaign":
        filters.append(a.position.is_not(None))
    if market:
        filters.append(a.market == market)
    if q.strip():
        filters.append(a.search.contains(q.strip().casefold(), autoescape=True))
    if category != "total":
        filters.append(status(mode) == category)
    return filters
