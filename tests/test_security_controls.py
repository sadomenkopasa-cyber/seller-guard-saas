"""Functional contracts for security controls. No customer accounts or external services."""
from io import BytesIO
from types import SimpleNamespace
import os
import secrets
import socket
import subprocess
import sys

import httpx
import jwt
import pytest
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

# The fixture sets isolated data and database paths before importing the application.
from test_api import client, register, SessionLocal, User
from app import auth, billing, limits, outbound, reviews, assistant, sheet_guard, api, catalog
from app.workbook import append


def test_session_contract(client):
    register(client, "sessionpolicy", paid=False)
    payload = jwt.decode(client.cookies[auth.COOKIE], auth.KEY, algorithms=["HS256"],
                         audience=auth.AUDIENCE, issuer=auth.ISSUER)
    assert payload["exp"] - payload["iat"] == 43200
    assert payload["nbf"] == payload["iat"]
    response = client.get("/api/auth/me")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").json()["email"] is None


def test_input_contracts():
    for model in (auth.Credentials, billing.Order, billing.Promo, billing.Grant, api.Settings,
                  catalog.Item, catalog.EditItem, assistant.SEO, assistant.Review,
                  reviews.Generate, reviews.Publish):
        assert model.model_config["extra"] == "forbid"
        assert not {"is_admin","plan_code","user_id","password_hash"} & model.model_fields.keys()
    assert billing.admin(SimpleNamespace(is_admin=True)).is_admin
    with pytest.raises(HTTPException) as result:
        billing.admin(SimpleNamespace(is_admin=False))
    assert result.value.status_code == 403


@pytest.mark.parametrize("group", ["register","login","ai","promo","payment","telegram"])
def test_budget_account_and_ip(client, group, monkeypatch):
    monkeypatch.setitem(limits.BUDGETS,group,(60,3,1))
    clock = SimpleNamespace(time=lambda:120)
    monkeypatch.setattr(limits,"time",clock)
    request = SimpleNamespace(client=SimpleNamespace(host="testclient"))
    limits.consume(request,group,"alpha")
    with pytest.raises(HTTPException) as account:
        limits.consume(request,group,"alpha")
    assert account.value.status_code == 429 and account.value.headers["Retry-After"]=="60"
    limits.consume(request,group,"beta")
    with pytest.raises(HTTPException) as ip:
        limits.consume(request,group,"gamma")
    assert ip.value.status_code == 429
    clock.time=lambda:180
    limits.consume(request,group,"alpha")


def test_credentials_round_trip(client):
    email = register(client,"masktest",paid=False)["email"]
    names = ("wb","ozon","openai","wb_reply","ozon_reply")
    values = {name+"_key": secrets.token_hex(18) for name in names}
    response = client.patch("/api/settings", json=dict(values, readonly_confirmed=True, reply_confirmed=True))
    assert response.status_code == 200
    with SessionLocal() as db:
        user = db.scalar(select(User).filter_by(email=email))
        from app.db import Store
        store=db.scalar(select(Store).filter_by(user_id=user.id))
        encrypted = [store.wb_key, store.ozon_key, db.get(assistant.AssistantSettings,store.id).encrypted,
                     db.get(reviews.ReviewKey,(store.id,"WB")).encrypted,
                     db.get(reviews.ReviewKey,(store.id,"Ozon")).encrypted]
        for name, encoded in zip(names,encrypted,strict=True):
            raw = values[name+"_key"]
            assert raw not in response.text and encoded not in response.text
            assert response.json()[name+"_mask"]=="••••"+raw[-4:]
            assert api.cipher.decrypt(encoded.encode()).decode()==raw
    assert outbound.mask(api.cipher,api.cipher.encrypt(b"tiny").decode())=="••••"


def test_public_destination_policy(monkeypatch):
    assert outbound.permitted_url("https://gateway.example/v1")
    assert all(not outbound.public(address) for address in ("127.0.0.1","10.0.0.1","192.168.0.1","169.254.169.254","::1"))
    assert not outbound.permitted_url("https://localhost")
    records = [(socket.AF_INET,socket.SOCK_STREAM,6,"",("1.1.1.1",443))]
    monkeypatch.setattr(socket,"getaddrinfo",lambda *a,**kw:records)
    assert outbound.public_address("gateway.example",443)=="1.1.1.1"
    records.append((socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443)))
    with pytest.raises(ValueError):
        outbound.public_address("gateway.example",443)


def test_pinned_model_transport(monkeypatch):
    monkeypatch.setattr(outbound,"public_address",lambda *args:"1.1.1.1")
    def fake(self, request):
        assert request.url.host=="1.1.1.1"
        assert request.headers["Host"]=="gateway.example"
        assert request.extensions["sni_hostname"]=="gateway.example"
        return httpx.Response(200,json={"ok":True})
    monkeypatch.setattr(httpx.HTTPTransport,"handle_request",fake)
    response=outbound.post_model("https://gateway.example/v1/chat/completions",
                                 headers={},json={},timeout=1)
    assert response.json()["ok"]


def test_spreadsheet_contract(monkeypatch):
    values=["=code","+code","-code","@code","\tcode","\rcode"]
    book=Workbook(write_only=True)
    append(book.create_sheet(),values)
    stream=BytesIO()
    book.save(stream)
    sheet_guard.check_excel(stream)
    restored=load_workbook(stream)
    for cell,value in zip(restored.active[1],values,strict=True):
        assert cell.data_type=="s" and cell.value.replace("\r","\n")==value.replace("\r","\n") and cell.quotePrefix
    restored.close()
    assert sheet_guard.csv_template([values]).count("'")==len(values)
    monkeypatch.setattr(sheet_guard,"UNPACKED",128)
    with pytest.raises(HTTPException) as limit:
        sheet_guard.check_excel(stream)
    assert limit.value.status_code==413


def test_file_formats(client):
    register(client,"formats",paid=False)
    data = client.get("/api/template.csv").content
    assert client.post("/api/products/import",files={"file":("catalog.xlsx", data)}).status_code==422
    assert client.post("/api/products/import",files={"file":("catalog.csv", data)}).status_code==200


def test_production_settings(tmp_path):
    env=dict(os.environ, SELLERGUARD_DATA=str(tmp_path), DATABASE_URL=f"sqlite:///{tmp_path/'prod.db'}",
             SELLERGUARD_PRODUCTION="1", SELLERGUARD_DEMO_PAYMENTS="1",
             JWT_SECRET=secrets.token_urlsafe(40), REVIEW_SIGNING_KEY=secrets.token_urlsafe(40),
             INTEGRATION_KEY=api.Fernet.generate_key().decode())
    subprocess.run([sys.executable,"-c", """
from fastapi.testclient import TestClient
from app.main import app
from app import plans
import secrets
assert not plans.demo_enabled()
with TestClient(app,base_url='https://testserver',headers={'X-SellerGuard':'1'}) as c:
    for path in ('/docs','/redoc','/openapi.json'):
        assert c.get(path).status_code==404
    res=c.post('/api/auth/register',json=dict(email='sample@example.com',password=secrets.token_urlsafe(20)))
    assert res.status_code==201
    assert 'Secure' in res.headers['set-cookie'] and 'HttpOnly' in res.headers['set-cookie']
    assert not c.get('/api/billing').json()['is_admin']
"""],env=env,check=True,timeout=35)
