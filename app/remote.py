"""Only fixed catalogue read operations and Telegram sendMessage."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import time

from cryptography.fernet import InvalidToken
import httpx

from .api import cipher
from .db import bot_token


class RemoteError(Exception):
    """Safe for storage and display. Never include request URLs, headers or responses."""


def request(client, method, url, *, telegram=False, allow_empty=False, array=False, **kwargs):
    try:
        r = client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        raise RemoteError("Таймаут соединения. Повторите позже.") from None
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise RemoteError("Ошибка соединения. Проверьте сеть и формат ключа.") from None
    if r.status_code == 429:
        delay = r.headers.get("Retry-After") or r.headers.get("X-Ratelimit-Retry")
        suffix = f" через {int(delay)} с" if delay and delay.isdigit() and len(delay)<8 else " позже"
        raise RemoteError("Лимит запросов. Повторите" + suffix + ".")
    if telegram and r.status_code in (400, 403):
        raise RemoteError("Проверьте Chat ID, запустите бота командой /start и разрешите сообщения.")
    if r.status_code in (401, 403) or (telegram and r.status_code == 404):
        raise RemoteError("Неверный ключ или недостаточно прав доступа.")
    if r.status_code == 402:
        raise RemoteError("Площадка требует платный доступ к методу.")
    if array and r.status_code==204:
        return []
    if allow_empty and r.status_code == 204:
        return {"data": {"items": []}}
    if not r.is_success:
        raise RemoteError(f"Ошибка API (HTTP {r.status_code}). Проверьте настройки и повторите позже.")
    try:
        payload = r.json()
        if array and isinstance(payload,list):
            return payload
        if array or not isinstance(payload, dict) or payload.get("error"):
            raise ValueError()
        return payload
    except ValueError:
        raise RemoteError("Неожиданный ответ API.") from None


def number(value, limit=Decimal("9999999999.99")):
    n = Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    if not n.is_finite() or not 0 <= n <= limit:
        raise ValueError()
    return n


@dataclass
class Row:
    external: str
    sku: str
    name: str
    base: Decimal | None
    current: Decimal | None
    discount: Decimal | None
    stock: int
    tariff: Decimal | None


def wb(client):
    cursor = {"limit": 100}
    cards = {}
    while True:
        response = request(client, "POST", "https://content-api.wildberries.ru/content/v2/get/cards/list",
                           json={"settings": {"cursor": cursor, "filter": {"withPhoto": -1},
                                              "sort": {"ascending": True}}})
        before = len(cards)
        for card in response["cards"]:
            cards[int(card["nmID"])] = card
        c = response["cursor"]
        if int(c["total"]) < 100:
            break
        if before == len(cards):
            raise ValueError()
        cursor = {"limit": 100, "updatedAt": c["updatedAt"], "nmID": c["nmID"]}
        time.sleep(.65)

    prices = {}
    offset = 0
    while True:
        data = request(client, "GET", "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter",
                       params={"limit": 1000, "offset": offset})["data"]["listGoods"]
        count = len(prices)
        for item in data:
            prices[int(item["nmID"])] = item
        if len(data) < 1000:
            break
        if count == len(prices):
            raise ValueError()
        offset += 1000
        time.sleep(.65)

    tariffs = request(client, "GET", "https://common-api.wildberries.ru/api/v1/tariffs/commission")
    commissions = {int(t["subjectID"]): t.get("paidStorageKgvp") for t in tariffs["report"]}
    stock = defaultdict(int)
    for endpoint in ("wb-warehouses", "seller-warehouses"):
        offset = 0
        while True:
            result = request(client, "POST", "https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/" + endpoint,
                             json={"limit": 250000, "offset": offset}, allow_empty=True)
            rows = result["data"]["items"]
            for row in rows:
                stock[int(row["nmId"])] += int(row["quantity"])
            if len(rows) < 250000:
                break
            offset += 250000
            time.sleep(20.1)
    for nm, card in cards.items():
        p = prices.get(nm, {})
        if p.get("currencyIsoCode4217", "RUB") != "RUB":
            raise RemoteError("Поддерживаются только цены в рублях.")
        size = min(p.get("sizes", []), key=lambda s: number(s["discountedPrice"]), default=None)
        fee = commissions.get(int(card["subjectID"]))
        yield Row(str(nm), str(card["vendorCode"]).strip(), card.get("title") or card["vendorCode"],
                  number(size["price"]) if size else None,
                  number(size["discountedPrice"]) if size else None,
                  number(p["discount"], 100) if size else None, stock[nm],
                  number(fee, 100) if fee is not None else None)


def ozon(client):
    def post(path, body):
        return request(client, "POST", "https://api-seller.ozon.ru" + path, json=body)

    def pages(path, key="cursor"):
        token = ""
        seen = set()
        while True:
            data = post(path, {"filter": {"visibility": "ALL"}, key: token, "limit": 1000})
            page = data["result"] if key == "last_id" else data
            if not page["items"]:
                return
            yield from page["items"]
            token = page.get(key)
            if not token:
                return
            if token in seen:
                raise ValueError()
            seen.add(token)
            time.sleep(.25)

    ids = [row["product_id"] for row in pages("/v3/product/list", "last_id") if not row.get("archived")]
    prices = {str(r["product_id"]): r for r in pages("/v5/product/info/prices")}
    stocks = {str(r["product_id"]): sum(max(0, int(s["present"]) - int(s.get("reserved", 0)))
                                      for s in r["stocks"]) for r in pages("/v4/product/info/stocks")}
    for start in range(0, len(ids), 1000):
        batch = ids[start:start + 1000]
        details = post("/v3/product/info/list", {"product_id": [str(i) for i in batch]})["items"]
        if len(details) != len(batch):
            raise RemoteError("Ozon вернул неполные данные о товарах. Повторите позже.")
        for item in details:
            pid = str(item["id"])
            if item.get("is_archived"):
                continue
            row = prices.get(pid, {})
            p = row.get("price", {})
            if p.get("currency_code", item.get("currency_code", "RUB")) != "RUB":
                raise RemoteError("Поддерживаются только цены в рублях.")
            base = number(p["price"]) if p.get("price") else None
            current = number(p.get("marketing_seller_price") or 0) or base
            discount = number(max(0, 100 * (base - current) / base), 100) if base else None
            fee = row.get("commissions", {}).get("sales_percent_fbo")
            yield Row(pid, item["offer_id"].strip(), item["name"], base, current,
                      discount, stocks.get(pid, 0), number(fee, 100) if fee is not None else None)
        if start + 1000 < len(ids):
            time.sleep(.25)


def download(user, market):
    encrypted = user.wb_key if market == "WB" else user.ozon_key
    if not encrypted or (market == "Ozon" and not user.ozon_client):
        raise RemoteError("Сохраните API-ключ" + (" и Client ID" if market == "Ozon" else "") + " в настройках.")
    try:
        key = cipher.decrypt(encrypted.encode()).decode()
        headers = {"Authorization": key} if market == "WB" else {"Client-Id": user.ozon_client, "Api-Key": key}
        with httpx.Client(headers=headers, timeout=httpx.Timeout(30, connect=8), follow_redirects=False) as client:
            rows = list(wb(client) if market == "WB" else ozon(client))
        if len({r.sku for r in rows}) != len(rows):
            raise RemoteError("Повторяющийся артикул на площадке. Проверьте карточки.")
        if any(not r.sku or len(r.sku)>80 or len(r.name)>200 or r.stock<0 for r in rows):
            raise RemoteError("Проверьте длину артикулов, названий и значения остатков.")
        return rows
    except InvalidToken:
        raise RemoteError("Не удалось расшифровать ключ. Введите его заново.") from None
    except (InvalidOperation, ValueError, TypeError, KeyError, AttributeError):
        raise RemoteError("Формат данных площадки изменился или данные неполные.") from None


def send(chat, text):
    token = bot_token()
    if not token or not chat:
        raise RemoteError("Укажите TELEGRAM_BOT_TOKEN в .env и сохраните Chat ID.")
    if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_:"
           for c in token) or ":" not in token:
        raise RemoteError("Проверьте формат TELEGRAM_BOT_TOKEN.")
    with httpx.Client(timeout=12) as client:
        data = request(client, "POST", f"https://api.telegram.org/bot{token}/sendMessage",
                       telegram=True, json={"chat_id": chat, "text": text,
                                            "link_preview_options": {"is_disabled": True}})
    if not data.get("ok"):
        raise RemoteError("Telegram не подтвердил отправку.")
