from io import BytesIO
from decimal import Decimal as D

from openpyxl import load_workbook
from test_api import client, register, product


def test_comparison_and_persistence(client):
    register(client, "compare")
    pid = client.post("/api/products", json=product).json()["id"]
    row, = client.get("/api/desk").json()["lines"]
    assert row["values"]["acquiring"] == 1.5
    x = dict(row["values"], price=2000, discount=10, promo=20, spp=25,
             cost=500, packaging=30, storage=10, logistics=80, returns=60, buyout=80,
             acquiring=1.5, tax=5, commission=12, ads=4, target=15, basis="buyer")
    def preview(strict, limit=15):
        return client.post(f"/api/desk/{pid}/preview", json=dict(values=x, strict=strict, limit=limit)).json()

    result = preview(False)
    assert result["parts"] == dict(purchase=530, commission=192, logistics=95, storage=10,
                                   acquiring=18, tax=60, ads=64)
    assert result["price"] == 1600 and result["current"] == 1800 and result["buyer"] == 1200
    assert result["profit"] == 631 and result["margin"] == 39.4375 and result["roi"] == 126.2
    assert result["before_profit"] == 789.25 and result["delta"] == -158.25
    assert result["status"]=="good"
    strict = preview(True)
    assert strict["status"]=="bad" and strict["safe"] > 1600 > result["safe"]
    x["promo"] = strict["maximum"]
    assert preview(True)["status"]=="good"
    x["promo"] = float(D(str(x["promo"])) + D(".01"))
    assert preview(True)["status"]=="bad"
    x.update(promo=20, basis="seller")
    assert preview(False)["parts"]["tax"]==80
    assert client.get("/api/desk").json()["lines"][0] == row
    assert client.put(f"/api/desk/{pid}", json=x).status_code==200
    updated, = client.get("/api/desk").json()["lines"]
    assert updated["values"] == x and updated["profit"]==611
    x.update(buyout=0)
    assert client.put(f"/api/desk/{pid}",json=x).status_code==422
    x.update(buyout=100,cost=0,target=95)
    assert preview(False)["roi"] is None and preview(False)["safe"] is None


def test_policy_boundaries_and_workbook(client):
    register(client,"limits")
    pid=client.post("/api/products",json=dict(product, name="=1+1")).json()["id"]
    row,=client.get("/api/desk").json()["lines"]
    values=dict(row["values"], cost=500, logistics=0, commission=0, tax=0,
                acquiring=0, promo=7.5, target=15)
    assert client.put(f"/api/desk/{pid}",json=values).status_code==200
    def apply(limit):
        client.put("/api/desk/mode",json=dict(strict=True,limit=limit))
        return client.get("/api/desk").json()["lines"][0]
    assert apply(15)["status"]=="good"
    assert apply(14.99)["status"]=="bad"
    content=client.get("/api/desk/export.xlsx?scope=catalog").content
    book=load_workbook(BytesIO(content))
    assert book["Решения"]["B2"].data_type=="s"
    assert book["Решения"]["D2"].value=="Исправить"
    assert book["Цены"]["C2"].value==925.1 and book["Цены"]["D2"].value==7.49
    assert book["Решения"]["I2"].value==925.05
    book.close()
    values.update(cost=900, promo=0)
    assert client.put(f"/api/desk/{pid}",json=values).status_code==200
    assert apply(50)["status"]=="bad"


def test_bulk_and_ownership(client):
    register(client,"before-bulk")
    foreign=client.post("/api/products",json=product).json()["id"]
    register(client,"bulk")
    a,b=[client.post("/api/products",json=dict(product,sku=code)).json()["id"] for code in ("X","Y")]
    values=dict(tax=8,buyout=64,acquiring=2,ads=5,packaging=30,basis="buyer",target=20)
    def bulk(ids,fields):
        return client.patch("/api/desk/bulk",json=dict(values=values,ids=ids,fields=fields))
    assert bulk([a,foreign],["tax"]).status_code==404
    assert bulk([],["tax"]).status_code==422
    assert bulk([a],["tax","target","basis","ads"]).json()["updated"]==1
    state={r["id"]:r["values"] for r in client.get("/api/desk").json()["lines"]}
    assert state[a]["tax"]==8 and state[a]["buyout"]==100 and state[b]["tax"]==5
    assert state[a]["basis"]=="buyer" and state[b]["basis"]=="seller"
    assert state[a]["target"]==20 and state[b]["target"]==15
    values["target"]=25
    assert bulk(None,["target","packaging"]).json()["updated"]==2
    assert float(client.get("/api/settings").json()["threshold"])==25
    assert all(r["values"]["target"]==25 and r["values"]["packaging"]==30
               for r in client.get("/api/desk").json()["lines"])
    assert client.put(f"/api/desk/{foreign}",json=state[a]).status_code==404
    assert client.get("/api/desk/export.xlsx").status_code==404


