from decimal import Decimal as D
import json
import httpx
import pytest
from test_api import client, register, product, excel_file, SessionLocal
from app import ads, remote, monitor


def get(c, **params):
    r = c.get("/api/ads",params=params)
    assert r.is_success, r.text
    return r.json()


def upload(c, content, market="WB"):
    a,b = ads.week()
    file = ("ads.csv",content.encode()) if isinstance(content,str) else ("ad.xlsx",content)
    return c.post("/api/ads/import",data=dict(start=str(a),end=str(b),market=market),files={"file":file})


HEADER = "ID кампании;Название кампании;Артикул;Тип рекламы;Расход ₽;Показы;Клики;Добавления в корзину;Заказы шт.;Выручка с рекламы ₽\n"
ROW = "1;Весна;A;Поиск;500;1000;50;10;5;2000\n"


@pytest.mark.parametrize("clicks,orders,spend,revenue,expected",[
    (50,5,500,2000,"loss"),(24,2,100,2000,"ctr"),(100,1,100,2000,"conversion"),
    (25,1,100,2000,"good"),(0,0,50,0,"loss"),(100,2,400,2000,"even")])
def test_thresholds(clicks,orders,spend,revenue,expected):
    info=ads.diagnose(dict(views=1000,clicks=clicks,orders=orders,carts=7,spend=spend,revenue=revenue),D(20))
    assert info["status"]==expected
    if not clicks:
        assert all(info[k] is None for k in ("cpc","cpo","cart_cr","drr","order_cr"))


def test_import_and_margin(client):
    register(client,"ad-import")
    pid = client.post("/api/products",json=product).json()["id"]
    for _ in range(2):
        r=upload(client,HEADER+ROW*2)
        assert r.is_success,r.text
    data = get(client)
    assert len(data["history"])==1
    row, = data["rows"]
    assert row["status"]=="loss" and float(row["margin"])==10.5
    assert [float(row[k]) for k in ("ctr","cpc","cart_cr","order_cr","cpo","drr","spend")]==[5,10,20,10,100,25,1000]
    assert client.patch(f"/api/desk/{pid}/cell",json={"field":"cost","value":200}).is_success
    assert get(client,status="good")["found"]==1
    assert upload(client,HEADER+ROW.replace(";500;",";-1;")).status_code==422
    assert get(client)["rows"][0]["orders"]==10
    sample = client.get("/api/ads/template.csv")
    assert upload(client,sample.content.decode("utf-8-sig"),"Ozon").is_success
    assert get(client,market="Ozon")["rows"][0]["status"]=="unknown"
    xlsx=excel_file([["Статистика"],[],["Кампания","SKU","Затраты, руб.","Показы","Клики","В корзину","Заказы, шт.","Заказы, ₽"],
                     ["Лето","A",10,500,25,3,2,500],["Итого",None,10]])
    assert upload(client,xlsx).is_success
    assert get(client,market="WB",q="лет")["found"]==1


def test_demo_isolation(client,monkeypatch):
    register(client,"ads-demo")
    msgs=[]
    monkeypatch.setattr(remote,"send",lambda _,t:msgs.append(t))
    assert client.patch("/api/settings",json={"telegram":"123"}).is_success
    assert client.post("/api/ads/demo").is_success
    assert get(client,demo=True)["campaigns"]==8 and get(client)["found"]==0
    assert client.post("/api/audit").is_success and not msgs
    batch=upload(client,HEADER+ROW).json()["id"]
    other=client.post("/api/stores",json={"name":"Второй","marketplace":"Ozon"}).json()["id"]
    client.headers["X-Store-Id"]=str(other)
    assert get(client)["found"]==get(client,demo=True)["found"]==0
    assert client.get("/api/ads",params={"batch_id":batch}).status_code==404
    assert upload(client,HEADER+ROW).status_code==422
    assert client.post("/api/ads/demo?market=Ozon").is_success


