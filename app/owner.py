"""Owner report API, demo data and Telegram delivery."""
from datetime import date
from decimal import Decimal as D
from typing import Literal

from fastapi import APIRouter, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy import select

from . import sales_feed, remote, monitor, stock
from .auth import CurrentStore as Account, DB
from .db import Store, Watch
from .jobs import exclusive
from .sales import Market, Snapshot, metrics, period, save
from .sales_file import read_sales
from .sheet_guard import csv_template

router=APIRouter(prefix="/api")


from .plans import paid


def ranges():
    return {k:dict(zip(("start","end"),period(days=n,weekly=k=="week")))
            for k,n in (("week",7),("7",7),("30",30))}


@router.get("/sales")
def view(user:Account,db:DB,start:date|None=None,end:date|None=None,market:Market|None=None,
         demo:bool=False,page:int=Query(1,ge=1),q:str="",losses:bool=False):
    a,b=period(start,end,weekly=True)
    data=metrics(db,user.id,a,b,market,demo)
    data["stock_warning"] = "" if demo else stock.warnings(db, user.id, market)[0]
    rows=[r for r in data["rows"] if q.casefold().strip() in r["article"].casefold()
          and (not losses or (r["profit"] is not None and r["profit"]<0))]
    data.update(found=len(rows),rows=rows[(page-1)*50:page*50],page=page,presets=ranges())
    data["history"]=[dict(start=s.period_start,end=s.period_end,market=s.market,source=s.source)
        for s in db.scalars(select(Snapshot).where(Snapshot.store_id==user.id,Snapshot.demo.is_(False))
                            .order_by(Snapshot.period_end.desc(),Snapshot.id.desc()).limit(36))]
    return data


