"""Aggregate seller exports by article. All money fields except unit cost are period totals."""
from decimal import Decimal as D, InvalidOperation
from itertools import islice
from fastapi import HTTPException
from .exports import table, header, plain, normalize_sku, TOTAL, Header
from .sales import COUNTS, COSTS, MONEY, UNASSIGNED, empty

ALIASES = {
    "operation":"обоснование для оплаты|обоснование для оплаты товара|sellerOperName|тип документа",
    "quantity":"кол во|количество|quantity",
    "sale_price":"цена розничная с учетом согласованной скидки|цена розничная с учетом скидки|retailPriceWithDisc",
    "payout":"к перечислению продавцу за реализованный товар|forPay",
    "article":"артикул|артикул поставщика|артикул продавца|offer id|vendor code|supplierarticle|код продавца",
    "external":"артикул wb|номенклатура|код номенклатуры|артикул ozon|sku|ozon sku|nm id|nmid|баркод|id товара",
    "orders_count":"заказы|заказано|количество заказов|заказали товаров|заказали шт|кол во заказов|заказано товаров|заказали|ordered units|orders",
    "buyouts_count":"выкупы|выкуплено|выкупили|количество выкупов|выкупили товаров|выкуплено товаров|продажи|продано|кол во выкупов|количество продаж|выкуп|доставлено|доставлено товаров|delivered units|buyouts",
    "returns_count":"возвраты|возвращено|вернули|кол во возвратов|количество возвратов|возвраты товаров|возвращено товаров|returns",
    "revenue":"выручка|выручка с выкупов|выручка после возвратов|выручка выкупы|выручка от выкупов|сумма выкупов|сумма продаж|продажи руб|выкупили на сумму|реализовано на сумму|выручка от продаж|sales amount",
    "ad_spend":"реклама|расход на рекламу|расходы на рекламу|затраты на рекламу|расходы на продвижение|рекламные расходы|рекламные затраты|фактический расход на рекламу|расходы на рекламу всего|расход рекламы|ad spend|advertising cost",
    "penalties_storage":"штрафы и хранение|штрафы хранение|штрафы и хранение всего|хранение и штрафы|штрафы и платное хранение|paidStorage",
    "penalty":"штрафы|сумма штрафов|общая сумма штрафов|общая сумма штрафов по детализации|penalty|штраф",
    "storage":"хранение|стоимость хранения|платное хранение",
    "commission":"комиссия|комиссия мп|комиссия маркетплейса|комиссия за продажу",
    "logistics":"логистика|логистика с возвратами|услуги по доставке товара покупателю|доставка и возвраты|deliveryService",
    "packaging":"упаковка|фулфилмент","acquiring":"эквайринг|эквайринг комиссия за организацию платежей",
    "tax":"налог|налог усн|налоги","purchase":"себестоимость проданных товаров|себестоимость продаж|себестоимость всего",
    "unit":"закупка|себестоимость|себестоимость единицы|себестоимость за шт"
}
NAMES={header(label):k for k,v in ALIASES.items() for label in [k,*v.split("|")]}


def detect(rows,kind,sheet):
    best=None
    for line,row in enumerate(islice(rows,15),1):
        cols=[plain(v) if v is not None else "" for v in row]
        fields=[]
        for c in cols:
            k=NAMES.get(header(c))
            if "%" in c:
                k=None
            if header(c)=="продажи" and ("₽" in c or "руб" in c.lower()):
                k="revenue"
            fields.append(k)
        if "обоснование для оплаты" in [header(c) for c in cols]:
            fields=[None if k=="operation" and header(c)=="тип документа" else k for k,c in zip(fields,cols)]
        keys=set(fields)-{None}
        if not {"article","external"} & keys or not keys & set((*COUNTS,*MONEY,"sale_price")):
            continue
        if not best or len(keys)>best.score[0]:
            best=Header(line,cols,fields,(len(keys),),False,sheet)
    return best


def value(raw,k):
    if isinstance(raw,bool) or len(str(raw))>80:
        raise ValueError()
    s="".join(plain(raw).lower().split()).replace("₽","").replace("руб.","").replace("руб","").replace("−","-")
    if s in ("","-","—"):
        return 0
    n=D(s.replace(",","."))
    if not n.is_finite() or abs(n)>=10**12:
        raise ValueError()
    if k in COUNTS or k=="quantity":
        if n<0 or int(n)!=n or n>10**8:
            raise ValueError()
        return int(n)
    return n.quantize(D(".01"))


