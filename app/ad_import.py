"""Shared validation and aggregation of ad reports from files and marketplace APIs."""
from decimal import Decimal as D
from itertools import islice
from fastapi import HTTPException
from .ads import NUMBERS
from .exports import table, Header, header, plain, normalize_sku, TOTAL

LABELS = {
    "campaign_id":"ID кампании|ID|ид кампании|номер кампании|id рк|id рекламной кампании|campaign id|campaignId|advertId",
    "name":"Название кампании|название рк|название id кампании|кампания|название рекламной кампании|название|campaign|campaign name",
    "article":"Артикул|артикул продавца|артикул поставщика|offer id|offerId|vendorCode",
    "external":"SKU|артикул wb|артикул ozon|код номенклатуры|номенклатура|nm id|nmId|ozon id|ozon sku",
    "kind":"Тип рекламы|тип рекламной кампании|тип кампании|тип продвижения|размещение|формат|тип|type",
    "spend":"Расход|расходы всего|расходы|затраты|расход на рекламу|расходы на рекламу|расход всего|сумма затрат|затрачено|потрачено|moneySpent|sum",
    "views":"Показы|просмотры|количество показов|число показов|impressions",
    "clicks":"Клики|количество кликов|переходы",
    "carts":"Добавления в корзину|добавили в корзину|добавление в корзину|добавлено в корзину|корзины|в корзину|количество добавлений в корзину|atbs|toCart",
    "orders":"Заказы|заказано|количество заказов|заказано товаров|заказы в штуках|заказов",
    "revenue":"Выручка с рекламы|выручка|продажи|сумма заказов|заказы на сумму|заказы в рублях|заказано на сумму|продажи с рекламы|ordersMoney|sumPrice|sum_price",
}
NAMES = {header(label):k for k, labels in LABELS.items() for label in [k,*labels.split("|")]}


def detect(rows, kind, sheet):
    best = None
    for line, row in enumerate(islice(rows,15),1):
        cols = [plain(v) if v is not None else "" for v in row]
        fields = []
        for c in cols:
            k = NAMES.get(header(c)) if "%" not in c else None
            if k == "orders" and ("₽" in c or "руб" in c.lower()):
                k = "revenue"
            fields.append(k)
        keys = set(fields)-{None}
        if not ({"article","external"} & keys and {"campaign_id","name"} & keys):
            continue
        if not best or len(keys)>best.score[0]:
            best = Header(line,cols,fields,(len(keys),),False,sheet)
    return best


def numeric(raw, field):
    if isinstance(raw,bool) or len(str(raw))>48:
        raise ValueError()
    v = "".join(str(raw).lower().split()).replace("руб.","").replace("руб","").replace("₽","")
    if v in ("—","-"):
        return 0
    n = D(v.replace(",","."))
    if not n.is_finite() or not 0<=n<10**13:
        raise ValueError()
    if field in ("revenue","spend"):
        return n.quantize(D("0.01"))
    if n!=int(n):
        raise ValueError()
    return int(n)


def add(rows, data):
    sku = normalize_sku(data.get("article") or data.get("external") or "")
    code = plain(data.get("campaign_id") or data.get("name") or "")
    name = plain(data.get("name") or code)
    kind = plain(data.get("kind") or "Не указан")
    if not sku or not code or len(code)>200 or len(sku)>80 or len(name)>240 or len(kind)>80 or "\x00" in sku+code+name+kind:
        raise ValueError()
    row = rows.setdefault((code,sku),dict(campaign_id=code,article=sku,name=name,kind=kind,
                                         **dict.fromkeys(NUMBERS,0)))
    for k in NUMBERS:
        row[k] += numeric(data[k],k)
        if row[k]>=10**15:
            raise ValueError()


def read(file):
    rows = {}
    with table(file,"single",detect) as (info, iterator):
        missing = [LABELS[k].split("|")[0] for k in NUMBERS if k not in info.fields]
        if missing:
            raise HTTPException(422,"Не хватает колонок — "+", ".join(missing))
        if any(info.fields.count(k)>1 for k in NUMBERS):
            raise HTTPException(422,"Оставьте по одной колонке на показатель.")
        for line, cells in iterator:
            data = {k:v for k,v in zip(info.fields,cells) if k and v is not None and plain(v)}
            if not data or any(TOTAL.match(plain(data.get(k,"")).lower()) for k in ("campaign_id","name","article","external")):
                continue
            if not data.keys() & set(NUMBERS) or all(header(v)==header(c) for c,v in zip(info.columns,cells) if v):
                continue
            try:
                add(rows,data)
            except (ArithmeticError, KeyError, ValueError):
                raise HTTPException(422,f"Строка {line} · проверьте кампанию, артикул и показатели. Для отсутствующих продаж укажите 0.") from None
    if not rows:
        raise HTTPException(422,"Нет строк рекламных кампаний.")
    return rows.values()
