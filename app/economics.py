"""Shared Decimal model. Round each charge once at the unit level."""
from decimal import Decimal as D, ROUND_CEILING, ROUND_HALF_UP, ROUND_FLOOR

CENT = D(".01")


def cents(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def target_for(p, default):
    return p.terms.target if p.terms and p.terms.target is not None else default


def adjusted(p, x):
    adj = getattr(p, "auto_price", None)
    if adj and adj.base == x["price"] and adj.promo == x["promo"]:
        return adj


def inputs(p, default, offer=None):
    t, d, live = p.terms, p.details, p.live
    missing = set(d.missing if d else ())
    if live and live.needs_cost:
        missing.add("cost")
    discount = live.discount if live and live.external_id else d.discount if d else None
    if t and t.scenario_discount is not None:
        discount = t.scenario_discount
    price = (t and t.scenario_base) or p.price or (offer and offer.offer_base)
    promo = d.promo if d and d.promo is not None else offer.promo if offer else None
    values = {k: getattr(p, k) if k not in missing else None
              for k in ("cost", "logistics", "buyout", "tax", "commission")}
    values.update(price=price, discount=discount or D(0),
                  promo=promo if promo is not None else discount or D(0),
                  returns=(d and d.returns) or D(0), target=target_for(p, default),
                  spp=t.spp if t else D(0), ads=t.ads if t else D(0),
                  acquiring=t.acquiring if t else D("1.5"), packaging=t.packaging if t else D(0),
                  storage=t.storage if t else D(0), basis=t.basis if t else "seller")
    adj = getattr(p, "auto_price", None)
    if adj and adj.base == price:
        values["promo"] = adj.promo
    return values


def reduced(base, discount, whole=False):
    return (base * (100 - discount) / 100).quantize(D(1) if whole else CENT,
                                                    rounding=ROUND_FLOOR if whole else ROUND_HALF_UP)


def charges(x, price):
    buyer = cents(price * (100 - x["spp"]) / 100)
    tax_base = buyer if x["basis"] == "buyer" else price
    buyout = x["buyout"]
    parts = dict(purchase=x["cost"] + x["packaging"],
                 commission=cents(price * x["commission"] / 100),
                 logistics=cents(x["logistics"] + (100 - buyout) * x["returns"] / buyout),
                 storage=x["storage"], acquiring=cents(buyer * x["acquiring"] / 100),
                 tax=cents(tax_base * x["tax"] / 100), ads=cents(price * x["ads"] / 100))
    profit = price - sum(parts.values())
    return dict(price=price, buyer=buyer, parts=parts, profit=profit,
                margin=profit * 100 / price if price else None,
                roi=profit * 100 / x["cost"] if x["cost"] else None)


def safe_price(x, floor_profit=D(0), whole=False):
    """Solve both constraints. Find the first feasible grid price despite rounding jumps."""
    factor = 1 - x["spp"] / 100
    net = 1 - (x["commission"] + x["ads"] + x["acquiring"] * factor
               + x["tax"] * (factor if x["basis"] == "buyer" else 1)) / 100
    margin = net - x["target"] / 100
    if margin <= 0:
        return None
    fixed = -charges(x, D(0))["profit"]
    step = D(1) if whole else CENT
    # Four rounded charges plus two possible effects of rounding the buyer price.
    bound = D(".03")
    low = max(step, (fixed - bound) / margin, (fixed + floor_profit - bound) / net)
    price = low.quantize(step, rounding=ROUND_CEILING)
    while price < 10**10:
        spent = price - charges(x, price)["profit"]
        required = max(spent * 100 / (100 - x["target"]), spent + floor_profit)
        if price >= required:
            return price
        # Charges cannot fall as price increases, so no skipped price can qualify.
        price = required.quantize(step, rounding=ROUND_CEILING)
    return None


def unit_result(product, price, threshold):
    x = inputs(product, threshold)
    result = charges(x, price)
    return dict(price=price, profit=result["profit"], margin=result["margin"], safe=safe_price(x))


def prices(p, offer, x):
    whole = bool(p.market == "WB" and offer and offer.plan_price is not None)
    if not x["price"]:
        return None, offer and offer.plan_price, whole
    before = reduced(x["price"], x["discount"], whole)
    if x["price"] == p.price and not (p.terms and p.terms.scenario_discount is not None):
        source = p.live if p.live and p.live.external_id else p.details
        if source and source.current and x["discount"] == (source.discount or 0):
            before = source.current
    base = offer.offer_base if offer and offer.offer_base and x["price"] == p.price and not (
        p.terms and p.terms.scenario_base) else x["price"]
    promo = reduced(base, x["promo"], whole)
    if offer and offer.plan_price and base == (offer.offer_base or p.price) and x["promo"] == (offer.promo or 0):
        promo = offer.plan_price
    if adj := adjusted(p, x):
        promo = adj.price
    return before, promo, whole


def evaluate(p, offer, x, strict=False, limit=D(15), detail=False):
    before, price, whole = prices(p, offer, x)
    result = dict(price=price, current=before, whole=whole)
    if x["cost"] is None:
        return dict(**result, status="missing")
    if None in x.values() or not price or not before:
        return dict(**result, status="incomplete")
    a, b = charges(x, before), charges(x, price)
    delta = b["profit"] - a["profit"]
    drop = max(D(0), -delta * 100 / a["profit"]) if a["profit"] > 0 else D(0)
    meets = b["profit"] * 100 >= price * x["target"]
    good = meets and (not strict or drop <= limit)
    result.update(profit=b["profit"], margin=b["margin"], before_profit=a["profit"],
                  drop=drop, meets=meets, status="good" if good else "bad")
    if detail:
        floor_profit = max(D(0), a["profit"] * (100 - limit) / 100) if strict else D(0)
        safe = safe_price(x, floor_profit, whole)
        base = x["price"]
        maximum = None
        if safe and safe <= base:
            minimum_raw = safe if whole else safe - CENT/2
            maximum = min(D("99.99"), (base-minimum_raw)*100/base).quantize(
                D(1) if whole else CENT, rounding=ROUND_FLOOR)
            while maximum >= 0:
                test = charges(x, reduced(base, maximum, whole))
                if test["profit"] >= max(floor_profit, test["price"] * x["target"] / 100):
                    break
                maximum -= 1 if whole else CENT
            if maximum < 0:
                maximum = None
        result.update(safe=safe, maximum=maximum, delta=delta, before_margin=a["margin"],
                      buyer=b["buyer"], roi=b["roi"], parts=b["parts"])
    return result
