from io import BytesIO
import os
from pathlib import Path
import tempfile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

temp = tempfile.TemporaryDirectory()
os.environ.update(SELLERGUARD_PRODUCTION="0", TELEGRAM_BOT_TOKEN="", SELLERGUARD_WORKER="0", SELLERGUARD_DATA=temp.name, DATABASE_URL=f"sqlite:///{Path(temp.name)/'tests.db'}")
from app.main import app
from app.db import SessionLocal, User, Store
from app.catalog import COLUMNS
from sqlalchemy import select


@pytest.fixture
def client():
    with TestClient(app, headers={"X-SellerGuard": "1"}) as c:
        from app.limits import Window
        with SessionLocal() as db:
            db.query(Window).delete()
            db.commit()
        yield c


def register(c, name, paid=True):
    credentials = {"email": f"{name}@example.com", "password": "valid-1234"}
    assert c.post("/api/auth/register", json=credentials).status_code == 201
    if paid:
        # Legacy integration scenarios exercise all paid capabilities.
        import time
        from app.db import Watch
        with SessionLocal() as db:
            user = db.scalar(select(User).filter_by(email=credentials["email"].lower()))
            user.plan_code = "business"
            user.plan_expires_at = int(time.time()) + 86400 * 30
            watch = db.get(Watch, db.scalar(select(Store.id).filter_by(user_id=user.id)))
            watch.hours, watch.weekly = 4, True
            db.commit()
    return credentials


def test_session_and_logout(client):
    c = client
    assert c.get("/api/products").status_code == 401
    cred = register(c, "person")
    assert c.post("/api/auth/register", json=cred).status_code == 409
    assert c.get("/api/auth/me").json()["email"] == cred["email"]
    assert c.post("/api/auth/logout", headers={"X-SellerGuard": "0"}).status_code == 403
    cookie = c.cookies["sg_session"]
    c.post("/api/auth/logout")
    assert c.get("/api/products").status_code == 401
    assert c.get("/api/products", headers={"Cookie": f"sg_session={cookie}"}).status_code == 401
    assert c.post("/api/auth/login", json=dict(cred, password="wrong-password")).status_code == 401
    assert c.post("/api/auth/login", json=cred).status_code == 200


def test_owner_and_catalog(client):
    c = client
    register(c, "first")
    assert c.post("/api/products/demo").json()["added"] == 15
    assert c.post("/api/products/demo").json()["added"] == 0
    items = c.get("/api/products").json()
    assert len(items) == 15
    body = items[0]
    endpoint = "/api/products/" + str(body.pop("id"))
    body.pop("details")
    body.pop("live")  # read-only snapshot
    assert c.post("/api/products", json=body).status_code == 409
    assert c.put(endpoint, json=dict(body, buyout=0)).status_code == 422
    assert c.put(endpoint, json=dict(body, price=-1)).status_code == 422
    assert c.put(endpoint, json=dict(body, cost=300)).status_code == 200
    register(c, "second")
    assert not c.get("/api/products").json()
    assert c.put(endpoint, json=body).status_code == 404
    assert c.delete(endpoint).status_code == 404
    added = c.post("/api/products", json=body)
    assert added.status_code == 201
    assert c.delete("/api/products/" + str(added.json()["id"])).status_code == 200


def test_import_transactions(client):
    c = client
    register(c, "importer")
    def upload(data, ext="csv"):
        return c.post("/api/products/import", files={"file": ("file."+ext,data)})
    sample = c.get("/api/template.csv").content
    assert upload(sample + b"WB;B-2;item;5;6;20;0").status_code == 422
    assert c.get("/api/products").json() == []
    assert upload(sample).json() == {"added": 1, "updated": 0}
    assert upload(b"broken","xlsx").status_code == 422
    wb = Workbook()
    sheet = wb.active
    sheet.append(list(COLUMNS.values())[:7])
    sheet.append(["WB", "WB-01", "Рюкзак", "440,75", .06, 110, .9])
    sheet["E2"].number_format = sheet["G2"].number_format = "0%"
    buf = BytesIO()
    wb.save(buf)
    assert upload(buf.getvalue(), "xlsx").json() == {"added": 0, "updated": 1}
    item, = c.get("/api/products").json()
    assert float(item["cost"]) == 440.75 and float(item["price"]) == 3490
    assert float(item["tax"]) == 6 and float(item["buyout"]) == 90


