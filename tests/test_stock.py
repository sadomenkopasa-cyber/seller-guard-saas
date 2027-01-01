from decimal import Decimal as D
from io import BytesIO
from openpyxl import load_workbook
import pytest

from test_api import client, register, product, package, excel_file, config, wire, load_week
from app.stock import estimate


def desk(c, **filters):
    res = c.get("/api/desk", params=filters)
    assert res.is_success, res.text
    return res.json()


def set_stock(c, pid, **inputs):
    return c.patch(f"/api/desk/{pid}/stock", json=inputs)


@pytest.mark.parametrize("qty,speed,level", [
    (None, 5, "unknown"), (0, None, "unknown"), (0, 0, "unknown"), (0, 4, "low"),
    (9, 2, "low"), (10, 2, "normal"), (120, 2, "normal"), (121, 2, "excess"), (5, 0, "excess")])
def test_levels(qty, speed, level):
    info = estimate(qty, speed, D(250), D(120))
    assert info["level"] == level
    if speed and qty is not None:
        assert info["days"] == D(qty)/speed
        assert info["lost"] == speed*1750
    if level == "excess":
        assert info["frozen"] == 120*qty


def test_import_and_filters(client):
    register(client, "stockfile")
    data = ("Артикул;Остаток, шт.;Средние продажи в день, шт.;Текущая цена;Закупка\n"
            "A;14;3,5;120;40\nB;5;1;100;30\nC;80;1;100;30\nD;10;;200;60")
    def upload(contents):
        return client.post("/api/products/import", data={"market":"WB"},
                           files={"file":("catalog.csv",contents.encode())})
    result = upload(data)
    assert result.is_success, result.text
    summary = desk(client)["stock_summary"]
    assert [summary[k] for k in ("low","normal","excess","unknown")] == [1,1,1,1]
    assert float(summary["lost"]) == 2940 and float(summary["frozen"]) == 2400
    row, = desk(client, stock="low")["lines"]
    assert row["sku"] == "A" and float(row["stock"]["days"]) == 4
    assert desk(client, stock="normal", q="A")["found"] == 0
    assert desk(client, stock="unknown")["lines"][0]["sku"] == "D"
    assert upload("SKU;Остаток, шт.\nA;1.4").status_code == 422
    assert upload("SKU;Остаток, шт.\nA;0").is_success
    assert float(desk(client, stock="low")["lines"][0]["stock"]["days"]) == 0
    result = client.get("/api/desk/export.xlsx?scope=catalog&stock=low")
    assert result.is_success
    wb = load_workbook(BytesIO(result.content), read_only=True)
    assert len(list(wb.worksheets[0].values)) == 2


def test_batch_and_selection(client):
    register(client,"stockbatch")
    goods = excel_file([["SKU","Остаток, шт.","Закупка","Средние продажи в день","Налог"],
                        ["P",4,100,1,4],["Q",35,110,1,4]])
    res = package(client, goods, "SKU;Цена;Скидка в акции\nP;500;10\nQ;300;15",
                  "SKU;Логистика;Комиссия\nP;50;15\nQ;45;15")
    assert res.is_success, res.text
    body = dict(selection=dict(scope="campaign",stock="low"), fields=["tax"],
                values=dict(target=15,tax=9,basis="seller",buyout=99,acquiring=1.5,ads=1,packaging=5))
    assert client.patch("/api/desk/bulk", json=body).json()["updated"] == 1
    assert {r["sku"]:float(r["values"]["tax"]) for r in desk(client)["lines"]} == {"P":9,"Q":4}


def test_sales_source_and_store(client):
    register(client,"stockshop")
    pid = client.post("/api/products",json=product).json()["id"]
    assert set_stock(client,pid,quantity=8).is_success
    for changes in (dict(quantity=-1),dict(quantity=1.2),dict(daily=-1),dict(store_id=2)):
        assert set_stock(client,pid,**changes).status_code == 422
    assert client.post("/api/sales/demo").is_success
    assert desk(client)["stock_summary"]["unknown"] == 1
    periods = client.get("/api/sales").json()["presets"]
    for span, orders in (("7",14),("30",30)):
        text = f"Артикул;Заказы;Выкупы;Возвраты;Выручка;Реклама;Штрафы и хранение\nA;{orders};10;0;10000;0;0"
        response = client.post("/api/sales/import",data=dict(periods[span],market="WB"),
                               files={"file":("sales.csv",text.encode())})
        assert response.is_success, response.text
    info = desk(client)["lines"][0]["stock"]
    assert info["period"]["days"] == 7 and float(info["days"]) == 4
    assert set_stock(client,pid,daily=0).is_success
    assert desk(client)["stock_summary"]["excess"] == 1
    assert set_stock(client,pid,daily=None).is_success
    assert desk(client)["stock_summary"]["low"] == 1
    other = client.post("/api/stores",json={"name":"Другой","marketplace":"WB"}).json()["id"]
    client.headers["X-Store-Id"] = str(other)
    assert set_stock(client,pid,quantity=0).status_code == 404
    second = client.post("/api/products",json=product).json()["id"]
    assert set_stock(client,second,quantity=2).is_success
    assert desk(client)["stock_summary"]["unknown"] == 1
    assert not client.get("/api/sales").json()["stock_warning"]


def test_sync_and_telegram(client,wire):
    register(client,"stockalert")
    assert client.patch("/api/settings",json=config).is_success
    pid = client.post("/api/products",json=dict(product,cost=100)).json()["id"]
    assert set_stock(client,pid,daily=3,quantity=80).is_success
    assert client.post("/api/sync/WB").json()["ok"]
    info = desk(client)["lines"][0]["stock"]
    assert info["quantity"] == 10 and float(info["daily"]) == 3 and float(info["lost"]) == 16800
    def audit():
        assert client.post("/api/audit").is_success
        return sum("Дефицит" in msg for msg in wire["messages"])
    assert audit() == audit() == 1
    assert set_stock(client,pid,daily=1).is_success
    assert audit() == 1
    assert set_stock(client,pid,daily=4).is_success
    assert audit() == 2
    load_week(client, ["A"])
    assert "Дефицит" in client.get("/api/sales").json()["stock_warning"]
    assert client.post("/api/report").json()["sent"]
    assert "Дефицит" in wire["messages"][-1] and "WB · A" in wire["messages"][-1]


def test_stock_pagination(client):
    register(client, "stockpages")
    contents = "SKU;Остаток;Средние продажи в день;Цена\n" + "\n".join(
        f"A{i};0;1;150" for i in range(1001))
    response = client.post("/api/products/import", data={"market":"Ozon"},
                           files={"file":("stock.csv",contents.encode())})
    assert response.is_success, response.text
    last = desk(client, stock="low", page=21)
    assert last["found"] == 1001 and len(last["lines"]) == 1
    assert float(last["stock_summary"]["lost"]) == 1001*1050
    assert desk(client, stock="unknown")["found"] == 0
