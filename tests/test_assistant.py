from pathlib import Path
import httpx
import pytest
from test_api import client, register, product, SessionLocal, temp
from app import assistant
from app.db import engine

assert Path(engine.url.database).resolve().parent == Path(temp.name).resolve()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for k in ("OPENAI_API_KEY","OPENAI_BASE_URL","OPENAI_ALLOWED_BASE_URLS"):
        monkeypatch.delenv(k,raising=False)
    def block(*args,**kwargs):
        pytest.fail("Unexpected external request")
    monkeypatch.setattr(assistant,"post_model",block)


def item(client,name):
    register(client,name)
    return client.post("/api/products",json=dict(product,name="Рюкзак городской 20 л")).json()["id"]


def test_local(client,monkeypatch):
    pid=item(client,"localcopy")
    assert client.get("/api/ai/usage").json()["ai_count"]==0
    data=dict(category="Рюкзаки",features="Мягкие лямки, 20 л",keywords="для города, для города, для ноутбука")
    result=client.post(f"/api/ai/{pid}/seo",json=data).json()
    print(result)
    assert result["provider"]=="local" and result["ai_count"]==1
    assert len(result["title"])<=60 and len(result["benefits"])>=2
    assert "Рюкзак" in result["description"] and "мягкие лямки" in result["description"].lower()
    assert client.post(f"/api/ai/{pid}/review",json={"review":" "}).status_code==422
    n=1
    for rating in ("positive","neutral","negative"):
        for tone in ("friendly","business","care"):
            comment="Отличное качество!" if rating=="positive" else "Пришёл порванный рюкзак"
            r=client.post(f"/api/ai/{pid}/review",json=dict(review=comment,rating=rating,tone=tone)).json()
            n+=1
            assert r["ai_count"]==n and r["reply"]
            if rating=="negative":
                assert "фото" in r["reply"]
    print(r)
    assert client.get("/api/settings").json()["ai_count"]==10
    monkeypatch.setattr(assistant,"month",lambda:"2099-02")
    assert client.get("/api/ai/usage").json()["ai_count"]==0
    register(client,"othercopy")
    assert client.post(f"/api/ai/{pid}/seo",json=data).status_code==404


def test_provider(client,monkeypatch):
    pid=item(client,"onlinecopy")
    monkeypatch.setenv("OPENAI_API_KEY","server-secret")
    monkeypatch.setenv("OPENAI_ALLOWED_BASE_URLS","https://gateway.example/v1")
    url="https://gateway.example/v1"
    assert client.patch("/api/settings",json={"openai_base_url":url}).status_code==422
    assert client.patch("/api/settings",json=dict(openai_key="personal-secret",openai_base_url="https://unknown.example")).status_code==422
    def send(path,**params):
        assert path==url+"/chat/completions"
        assert params["headers"]["Authorization"]=="Bearer personal-secret"
        assert params["json"]["model"]=="gpt-4o-mini" and not params["follow_redirects"]
        payload=params["json"]["messages"][1]["content"]
        assert "cost" not in payload and "secret" not in payload
        answer='{"reply":"Спасибо за отзыв!"}' if "review" in payload else '{"title":"Рюкзак городской","benefits":["Мягкие лямки"],"description":"Модель для города."}'
        return httpx.Response(200,request=httpx.Request("POST",path),json={"choices":[{"message":{"content":answer}}]})
    monkeypatch.setattr(assistant,"post_model",send)
    res=client.patch("/api/settings",json=dict(openai_key="personal-secret",openai_base_url=url))
    assert res.json()["openai_saved"] and "secret" not in res.text
    with SessionLocal() as db:
        assert "secret" not in db.query(assistant.AssistantSettings).first().encrypted
    assert client.post(f"/api/ai/{pid}/seo",json={"market":"Ozon"}).json()["provider"]=="openai"
    r=client.post(f"/api/ai/{pid}/review",json=dict(review="Класс!",rating="positive",tone="friendly")).json()
    assert r["provider"]=="openai" and r["reply"]=="Спасибо за отзыв!"
    def fail(*args,**kwargs):
        raise httpx.ReadTimeout("secret")
    monkeypatch.setattr(assistant,"post_model",fail)
    r=client.post(f"/api/ai/{pid}/seo",json={})
    assert r.json()["provider"]=="fallback" and r.json()["ai_count"]==3 and "secret" not in r.text
    assert not client.patch("/api/settings",json={"openai_key":None}).json()["openai_saved"]


def test_server_key_and_bad_model(client,monkeypatch):
    pid=item(client,"servercopy")
    monkeypatch.setenv("OPENAI_API_KEY","test-server-key")
    def invalid(path,**params):
        assert path=="https://api.openai.com/v1/chat/completions"
        assert params["headers"]["Authorization"]=="Bearer test-server-key"
        return httpx.Response(200,request=httpx.Request("POST",path),json={"choices":[{"message":{"content":"invalid"}}]})
    monkeypatch.setattr(assistant,"post_model",invalid)
    for market,limit in (("WB",60),("Ozon",200)):
        row=client.post(f"/api/ai/{pid}/seo",json=dict(market=market,name="Рюкзак городской для школы и прогулок с отделением для ноутбука большого размера",keywords="для города, для города, скидка, купить")).json()
        assert row["provider"]=="fallback" and len(row["title"])<=limit
        assert "купить" not in row["description"] and row["description"].count("для города")<=1
    assert client.get("/api/settings").json()["ai_count"]==2
    register(client,"anotherassistant")
    assert client.get("/api/ai/usage").json()["ai_count"]==0