def test_index_rebuilt_for_owner_after_changes(client):
    register(client, "projection")
    pid = client.post("/api/products", json=dict(product, name="Скатерть 50%")).json()["id"]
    def page(**params):
        return client.get("/api/desk",params=params).json()
    assert page(q="СКАТЕРТЬ 50%")["found"] == 1
    assert page(q="50_")["found"] == 0
    assert page(category="bad")["found"] == 1
    values = page()["lines"][0]["values"]
    values.update(cost=20, promo=20)
    assert client.put(f"/api/desk/{pid}",json=values).status_code==200
    assert page(category="good")["found"] == 1
    assert client.put("/api/desk/mode",json=dict(strict=True,limit=1)).status_code==200
    assert page(category="bad")["found"] == 1
    assert page(market="Ozon")["found"] == 0
    assert client.delete(f"/api/products/{pid}").status_code==200
    assert page()["total"] == 0
    register(client,"projection-other")
    assert page()["found"] == 0


def test_cell_edit(client):
    register(client, "celluser")
    pid = client.post("/api/products", json=product).json()["id"]
    path = f"/api/desk/{pid}/cell"
    def change(field, value):
        return client.patch(path, json=dict(field=field, value=value))
    assert client.get("/api/desk").json()["counts"]["bad"] == 1
    assert change("cost", "200.50").json()["profit"] == 534.5
    assert client.get("/api/desk").json()["counts"]["good"] == 1
    assert change("promo", 20).json()["price"] == 800
    assert change("logistics", 60).json()["profit"] == 367.5
    for field, value in (("cost",-2),("price",10),("promo",100),("logistics",1.234)):
        assert change(field,value).status_code == 422
    row, = client.get("/api/desk").json()["lines"]
    assert row["profit"] == 367.5 and row["values"]["promo"] == 20
    register(client,"cellother")
    assert change("cost", 0).status_code == 404


def test_whole_campaign_export(client):
    from test_api import package
    register(client, "cellcampaign")
    client.post("/api/products",json=product)
    def rows(header, values):
        return "Артикул;"+header+"\n"+"\n".join(f"Z{i};{values}" for i in range(123))
    r = package(client, rows("Название;Закупка;Выкуп;Налог","Товар;100;100;5"),
                rows("Цена;Скидка продавца;Плановая скидка","1000;0;10"),
                rows("КВВ;Логистика;Возврат","10;50;30"))
    assert r.status_code == 200, r.text
    page=client.get("/api/desk?scope=campaign").json()
    assert len(page["lines"]) == 50 and page["found"] == 123
    last=client.get("/api/desk?scope=campaign&page=3").json()["lines"][-1]
    assert client.patch(f"/api/desk/{last['id']}/cell",json=dict(field="promo",value=15)).status_code==200
    book=load_workbook(BytesIO(client.get("/api/desk/export.xlsx?scope=campaign").content))
    assert {r[0] for r in list(book["Решения"].values)[1:-1]} == {f"Z{i}" for i in range(123)}
    assert book["Цены"].max_row==124 and book["Цены"]["C124"].value==850
    book.close()


def test_cost_fills_only_one_gap(client):
    register(client, "gapcell")
    csv="Артикул;Название;Цена;Налог;Выкуп;Комиссия\nQ1;Чашка;1000;5;100;15"
    response=client.post("/api/products/import",files={"file":("rows.csv",csv.encode())},data={"market":"WB"})
    assert response.status_code==200
    row,=client.get("/api/desk?category=missing").json()["lines"]
    url=f"/api/desk/{row['id']}/cell"
    assert client.patch(url,json=dict(field="cost",value=200)).status_code==200
    state=client.get("/api/desk").json()
    assert state["counts"]["missing"]==0 and state["lines"][0]["values"]["logistics"] is None
    assert client.patch(url,json=dict(field="logistics",value=50)).json()["status"]=="good"
    assert client.get("/api/desk?category=good").json()["found"]==1


def test_filtered_workbook_and_totals(client):
    register(client, "filterexcel")
    for sku,market,cost in [("M1","WB",200),("M2","WB",400),("M3","Ozon",500),
                            ("M4","WB",999),("ZZ","WB",100)]:
        client.post("/api/products",json=dict(product,sku=sku,market=market,cost=cost))
    args=dict(promo_only=False,market="WB",category="good",q="m")
    page=client.get("/api/desk",params=args).json()
    assert page["counts"]["total"]==3 and page["counts"]["bad"]==1
    assert page["found"]==page["counts"]["good"]==2
    book=load_workbook(BytesIO(client.get("/api/desk/export.xlsx",params=args).content))
    assert [r[1] for r in list(book["Цены"].values)[1:]]==["M2","M1"]
    decisions=list(book["Решения"].values)
    assert len(decisions)==4 and decisions[-1][0]=="Итого"
    assert decisions[-1][5:8]==(2000,870,43.5)
    assert book["Решения"].auto_filter.ref=="A1:M3"
    book.close()
    assert client.get("/api/desk/export.xlsx",params=dict(args,q="absent")).status_code==404