@router.get("/sales/template.csv")
def template(user:Account):
    data="Артикул;Заказы;Выкупы;Возвраты;Выручка;Реклама;Штрафы и хранение;Себестоимость единицы;Комиссия;Логистика;Эквайринг;Упаковка;Налог\r\n"
    data+="EXAMPLE-01;15;12;2;10000;750;150;350;1500;1100;150;120;600\r\n"
    return Response(csv_template(line.split(";") for line in data.splitlines()),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=sales.csv"})


@router.post("/sales/import")
def upload(user:Account,db:DB,file:UploadFile,market:Market=Form(...),
           start:date=Form(...),end:date=Form(...)):
    user.require_market(market)
    period(start,end)
    with exclusive(user.id):
        facts,notes=read_sales(file)
        count=save(db,user.id,market,start,end,"file",facts,notes)
        db.commit()
        return dict(start=start,end=end,count=count,market=market)


@router.post("/sales/demo")
def demo(user:Account,db:DB):
    a,b=period(weekly=True)
    with exclusive(user.id):
        for m in ("WB","Ozon"):
            if not user.accepts(m):
                continue
            facts={}
            for i in range(4):
                qty=12-i*2
                returns=i
                net=qty-returns
                revenue=net*(1000 if m=="WB" else 900)
                facts[f"DEMO-{m}-{i+1}"]=dict(orders_count=qty+2,buyouts_count=qty,returns_count=returns,
                    revenue=D(revenue),ad_spend=D(500+i*400),penalties_storage=D(100),
                    purchase=D(net*(300+i*120)),commission=D(revenue)*D(".15"),
                    logistics=D(qty*80+returns*40),tax=D(revenue)*D(".06"),
                    acquiring=D(revenue)*D(".015"),packaging=D(qty*15))
            save(db,user.id,m,a,b,"demo",facts)
        db.commit()
    return dict(start=a,end=b,demo=True,count=8 if user.marketplace=='Оба' else 4)


def refresh(db,user,market,a,b):
    credentials=(user.wb_key,user.ozon_client,user.ozon_key)
    db.commit()
    facts,notes=sales_feed.fetch(user,market,a,b)
    db.refresh(user)
    if credentials!=(user.wb_key,user.ozon_client,user.ozon_key):
        raise remote.RemoteError("Ключи изменились. Повторите синхронизацию.")
    count=save(db,user.id,market,a,b,"api",facts,notes)
    db.commit()
    return count


@router.post("/sales/sync/{market}")
def sync(market:Market,user:Account,db:DB,days:Literal["7","30","week"]="7"):
    user.require_market(market)
    paid(user)
    a,b=period(days=30 if days=="30" else 7,weekly=days=="week")
    with exclusive(user.id):
        try:
            count=refresh(db,user,market,a,b)
        except remote.RemoteError as exc:
            raise HTTPException(502,str(exc)) from None
    return dict(start=a,end=b,count=count,market=market)


def fmt(n,suffix=" ₽"):
    if n is None:
        return "нет данных"
    return f"{n:,.2f}".replace(","," ").replace(".",",")+suffix


def message(data):
    t=data["totals"]
    lines=[f"SellerGuard · Отчёт собственника · {data['start']:%d.%m.%Y} — {data['end']:%d.%m.%Y}",
           " · ".join(data["sources"])]
    if not data["sources"]:
        return lines[0]+"\nЗа неделю нет закрытого отчёта. Загрузите продажи в кабинете."
    lines.extend([f"Заказано {t['orders_count']} · выкуплено {t['buyouts_count']} · возвраты {t['returns_count']}",
        "Выручка "+fmt(t["revenue"]), "Себестоимость "+fmt(t["purchase"]),
        "Комиссия, доставка, эквайринг, упаковка и налог "+fmt(t["fees"]),
        "Реклама "+fmt(t["ad_spend"])+" · штрафы и хранение "+fmt(t["penalties_storage"]),
        "Чистая прибыль "+fmt(t["profit"])+" · маржа "+fmt(t["margin"],"%")])
    if data["estimated"]:
        lines.append("Часть расходов рассчитана по параметрам карточек.")
    if data["skipped"]:
        lines.append(f"Неполные данные по {data['skipped']} строкам. Рейтинг только по рассчитанным позициям.")
    for label,items in (("Топ-3 по прибыли",data["top"]),("Топ-3 убытков",data["losses"])):
        lines.append(label)
        lines.extend([f"{r['market']} · {r['article'][:90]} · {fmt(r['profit'])}" for r in items] or ["Нет позиций"])
    lines.extend(data["notes"])
    return "\n".join(lines)[:4000]


def deliver(db,uid,scheduled=False,start=None,end=None,market=None):
    stamp=monitor.now()
    a,b=period(start,end,weekly=True,stamp=stamp)
    user=db.get(Store,uid)
    notes=[]
    if scheduled:
        for m,enabled in (("WB",user.wb_key),("Ozon",user.ozon_key)):
            if not enabled:
                continue
            existing=db.scalar(select(Snapshot).filter_by(store_id=uid,market=m,period_start=a,
                                                         period_end=b,demo=False))
            if existing and existing.source=="file":
                continue
            try:
                refresh(db,user,m,a,b)
            except remote.RemoteError as exc:
                db.rollback()
                notes.append(f"{m} · не удалось обновить неделю. {exc}")
    data=metrics(db,uid,a,b,market)
    data["notes"].extend(notes)
    text=message(data)
    if not data["sources"] and notes:
        text+="\n"+"\n".join(notes)
    warning, _ = stock.warnings(db, uid, market)
    if warning:
        text = text[:3900-len(warning)] + "\n\nСклад сейчас · " + user.name[:80] + "\n" + warning
    chat=user.telegram
    db.commit()
    sent=False
    status="Нет продаж за выбранный период. Загрузите отчёт."
    if data["sources"] or scheduled:
        try:
            remote.send(chat,text)
            status="Отправлено в Telegram"
            sent=True
        except remote.RemoteError as exc:
            status=str(exc)
    watch=db.get(Watch,uid)
    watch.last_report=stamp
    watch.report_status=status+(" · "+" ".join(notes) if notes else "")
    db.commit()
    return dict(sent=sent,message=status,text=text,included=data["count"]-data["skipped"],
                skipped=data["skipped"],below=sum((r["profit"] or 0)<0 for r in data["rows"]))


@router.post("/report")
def report(user:Account,db:DB,start:date|None=None,end:date|None=None,market:Market|None=None):
    paid(user)
    with exclusive(user.id):
        return deliver(db,user.id,start=start,end=end,market=market)
