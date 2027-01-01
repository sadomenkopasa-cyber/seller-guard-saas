import json
import httpx
import pytest
from test_api import client, register, SessionLocal
from app import assistant

DATE = "2026-03-05T12:00:00Z"


@pytest.fixture
def store(client, monkeypatch, request):
    register(client, request.node.name.replace("_", "").replace("[","").replace("]",""))
    monkeypatch.setenv("OPENAI_API_KEY", "")
    config = dict(wb_key="catalog", ozon_key="catalog", ozon_client="123", readonly_confirmed=True)
    assert client.patch("/api/settings", json=config).status_code == 200
    state = dict(writes=[], error=0, answered=False)

    def fake(self, req):
        path = req.url.path
        body = json.loads(req.content) if req.content else {}
        wb = req.url.host == "feedbacks-api.wildberries.ru"
        key = req.headers["authorization" if wb else "api-key"]
        if not wb:
            assert req.headers["client-id"] == "123"
        if state["error"]:
            return httpx.Response(state["error"])
        if path.endswith("/feedbacks"):
            assert key == "catalog"
            answered = req.url.params["isAnswered"] == "true"
            row = dict(id="wb2" if answered else "wb1", text="Спасибо!", pros="Ткань", cons="",
                       productValuation=5, createdDate=DATE, productDetails=dict(
                           supplierArticle="art", productName="Куртка"))
            return httpx.Response(200,json=dict(data=dict(feedbacks=[row])))
        if path.endswith("/review/list"):
            assert body["status"] in ("ALL","UNPROCESSED")
            return httpx.Response(200,json=dict(reviews=[dict(id="oz1", sku=111, text="Брак",
                published_at=DATE, rating=1, comments_amount=0)]))
        if path.endswith("/product/info/list"):
            assert body["sku"]==["111"]
            return httpx.Response(200,json=dict(items=[dict(sku=111,name="Куртка",offer_id="art")]))
        assert key=="writer"
        if path.endswith("/feedback"):
            return httpx.Response(200,json=dict(data=dict(id="wb1",answer={"text":"ok"} if state["answered"] else None)))
        if path.endswith("/review/comment/list"):
            return httpx.Response(200,json=dict(comments=[dict(is_owner=state["answered"])]))
        assert path in ("/api/v1/feedbacks/answer","/v1/review/comment/create")
        state["writes"].append(body)
        if state.get("timeout"):
            raise httpx.ReadTimeout("timeout")
        if state.get("forbidden"):
            return httpx.Response(403)
        return httpx.Response(204) if wb else httpx.Response(200,json=dict(comment_id="sent"))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fake)
    return state


def enable(client):
    response=client.patch("/api/settings",json=dict(wb_reply_key="writer",ozon_reply_key="writer",
                                                    reply_confirmed=True))
    assert response.json()["wb_reply_saved"] and "writer" not in response.text


def message(client, market="WB"):
    result=client.get("/api/reviews/"+market).json()
    return dict(proof=result["items"][0]["proof"],text="Спасибо за отзыв!",confirmed=True)


@pytest.mark.parametrize("market",["WB","Ozon"],ids=["wb","ozon"])
def test_publish(client,store,market):
    enable(client)
    path="/api/reviews/"+market
    rows=client.get(path+"?unanswered=false").json()["items"]
    assert rows[0]["name"]=="Куртка" and rows[0]["sku"]=="art" and rows[0]["published"]
    if market=="WB":
        assert rows[1]["status"]=="sent" and "Ткань" in rows[0]["text"]
    data=message(client,market)
    generated=client.post(path+"/generate",json={"proof":data["proof"]}).json()
    assert generated["ai_count"]==1 and generated["reply"]
    assert client.post(path+"/send",json=dict(data,confirmed=False)).status_code==422
    assert client.post(path+"/send",json=data).status_code==200
    assert client.post(path+"/send",json=data).status_code==409
    assert not client.get(path).json()["items"]
    assert len(store["writes"])==1
    assert store["writes"][0]==({"id":"wb1","text":data["text"]} if market=="WB" else
        dict(review_id="oz1",mark_review_as_processed=True,text=data["text"]))
    assert client.get("/api/ai/usage").json()["ai_count"]==1


def test_permissions(client,store):
    assert client.patch("/api/settings",json={"wb_reply_key":"writer"}).status_code==422
    data=message(client)
    assert client.post("/api/reviews/WB/send",json=data).status_code==403
    assert client.post("/api/reviews/WB/generate",json={"proof":data["proof"]}).status_code==200
    store["error"]=403
    assert "Вопросы и отзывы" in client.get("/api/reviews/WB").json()["detail"]
    assert "подписку" in client.get("/api/reviews/Ozon").json()["detail"]
    store["error"]=429
    assert client.get("/api/reviews/WB").status_code==429
    assert not store["writes"]


def test_timeout(client,store):
    enable(client)
    data=message(client)
    store["timeout"]=True
    assert client.post("/api/reviews/WB/send",json=data).status_code==502
    assert client.post("/api/reviews/WB/send",json=data).status_code==409
    assert len(store["writes"])==1


def test_market_answered(client,store):
    enable(client)
    store["answered"]=True
    for market in ("Ozon","WB"):
        data=message(client,market)
        assert client.post("/api/reviews/"+market+"/send",json=data).status_code==409
    assert not store["writes"]


def test_scope_and_quota(client,store):
    enable(client)
    data=message(client)
    uid=client.get("/api/billing").json()["id"]
    with SessionLocal() as db:
        db.add(assistant.Usage(user_id=uid,month=assistant.month(),count=500))
        db.commit()
    assert client.post("/api/reviews/WB/generate",json={"proof":data["proof"]}).status_code==402
    assert client.post("/api/reviews/Ozon/send",json=data).status_code==403
    assert client.post("/api/reviews/WB/send",json=dict(data,proof="demo")).status_code==422
    register(client,"anotherreviewer")
    assert client.post("/api/reviews/WB/send",json=data).status_code==403
    assert not store["writes"]

def test_retry_after_rejection_and_rotation(client,store):
    enable(client)
    data=message(client)
    store["forbidden"]=True
    assert client.post("/api/reviews/WB/send",json=data).status_code==403
    store["forbidden"]=False
    assert client.post("/api/reviews/WB/send",json=data).status_code==200
    data=message(client,"Ozon")
    r=client.patch("/api/settings",json={"ozon_reply_key":None})
    assert r.json()["ozon_reply_saved"] is False
    assert client.post("/api/reviews/Ozon/send",json=data).status_code==403
    assert len(store["writes"])==2
