from io import BytesIO

from openpyxl import load_workbook
from test_api import client, register, product, package, SessionLocal
from sqlalchemy import create_engine, text
from app import stores
from app.db import Base, Store, User


def add(c,name,market="Оба"):
    return c.post("/api/stores",json={"name":name,"marketplace":market})


def switch(c,sid):
    c.headers["X-Store-Id"]=str(sid)


def test_store_limits(client,monkeypatch):
    register(client,"storesfree",paid=False)
    data=client.get("/api/stores").json()
    assert data["limit"]==1 and data["items"][0]["name"]=="Основной магазин"
    assert add(client,"ИП").status_code==402
    monkeypatch.setenv("SELLERGUARD_PRO30","1")
    assert client.post("/api/billing/promo",json={"code":"PRO30"}).is_success
    assert add(client,"ИП").is_success
    assert add(client,"ип").status_code==409
    assert add(client,"Третий").is_success
    assert add(client,"Четвёртый").status_code==402
    assert client.get("/api/stores").json()["limit"]==3


def test_separate_products_sales_and_keys(client,monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY","")
    register(client,"shops")
    main=client.get("/api/stores").json()["items"][0]["id"]
    other=add(client,"Второй","WB").json()["id"]
    assert add(client,"Третий").is_success and add(client,"Четвёртый").is_success
    assert client.get("/api/stores").json()["limit"] is None
    primary=client.post("/api/products",json=product).json()["id"]
    assert client.patch("/api/settings",json=dict(wb_key="encrypted-sample",telegram="123",readonly_confirmed=True)).is_success
    assert client.post("/api/sales/demo").is_success
    switch(client,other)
    assert not client.get("/api/settings").json()["wb_saved"]
    assert not client.get("/api/settings").json()["telegram"]
    assert not client.get("/api/products").json()
    assert client.get("/api/sales?demo=true").json()["found"]==0
    assert client.post("/api/products",json=dict(product,market="Ozon")).status_code==422
    second=client.post("/api/products",json=product).json()["id"]
    assert client.get("/api/billing").json()["products"]==2
    assert client.patch(f"/api/desk/{primary}/cell",json=dict(field="cost",value=10)).status_code==404
    assert client.post(f"/api/ai/{second}/seo",json={}).json()["ai_count"]==1
    assert client.put("/api/desk/mode",json=dict(strict=True,limit=8)).is_success
    assert client.get("/api/desk").json()["strict"]
    switch(client,main)
    assert client.get("/api/ai/usage").json()["ai_count"]==1
    assert client.get("/api/settings").json()["wb_saved"]
    assert client.get("/api/sales?demo=true").json()["found"]==8
    assert not client.get("/api/desk").json()["strict"]
    register(client,"otherowner")
    assert client.get("/api/desk").status_code==404
    assert client.get("/api/settings").status_code==404


def test_prices_all_pages_and_undo(client):
    register(client,"autosafe")
    main=client.get("/api/stores").json()["items"][0]["id"]
    other=add(client,"ИП 2").json()["id"]
    client.post("/api/products",json=product)
    switch(client,other)
    def rows(header, values):
        return "Артикул;"+header+"\n"+"\n".join(f"Z{i};{values}" for i in range(63))
    assert package(client, rows("Название;Закупка;Выкуп;Налог","Товар;500;100;5"),
                   rows("Цена;Скидка продавца;Плановая скидка","1000;0;30"),
                   rows("КВВ;Логистика;Возврат","10;50;30")).is_success
    client.put("/api/desk/mode",json=dict(strict=True,limit=5))
    def desk():
        return client.get("/api/desk?scope=campaign&page=2").json()
    before=desk()
    assert before["counts"]["bad"]==63
    row=before["lines"][0]
    expected=client.post(f"/api/desk/{row['id']}/preview",json=dict(values=row["values"],strict=True,limit=5)).json()
    url="/api/desk/safe-prices"
    result=client.post(url).json()
    assert result["updated"]==63 and result["skipped"]==0
    after=desk()
    assert after["counts"]["good"]==63 and after["undo"]==result["undo"]
    assert after["lines"][0]["price"]==expected["safe"]
    assert after["lines"][0]["before_profit"]==row["before_profit"]
    assert client.post(url).json()["updated"]==0
    book=load_workbook(BytesIO(client.get("/api/desk/export.xlsx?category=good").content))
    assert book["Цены"].max_row==64 and book["Цены"]["C52"].value==expected["safe"]
    book.close()
    undo=url+"/"+result["undo"]+"/undo"
    switch(client,main)
    assert client.get("/api/desk").json()["counts"]["bad"]==1
    assert client.post(undo).status_code==409
    switch(client,other)
    assert client.post(undo).json()["updated"]==63
    assert desk()["lines"]==before["lines"]
    assert client.post(undo).status_code==409


def test_recalculate_and_preserve_manual_edit(client):
    register(client,"recalc")
    pid=client.post("/api/products",json=product).json()["id"]
    url="/api/desk/safe-prices"
    assert client.post(url).json()["updated"]==1
    first=client.get("/api/desk").json()["lines"][0]["price"]
    assert client.patch(f"/api/desk/{pid}/cell",json=dict(field="cost",value=900)).is_success
    repeat=client.post(url).json()
    assert repeat["updated"]==1
    assert client.post(url+"/"+repeat["undo"]+"/undo").is_success
    assert client.get("/api/desk").json()["lines"][0]["price"]==first
    assert client.patch(f"/api/desk/{pid}/cell",json=dict(field="promo",value=10)).is_success
    assert client.get("/api/desk").json()["lines"][0]["price"]==900


def test_migration_idempotence():
    engine=create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT,password_hash TEXT,wb_key TEXT,ozon_key TEXT,ozon_client TEXT,telegram TEXT)"))
        conn.execute(text("INSERT INTO users (id,telegram) VALUES (10,'11'),(12,'22')"))
        conn.execute(text("CREATE TABLE audit_policy (user_id INTEGER PRIMARY KEY,strict BOOLEAN, [limit] NUMERIC)"))
        conn.execute(text("INSERT INTO audit_policy VALUES (12,1,7)"))
    Base.metadata.create_all(engine)
    stores.migrate(engine)
    stores.migrate(engine)
    with engine.connect() as conn:
        assert conn.execute(text("select store_id,strict from audit_policy")).all()==[(12,1)]
        assert conn.execute(text("select user_id,telegram from stores order by id")).all()==[(10,"11"),(12,"22")]
