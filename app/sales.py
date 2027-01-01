"""Owner statements. A snapshot covers an inclusive interval for one shop."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import ForeignKey, Numeric, UniqueConstraint, Index, JSON, delete, insert, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Product, ImportDetails, Listing, Terms
from .desk_index import chunks
from .economics import cents
from .exports import normalize_sku

MSK = timezone(timedelta(hours=3))
Market = Literal["WB","Ozon"]
COUNTS = ("orders_count","buyouts_count","returns_count")
MONEY = ("revenue","ad_spend","penalties_storage")
COSTS = ("purchase","commission","logistics","acquiring","tax","packaging")
UNASSIGNED = "Без привязки к товару"


class Snapshot(Base):
    __tablename__ = "sales_snapshots"
    __table_args__ = (UniqueConstraint("store_id","market","period_start","period_end","demo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id",ondelete="CASCADE"))
    market: Mapped[str]
    period_start: Mapped[date]
    period_end: Mapped[date]
    source: Mapped[str]
    demo: Mapped[bool]
    notes: Mapped[list] = mapped_column(JSON)


class SalesReport(Base):
    __tablename__ = "sales_reports"
    __table_args__ = (UniqueConstraint("snapshot_id","article"),
                      Index("ix_sales_period","store_id","period_start","period_end","market"))
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("sales_snapshots.id", ondelete="CASCADE"))
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id",ondelete="CASCADE"))
    market: Mapped[str]
    period_start: Mapped[date]
    period_end: Mapped[date]
    article: Mapped[str]
    orders_count: Mapped[int]
    buyouts_count: Mapped[int]
    returns_count: Mapped[int]
    revenue: Mapped[D] = mapped_column(Numeric(18,2))
    ad_spend: Mapped[D | None] = mapped_column(Numeric(18,2))
    penalties_storage: Mapped[D | None] = mapped_column(Numeric(18,2))
    expenses: Mapped[dict] = mapped_column(JSON)
    estimated: Mapped[list] = mapped_column(JSON)
    missing: Mapped[list] = mapped_column(JSON)


def period(start=None,end=None,days=7,weekly=False,stamp=None):
    today = (datetime.fromtimestamp(stamp, MSK) if stamp is not None else datetime.now(MSK)).date()
    if start is None and end is None:
        end = today - timedelta(days=1 + (today.weekday() if weekly else 0))
        start = end - timedelta(days=days-1)
    if not start or not end or start>end or end>today:
        raise HTTPException(422,"Укажите обе даты по порядку, без будущих дней.")
    return start,end


def key(value):
    return normalize_sku(value).casefold()


def catalog(db, uid, market):
    q = (select(Product.sku,Product.cost,Product.tax,Product.logistics,Product.commission,
                Listing.external_id, Listing.needs_cost, ImportDetails.aliases, ImportDetails.missing,
                ImportDetails.returns, Terms.packaging, Terms.basis, Terms.spp, Terms.acquiring)
         .outerjoin(ImportDetails).outerjoin(Terms).outerjoin(Listing)
         .where(Product.store_id==uid, Product.market==market))
    direct, aliases = {}, {}
    for p in db.execute(q):
        direct[key(p.sku)] = p
        for code in [p.external_id, *(p.aliases or [])]:
            if code and aliases.setdefault(key(code),p) is not p:
                aliases[key(code)] = None
    return {**aliases,**direct}


def empty():
    return dict(orders_count=0,buyouts_count=0,returns_count=0,
                revenue=D(0),ad_spend=D(0),penalties_storage=D(0))


def calculate(f,p):
    net = f["buyouts_count"]-f["returns_count"]
    gross = f["buyouts_count"]
    rev = f["revenue"]
    absent = set(p.missing or ()) if p else set()
    est, gaps, costs = [], [], {}
    buyer = cents(rev*(100-(p.spp or 0))/100) if p else rev
    defaults = {
        "purchase": (p.cost*net if p and not p.needs_cost and "cost" not in absent else None) if net else 0,
        "commission": (rev*p.commission/100 if p and p.commission is not None else None) if rev else 0,
        "tax": ((buyer if p.basis=="buyer" else rev)*p.tax/100 if p and "tax" not in absent else None) if rev else 0,
        "acquiring": (buyer*(p.acquiring if p and p.acquiring is not None else D("1.5"))/100) if rev else 0,
        "packaging": (p.packaging or 0)*gross if p else 0,
        "logistics": ((p.logistics*gross+(p.returns or 0)*f["returns_count"]) if p and
                      "logistics" not in absent else None) if gross or f["returns_count"] else 0,
    }
    for k in COSTS:
        v = f.get(k)
        if v is None:
            v = defaults[k]
            if v is not None and (gross or f["returns_count"] or rev):
                est.append(k)
        if v is None:
            gaps.append(k)
        else:
            costs[k] = str(cents(D(v)))
    for k in ("ad_spend","penalties_storage"):
        if f.get(k) is None:
            gaps.append(k)
    return dict(expenses=costs,estimated=est,missing=gaps)


def save(db,uid,market,start,end,source,facts,notes=()):
    demo = source=="demo"
    lookup = {} if demo else catalog(db,uid,market)
    scope = dict(store_id=uid,market=market,period_start=start,period_end=end)
    db.execute(delete(Snapshot).filter_by(**scope,demo=demo))
    snap = Snapshot(**scope,source=source,demo=demo,notes=list(notes))
    db.add(snap)
    db.flush()
    grouped = {}
    for code, f in facts.items():
        p = lookup.get(key(code))
        article = p.sku if p else code
        if article in grouped:
            old=grouped[article]
            for k,v in f.items():
                old[k] = None if v is None or old.get(k,0) is None else old.get(k,0)+v
        else:
            grouped[article]=dict(f)
    for part in chunks(grouped.items()):
        records=[]
        for article,f in part:
            attrs = calculate(f,lookup.get(key(article)))
            records.append(dict(**scope,snapshot_id=snap.id,article=article,**attrs,
                                **{k:f[k] for k in (*COUNTS,*MONEY)}))
        db.execute(insert(SalesReport.__table__),records)
    return len(grouped)


def coverage(snaps,start,end):
    # Prefer an exact snapshot. Combine only adjacent periods without any overlap.
    paths={start:[]}
    for s in sorted(snaps,key=lambda x:x.period_start):
        if s.period_start in paths:
            after=s.period_end+timedelta(days=1)
            path=paths[s.period_start]+[s]
            if after not in paths or len(path)<len(paths[after]):
                paths[after]=path
    return paths.get(end+timedelta(days=1),[])


def metrics(db,uid,start,end,market=None,demo=False):
    snaps=db.scalars(select(Snapshot).filter_by(store_id=uid,demo=demo)
                     .where(Snapshot.period_start>=start,Snapshot.period_end<=end)).all()
    selected=[]
    for m in ([market] if market else ["WB","Ozon"]):
        selected.extend(coverage([s for s in snaps if s.market==m],start,end))
    notes=list(dict.fromkeys(n for s in selected for n in s.notes))
    amounts=(*MONEY,*COSTS)
    rows={}
    q=select(SalesReport).where(SalesReport.store_id==uid,
        SalesReport.snapshot_id.in_([s.id for s in selected])).execution_options(yield_per=2000)
    estimated=set()
    for f in db.scalars(q):
        r=rows.setdefault((f.market,f.article),dict(market=f.market,article=f.article,
                          missing=set(),**empty(),**dict.fromkeys(COSTS,D(0))))
        r["missing"].update(f.missing)
        estimated.update(f.estimated)
        for k in COUNTS:
            r[k]+=getattr(f,k)
        for k in amounts:
            v=getattr(f,k) if k in MONEY else f.expenses.get(k)
            r[k]=r[k]+D(v) if v is not None and r[k] is not None else None
    def derive(r):
        r["fees"]=sum(r[k] for k in ("commission","logistics","tax","acquiring","packaging")) if all(
            r[k] is not None for k in ("commission","logistics","tax","acquiring","packaging")) else None
        r["marketing"]=r["ad_spend"]+r["penalties_storage"] if None not in (
            r["ad_spend"],r["penalties_storage"]) else None
        r["profit"]=r["revenue"]-r["purchase"]-r["fees"]-r["marketing"] if None not in (
            r["purchase"],r["fees"],r["marketing"]) else None
        for k,v in (("margin",r["profit"]),("drr",r["ad_spend"])):
            r[k]=cents(100*v/r["revenue"]) if r["revenue"]>0 and v is not None else None
    items=list(rows.values())
    for r in items:
        r["missing"]=sorted(r["missing"])
        derive(r)
    totals={k:sum(r[k] for r in items) if all(r[k] is not None for r in items) else None
            for k in (*COUNTS,*amounts)}
    derive(totals)
    if not selected:
        totals=dict.fromkeys(totals,None)
    items.sort(key=lambda r:(r["profit"] is None,r["profit"] or 0,r["article"]))
    ranked=[r for r in items if r["profit"] is not None and r["article"]!=UNASSIGNED]
    best=[r for r in reversed(ranked) if r["profit"]>0][:3]
    worst=[r for r in ranked if r["profit"]<0][:3]
    return dict(start=start,end=end,demo=demo,totals=totals,rows=items,count=len(items),
                sources=sorted({s.market+" · "+s.source for s in selected}), notes=notes,
                estimated=sorted(estimated),skipped=sum(bool(r["missing"]) for r in items),
                top=best,losses=worst)
