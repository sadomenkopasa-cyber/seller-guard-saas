import logging
import os
from threading import Event, Lock, Thread
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select, or_, and_

from . import monitor, remote, plans
from .auth import CurrentStore as Account, DB
from .db import SessionLocal, Watch, User, Store, Incident, SyncLog
from .schedule import monday, new_watch

router = APIRouter(prefix="/api")
logger = logging.getLogger("uvicorn.error")
_locks = {}
_guard = Lock()


@contextmanager
def exclusive(uid):
    # The local deployment runs a single Uvicorn process.
    with _guard:
        lock = _locks.setdefault(uid, Lock())
        if not lock.acquire(False):
            raise HTTPException(409, "Для аккаунта уже выполняется операция. Повторите позже.")
    try:
        yield
    finally:
        with _guard:
            lock.release()
            del _locks[uid]


@router.post("/sync/{market}")
def synchronize(market: Literal["WB", "Ozon"], user: Account, db: DB):
    with exclusive(user.id):
        plans.paid(user)
        user.require_market(market)
        result = monitor.sync(db, user.id, market)
        if not result.ok and getattr(result, "limit", None):
            raise HTTPException(402, result.limit)
        if not result.ok:
            raise HTTPException(502, result.message)
        return result


@router.get("/sync")
def logs(user: Account, db: DB):
    return [db.scalar(select(SyncLog).filter_by(store_id=user.id, market=market)
                      .order_by(SyncLog.id.desc()).limit(1)) for market in ("WB", "Ozon")]


@router.post("/audit")
def audit(user: Account, db: DB):
    with exclusive(user.id):
        return monitor.audit(db, user.id, refresh=plans.effective(user) != "free")


@router.get("/alerts")
def alerts(user: Account, db: DB, before: int | None = Query(None, gt=0), opened: bool = False):
    query = select(Incident).filter_by(store_id=user.id)
    if before:
        query = query.where(Incident.id < before)
    if opened:
        query = query.where(Incident.resolved.is_(None))
    return db.scalars(query.order_by(Incident.id.desc()).limit(50)).all()


@router.post("/telegram/test")
def test_push(user: Account):
    with exclusive(user.id):
        try:
            remote.send(user.telegram, "✅ SellerGuard · Проверка связи. Этот чат принимает уведомления.")
        except remote.RemoteError as exc:
            raise HTTPException(502, str(exc)) from None
        return {"message": "Тестовое сообщение отправлено в Telegram"}


def tick(stop=None):
    now = monitor.now()
    with SessionLocal() as db:
        due = list(db.scalars(select(Watch.store_id).join(Store).join(User).where(
            User.plan_code.in_(("business", "pro")), User.plan_expires_at > now, or_(
            and_(Watch.hours > 0, Watch.next_audit <= now),
            and_(Watch.weekly.is_(True), Watch.next_report <= now))).order_by(User.plan_code, Watch.next_audit)))
    for uid in due:
        if stop and stop.is_set():
            return
        try:
            with exclusive(uid), SessionLocal() as db:
                plans.paid(db.get(Store, uid))
                watch = db.get(Watch, uid)
                if watch.hours and watch.next_audit <= now:
                    monitor.audit(db, uid)
                if watch.weekly and watch.next_report <= now:
                    from .owner import deliver
                    deliver(db, uid, scheduled=True)
                    watch.next_report = monday(now)
                    db.commit()
        except HTTPException:
            continue
        except Exception as exc:
            logger.error("Watch job %d failed (%s)", uid, type(exc).__name__)


def run(stop, interval=30):
    while not stop.is_set():
        try:
            tick(stop)
        except Exception as exc:
            logger.error("Watch scheduler failed (%s)", type(exc).__name__)
        stop.wait(interval)


@contextmanager
def background():
    with SessionLocal() as db:
        pending = list(db.scalars(select(Store.id).where(~Store.id.in_(select(Watch.store_id)))))
        db.add_all(new_watch(uid) for uid in pending)
        db.commit()
    stop = Event()
    thread = Thread(target=run, args=(stop,), name="sellerguard-watch", daemon=True)
    if os.getenv("SELLERGUARD_WORKER", "1") != "0":
        thread.start()
    try:
        yield
    finally:
        stop.set()
        if thread.is_alive():
            thread.join(timeout=3)
