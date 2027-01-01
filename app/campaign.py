"""Join the WB promotion template to cost and tariff records and price the last batch."""
from collections import defaultdict
from decimal import Decimal
from sqlalchemy import select

from .db import CampaignLine, Product, Watch, Policy
from .economics import inputs, evaluate, adjusted


def identifiers(values):
    codes = values.get("_codes", {})
    for kind in ("external", "seller", "sku", "barcode"):
        for code in codes.get(kind, []):
            yield ("seller" if kind == "sku" else kind), code.casefold()


def reconcile_wb(goods, prices):
    """Prefer WB nomenclature, then seller code, then a unique barcode."""
    lookup = defaultdict(set)
    for _, ids, row in goods:
        for ident in identifiers(row):
            lookup[ident].add(ids[0])
    aligned = []
    for market, ids, row in prices:
        match, source = None, "missing"
        for ident in identifiers(row):
            hits = lookup.get(ident, ())
            if len(hits) == 1:
                match, source = next(iter(hits)), ident[0]
                break
        if not match:
            # Missing procurement must remain visible in the promotion.
            match = ids[0]
            goods.append((market, [match], {}))
        row["_source"] = source
        row["_promo_sku"] = ids[0]
        aligned.append((market, [match, *ids], row))
    return aligned


def make_offer(p, values):
    return CampaignLine(store_id=p.store_id, product_id=p.id, position=values["_position"],
                        sku=values.get("_promo_sku", p.sku),
                        nm_id=next(iter(values.get("_codes", {}).get("external", [])), None),
                        plan_price=values.get("plan_price"), offer_base=values.get("offer_base"),
                        promo=values.get("promo"), coupon=values.get("coupon"),
                        source=values.get("_source", "catalog"))


def policy(db, uid):
    row = db.get(Policy, uid)
    return dict(strict=row.strict, limit=row.limit) if row else dict(strict=False, limit=Decimal(15))


def inventory(db, uid, campaign_only=False):
    query = (select(Product, CampaignLine)
             .join(CampaignLine, (Product.id == CampaignLine.product_id) & (CampaignLine.store_id == uid),
                   isouter=not campaign_only)
             .where(Product.store_id == uid)
             .order_by(CampaignLine.position.asc().nulls_last(), Product.id.desc()))
    return db.execute(query)


def line(p, offer, x, mode, detail=False):
    auto = adjusted(p,x)
    return dict(adjusted=bool(auto), outside=bool(auto and offer and offer.plan_price and auto.price>offer.plan_price),
                id=p.id, sku=offer.sku if offer else p.sku, nm_id=offer and offer.nm_id,
                base=(offer and offer.offer_base) or p.price, discount=x["promo"],
                source=offer and offer.source, campaign=bool(offer),
                exact_price=bool(offer and offer.plan_price is not None),
                **evaluate(p, offer, x, **mode, detail=detail))


def audit_campaign(db, user):
    threshold = db.get(Watch, user.id).threshold
    mode = policy(db, user.id)
    counts = dict(total=0, good=0, bad=0, missing=0, incomplete=0)
    lines = []
    for p, offer in inventory(db, user.id, True):
        row = line(p, offer, inputs(p, threshold, offer), mode, True)
        counts["total"] += 1
        counts[row["status"]] += 1
        lines.append(row)
    return {"counts": counts, "threshold": threshold, "lines": lines, **mode}
