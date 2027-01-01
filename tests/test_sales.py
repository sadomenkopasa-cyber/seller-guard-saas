import json
from datetime import date
import httpx
import pytest
from test_api import client, register, product, excel_file, wire
from app import remote, sales_feed


def upload(c, content, market="WB", start="2025-01-01",end="2025-01-07",name="data.csv"):
    return c.post("/api/sales/import",data=dict(start=start,end=end,market=market),
                  files={"file":(name,content)})


def read(c, **kw):
    return c.get("/api/sales",params=dict({"start":"2025-01-01","end":"2025-01-07"},**kw)).json()


def test_file_and_demo(client,wire):
    assert client.get("/api/sales").status_code==401
    register(client,"financial")
    client.patch("/api/settings",json={"telegram":"-123"})
    assert not client.post("/api/report").json()["sent"]
    assert client.post("/api/sales/demo").json()["count"]==8
    demo=client.get("/api/sales?demo=true").json()
    assert demo["totals"]["profit"]==2055 and demo["totals"]["margin"]==3.61
    assert demo["count"]==8 and len(demo["top"])==len(demo["losses"])==3
    assert client.get("/api/sales").json()["count"]==0 and not wire["messages"]
    file=client.get("/api/sales/template.csv").content
    for _ in range(2):
        r=upload(client,file)
        assert r.status_code==200,r.text
    data=read(client)
    assert data["count"]==1 and not data["estimated"]
    t=data["totals"]
    assert t["profit"]==2130 and t["margin"]==21.3 and t["drr"]==7.5
    assert t["purchase"]==3500 and t["fees"]==3470 and t["marketing"]==900
    assert upload(client,b"broken").status_code==422
    assert read(client)["totals"]==t
    assert client.post("/api/report?start=2025-01-01&end=2025-01-07").json()["sent"]
    assert "2 130,00" in wire["messages"][-1]
    register(client,"second-financial")
    assert read(client)["count"]==0


def test_excel_and_adjacent_periods(client):
    register(client,"periods")
    client.post("/api/products",json=product)
    file=excel_file([["Отчёт за неделю"],[],["Offer ID","Заказано, шт.","Выкупили товаров, шт.",
        "Возвращено","Выручка, руб.","Расходы на рекламу","Хранение","Штрафы"],
        ["A",4,3,1,1600,200,30,10],[],["A",2,2,0,1800,50,5,0]])
    for start,end in [("2025-01-01","2025-01-07"),("2025-01-08","2025-01-14")]:
        result=upload(client,file,start=start,end=end,name="report.xlsx")
        assert result.status_code==200,result.text
    t=read(client)["totals"]
    assert t["purchase"]==2520 and t["logistics"]==250 and t["ad_spend"]==250
    assert t["profit"]==3400-2520-250-250-45-510-51-170
    assert read(client,end="2025-01-14")["totals"]["profit"]==2*t["profit"]
    assert read(client,end="2025-01-13")["count"]==0
    assert read(client,losses=True)["found"]==1
    assert read(client,market="Ozon")["count"]==0
    assert upload(client,"Артикул;Выкупы;Выручка\nQ;1;1000".encode()).status_code==200
    assert read(client)["totals"]["profit"] is None
    assert client.get("/api/sales?start=2025-01-08&end=2025-01-01").status_code==422


@pytest.mark.parametrize("market,days",[("WB",7),("Ozon",30)])
def test_market_facts(client,monkeypatch,market,days):
    register(client,"feed"+market)
    client.post("/api/products",json=dict(product,market=market))
    client.patch("/api/settings",json=dict(wb_key="wb",ozon_client="123",ozon_key="oz",readonly_confirmed=True))
    calls=[]
    def money(n):
        return dict(currency="RUB",amount=str(n))
    def handle(req):
        path=req.url.path
        calls.append(path)
        body=json.loads(req.content) if req.content else {}
        if market=="WB":
            assert req.headers["Authorization"]=="wb"
            if path.endswith("/orders"):
                day=req.url.params["dateFrom"]
                result=[dict(date=day,nmId=42,srid="order",supplierArticle="A")]
            elif path.endswith("/detailed"):
                assert body["period"]=="daily"
                result=[dict(nmId=42,quantity=1,vendorCode="A",sellerOperName="Продажа",
                             retailPriceWithDisc="1000",forPay="850",deliveryService="50",penalty=10,paidStorage=5)]
            elif path.endswith("/count"):
                result=dict(adverts=[dict(status=9,advert_list=[dict(advertId=3)])])
            elif path.endswith("/fullstats"):
                result=dict(rows=[dict(conversionType="direct",nmId=42,sum=75),
                                  dict(conversionType="associated",nmId=42,sum=75)])
            else:
                pytest.fail(path)
        else:
            assert req.headers["Client-Id"]=="123" and req.headers["Api-Key"]=="oz"
            if path.endswith("/analytics/data"):
                result=dict(result=dict(data=[dict(dimensions=[dict(id="42")],metrics=[1])]))
            elif path.endswith("/types"):
                result=dict(accrual_types=[dict(id=41,name="PayPerClick"),dict(id=46,name="Placements")])
            elif path.endswith("/by-day"):
                result=dict(last_id="",accruals=[])
                if calls.count(path)==1:
                    result["accruals"]=[
                        dict(posting=dict(products=[dict(sku=42,quantity=1,
                              commission=dict(seller_price=money(1000),sale_commission=money(-150)),
                              delivery=dict(services=[dict(type_id=32,accrued=money(-50))]))])),
                        dict(item_fees=dict(fees=[dict(sku=42,fees=[dict(type_id=41,accrued=money(-75)),
                            dict(type_id=46,accrued=money(-15))])]))]
            elif path.endswith("/product/info/list"):
                result=dict(items=[dict(sku=42,offer_id="A")])
            else:
                pytest.fail(path)
        return httpx.Response(200,json=result)
    real=httpx.Client
    monkeypatch.setattr(remote.httpx,"Client",lambda **kw:real(transport=httpx.MockTransport(handle),**kw))
    monkeypatch.setattr(sales_feed.time,"sleep",lambda n:None)
    r=client.post(f"/api/sales/sync/{market}?days={days}")
    assert r.status_code==200,r.text
    payload=r.json()
    assert (date.fromisoformat(payload["end"])-date.fromisoformat(payload["start"])).days==days-1
    data=read(client,start=payload["start"],end=payload["end"])
    t=data["totals"]
    assert t["orders_count"]==t["buyouts_count"]==1
    assert t["profit"]==1000-630-150-50-50-75-15 and t["ad_spend"]==75 and t["penalties_storage"]==15
    if market=="Ozon":
        assert calls.count("/v1/finance/accrual/by-day")==days


def test_wb_detail_rows(client):
    register(client,"sales-detail")
    client.post("/api/products",json=product)
    content=("Артикул поставщика;Обоснование для оплаты;Кол-во;Цена розничная с учетом согласованной скидки;"
             "К перечислению продавцу за реализованный товар;Услуги по доставке товара покупателю;"
             "Хранение;Реклама\nA;Продажа;2;1000;1700;0;0;0\nA;Возврат;1;900;765;0;0;0\n"
             "A;Логистика;0;0;0;120;0;0\nA;Продвижение;0;0;0;0;30;20")
    res=upload(client,content.encode())
    assert res.status_code==200,res.text
    t=read(client)["totals"]
    assert t["buyouts_count"]==2 and t["returns_count"]==1
    assert t["commission"]==165 and t["acquiring"]==0 and t["revenue"]==1100
    assert t["profit"]==1100-630-165-120-30-20-55