def test_integration_keys(client):
    c = client
    cred = register(c, "integration")
    values = {"wb_key": "sample-wb", "ozon_key": "sample-ozon", "telegram": "-1001"}
    assert c.patch("/api/settings", json=values).status_code == 422
    response = c.patch("/api/settings", json=dict(values, readonly_confirmed=True))
    assert "sample-" not in response.text and response.json()["wb_saved"]
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == cred["email"]))
        store = db.scalar(select(Store).filter_by(user_id=user.id))
        assert store.wb_key and store.wb_key != values["wb_key"]
        assert user.password_hash.startswith("$argon2id$")
    assert not c.patch("/api/settings", json={"wb_key": None}).json()["wb_saved"]
    assert c.get("/api/settings").json()["ozon_saved"]
    register(c, "unrelated")
    assert not c.get("/api/settings").json()["ozon_saved"]


import json
import threading
import time
import httpx
from app import remote, monitor, jobs
from app.db import Watch
from app.schedule import monday


@pytest.fixture
def wire(monkeypatch):
    state = {"calls": [], "messages": [], "price": 800, "discount": 20}
    def handle(req):
        path = req.url.path
        body = json.loads(req.content) if req.content else {}
        state["calls"].append(path)
        if state.get("timeout"):
            raise httpx.ReadTimeout("hidden")
        if state.get("error"):
            return httpx.Response(state["error"], json={"detail": "secret-api-data"})
        if req.url.host == "api.telegram.org":
            assert path == "/bot123:test/sendMessage" and body["chat_id"] == "-123"
            state["messages"].append(body["text"])
            return httpx.Response(200, json={"ok": True})
        if req.url.host == "api-seller.ozon.ru":
            assert req.headers["Api-Key"] == "oz" and req.headers["Client-Id"] == "42"
            responses = {
                "/v3/product/list": {"result": {"items": [] if body.get("last_id") else [{"product_id":42}], "last_id":"next"}},
                "/v3/product/info/list": {"items":[{"id":42, "name":"Рюкзак", "offer_id":"A"}]},
                "/v5/product/info/prices": {"items":[{"product_id":42, "price":{"price":1200,
                    "marketing_seller_price":1050}, "commissions":{"sales_percent_fbo":18}}]},
                "/v4/product/info/stocks": {"items":[{"product_id":42,
                    "stocks":[{"present":14,"reserved":2},{"present":5,"reserved":0}]}]}
            }
            return httpx.Response(200,json=responses[path])
        assert req.headers["Authorization"] == "wb"
        responses = {
            "/content/v2/get/cards/list":{"cards":[{"nmID":1,"subjectID":2,"title":"Чашка","vendorCode":"A"}],
                                           "cursor":{"total":1}},
            "/api/v2/list/goods/filter":{"data":{"listGoods":[{"nmID":1,"discount":state["discount"],
                "sizes":[{"price":1000,"discountedPrice":state["price"]}]}]}},
            "/api/v1/tariffs/commission":{"report":[{"subjectID":2,"paidStorageKgvp":17}]},
            "/api/analytics/v1/stocks-report/wb-warehouses":{"data":{"items":[{"nmId":1,"quantity":3}]}},
            "/api/analytics/v1/stocks-report/seller-warehouses":{"data":{"items":[{"nmId":1,"quantity":7}]}}
        }
        return httpx.Response(200,json=responses[path])

    real = httpx.Client
    monkeypatch.setattr(remote.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","123:test")
    return state


product = dict(name="Чашка", market="WB", sku="A", cost=630, price=1000, logistics=50,
               tax=5, buyout=100, commission=15)
config = dict(wb_key="wb", readonly_confirmed=True, telegram="-123")


def load_week(client, articles):
    dates=client.get("/api/sales").json()["presets"]["week"]
    text="Артикул;Заказы;Выкупы;Возвраты;Выручка;Реклама;Штрафы и хранение\n"
    text+="\n".join(f"{sku};12;10;0;10000;0;0" for sku in articles)
    r=client.post("/api/sales/import",data=dict(dates,market="WB"),files={"file":("sales.csv",text.encode())})
    assert r.status_code==200,r.text


def test_sync_and_report(client, wire):
    c = client
    register(c,"sync")
    s = c.get("/api/settings").json()
    assert float(s["threshold"]) == 15 and s["hours"] == 4
    assert c.patch("/api/settings", json=dict(hours=3)).status_code == 422
    c.patch("/api/settings", json=dict(config,ozon_key="oz",ozon_client="42"))
    c.post("/api/products", json=product)
    for m in ["WB", "Ozon", "WB"]:
        assert c.post("/api/sync/"+m).json()["ok"]
    oz, wb = c.get("/api/products").json()
    assert oz["live"]["needs_cost"] and oz["live"]["stock"] == 17
    assert float(oz["live"]["current"]) == 1050 and float(oz["live"]["discount"]) == 12.5
    assert float(wb["cost"]) == 630 and float(wb["commission"]) == 15
    assert float(wb["live"]["tariff"]) == 17 and wb["live"]["stock"] == 10
    assert c.post("/api/telegram/test").status_code == 200
    audit = c.post("/api/audit").json()
    assert audit["checked"] == audit["problems"] == audit["delivered"] == 1
    msg = wire["messages"][-1]
    assert all(v in msg for v in ("Чашка", "800.00", "-52.00", "-6.50%", "1070.86", "WB"))
    assert c.post("/api/audit").json()["delivered"] == 0
    assert len(c.get("/api/alerts").json()) == 1
    load_week(c,["A","unknown"])
    r = c.post("/api/report").json()
    assert r["sent"] and r["included"] == 1 and r["skipped"] == 1
    assert r["text"] == wire["messages"][-1]
    assert len(c.get("/api/sync").json()) == 2
    register(c,"isolated")
    assert c.get("/api/sync").json() == [None,None]
    assert not c.get("/api/alerts").json()
    assert not c.post("/api/report").json()["sent"]


def test_recovery_and_spikes(client,wire,monkeypatch):
    register(client,"spikes")
    client.patch("/api/settings", json=config)
    client.post("/api/products",json=dict(product,cost=100))
    assert client.post("/api/audit").json()["problems"] == 0
    wire["discount"] = 25
    assert client.post("/api/audit").json()["problems"] == 1
    assert "Скидка" in client.get("/api/alerts").json()[0]["reason"]
    assert client.post("/api/audit").json()["problems"] == 0
    assert not client.get("/api/alerts?opened=true").json()
    wire["price"] = 400
    assert client.post("/api/audit").json()["delivered"] == 1
    assert "Цена" in client.get("/api/alerts").json()[0]["reason"]
    wire["price"] = 100
    assert client.post("/api/audit").json()["delivered"] == 0
    now = monitor.now()
    monkeypatch.setattr(monitor,"now",lambda:now+86401)
    assert client.post("/api/audit").json()["delivered"] == 1
    assert len(wire["messages"]) == 3


@pytest.mark.parametrize("code,part", [(401,"ключ"),(403,"прав"),(429,"Лимит"),(500,"HTTP"),(None,"Таймаут")])
def test_failure_log(client,wire,code,part):
    register(client,f"error{code}")
    client.patch("/api/settings",json=config)
    client.post("/api/sync/WB")
    old = client.get("/api/products").json()
    wire.update(error=code,timeout=not code)
    response = client.post("/api/sync/WB")
    assert response.status_code == 502 and part in response.json()["detail"]
    assert client.get("/api/products").json() == old
    log = client.get("/api/sync").json()[0]
    assert not log["ok"] and part in log["message"] and "secret" not in log["message"]


def test_worker(client,wire):
    cred = register(client,"scheduler")
    client.patch("/api/settings",json=dict(telegram="-123",hours=2))
    client.post("/api/products",json=dict(product,price=600))
    with SessionLocal() as db:
        uid = db.scalar(select(Store.id).join(User).where(User.email==cred['email']))
        w = db.get(Watch,uid)
        w.next_audit = w.next_report = 1
        db.commit()
    load_week(client,["A"])
    stop = threading.Event()
    thread = threading.Thread(target=jobs.run,args=(stop,.03))
    thread.start()
    try:
        for _ in range(100):
            if len(wire["messages"]) == 2:
                break
            time.sleep(.025)
    finally:
        stop.set()
        thread.join(3)
    jobs.tick()
    assert len(wire["messages"]) == 2
    assert "Чистая прибыль" in wire["messages"][-1] and "10 000,00" in wire["messages"][-1]
    s = client.get("/api/settings").json()
    assert s["next_report"] == monday(s["last_report"])
    assert s["next_audit"] == s["last_audit"]+7200
    assert len(client.get("/api/alerts").json()) == 1


def test_requires_account(client):
    for path in ["sync","alerts"]:
        assert client.get("/api/"+path).status_code == 401
    for path in ["audit","sync/WB","report","telegram/test"]:
        assert client.post("/api/"+path).status_code == 401


def test_price_change_without_cost(client,wire):
    register(client, "uncosted")
    client.patch("/api/settings", json=config)
    assert client.post("/api/audit").json()["skipped"] == 1
    wire["price"] = 700
    assert client.post("/api/audit").json()["problems"] == 1
    incident, = client.get("/api/alerts").json()
    assert incident["profit"] is None and incident["safe"] is None
    assert "себестоимость" in wire["messages"][-1]


def test_top_three_and_partial_delivery(client,wire):
    register(client, "owner")
    client.patch("/api/settings", json={"telegram":"-123"})
    for n in range(8):
        client.post("/api/products", json=dict(product, sku=f"T-{n}", cost=100+180*n))
    load_week(client,[f"T-{n}" for n in range(8)])
    r = client.post("/api/report").json()
    assert r["included"] == 8 and r["below"] == 4
    assert all(f"T-{i}" in r["text"] for i in [0,1,2,5,6,7])
    assert "T-3" not in r["text"] and "T-4" not in r["text"]
    wire["error"] = 403
    assert not client.post("/api/report").json()["sent"]
    assert client.post("/api/telegram/test").status_code == 502


def test_dynamic_bot_token(client,wire,monkeypatch,tmp_path):
    from app import db as database
    monkeypatch.setattr(database,"ROOT",tmp_path)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    register(client, "rotate")
    client.patch("/api/settings", json={"telegram":"-123"})
    assert not client.get("/api/settings").json()["bot"]
    (tmp_path/".env").write_text("TELEGRAM_BOT_TOKEN=123:test",encoding="utf-8")
    assert client.get("/api/settings").json()["bot"]
    assert client.post("/api/telegram/test").status_code == 200
    (tmp_path/".env").write_text("TELEGRAM_BOT_TOKEN=",encoding="utf-8")
    assert client.post("/api/telegram/test").status_code == 502


def excel_file(rows):
    book = Workbook()
    book.active.append(["Инструкция"])
    sheet = book.create_sheet("Товары")
    for row in rows:
        sheet.append(row)
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def package(client, goods, prices, fees, market="WB"):
    files = {k: (k+".csv", v.encode("utf-8-sig")) if isinstance(v,str) else (k+".xlsx",v)
             for k,v in dict(goods=goods,prices=prices,fees=fees).items()}
    return client.post("/api/products/import/batch", data={"market":market}, files=files)


def test_batch_mixed_formats_and_aliases(client):
    register(client, "mixedwb")
    goods = excel_file([
        ["Отчёт за неделю"], [],
        ["Артикул продавца", "Артикул WB", "Название товара", "Предмет", "Закупка, ₽", "Выкуп %", "Налог"],
        [" A 10 ", 12345, "Платье", " ПЛАТЬЯ ", "1 000,50", "80%", 6],
        ["A10", 12345, "", "", "950,50", None, None],
        ["0007", 12346, "Платье миди", "Платья", 650, 90, 6],
    ])
    prices = "Версия 2\nАртикул WB;Текущая цена, руб.;Скидка продавца, %;Плановая скидка в акцию\n12345.0;1 800 ₽;10%;22,5\n12346;900;10;20\n4444;1550;5;10"
    fees = "SKU;Категория;КВВ, %;Логистика;Обратная логистика\n;платья;19;90;45\nA 10;;15;;\nA10;;16;;"
    result = package(client,goods,prices,fees)
    assert result.status_code==200, result.text
    assert result.json()==dict(added=2,updated=0,duplicates=2,category_matches=2,unmatched=["4444"],incomplete=[])
    a,b = sorted(client.get("/api/products").json(),key=lambda x:x["sku"],reverse=True)
    assert a["sku"]=="A10" and float(a["cost"])==950.50 and a["name"]=="Платье"
    assert float(a["price"])==2000 and float(a["commission"])==16
    assert float(a["details"]["current"])==1800 and float(a["details"]["promo"])==22.5
    assert float(a["logistics"])==90 and float(a["details"]["returns"])==45
    assert b["sku"]=="0007" and float(b["commission"])==19
    assert package(client,goods,prices,fees).json()["updated"]==2
    with SessionLocal() as db:
        from app.db import Product
        from decimal import Decimal
        p = db.get(Product,a["id"])
        # 1800 - 950.50 - (90 + .2*45/.8) - 1800*.235
        assert monitor.economics(p,Decimal(15))["profit"]==Decimal("325.25")


def test_batch_missing_and_complete(client):
    credentials = register(client, "missing")
    goods = "Offer ID,SKU,Наименование товара,Категория,Себестоимость,Налог %,Процент выкупа\n OZ 12 ,700,Мяч,Спорт,,6,90"
    prices = excel_file([["SKU","Цена до скидки","Скидка","Плановая скидка"],[700,1000,15,None]])
    fees = "Предмет\tКомиссия %\tСтоимость доставки\tСтоимость возврата\nСумки\t15\t85\t50"
    response = package(client,goods,prices,fees,"Ozon")
    assert response.status_code==200, response.text
    item, = response.json()["incomplete"]
    assert item["sku"]=="OZ12" and item["market"]=="Ozon"
    assert set(item["missing"])=={"commission","logistics","returns","promo","cost"}
    assert client.post("/api/audit").json()["skipped"]==1
    url = "/api/products/import/complete"
    patch = {str(item["id"]):dict(cost="250,50",commission="19%",logistics="50",returns="25",promo="0")}
    register(client,"stranger")
    assert client.patch(url,json=patch).status_code==404
    client.post("/api/auth/login",json=credentials)
    assert client.patch(url,json=patch).status_code==200
    assert not client.get("/api/products").json()[0]["details"]["missing"]
    assert client.patch(url,json=patch).status_code==409
    assert client.post("/api/audit").json()["checked"]==1
    assert package(client,goods,prices,fees,"Ozon").json()["incomplete"]==[]
    assert float(client.get("/api/products").json()[0]["cost"])==250.5


def test_single_soft_import(client):
    register(client, "soft")
    def submit(content):
        return client.post("/api/products/import", data={"market":"Ozon"},
                           files={"file": ("file.csv",content.encode("cp1251"))})
    header = "Артикул продавца;Название;Себестоимость;Налог;Выкуп;Логистика;Цена;Комиссия %"
    r = submit(header+"\n 00 04.0;Товар;350;6;85;100;1400;12\n0004;;360;;;;;")
    assert r.status_code==200 and r.json()["duplicates"]==1
    item, = client.get("/api/products").json()
    assert item["sku"]=="0004" and item["market"]=="Ozon" and float(item["cost"])==360
    assert submit("Площадка;"+header+"\nWB;0004;Товар;350;6;85;100;1400;12").json()["added"]==1
    assert submit("Offer ID;Закупка\n0004;399").json()["updated"]==1
    assert len(client.get("/api/products").json())==2


def test_batch_atomic(client):
    register(client,"rollback")
    r = package(client, "Артикул;Название\nX;Телефон", "SKU;Цена\nX;1200", "SKU;КВВ\nX;110%")
    assert r.status_code==422 and "Файл 3" in r.json()["detail"]
    assert not client.get("/api/products").json()


def test_example_files(client):
    register(client, "examples")
    folder = Path(__file__).resolve().parents[1] / "examples"
    files = {slot:(path.name, path.read_bytes()) for slot,path in zip(
        ("goods","prices","fees"), sorted(folder.glob("[123]-*.csv")))}
    resp = client.post("/api/products/import/batch",data={"market":"WB"},files=files)
    assert resp.status_code==200, resp.text
    result = resp.json()
    assert result["added"]==3 and result["duplicates"]==1 and result["category_matches"]==2
    missing, = result["incomplete"]
    assert missing["sku"]=="DEMO-103" and missing["missing"]==["cost"]
    quick = client.post("/api/products/import",data={"market":"Ozon"},
                        files={"file":("quick.csv",(folder/"quick.csv").read_bytes())})
    assert quick.json()["added"]==2 and quick.json()["incomplete"]==[]
    assert client.post("/api/audit").json()["checked"] == 4


def test_partial_current_price(client):
    register(client, "current")
    r = package(client, "Артикул;Название;Закупка;Выкуп;Налог\nC;Сумка;380;80%;6",
                "Артикул;Текущая цена;Плановая скидка\nC;900;25",
                "Артикул;Комиссия;Логистика;Возврат\nC;10;50;20")
    row, = r.json()["incomplete"]
    assert row["missing"]==["discount"]
    assert client.patch("/api/products/import/complete",json={str(row["id"]):{"discount":"10"}}).status_code==200
    p, = client.get("/api/products").json()
    assert float(p["price"]) == 1000 and float(p["details"]["current"]) == 900


def inspect_sheet(client, kind, content, extension="csv"):
    return client.post("/api/products/import/inspect", data={"kind": kind},
                       files={"file": ("market."+extension, content)})


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_shifted_exports_and_service_rows(client, ext):
    register(client, "shift"+ext)
    tables = {
        "goods": [
            ["Артикул", "Название"], ["Отчёт за апрель"],
            ["ID товара", "Название", "Закупка", "Категория", "Налог", "Выкуп"],
            ["A 001", "Сумка", 400, "Сумки", 6, 90],
            [], ["", "Итого", "сумма"], ["-----", "Раздел", "—"],
            ["B002", "Рюкзак", 350, "Рюкзаки", 6, 85],
            ["Итого:", "", 750],
        ],
        "prices": [
            ["Подготовлено продавцом"], [], ["Период", "2026"],
            ["Артикул Ozon", "Цена", "Скидка продавца", "Скидка в акции"],
            ["A001", 1000, 5, 15], [], [None, "Итого", "n/a", "n/a"],
            ["B002", 1200, 10, 20], ["Итого по магазину", 2200],
        ],
        "fees": [
            ["Тарифы"], ["Озон"], ["За период"], [],
            ["Предмет", "Комиссия %", "Логистика", "Возврат"],
            ["Сумки", 10, 40, 30], [], ["Итого", "нет", "нет", "нет"],
            ["Рюкзаки", 12, 45, 50],
        ],
    }
    files = {}
    for line, (kind, rows) in enumerate(tables.items(), 3):
        data = (excel_file(rows) if ext=="xlsx" else
                "\n".join(";".join(str(v) if v is not None else "" for v in row)
                          for row in rows).encode("utf-8-sig"))
        preview = inspect_sheet(client, kind, data, ext).json()
        assert preview["header_row"] == line and not preview["needs_sku"], preview
        files[kind] = (kind+"."+ext, data)
    assert not client.get("/api/products").json()
    response = client.post("/api/products/import/batch", data={"market":"Ozon"}, files=files)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["added"] == report["category_matches"] == 2 and not report["incomplete"]
    assert report["skipped"] == 9
    assert [w["lines"] for w in report["warnings"]] == [[5,6,7,9],[6,7,9],[7,8]]
    rows = {p["sku"]:p for p in client.get("/api/products").json()}
    assert set(rows) == {"A001","B002"}
    assert float(rows["B002"]["commission"]) == 12 and float(rows["B002"]["price"]) == 1200


def test_all_supported_identifiers(client):
    register(client, "detectids")
    for title in ("Артикул", "Артикул продавца", "Артикул WB", "Артикул Ozon",
                  "Код номенклатуры", "Номенклатура", "SKU", "Offer ID", "ID товара", "Баркод"):
        csv = f"Описание\n\nНазвание;{title};Закупка\nЧай;A12;120".encode()
        info = inspect_sheet(client, "goods", csv).json()
        assert info["detected"] == [1] and info["header_row"]==3, (title, info)


def test_unknown_columns_selected_per_zone(client):
    register(client, "mapcolumns")
    files = {
        "goods": ("goods.xlsx",excel_file([["Заголовок"],[],["Наш номер","Название","Себестоимость"],
                                          ["ABC", "Кофе",250]])),
        "prices": ("prices.csv","Примечания\n\n\nЦена;Ключ позиции\n;999\n580;ABC".encode()),
        "fees": ("fees.csv","Отчёт\n\nКомиссия;Логистика;Внутренний код\n12;70;ABC".encode()),
    }
    for i, (kind,(filename,content)) in enumerate(files.items()):
        info = inspect_sheet(client,kind,content,filename.split(".")[-1]).json()
        assert info["needs_sku"] and info["columns"][i] in ("Наш номер","Ключ позиции","Внутренний код")
    url = "/api/products/import/batch"
    form = dict(market="WB", goods_sku="0",prices_sku="1",fees_sku="2")
    assert client.post(url, data={"market":"WB"}, files=files).status_code==422
    assert client.post(url, data=dict(form,fees_sku="3"), files=files).status_code==422
    assert not client.get("/api/products").json()
    r = client.post(url, data=form, files=files)
    assert r.status_code==200,r.text
    assert r.json()["skipped"]==1
    item, = client.get("/api/products").json()
    assert item["sku"]=="ABC" and float(item["price"])==580 and float(item["commission"])==12


def test_quick_header_boundary(client):
    register(client, "quickmap")
    data = ("\n"*14 + "Локальный ключ;Название;Цена\nA;Кофе;500\n;;1250\n\nB;Чай;750").encode()
    assert inspect_sheet(client,"single",data).json()["header_row"]==15
    assert inspect_sheet(client,"single",b"\n"+data).status_code==422
    r = client.post("/api/products/import",data={"market":"Ozon","file_sku":"0"},
                    files={"file": ("goods.csv",data)})
    assert r.json()["added"]==2 and r.json()["skipped"]==2
    assert r.json()["warnings"][0]["lines"]==[17,18]


def test_real_row_with_invalid_value_still_blocks(client):
    register(client, "invalidprice")
    data = "Отчёт\n\nSKU;Название;Цена\n;;не число\nA;Кофе;500\nB;Чай;ошибка".encode()
    r = client.post("/api/products/import",data={"market":"WB"},files={"file": ("goods.csv",data)})
    assert r.status_code == 422 and "Строка 6" in r.json()["detail"]
    assert not client.get("/api/products").json()


def test_custom_column_fallback(client):
    register(client, "customheader")
    csv = "Бренд\n\nЛичный номер;Внутренняя подпись\nQ3;Сумка".encode()
    preview = inspect_sheet(client,"single",csv).json()
    assert preview["header_row"] == 3 and preview["needs_sku"]
    assert preview["columns"] == ["Личный номер", "Внутренняя подпись"]
    result = client.post("/api/products/import", data={"market":"WB","file_sku":"0"},
                         files={"file":("custom.csv",csv)})
    assert result.json()["incomplete"][0]["sku"]=="Q3"
