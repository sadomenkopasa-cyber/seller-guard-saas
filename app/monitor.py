"""Sync, unit economics and persistent alarms."""
import time
from fastapi import HTTPException
from . import plans, stock, ads

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from . import remote
from .economics import cents, unit_result, target_for
from .exports import normalize_sku
from .db import Product, Watch, Listing, SyncLog, Incident, Store


def now():
    return int(time.time())


def sync(db, uid, market):
    user = db.get(Store, uid)
    ok = False
    limit = None
    try:
        # Keep network waits outside SQLite write transactions.
        credentials = (user.wb_key, user.ozon_key, user.ozon_client)
        db.commit()
        rows = remote.download(user, market)
        db.refresh(user)
        if credentials != (user.wb_key, user.ozon_key, user.ozon_client):
            raise remote.RemoteError("Ключи изменились. Запустите синхронизацию повторно.")
        existing = {}
        for p in db.scalars(select(Product).filter_by(store_id=uid, market=market)):
            key = normalize_sku(p.sku)
            if key in existing:
                raise remote.RemoteError("Неоднозначные артикулы в каталоге. Уточните их перед синхронизацией.")
            existing[key] = p
        found = set()
        refreshed = []
        added = incomplete = 0
        stamp = now()
        for row in rows:
            code = normalize_sku(row.sku)
            if not code or code in found:
                raise remote.RemoteError("Проверьте повторяющиеся или пустые артикулы площадки.")
            found.add(code)
            p = existing.get(code)
            if p is None:
                p = Product(store_id=uid, market=market, sku=row.sku, name=row.name, cost=0, tax=6,
                            logistics=0, buyout=100, live=Listing(needs_cost=True))
                db.add(p)
                added += 1
            if not p.live:
                p.live = Listing(needs_cost=False)
            live = p.live
            if live.external_id and live.external_id != row.external:
                raise remote.RemoteError("Артикул связан с другой карточкой. Проверьте соответствие товаров.")
            if p.commission is None or (live.tariff is not None and p.commission == live.tariff):
                p.commission = row.tariff if row.tariff is not None else p.commission
            if row.base and p.price != row.base and p.auto_price:
                db.delete(p.auto_price)
            if row.base:
                p.price = row.base
            if not live.external_id:
                live.last_price = row.current
                live.last_discount = row.discount
            live.external_id = row.external
            live.tariff = row.tariff
            live.current = row.current
            live.discount = row.discount
            if row.stock is not None:
                live.stock = row.stock
                if p.id:
                    refreshed.append(p.id)
            live.synced = stamp
            live.active = True
            if p.details:
                supplied = {k for k in ("price", "commission") if getattr(p, k) is not None}
                if row.discount is not None:
                    supplied.add("discount")
                p.details.missing = [k for k in p.details.missing if k not in supplied]
            if live.needs_cost or not live.current or p.commission is None:
                incomplete += 1
        for sku, p in existing.items():
            if sku not in found and p.live and p.live.external_id:
                p.live.active = False
        message = f"Добавлено {added}, обновлено {len(rows)-added}. Без полного расчёта {incomplete}."
        db.flush()
        stock.synced(db, refreshed)
        plans.check_growth(db, user, added)
        ok = True
    except HTTPException as exc:
        db.rollback()
        if exc.status_code != 402:
            raise
        limit = exc.detail
        message = limit["message"]
    except remote.RemoteError as exc:
        db.rollback()
        message = str(exc)
    except SQLAlchemyError:
        db.rollback()
        message = "Ошибка сохранения каталога. Изменения отменены."
    log = SyncLog(store_id=uid, market=market, at=now(), ok=ok, message=message)
    db.add(log)
    db.commit()
    log.limit = limit
    return log


def economics(p, threshold):
    price = p.price
    if p.details:
        if set(p.details.missing).intersection({"cost", "buyout", "tax", "logistics"}):
            return None
        if p.details.current is not None:
            price = p.details.current
        elif price and p.details.discount is not None:
            price = cents(price * (100 - p.details.discount) / 100)
    if p.live and p.live.external_id:
        price = p.live.current
    if not price or p.commission is None or (p.live and p.live.needs_cost):
        return None
    return unit_result(p, price, threshold)


def reason_for(p, calc, threshold):
    live = p.live
    reasons = []
    if calc["profit"] is not None:
        if calc["profit"] < 0:
            reasons.append("Продажа в минус")
        elif calc["margin"] < threshold:
            reasons.append(f"Маржа ниже порога {threshold:g}%")
    if live.last_price and abs(calc["price"] - live.last_price) * 100 >= 10 * live.last_price:
        reasons.append(f"Цена изменилась на 10% или больше (было {live.last_price} ₽)")
    discount = live.discount if live.external_id or not p.details else p.details.discount
    if live.last_discount is not None and discount is not None and abs(live.last_discount - discount) >= 5:
        reasons.append(f"Скидка изменилась с {live.last_discount}% до {discount}%")
    return " · ".join(reasons)