def test_audit_and_recovery(client,monkeypatch):
    register(client,"ads-audit")
    msgs=[]
    monkeypatch.setattr(remote,"send",lambda _,t:msgs.append(t))
    assert client.patch("/api/settings",json={"telegram":"123"}).is_success
    assert client.post("/api/products",json=dict(product,cost=450)).is_success
    bad=HEADER+ROW.replace(";500;",";900;")
    assert upload(client,bad).is_success
    assert client.post("/api/audit").json()["delivered"]==1
    assert "ДРР 45.00%" in msgs[-1] and "Весна" in msgs[-1]
    assert upload(client,bad).is_success
    assert client.post("/api/audit").json()["delivered"]==0
    assert upload(client,bad.replace(";900;",";1200;")).is_success
    assert client.post("/api/audit").json()["delivered"]==1
    assert upload(client,HEADER+ROW).is_success
    assert client.post("/api/audit").json()["delivered"]==0
    assert upload(client,bad).is_success
    assert client.post("/api/audit").json()["delivered"]==1
    now=monitor.now()
    monkeypatch.setattr(monitor,"now",lambda:now+86401)
    assert client.post("/api/audit").json()["delivered"]==1


def test_api_sync(client,monkeypatch):
    register(client,"ad-sync")
    calls=[]
    def handler(req):
        calls.append(req.url.path)
        path=req.url.path
        if path.endswith("/adverts"):
            assert req.headers["authorization"]=="wb-ads"
            result={"adverts":[{"advertId":42,"settings":{"name":"Чай","placements":["search"]}}]}
        elif path.endswith("/fullstats"):
            item=dict(advertId=42,nmId=50,conversionType="direct",views=120,clicks=6,atbs=4,orders=1,sum=15,sumPrice=120)
            result={"rows":[item,item,dict(item,conversionType="associated")]}
        elif path.endswith("/token"):
            assert json.loads(req.content)["client_secret"]=="oz-ads"
            result={"access_token":"temporary"}
        else:
            assert req.headers["Authorization"]=="Bearer temporary"
            result={"/api/client/campaign":{"list":[{"id":"72","title":"Чашка"}]},
                    "/api/client/statistics/json":{"UUID":"test-task"},
                    "/api/client/statistics/test-task":{"state":"OK"},
                    "/api/client/statistics/report":{"72":{"report":{"rows":[dict(sku="12345",views="1200",clicks="20",
                        toCart="5",moneySpent="13,50",orders="2",ordersMoney="200")]}}}}[path]
        return httpx.Response(200,json=result)
    real=httpx.Client
    monkeypatch.setattr(remote.httpx,"Client",lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    for market,cfg in (("WB",dict(token="wb-ads",auto=True)),("Ozon",dict(token="oz-ads",client="oz-id"))):
        assert client.put("/api/ads/connection/"+market,json=cfg).is_success
        res=client.post("/api/ads/sync/"+market)
        assert res.is_success,res.text
        info=get(client,market=market)
        assert cfg["token"] not in json.dumps(info)
        assert float(info["rows"][0]["spend"])==(30 if market=="WB" else 13.5)
    assert client.post("/api/audit").is_success
    assert calls.count("/api/advert/v4/fullstats")==2 and calls.count("/api/client/token")==1
    with SessionLocal() as db:
        assert all(x.token not in ("oz-ads","wb-ads") for x in db.query(ads.AdConnection))
    monkeypatch.setattr(remote.httpx,"Client",lambda **kw:real(transport=httpx.MockTransport(
        lambda _:httpx.Response(429,json={"error":"private"})),**kw))
    r=client.post("/api/ads/sync/WB")
    assert r.status_code==502 and "private" not in r.text and get(client,market="WB")["found"]==1


def test_worker_and_failure(client,monkeypatch):
    from app import jobs
    from app.db import Watch
    register(client,"ad-schedule")
    sid=client.get("/api/stores").json()["items"][0]["id"]
    assert client.patch("/api/settings",json={"telegram":"123","hours":2}).is_success
    assert upload(client,HEADER+ROW.replace(";2000",";0")).is_success
    messages=[]
    def send(chat,text):
        messages.append(text)
        if len(messages)==1:
            raise remote.RemoteError("Ошибка Telegram")
    monkeypatch.setattr(remote,"send",send)
    for _ in range(3):
        with SessionLocal() as db:
            watch=db.get(Watch,sid)
            watch.next_audit=1
            watch.next_report=monitor.now()+86400
            db.commit()
        jobs.tick()
    assert len(messages)==2 and "нет выручки" in messages[1]


def test_access(client):
    assert client.get("/api/ads").status_code==401
    register(client,"adsfree",paid=False)
    assert client.post("/api/ads/sync/WB").status_code==402
    assert client.put("/api/ads/connection/WB",json=dict(auto=True,token="token")).status_code==402
    assert client.put("/api/ads/connection/WB",json=dict(store_id=42,token="token")).status_code==422
    assert upload(client,HEADER+ROW).is_success