def read_sales(file):
    facts={}
    provided=set()
    with table(file,"single",detect) as (info, rows):
        fields=info.fields
        operations={"operation","quantity","sale_price"}.issubset(fields) and "buyouts_count" not in fields
        for k in (() if operations else ("buyouts_count","revenue")):
            if k not in fields:
                raise HTTPException(422,"В отчёте нужны артикул, выкупы в штуках и выручка после возвратов.")
        if any(fields.count(k)>1 for k in (*COUNTS,*MONEY,*COSTS)):
            raise HTTPException(422,"Есть повторяющиеся показатели. Оставьте одну колонку на каждый показатель.")
        for line,row in rows:
            data={k:v for k,v in zip(fields,row) if k and v is not None and plain(v)}
            code=normalize_sku(data.get("article") or data.get("external") or "")
            if TOTAL.match(str(data.get("article",code)).lower()) or header(code) in (
                    "артикул","артикул продавца","sku","offer id"):
                continue
            if not code:
                if operations and data.get("operation"):
                    code=UNASSIGNED
                elif any(data.get(k) for k in (*COUNTS,*MONEY)):
                    raise HTTPException(422,f"Строка {line} · нет артикула для операции.")
                else:
                    continue
            if len(code)>120:
                raise HTTPException(422,f"Строка {line} · слишком длинный артикул")
            if any(header(v)==header(info.columns[i]) for i,v in enumerate(row[:len(fields)])
                   if fields[i] in ("article","external") and v is not None):
                continue
            if not any(k in data for k in (*COUNTS,*MONEY,*COSTS,"penalty","storage","quantity","sale_price")):
                continue
            try:
                nums={k:value(v,k) for k,v in data.items() if k not in ("article","external","operation")}
            except (InvalidOperation,ValueError,OverflowError):
                raise HTTPException(422,f"Строка {line} · проверьте суммы и целые количества.")
            if operations:
                op=header(data.get("operation",""))
                nums.pop("acquiring",None)
                if op in ("продажа","возврат"):
                    qty=nums.get("quantity")
                    if not qty or "sale_price" not in nums or code==UNASSIGNED:
                        raise HTTPException(422,f"Строка {line} · нужны артикул, количество и цена реализации.")
                    sign=1 if op=="продажа" else -1
                    nums["buyouts_count" if sign==1 else "returns_count"]=qty
                    nums["revenue"]=sign*qty*abs(nums["sale_price"])
                    if "payout" in nums:
                        nums["commission"]=nums["revenue"]-sign*abs(nums["payout"])
                        nums["acquiring"]=0
            if nums.get("buyouts_count") and "revenue" not in nums:
                raise HTTPException(422,f"Строка {line} · заполните выручку.")
            r=facts.setdefault(code,empty())
            if "unit" in nums and "purchase" not in nums:
                nums["purchase"]=nums["unit"]*(nums.get("buyouts_count",0)-nums.get("returns_count",0))
            if "penalties_storage" not in fields and ("storage" in fields or "penalty" in fields):
                nums["penalties_storage"]=nums.get("storage",0)+nums.get("penalty",0)
            provided.update(nums)
            for k in (*COUNTS,*MONEY,*COSTS):
                if k in nums:
                    r[k]=r.get(k,0)+nums[k]
    if not facts:
        raise HTTPException(422,"В файле нет продаж. Проверьте столбцы и артикулы.")
    notes=["Детализация WB · Выручка по цене реализации, из неё вычтены возвраты."] if operations else []
    for k,label in (("orders_count","заказов"),("returns_count","возвратов")):
        if k not in fields and not (operations and k=="returns_count"):
            notes.append(f"Нет столбца {label}. В расчёте принято 0.")
    for k,label in (("ad_spend","рекламы"),("penalties_storage","штрафов и хранения")):
        if k not in provided:
            for f in facts.values():
                f[k]=None
            notes.append(f"Нет данных о расходах на {label} — итоговая прибыль не рассчитана.")
    return facts,notes
