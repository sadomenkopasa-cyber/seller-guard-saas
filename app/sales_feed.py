"""Read marketplace statements. No changes to prices, orders or campaigns."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal as D, InvalidOperation
import time

import httpx
from cryptography.fernet import InvalidToken
from .api import cipher
from .remote import RemoteError, request
from .sales import UNASSIGNED, empty, cents


def money(raw):
    value=D(str(raw))
    if not value.is_finite() or abs(value)>=10**14:
        raise ValueError()
    return cents(value)


def actual():
    return dict(empty(), commission=D(0), logistics=D(0), acquiring=D(0))


def wb(client,start,end):
    facts=defaultdict(actual)
    aliases={}
    notes=["WB · Продажи и возвраты по дате начисления. Комиссия включает эквайринг. Продвижение по статистике товарных кампаний."]
    cursor=start.isoformat()
    seen=set()
    while True:
        rows=request(client,"GET","https://statistics-api.wildberries.ru/api/v1/supplier/orders",
                     params={"dateFrom":cursor,"flag":0},array=True)
        for row in rows:
            if not start.isoformat()<=row["date"][:10]<=end.isoformat():
                continue
            code=row.get("supplierArticle") or str(row["nmId"])
            aliases[str(row["nmId"])]=code
            if row["srid"] not in seen:
                facts[code]["orders_count"]+=1
                seen.add(row["srid"])
        if len(rows)<80000:
            break
        if cursor==rows[-1]["lastChangeDate"]:
            raise RemoteError("WB не продвинул курсор заказов.")
        cursor=rows[-1]["lastChangeDate"]
        time.sleep(61)
    cursor=0
    while True:
        rows=request(client,"POST","https://finance-api.wildberries.ru/api/finance/v1/sales-reports/detailed",
                     json=dict(dateFrom=start.isoformat(),dateTo=end.isoformat(),period="daily",
                               limit=100000,rrdId=cursor),array=True)
        for row in rows:
            if row.get("currency","RUB") not in ("RUB","RUR"):
                raise RemoteError("Найдены начисления не в рублях. Загрузите отчёт в ₽.")
            nm=str(row.get("nmId") or "")
            code=row.get("vendorCode") or aliases.get(nm) or nm or UNASSIGNED
            if nm:
                aliases[nm]=code
            f=facts[code]
            op=row.get("sellerOperName") or row.get("docTypeName")
            if op in ("Продажа","Возврат"):
                qty=int(row["quantity"])
                sign=1 if op=="Продажа" else -1
                f["buyouts_count" if sign==1 else "returns_count"]+=abs(qty)
                value=sign*abs(money(row["retailPriceWithDisc"]))*abs(qty)
                f["revenue"]+=value
                f["commission"]+=value-sign*abs(money(row["forPay"]))
            f["logistics"]+=money(row.get("deliveryService") or 0)
            f["penalties_storage"]+=money(row.get("paidStorage") or 0)+money(row.get("penalty") or 0)
        if len(rows)<100000:
            break
        if rows[-1]["rrdId"]==cursor:
            raise RemoteError("WB не продвинул курсор финансового отчёта.")
        cursor=rows[-1]["rrdId"]
        time.sleep(61)
    if not cursor and not rows and facts:
        raise RemoteError("WB пока не вернул финансовую детализацию. Повторите позже или загрузите файл.")
    host="https://advert-api.wildberries.ru"
    try:
        counts=request(client,"GET",host+"/adv/v1/promotion/count")
        ids=sorted({r["advertId"] for g in counts.get("adverts") or [] if g["status"] in (7,9,11)
                    for r in g["advert_list"]})
        for i in range(0,len(ids),50):
            if i:
                time.sleep(21)
            params=dict(advertIds=",".join(map(str,ids[i:i+50])),beginDate=start.isoformat(),endDate=end.isoformat())
            try:
                stats=request(client,"GET",host+"/api/advert/v4/fullstats",params=params)["rows"]
                for r in stats:
                    if r["conversionType"]=="direct":
                        nm=str(r["nmId"])
                        facts[aliases.get(nm,nm)]["ad_spend"]+=money(r["sum"])
            except RemoteError as exc:
                if "HTTP 404" not in str(exc):
                    raise
                params["ids"]=params.pop("advertIds")
                for campaign in request(client,"GET",host+"/adv/v3/fullstats",params=params,array=True):
                    for day in campaign["days"]:
                        for app in day["apps"]:
                            for r in app["nms"]:
                                nm=str(r["nmId"])
                                facts[aliases.get(nm,nm)]["ad_spend"]+=money(r["sum"])
    except RemoteError as exc:
        notes.append(f"WB · Расходы на продвижение недоступны. {exc} Итоговая прибыль не рассчитана.")
        for f in facts.values():
            f["ad_spend"]=None
    return facts,notes


def rub(value):
    if isinstance(value,dict):
        if value.get("currency","RUB") not in ("RUB","RUR"):
            raise RemoteError("Для отчёта нужны рублёвые начисления.")
        value=value["amount"]
    return money(value or 0)


def ozon_day(post,day):
    cursors=set()
    cursor=""
    while True:
        response=post("/v1/finance/accrual/by-day",{"date":day.isoformat(),"last_id":cursor})
        yield from response["accruals"]
        cursor=response.get("last_id")
        if not cursor or not response["accruals"]:
            return
        if cursor in cursors:
            raise RemoteError("Повторилась страница начислений Ozon.")
        cursors.add(cursor)
        time.sleep(.3)


def ozon(client,start,end):
    def post(path,body):
        return request(client,"POST","https://api-seller.ozon.ru"+path,json=body)
    facts=defaultdict(actual)
    notes=["Ozon · Реклама по списаниям Seller API. Комиссия и прочие услуги площадки взяты из начислений."]
    offset=0
    while True:
        data=post("/v1/analytics/data",dict(date_from=start.isoformat(),date_to=end.isoformat(),
                  metrics=["ordered_units"],dimension=["sku"],limit=1000,offset=offset))["result"]["data"]
        size=len(facts)
        for row in data:
            facts[str(row["dimensions"][0]["id"])]["orders_count"]+=int(row["metrics"][0])
        if len(data)<1000:
            break
        if size==len(facts):
            raise ValueError()
        offset+=len(data)
    types=post("/v1/finance/accrual/types",{})["accrual_types"]
    names={str(t["id"]):(t["name"]+" "+(t.get("description") or "")).casefold() for t in types}
    unknown=set()

    def charge(sku,fee):
        tid=str(fee["type_id"])
        name=names.get(tid,"")
        if tid in ("41","54") or any(k in name for k in (
                "payperclick","payperorder","promotion","реклам","продвижени","трафарет","оплата за клик","оплата за заказ")):
            field="ad_spend"
        elif tid in ("46","78") or any(k in name for k in (
                "storage","penalty","fine","штраф","хранение","размещение товаров")):
            field="penalties_storage"
        elif tid=="1" or "acquiring" in name:
            field="acquiring"
        else:
            field="logistics"
            if not name:
                unknown.add(tid)
        facts[str(sku or UNASSIGNED)][field]-=rub(fee["accrued"])

    for i in range((end-start).days+1):
        if i:
            time.sleep(.3)
        for record in ozon_day(post,start+timedelta(days=i)):
            posting=record.get("posting") or {}
            for item in posting.get("products") or []:
                sku=str(item["sku"])
                f=facts[sku]
                commission=item.get("commission") or {}
                revenue=rub(commission.get("seller_price"))
                if revenue:
                    units=abs(int(item.get("quantity") or commission.get("quantity") or 1))
                    f["buyouts_count" if revenue>0 else "returns_count"]+=units
                    f["revenue"]+=revenue
                    f["commission"]-=rub(commission["sale_commission"])
                for fee in (item.get("delivery") or {}).get("services") or []:
                    charge(sku,fee)
            for group in (record.get("item_fees") or {}).get("fees") or []:
                for fee in group["fees"]:
                    charge(group.get("sku") or fee.get("sku"),fee)
            if fee:=record.get("non_item_fee"):
                charge(None,fee)
            if not any(record.get(k) for k in ("posting","item_fees","non_item_fee")):
                if "total_amount" not in record:
                    raise RemoteError("Неизвестный формат начисления Ozon. Загрузите файл.")
                facts[UNASSIGNED]["logistics"]-=rub(record["total_amount"])
                unknown.add(record.get("accrued_category","прочее"))
    if unknown:
        notes.append("Ozon · Неопознанные начисления включены в прочие услуги площадки.")
    skus=[k for k in facts if k!=UNASSIGNED]
    for i in range(0,len(skus),1000):
        for row in post("/v3/product/info/list",{"sku":skus[i:i+1000]})["items"]:
            codes={str(row.get("sku")),*(str(s.get("sku")) for s in row.get("sources") or [])}
            for sku in codes:
                if sku in facts and row.get("offer_id") and row["offer_id"]!=sku:
                    for k,v in facts.pop(sku).items():
                        facts[row["offer_id"]][k]+=v
    return facts,notes


def fetch(user,market,start,end):
    token=user.wb_key if market=="WB" else user.ozon_key
    if not token or market=="Ozon" and not user.ozon_client:
        raise RemoteError("Сохраните ключ и реквизиты площадки в интеграциях.")
    try:
        key=cipher.decrypt(token.encode()).decode()
        headers={"Authorization":key} if market=="WB" else {"Client-Id":user.ozon_client,"Api-Key":key}
        with httpx.Client(headers=headers,timeout=httpx.Timeout(45,connect=8),follow_redirects=False) as client:
            return (wb if market=="WB" else ozon)(client,start,end)
    except InvalidToken:
        raise RemoteError("Обновите сохранённый ключ.") from None
    except (InvalidOperation,KeyError,ValueError,TypeError,AttributeError,IndexError):
        raise RemoteError("Площадка вернула неполный отчёт или изменила формат данных.") from None
