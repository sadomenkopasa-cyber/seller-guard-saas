"""Join on seller codes first, then secondary IDs. Apply one transaction per upload."""
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException
from types import SimpleNamespace
from sqlalchemy import delete, select, insert, update
from . import stock
from .desk_index import chunks, AuditRow, project, products
from .db import AutoPrice, Terms, Watch, Listing

from .db import Product, ImportDetails, CampaignLine, TemplateData
from .campaign import make_offer, reconcile_wb
from .exports import CAT, EXTRA, LABELS, TARIFFS, amount, canonical, normalize_sku

BASIC = ("name", "cost", "tax", "buyout", "logistics", "price", "commission")
BATCH = ("discount", "promo", "returns")


def index_alias(index, alias, key):
    if alias not in index:
        index[alias] = key
    elif index[alias] != key:
        index[alias] = None  # An ambiguous secondary ID must not select a random product.


def find_key(ids, direct, aliases):
    if ids[0] in direct:
        return ids[0]
    matches = {aliases[i] for i in ids if i in aliases}
    if None in matches or len(matches) > 1:
        raise HTTPException(422, f"Артикул {ids[0]} совпадает с несколькими товарами. Проверьте идентификаторы.")
    return next(iter(matches), None)


def join(goods, prices, fees):
    products, aliases = {}, {}
    duplicates = 0
    unmatched = []
    for _, ids, values in goods:
        key = ids[0]
        if key in products:
            duplicates += 1
        data = products.setdefault(key, {"aliases": []})
        data.update(values)
        data["aliases"] = list(dict.fromkeys(data["aliases"] + ids))
        for alias in ids:
            index_alias(aliases, alias, key)

    categories, overrides = {}, {}
    seen = set()
    for position, (_, ids, values) in enumerate(prices):
        key = find_key(ids, products, aliases)
        if not key:
            unmatched.append(ids[0])
            continue
        duplicates += int(key in seen)
        seen.add(key)
        products[key]["_position"] = position
        for k, v in values.items():
            if k not in (*CAT, "name") or k not in products[key] or (k in CAT and "_source" in values):
                products[key][k] = v
        for alias in ids:
            index_alias(aliases, alias, key)
            if alias not in products[key]["aliases"]:
                products[key]["aliases"].append(alias)
    for _, ids, values in fees:
        rates = {k: values[k] for k in TARIFFS if k in values}
        if ids:
            key = find_key(ids, products, aliases)
            if not key:
                unmatched.append(ids[0])
                continue
            duplicates += int(key in overrides)
            overrides.setdefault(key, {}).update(rates)
        else:
            group = canonical(values.get("subject") or values["category"])
            duplicates += int(group in categories)
            categories.setdefault(group, {}).update(rates)
    matched = 0
    for key, values in products.items():
        defaults = {}
        for field in CAT:
            defaults.update(categories.get(canonical(values.get(field, "")), {}))
        direct = overrides.get(key, {})
        if defaults.keys() - direct.keys():
            matched += 1
            values["_category_match"] = True
        values.update(defaults)
        values.update(direct)
    return products, duplicates, matched, list(dict.fromkeys(unmatched))


def fill(product, data, missing, batch):
    d = product.details
    for field, value in data.items():
        if field in BASIC:
            setattr(product, field, value)
        if field in EXTRA:
            setattr(d, field, value)
    if "cost" in data and product.live:
        product.live.needs_cost = False
    if "discount" in data and "price" not in data and "current" not in data and d.current is not None:
        data["current"] = d.current
    if "current" in data and data["current"] is not None and "price" not in data:
        factor = 100 - (d.discount or 0)
        if factor <= 0:
            raise HTTPException(422, f"{product.sku} · положительная цена несовместима со скидкой 100%")
        product.price = amount_checked(product.sku, data["current"] * 100 / factor)
    elif "price" in data or "discount" in data:
        if "current" not in data:
            d.current = None
    missing = set(missing) - {k for k, v in data.items() if v is not None}
    for field in ("price", "commission"):
        if getattr(product, field) is None:
            missing.add(field)
        else:
            missing.discard(field)
    if batch:
        missing.update(k for k in BATCH if getattr(d, k) is None)
    if product.live and product.live.needs_cost:
        missing.add("cost")
    d.missing = [k for k in (*BASIC, *BATCH) if k in missing]


