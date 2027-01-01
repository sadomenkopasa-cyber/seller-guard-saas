from datetime import date
from itertools import islice
from decimal import Decimal as D
from typing import Literal
from fastapi import APIRouter, Form, HTTPException, Query, UploadFile, Response
from pydantic import BaseModel, ConfigDict, Field

from . import ad_import, ads, plans, remote
from .api import cipher
from .auth import CurrentStore, DB
from .jobs import exclusive
from .sales import Market, period
from .sheet_guard import csv_template

router = APIRouter(prefix="/api/ads")


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    token: str = Field(default="", max_length=8192, pattern=r"^[!-~]*$")
    client: str = Field(default="", max_length=512, pattern=r"^[!-~]*$")
    auto: bool = False
    clear: bool = False


@router.put("/connection/{market}")
def connection(market: Market, body: Credentials, user: CurrentStore, db: DB):
    user.require_market(market)
    if body.auto:
        plans.paid(user)
    with exclusive(user.id):
        cfg = db.get(ads.AdConnection,(user.id,market))
        if body.clear:
            if cfg:
                db.delete(cfg)
        else:
            if not cfg:
                cfg = ads.AdConnection(store_id=user.id, market=market)
                db.add(cfg)
            if market=="Ozon" and bool(body.token)!=bool(body.client):
                raise HTTPException(422,"Введите оба значения из Ozon Performance.")
            if body.token:
                cfg.token = cipher.encrypt(body.token.encode()).decode()
            if market=="Ozon" and body.client:
                cfg.client = cipher.encrypt(body.client.encode()).decode()
            if not cfg.token and not (market=="WB" and user.wb_key):
                raise HTTPException(422,"Введите рекламный ключ.")
            cfg.auto, cfg.error = body.auto, None
        db.commit()
        return {"saved":not body.clear}


def describe(batch):
    return dict(id=batch.id,market=batch.market,start=batch.start,end=batch.end,source=batch.source)


@router.get("")
def dashboard(user: CurrentStore, db: DB, market: Market|None=None, batch_id:int|None=None, demo:bool=False,
              status:Literal["","loss","ctr","conversion","good","unknown","empty","even"]="",
              q:str=Query("",max_length=200),page:int=Query(1,ge=1)):
    if market:
        user.require_market(market)
    options = {}
    for m in ("WB","Ozon"):
        if user.accepts(m):
            cfg = db.get(ads.AdConnection,(user.id,m))
            options[m]=dict(saved=bool(cfg and cfg.token),auto=bool(cfg and cfg.auto),
                            error=cfg.error if cfg else None, shared=bool(m=="WB" and user.wb_key))
    history = list(islice(ads.history(db,user.id,demo,market),100))
    batch = history[0] if history else None
    if batch_id is not None:
        batch = db.get(ads.AdBatch,batch_id)
        if (not batch or batch.store_id!=user.id or (market and market!=batch.market)
                or demo!=(batch.source=="demo")):
            raise HTTPException(404,"Отчёт не найден.")
        if batch not in history:
            history.insert(0,batch)
    start,end=ads.week()
    result = dict(connections=options,history=[describe(b) for b in history],
                  batch=describe(batch) if batch else None, start=start,end=end)
    counts = dict.fromkeys(ads.TIPS,0)
    totals = dict.fromkeys(ads.NUMBERS,0)
    rows, found, loss_spend, ids = [], 0, D(0), set()
    term = q.strip().casefold()
    if batch:
        for r in ads.evaluate(db,batch):
            if term and term not in " ".join((r["name"],r["campaign_id"],r["article"])).casefold():
                continue
            counts[r["status"]]+=1
            if status and status!=r["status"]:
                continue
            ids.add(r["campaign_id"])
            if r["status"]=="loss":
                loss_spend += r["spend"]
            for k in ads.NUMBERS:
                totals[k]+=r[k]
            if (page-1)*50<=found<page*50:
                rows.append(r)
            found+=1
    return dict(**result,rows=rows,found=found,counts=counts,page=page,campaigns=len(ids),
                totals=dict(**totals,**ads.rates(totals),loss_spend=loss_spend))


@router.get("/template.csv")
def template(user: CurrentStore):
    data = csv_template([[labels.split("|")[0] for k,labels in ad_import.LABELS.items() if k!="external"],
                         ["101","Летняя коллекция","A-1","Поиск",560,5000,180,25,9,8000]])
    return Response(data,media_type="text/csv",headers={"Content-Disposition":"attachment; filename=ads.csv"})


@router.post("/import")
def upload(user: CurrentStore, db: DB, file:UploadFile, market:Market=Form(...),
           start:date=Form(...),end:date=Form(...)):
    user.require_market(market)
    period(start,end)
    with exclusive(user.id):
        rows = ad_import.read(file)
        batch = ads.save(db,user.id,market,start,end,"file",rows)
        db.commit()
        return describe(batch)


@router.post("/sync/{market}")
def sync(market:Market,user:CurrentStore,db:DB,start:date|None=None,end:date|None=None):
    user.require_market(market)
    plans.paid(user)
    a,b = period(start,end) if start or end else ads.week()
    if (b-a).days>=31:
        raise HTTPException(422,"Для синхронизации выберите до 31 дня.")
    with exclusive(user.id):
        try:
            return describe(ads.refresh(db,user,market,a,b))
        except remote.RemoteError as exc:
            raise HTTPException(502,str(exc)) from None


@router.post("/demo")
def demo(user:CurrentStore, db:DB, market:Market|None=None):
    market = market or ("WB" if user.accepts("WB") else "Ozon")
    user.require_market(market)
    names = ("Термокружки","Органайзеры","Городские рюкзаки","Льняные пледы",
             "Лампы для чтения","Дорожные сумки","Наборы полотенец","Бутылки для воды")
    samples = [(3500,400,64,10,10000),(940,120,21,6,6200),(250,500,40,4,2700),(1200,450,98,35,22100),
               (680,280,18,0,0),(710,460,55,7,6500),(1100,150,18,5,7100),(1880,530,122,45,27200)]
    rows = []
    for i,(spend,clicks,carts,orders,revenue) in enumerate(samples):
        kind = "Поиск" if i%2 else "Автореклама" if market=="WB" else "Трафареты"
        rows.append(dict(campaign_id=str(1101+i),name=names[i],article=f"DEMO-{i+1}",kind=kind,
                         spend=spend,views=10000,clicks=clicks,carts=carts,orders=orders,revenue=revenue))
    with exclusive(user.id):
        batch = ads.save(db,user.id,market,*ads.week(),"demo",rows)
        db.commit()
        return describe(batch)
