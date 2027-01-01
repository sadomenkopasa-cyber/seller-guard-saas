import time
from test_api import client, register, product, package, SessionLocal
from sqlalchemy import select, create_engine, text
from app import jobs, remote, plans
from app.db import User, Watch, Base, Store

ORDER = dict(plan="business", period="year", currency="BYN")


def test_migration():
    db = create_engine("sqlite://")
    with db.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, password_hash TEXT,"
                          "wb_key TEXT, ozon_key TEXT, ozon_client TEXT, telegram TEXT)"))
        conn.execute(text("INSERT INTO users (id) VALUES (7),(23)"))
    Base.metadata.create_all(db)
    plans.migrate(db)
    plans.migrate(db)
    with db.connect() as conn:
        assert conn.execute(text("SELECT id, is_admin, plan_code FROM users ORDER BY id")).all() == [
            (7, 1, "free"), (23, 0, "free")]


def test_catalog(client):
    register(client, "freecatalog", paid=False)
    assert client.get("/api/billing").json()["plan"] == "free"
    assert client.post("/api/products/demo").json()["added"] == 15
    for i in range(10):
        assert client.post("/api/products", json=dict(product, sku=str(i))).status_code == 201
    assert client.post("/api/products", json=product).status_code == 402
    def upload(rows):
        return client.post("/api/products/import", data={"market":"WB"},
                           files={"file":("a.csv",("Артикул;Название;Закупка\n"+rows).encode())})
    assert upload("1;Обновление;200\n999;Новинка;500").status_code == 402
    assert all(p["name"]!="Обновление" for p in client.get("/api/products").json())
    assert upload("1;Обновление;200").status_code == 200
    assert package(client,"Артикул;Название;Закупка\n999;Новинка;500",
                   "Артикул;Цена\n999;1000","Артикул;Комиссия\n999;12").status_code == 402
    assert client.get("/api/billing").json()["products"] == 25


def test_ai_and_promo(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY","")
    monkeypatch.setenv("SELLERGUARD_PRO30","1")
    register(client, "freecopy", paid=False)
    pid = client.post("/api/products", json=product).json()["id"]
    path = f"/api/ai/{pid}/seo"
    for i in range(10):
        assert client.post(path, json={}).json()["ai_count"] == i+1
    assert client.post(path, json={}).status_code == 402
    assert client.patch("/api/settings",json={"hours":4}).status_code == 402
    assert client.patch("/api/settings",json={"weekly":True}).status_code == 402
    assert client.post("/api/report").status_code == 402
    assert client.post("/api/sync/WB").status_code == 402
    assert client.post("/api/billing/promo",json={"code":"bad"}).status_code == 422
    promo = client.post("/api/billing/promo",json={"code":" pro30 "}).json()
    assert promo["plan"]=="pro" and abs(promo["expires"]-time.time()-30*86400)<5
    assert client.post("/api/billing/promo",json={"code":"PRO30"}).status_code == 409
    assert client.post(path, json={}).json()["ai_count"] == 11
    assert client.patch("/api/settings",json={"hours":1}).status_code == 402
    assert client.patch("/api/settings",json={"hours":4}).status_code == 200
    with SessionLocal() as db:
        db.get(User,promo["id"]).plan_expires_at = 1
        db.get(Watch,db.scalar(select(Store.id).filter_by(user_id=promo["id"]))).next_audit = 0
        db.commit()
    calls=[]
    monkeypatch.setattr(jobs.monitor,"audit",lambda db,uid:calls.append(uid))
    jobs.tick()
    assert promo["id"] not in calls
    assert client.get("/api/settings").json()["hours"]==0
    assert client.post(path,json={}).status_code==402


def test_admin_and_requests(client,monkeypatch):
    owner = register(client,"ownerbilling",paid=False)
    with SessionLocal() as db:
        db.scalar(select(User).filter_by(email=owner["email"])).is_admin=True
        db.commit()
    register(client,"customerbilling",paid=False)
    uid=client.get("/api/billing").json()["id"]
    path=f"/api/admin/users/{uid}"
    assert client.get("/api/admin").status_code==403
    assert client.post(path,json={"plan":"business"}).status_code==403
    calls=[]
    monkeypatch.setenv("ADMIN_TELEGRAM_CHAT_ID","123")
    monkeypatch.setattr(remote,"send",lambda chat,msg:calls.append((chat,msg)))
    resp=client.post("/api/billing/request",json=ORDER).json()
    assert resp["amount"]==1104 and calls[0][0]=="123" and "1104" in calls[0][1]
    assert client.post("/api/billing/request",json=ORDER).status_code==409
    approve=f"/api/admin/requests/{resp['id']}/approve"
    assert client.post(approve).status_code==403
    assert client.post("/api/auth/login",json=owner).status_code==200
    assert client.post(approve).status_code==200
    assert client.post(approve).status_code==409
    def customer():
        return next(u for u in client.get("/api/admin").json()["users"] if u["id"]==uid)
    assert abs(customer()["expires"]-time.time()-365*86400)<5
    for code in ("pro","business","free"):
        assert client.post(path,json={"plan":code}).status_code==200
        assert customer()["plan"]==code
        with SessionLocal() as db:
            assert db.get(Watch,db.scalar(select(Store.id).filter_by(user_id=uid))).hours=={"pro":4,"business":1,"free":0}[code]


def test_demo(client,monkeypatch):
    register(client,"democharge",paid=False)
    monkeypatch.setenv("SELLERGUARD_DEMO_PAYMENTS","0")
    assert client.post("/api/billing/demo",json=ORDER).status_code==403
    monkeypatch.setenv("SELLERGUARD_DEMO_PAYMENTS","1")
    assert client.post("/api/billing/demo",json=ORDER).json()["plan"]=="business"
    assert client.get("/api/settings").json()["hours"]==1
    monkeypatch.setenv("SELLERGUARD_DEMO_PAYMENTS","0")
    assert client.get("/api/billing").json()["plan"]=="free"

def test_catalog_boundaries_and_expired_account(client):
    from app.db import Product
    from app.billing import grant
    register(client, "quotaedge", paid=False)
    uid = client.get("/api/billing").json()["id"]
    with SessionLocal() as db:
        user = db.get(User, uid)
        grant(db, user, "pro")
        sid=db.scalar(select(Store.id).filter_by(user_id=uid))
        db.add_all(Product(store_id=sid, **dict(product,sku=str(i))) for i in range(999))
        db.commit()
    assert client.post("/api/products",json=product).status_code==201
    assert client.post("/api/products/demo").status_code==402
    with SessionLocal() as db:
        user = db.get(User,uid)
        user.plan_expires_at = 1
        db.commit()
    assert client.get("/api/billing").json()["products"]==1000
    assert client.post("/api/products",json=dict(product,sku="extra")).status_code==402
    item=client.get("/api/products").json()[0]
    assert client.put("/api/products/"+str(item["id"]),json=dict(product,sku=item["sku"],cost=777)).status_code==200


def test_undelivered_request(client,monkeypatch):
    register(client, "requestretry", paid=False)
    def unavailable(*args):
        raise remote.RemoteError("Telegram unavailable")
    monkeypatch.setattr(remote,"send",unavailable)
    monkeypatch.setenv("ADMIN_TELEGRAM_CHAT_ID","123")
    data=client.post("/api/billing/request",json=dict(plan="pro",period="year",currency="RUB")).json()
    assert data["amount"]==14304 and not data["notified"]
    assert client.get("/api/billing").json()["pending"]["id"]==data["id"]