def amount_checked(sku, price):
    value = price.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    if value >= 10**10:
        raise HTTPException(422, f"{sku} · проверьте цену и скидку")
    return value


def save_import(db, user, goods, prices=None, fees=None):
    batch = prices is not None
    wb_report = batch and any(m == "WB" and ("plan_price" in data or "offer_base" in data)
                              for m, _, data in prices)
    if wb_report:
        prices = reconcile_wb(goods, prices)
    for market, _, row in goods:
        user.require_market(market)
        row.pop("_codes",None)
    if not wb_report:
        for _, _, row in prices or ():
            row.pop("_codes",None)
    existing = {}
    markets = {r[0] for r in goods}
    indices = {}
    query = (select(Product.id, Product.sku, Product.market, ImportDetails.aliases, ImportDetails.subject,
                    ImportDetails.category, Listing.external_id)
             .outerjoin(ImportDetails).outerjoin(Listing)
             .where(Product.store_id == user.id, Product.market.in_(markets)))
    for p in db.execute(query):
        key = normalize_sku(p.sku)
        direct = existing.setdefault(p.market, {})
        if key in direct:
            raise HTTPException(422, f"В каталоге совпали артикулы {p.sku} и {direct[key].sku}. Уточните их.")
        direct[key] = p
        lookup = indices.setdefault(p.market, {})
        for alias in [key, *(p.aliases or []), p.external_id]:
            if alias:
                index_alias(lookup, alias, key)

    threshold = db.get(Watch, user.id).threshold
    if batch:
        db.execute(delete(AutoPrice).where(AutoPrice.store_id==user.id, AutoPrice.product_id.in_(
            select(CampaignLine.product_id).where(CampaignLine.store_id==user.id))))
        db.execute(delete(AuditRow).where(AuditRow.store_id == user.id, AuditRow.position.is_not(None)))
        db.execute(delete(CampaignLine).where(CampaignLine.store_id == user.id))
    incomplete, unmatched = [], []
    added = updated = duplicates = matched = campaign_size = 0
    for market in dict.fromkeys(r[0] for r in goods):
        direct = existing.get(market, {})
        lookup = indices.get(market, {})
        resolved = []
        for m, ids, values in goods:
            if m != market:
                continue
            key = find_key(ids, direct, lookup)
            if key:
                ids = [key] + ids
                p = direct[key]
                ids += p.aliases or []
                for field in CAT:
                    if getattr(p, field):
                        values.setdefault(field, getattr(p, field))
                if p.external_id:
                    ids.append(p.external_id)
            resolved.append((m, ids, values))
        rows, count, by_category, unused = join(resolved, prices or [], fees or [])
        duplicates += count
        matched += by_category
        unmatched.extend(unused)
        if batch:
            goods.clear()
            prices.clear()

        resolved.clear()
        for part in chunks(rows.items()):
            keys = [direct[sku].id for sku, _ in part if sku in direct]
            if keys:
                db.execute(delete(AutoPrice).where(AutoPrice.store_id==user.id, AutoPrice.product_id.in_(keys)))
            current = {p.id:p for p, _ in db.execute(products(user.id).where(Product.id.in_(keys)))} if keys else {}
            # Detach existing rows: all writes below use Core executemany, never per-object flushes.
            for p in current.values():
                for obj in (p.details, p.terms, p.live, p):
                    if obj is not None:
                        db.expunge(obj)
            pending, new, changed, supplied = [], [], [], []
            for sku, data in part:
                p = current[direct[sku].id] if sku in direct else None
                if p is None:
                    p = SimpleNamespace(id=None, store_id=user.id, market=market, sku=sku, name=sku,
                                        cost=0, tax=0, logistics=0, buyout=100, price=None, commission=None,
                                        live=None, details=None, terms=None)
                    missing = BASIC
                else:
                    missing = p.details.missing if p.details else ()
                if wb_report:
                    if "name" in missing and not data.get("name"):
                        data["name"] = " · ".join(v for v in (data.get("brand"), data.get("subject")) if v) or sku
                    for field, default in (("buyout",100), ("tax",0), ("returns",0)):
                        if field in missing or (field=="returns" and not (p.details and p.details.returns is not None)):
                            data.setdefault(field, default)
                    if data.get("cost") == 0:
                        data.pop("cost")
                    if not data.get("price") and data.get("offer_base"):
                        data["price"] = data["offer_base"]
                had_details = p.details is not None
                if not had_details:
                    p.details = ImportDetails() if p.id else SimpleNamespace(**dict.fromkeys(EXTRA))
                p.details.aliases = data.pop("aliases")
                fill(p, data, missing, batch)
                if p.live and "cost" in data:
                    supplied.append(p.id)
                basic = {k:getattr(p,k) for k in BASIC}
                if p.id:
                    changed.append(dict(id=p.id, **basic))
                else:
                    new.append(dict(store_id=user.id, market=market, sku=sku, **basic))
                pending.append((p,data,had_details))
            ids = {}
            if new:
                ids = {sku:pid for sku,pid in db.execute(insert(Product.__table__).returning(
                    Product.sku, Product.id), new)}
            if changed:
                db.execute(update(Product), changed)
                db.execute(delete(AuditRow).where(AuditRow.product_id.in_(keys)))
            if supplied:
                db.execute(update(Listing).where(Listing.product_id.in_(supplied)).values(needs_cost=False))
            added += len(new)
            updated += len(changed)
            details, edits, offers, metadata, projections = [], [], [], [], []
            for p, data, had_details in pending:
                if p.id is None:
                    p.id = ids[p.sku]
                detail = {k:getattr(p.details,k,None) for k in (*EXTRA, "missing","aliases")}
                (edits if had_details else details).append(dict(product_id=p.id, **detail))
                offer = None
                if "_position" in data:
                    offer = make_offer(p, data)
                    offers.append({c.name:getattr(offer,c.name) for c in CampaignLine.__table__.columns})
                    if p.terms:
                        p.terms.scenario_base = p.terms.scenario_discount = None
                    if wb_report:
                        codes = data.get("_codes", {})
                        metadata.append(dict(product_id=p.id, brand=data.get("brand"), supplier=data.get("_supplier"),
                                             barcode=next(iter(codes.get("barcode", [])), None)))
                if p.details.missing and (not wb_report or offer):
                    incomplete.append(dict(id=p.id, market=p.market, sku=p.sku, missing=p.details.missing))
                if batch:
                    projections.append(project(p, offer, threshold))
            stock.write(db, ({"product_id": p.id, **{k: row[k] for k in ("quantity", "daily") if k in row}}
                             for p, row, _ in pending))
            if edits:
                db.execute(update(ImportDetails), edits)
            if offers:
                campaign_size += len(offers)
                db.execute(update(Terms).where(Terms.product_id.in_([r["product_id"] for r in offers]))
                           .values(scenario_base=None, scenario_discount=None))
            for model, records in ((ImportDetails,details), (CampaignLine,offers),
                                   (TemplateData,metadata), (AuditRow,projections)):
                if records:
                    db.execute(insert(model.__table__), records)
    result = dict(added=added, updated=updated, duplicates=duplicates, category_matches=matched,
                  unmatched=unmatched, incomplete=incomplete)
    if wb_report:
        result.update(campaign_size=campaign_size, category_matches=sum(
            bool(r.get("_category_match")) for r in rows.values() if "_position" in r))
    return result


def complete(db, user, changes):
    for batch in chunks(changes):
        complete_part(db, user, {i:changes[i] for i in batch})
        db.flush()
    return {"updated":len(changes)}


def complete_part(db, user, changes):
    ids = list(changes)
    owned = {p.id:p for p in db.scalars(select(Product).where(
        Product.store_id == user.id, Product.id.in_(ids)))}
    for pid, row in changes.items():
        p = owned.get(pid)
        if not p or not p.details:
            raise HTTPException(404, "Товар не найден")
        values = {}
        for k, raw in row.items():
            if k not in p.details.missing:
                raise HTTPException(409, f"{p.sku} · данные уже изменились. Обновите каталог.")
            try:
                if k == "name":
                    if not raw.strip() or len(raw)>200 or "\x00" in raw:
                        raise ValueError()
                    values[k] = raw.strip()
                else:
                    values[k] = amount(k, raw)
            except (ArithmeticError, ValueError):
                raise HTTPException(422, f"{p.sku} · проверьте поле «{LABELS[k]}»")
        fill(p, values, p.details.missing, False)
