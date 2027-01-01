"""Marketplace review methods. Never retry a write with an uncertain result."""
from contextlib import contextmanager
from datetime import datetime
import httpx
from cryptography.fernet import InvalidToken
from fastapi import HTTPException

from .api import cipher

WB = "https://feedbacks-api.wildberries.ru/api/v1"
OZ = "https://api-seller.ozon.ru"
HELP = {"WB": "Включите «Вопросы и отзывы» в токене WB.",
        "Ozon": "Проверьте доступ к отзывам в Ozon Seller, Client ID и подписку на API отзывов."}


@contextmanager
def connection(user, market, encrypted):
    if not encrypted or (market == "Ozon" and not user.ozon_client):
        raise HTTPException(422, "Сохраните ключ и реквизиты площадки в интеграциях или загрузите 5 тестовых отзывов.")
    try:
        key = cipher.decrypt(encrypted.encode()).decode()
        headers = {"Authorization": key} if market == "WB" else {"Client-Id": user.ozon_client, "Api-Key": key}
        with httpx.Client(headers=headers, timeout=httpx.Timeout(12, connect=5), follow_redirects=False) as client:
            yield client
    except (InvalidToken, UnicodeError):
        raise HTTPException(422, "Проверьте ключ площадки в интеграциях.") from None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise HTTPException(502, "Неожиданный формат отзыва. Обновите список позже.") from None


def call(client, market, path, *, params=None, body=None, writing=False):
    base = WB if market == "WB" else OZ
    try:
        r = client.get(base + path, params=params) if params is not None else client.post(base + path, json=body)
    except httpx.HTTPError:
        raise HTTPException(502, "Площадка не ответила. Проверьте соединение и формат ключа.") from None
    if r.status_code in (401, 402, 403):
        hint = " Для публикации нужен отдельный ключ с правом ответа." if writing else " Можно загрузить 5 тестовых отзывов."
        raise HTTPException(403, "Проверьте ключ. " + HELP[market] + hint)
    if r.status_code == 429:
        raise HTTPException(429, "Лимит запросов площадки. Повторите позже.")
    if r.status_code in (400, 404, 422):
        raise HTTPException(422, "Площадка отклонила запрос. Проверьте отзыв, текст и права ключа.")
    if writing and market == "WB" and r.status_code == 204:
        return {}
    if not r.is_success:
        raise HTTPException(502, f"Ошибка площадки (HTTP {r.status_code}).")
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("error"):
        raise HTTPException(502, "Площадка не подтвердила запрос.")
    return data


def item(row, sku, name, text, answered, wb=False):
    rid = str(row["id"] or "").strip()
    rating = int(row["productValuation" if wb else "rating"])
    stamp = row["createdDate" if wb else "published_at"]
    if not rid or len(rid) > 160 or not 1 <= rating <= 5:
        raise ValueError()
    return dict(external=rid, sku=str(sku or "—")[:160], name=str(name or "Товар")[:300],
                text=text.strip()[:5000], rating=rating, answered=answered,
                published=int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()))


def wildberries(client, unanswered):
    rows = []
    for answered in ([False] if unanswered else [False, True]):
        data = call(client, "WB", "/feedbacks", params={"isAnswered": answered,
                    "take": 20, "skip": 0, "order": "dateDesc"})
        for row in data["data"]["feedbacks"] or []:
            p = row.get("productDetails") or {}
            text = "\n".join(label + row[k] for k, label in
                             (("text", ""), ("pros", "Плюсы: "), ("cons", "Минусы: ")) if row.get(k))
            rows.append(item(row, p.get("supplierArticle") or p.get("nmId"), p.get("productName"),
                             text, answered or bool(row.get("answer")), wb=True))
    return sorted(rows, key=lambda x: -x["published"])[:20]


def owner_comment(client, rid):
    offset = 0
    while offset < 1000:
        data = call(client, "Ozon", "/v1/review/comment/list",
                    body=dict(review_id=rid, sort_dir="DESC", limit=100, offset=offset))
        comments = data["comments"]
        if any(c["is_owner"] for c in comments):
            return True
        if not data.get("has_next") and len(comments) < 100:
            return False
        if not comments:
            break
        offset += len(comments)
    raise HTTPException(502, "Не удалось проверить все комментарии к отзыву.")


def ozon(client, unanswered, catalog_client=None):
    rows = call(client, "Ozon", "/v1/review/list",
                body=dict(status="UNPROCESSED" if unanswered else "ALL",
                          limit=20, last_id="", sort_dir="DESC"))["reviews"]
    products = {}
    if rows and catalog_client:
        try:
            details = call(catalog_client, "Ozon", "/v3/product/info/list",
                           body={"sku": list({str(r["sku"]) for r in rows})})
            for p in details["items"]:
                for s in [p, *(p.get("sources") or [])]:
                    if s.get("sku"):
                        products[str(s["sku"])] = p
        except HTTPException:
            pass  # The review still identifies the product by Ozon SKU.
    result = []
    for row in rows:
        sku = str(row["sku"])
        p = products.get(sku, {})
        answered = int(row.get("comments_amount") or 0) > 0 and owner_comment(client, row["id"])
        result.append(item(row, p.get("offer_id") or sku, p.get("name") or f"Товар Ozon · SKU {sku}",
                           row.get("text") or "", answered))
    return result


def already_answered(client, market, rid):
    if market == "Ozon":
        return owner_comment(client, rid)
    review = call(client, "WB", "/feedback", params={"id": rid})["data"]
    if str(review["id"]) != rid or "answer" not in review:
        raise HTTPException(502, "Не удалось проверить статус ответа WB.")
    return bool(review["answer"])


def publish(client, market, rid, text):
    if market == "WB":
        call(client, market, "/feedbacks/answer", body=dict(id=rid, text=text), writing=True)
    else:
        result = call(client, market, "/v1/review/comment/create", writing=True,
                      body=dict(review_id=rid, text=text, mark_review_as_processed=True))
        if not result.get("comment_id"):
            raise HTTPException(502, "Ozon не подтвердил публикацию.")
