"""Read-only WB promotion and Ozon Performance statistics. Only fixed hosts."""
import re
import time
import httpx
from cryptography.fernet import InvalidToken
from .api import cipher
from .remote import RemoteError, request
from .ad_import import add
from .desk_index import chunks

WB = "https://advert-api.wildberries.ru/api/advert"
OZ = "https://api-performance.ozon.ru/api/client"


def wb(client, start, end):
    cursor, seen, campaigns, rows = "", set(), {}, {}
    while True:
        params = dict(statuses="7,9,11",limit=50)
        if cursor:
            params["next"] = cursor
        page = request(client,"GET",WB+"/v3/adverts",params=params)
        for ad in page["adverts"] or []:
            if ad.get("currency","RUB")!="RUB":
                raise RemoteError("Для статистики нужны кампании в рублях.")
            settings = ad["settings"]
            kind = "Поиск" if "search" in settings.get("placements",[]) else "Автореклама"
            campaigns[str(ad["advertId"])] = (settings["name"],kind)
        cursor = page.get("next")
        if not cursor:
            break
        if cursor in seen:
            raise ValueError()
        seen.add(cursor)
        time.sleep(.25)
    ids = list(campaigns)
    for i in range(0,len(ids),50):
        if i:
            time.sleep(21)
        params = dict(advertIds=",".join(ids[i:i+50]),beginDate=start.isoformat(),endDate=end.isoformat())
        stats = request(client,"GET",WB+"/v4/fullstats",params=params)
        for r in stats["rows"] or []:
            if r["conversionType"]!="direct":
                continue
            if r.get("currency","RUB")!="RUB":
                raise RemoteError("Статистика доступна только в рублях.")
            cid = str(r["advertId"])
            name, kind = campaigns[cid]
            add(rows,dict(campaign_id=cid,name=name,kind=kind,article=r["nmId"],views=r["views"],
                          clicks=r["clicks"],carts=r["atbs"],orders=r["orders"],
                          spend=r["sum"],revenue=r["sumPrice"]))
    return rows.values()


def oz_report(client, ids, start, end):
    task = request(client,"POST",OZ+"/statistics/json",json=dict(campaigns=ids,
                   dateFrom=start.isoformat(),dateTo=end.isoformat(),groupBy="NO_GROUP_BY"))
    uid = task["UUID"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",uid):
        raise ValueError()
    for _ in range(30):
        state = request(client,"GET",OZ+"/statistics/"+uid)["state"]
        if state=="OK":
            return request(client,"GET",OZ+"/statistics/report",params={"UUID":uid})
        if state=="ERROR":
            raise RemoteError("Ozon не смог подготовить отчёт. Повторите позже.")
        time.sleep(2)
    raise RemoteError("Ozon формирует отчёт больше минуты. Повторите синхронизацию позже.")


def ozon(client, client_id, secret, start, end):
    token = request(client,"POST",OZ+"/token",json=dict(client_id=client_id,client_secret=secret,
                                                       grant_type="client_credentials"))
    client.headers["Authorization"]="Bearer "+token["access_token"]
    page, campaigns, rows, seen = 1, {}, {}, set()
    while True:
        data = request(client,"GET",OZ+"/campaign",params=dict(advObjectType="SKU",page=page,pageSize=100))
        ads = data["list"] or []
        keys = {str(r['id']) for r in ads}
        if keys and keys <= seen:
            raise ValueError()
        seen.update(keys)
        for ad in ads:
            if ad.get("fromDate") and ad["fromDate"][:10]>end.isoformat():
                continue
            if ad.get("toDate") and ad["toDate"][:10]<start.isoformat():
                continue
            placement = str(ad.get("placement","")).upper()
            kind = "Поиск" if "SEARCH" in placement else "Трафареты"
            campaigns[str(ad["id"])] = (ad["title"],kind)
        if not ads or (len(ads)<100 and not data.get("total")) or page*100>=int(data.get("total") or 10**12):
            break
        page += 1
    ids = list(campaigns)
    for i in range(0,len(ids),10):
        group = ids[i:i+10]
        result = oz_report(client,group,start,end)
        for cid, report in result.items():
            if cid not in group:
                raise ValueError()
            name, kind = campaigns[cid]
            for r in report["report"]["rows"] or []:
                add(rows,dict(campaign_id=cid,name=name,kind=kind,article=r.get("offerId") or r["sku"],
                              views=r["views"],clicks=r["clicks"],carts=r["toCart"],orders=r["orders"],
                              spend=r["moneySpent"],revenue=r["ordersMoney"]))
    return rows.values()


def decrypt(value):
    return cipher.decrypt(value.encode()).decode()


def seller_codes(store, rows):
    # Performance SKU and Seller product_id are different identifiers.
    ids = {r["article"] for r in rows if r["article"].isdigit()}
    if not ids or not store.ozon_key or not store.ozon_client:
        return rows
    aliases = {}
    headers = {"Client-Id":store.ozon_client,"Api-Key":decrypt(store.ozon_key)}
    with httpx.Client(headers=headers,timeout=20,follow_redirects=False) as client:
        for part in chunks(ids):
            for i in range(0,len(part),1000):
                result = request(client,"POST","https://api-seller.ozon.ru/v3/product/info/list",
                                 json={"sku":part[i:i+1000]})
                for item in result["items"]:
                    for sku in [item.get("sku"),*(s.get("sku") for s in item.get("sources") or [])]:
                        if sku:
                            aliases[str(sku)] = item["offer_id"]
    merged = {}
    for r in rows:
        add(merged,dict(r,article=aliases.get(r["article"],r["article"])))
    return merged.values()


def fetch(store, market, conn, start, end):
    try:
        with httpx.Client(timeout=httpx.Timeout(30,connect=8),follow_redirects=False) as client:
            if market=="WB":
                encrypted = conn.token if conn and conn.token else store.wb_key
                if not encrypted:
                    raise RemoteError("Укажите токен WB с правом «Продвижение» на чтение.")
                client.headers["Authorization"]=decrypt(encrypted)
                return wb(client,start,end)
            if not conn or not conn.token or not conn.client:
                raise RemoteError("Укажите Client ID и Client Secret из Ozon Performance.")
            rows = ozon(client,decrypt(conn.client),decrypt(conn.token),start,end)
        return seller_codes(store,rows)
    except InvalidToken:
        raise RemoteError("Не удалось расшифровать ключ. Сохраните его заново.") from None
    except (ValueError,TypeError,AttributeError,KeyError,ArithmeticError):
        raise RemoteError("Неожиданный формат данных рекламной площадки. Предыдущий отчёт сохранён.") from None