def alert_text(incident, threshold):
    if incident.profit is None:
        return (f"⚠️ SellerGuard · {incident.market}\n{incident.name} · {incident.sku}\n"
                f"Цена {incident.price} ₽ · {incident.reason}\n"
                "Для расчёта прибыли и безопасной цены заполните себестоимость и комиссию.")
    safe = f"{incident.safe} ₽" if incident.safe else "цель недостижима"
    return (f"🚨 SellerGuard · {incident.market}\n{incident.name} · {incident.sku}\n"
            f"Цена {incident.price} ₽\nМаржа {incident.margin}% · прибыль {incident.profit} ₽\n"
            f"{incident.reason}\nБезопасная цена для маржи {threshold:g}% — {safe}")


def audit(db, uid, refresh=True):
    user = db.get(Store, uid)
    failed = []
    if refresh:
        for market, key in (("WB", user.wb_key), ("Ozon", user.ozon_key)):
            if key:
                last = db.scalar(select(SyncLog).filter_by(store_id=uid, market=market)
                                 .order_by(SyncLog.id.desc()).limit(1))
                prior = db.get(Watch, uid).last_audit or 0
                # A manual refresh immediately followed by audit should not spend quota twice.
                if last and last.ok and last.at > prior and 0 <= now() - last.at < 60:
                    continue
                if not sync(db, uid, market).ok:
                    failed.append(market)
    ad_failed = ads.auto_refresh(db,user) if refresh and plans.effective(user)!="free" else []
    db.expire_all()
    w = db.get(Watch, uid)
    stamp = now()
    active = {i.product_id: i for i in db.scalars(select(Incident).filter_by(store_id=uid, resolved=None))}
    checked = skipped = problems = 0
    queue = []
    for p in db.scalars(select(Product).filter_by(store_id=uid)):
        previous = active.get(p.id)
        if p.live and not p.live.active:
            if previous:
                previous.resolved = stamp
            continue
        if p.live and p.live.external_id and p.market in failed:
            skipped += 1
            continue
        calc = economics(p, w.threshold)
        if not calc:
            skipped += 1
            if not p.live or p.live.current is None:
                continue
            calc = {"price": p.live.current, "profit": None, "margin": None, "safe": None}
        else:
            checked += 1
        if not p.live:
            p.live = Listing()
        threshold = target_for(p, w.threshold)
        reason = reason_for(p, calc, threshold)
        p.live.last_price = calc["price"]
        p.live.last_discount = p.live.discount if p.live.external_id or not p.details else p.details.discount
        if not reason:
            if previous and (calc["profit"] is not None or previous.profit is None):
                previous.resolved = stamp
            continue
        problems += 1
        incident = previous or Incident(store_id=uid, product_id=p.id, opened=stamp)
        incident.market, incident.sku, incident.name = p.market, p.sku, p.name
        incident.checked, incident.reason = stamp, reason
        for key, value in calc.items():
            setattr(incident, key, str(cents(value)) if value is not None else None)
        db.add(incident)
        if not incident.sent or stamp - incident.sent >= 86400:
            incident.delivery = "Ожидает отправки"
            queue.append((incident, threshold))
    w.last_audit = stamp
    w.next_audit = stamp + w.hours * 3600
    summary = f"Проверено {checked}, рисков {problems}, пропущено {skipped}."
    if failed:
        summary += " Ошибка синхронизации " + ", ".join(failed) + "."
    db.flush()
    alert, due = stock.warnings(db, uid, stamp=stamp, skip=failed)
    if due:
        summary += f" Дефицит · {len(due)} поз. требуют поставки."
    ad_text, notices = ads.warnings(db, uid, stamp, ad_failed)
    if notices:
        summary += f" Перерасход рекламы · {len(notices)} поз."
    if ad_failed:
        summary += " Не обновилась реклама " + ", ".join(ad_failed) + "."
    w.audit_status = summary
    chat = user.telegram if plans.effective(user) != "free" else None
    db.commit()
    delivered = 0
    failure = "Уведомления отключены на тарифе Старт." if queue and plans.effective(user) == "free" else None
    if notices and chat:
        try:
            remote.send(chat, f"SellerGuard · {user.name}\n{ad_text}")
            ads.sent(db, notices)
            db.commit()
            delivered += 1
            if due or queue:
                time.sleep(1.05)
        except remote.RemoteError as exc:
            failure = str(exc)
    if due and chat:
        try:
            remote.send(chat, f"SellerGuard · {user.name}\n{alert}")
            stock.write(db, (dict(product_id=pid, notified=stamp) for pid in due))
            db.commit()
            delivered += 1
            if queue:
                time.sleep(1.05)
        except remote.RemoteError as exc:
            failure = str(exc)
    for position, (incident, threshold) in enumerate(queue, 1):
        if not failure:
            try:
                remote.send(chat, alert_text(incident, threshold))
                incident.sent = now()
                incident.delivery = "Отправлено"
                delivered += 1
                db.commit()
                if position < len(queue):
                    time.sleep(1.05)
            except remote.RemoteError as exc:
                failure = str(exc)
        if failure:
            incident.delivery = failure
    w.audit_status = summary + f" Отправлено {delivered}." + (f" {failure}" if failure else "")
    db.commit()
    return {"checked": checked, "problems": problems, "skipped": skipped, "delivered": delivered,
            "message": w.audit_status, "failed": failed}
