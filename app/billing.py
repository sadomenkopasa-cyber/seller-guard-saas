import os
import time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Depends
from pydantic import ConfigDict, BaseModel, Field
from sqlalchemy import ForeignKey, select, func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from . import remote
from .auth import Account, DB
from .db import Base, Product, User, Store, Watch
from .db import production
from .plans import PLANS, count_products, demo_enabled, effective
from .schedule import monday

router = APIRouter(prefix="/api")
public = APIRouter(prefix="/api")
Paid = Literal["pro", "business"]


class Redemption(Base):
    __tablename__ = "pro30_redemptions"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    redeemed_at: Mapped[int]


class Payment(Base):
    __tablename__ = "payment_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    plan: Mapped[str]
    period: Mapped[str]
    currency: Mapped[str]
    amount: Mapped[int]
    created: Mapped[int]
    status: Mapped[str] = mapped_column(index=True)
    notified: Mapped[bool] = mapped_column(default=False)
    reviewer: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: Paid
    period: Literal["month", "year"]
    currency: Literal["RUB", "BYN"]


class Promo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=64)


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: Literal["free", "pro", "business"]


def admin(user: Account):
    if not user.is_admin:
        raise HTTPException(403, "Только для администратора")


    return user


Admin = Annotated[User, Depends(admin)]


def locked(db, uid):
    # Obtain a SQLite write lock before reading current subscription or pending orders.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(User).where(User.id == uid).values(plan_code=User.plan_code))
    user = db.get(User, uid, populate_existing=True, with_for_update=True)
    if not user:
        raise HTTPException(404, "Пользователь не найден")
    return user


def grant(db, user, plan, days=30, demo=False):
    old = effective(user)
    now = int(time.time())
    renewal = old == plan and user.plan_demo == demo and plan != "free"
    start = user.plan_expires_at if renewal else now
    user.plan_code = plan
    user.plan_expires_at = start + days * 86400 if plan != "free" else None
    user.plan_demo = demo
    if not renewal:
        watches = db.scalars(select(Watch).join(Store).where(Store.user_id == user.id))
        for watch in watches:
            watch.hours = {"free": 0, "pro": 4, "business": 1}[plan]
            watch.weekly = plan != "free"
            watch.next_audit = now + watch.hours * 3600
            watch.next_report = monday(now)


def profile(user, products):
    plan = effective(user)
    return dict(id=user.id, email=user.email, plan=plan, products=products,
                expires=user.plan_expires_at if plan != "free" else None,
                demo=user.plan_demo and plan != "free", is_admin=user.is_admin)


@public.get("/plans")
def plans():
    return PLANS


@router.get("/billing")
def billing(user: Account, db: DB):
    pending = db.scalar(select(Payment).filter_by(user_id=user.id, status="pending"))
    return dict(**profile(user, count_products(db, user.id)), demo_enabled=demo_enabled(),
                pending=pending, redeemed=bool(db.get(Redemption, user.id)))


@router.post("/billing/promo")
def redeem(body: Promo, user: Account, db: DB):
    if body.code.strip().upper() != "PRO30" or os.getenv("SELLERGUARD_PRO30", "0" if production() else "1") != "1":
        raise HTTPException(422, "Промокод недействителен")
    user = locked(db, user.id)
    if effective(user) == "business" and not user.plan_demo:
        raise HTTPException(409, "У вас уже подключён Бизнес")
    db.add(Redemption(user_id=user.id, redeemed_at=int(time.time())))
    try:
        db.flush()
        grant(db, user, "pro")
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Этот промокод уже использован")
    return billing(user, db)


@router.post("/billing/request")
def request_payment(body: Order, user: Account, db: DB):
    user = locked(db, user.id)
    if db.scalar(select(Payment.id).filter_by(user_id=user.id, status="pending")):
        raise HTTPException(409, "У вас уже есть заявка на рассмотрении")
    if effective(user) == "business" and not user.plan_demo and body.plan == "pro":
        raise HTTPException(409, "Дождитесь окончания тарифа Бизнес")
    price = PLANS[body.plan][body.currency]
    payment = Payment(**body.model_dump(), user_id=user.id, created=int(time.time()),
                      amount=price if body.period == "month" else price * 12 * 8 // 10,
                      status="pending")
    db.add(payment)
    chat = os.getenv("ADMIN_TELEGRAM_CHAT_ID", "").strip() or db.scalar(
        select(Store.telegram).join(User).where(User.is_admin.is_(True)).order_by(User.id, Store.id).limit(1))
    db.commit()
    period = "год" if body.period == "year" else "месяц"
    if chat:
        try:
            remote.send(chat, f'Заявка SellerGuard №{payment.id} · {user.email}\n'
                        f'{PLANS[body.plan]["name"]} · {period} · {payment.amount} {body.currency}')
            payment.notified = True
            db.commit()
        except remote.RemoteError:
            pass  # The durable pending request stays in the admin inbox.
    return payment


@router.post("/billing/demo")
def simulate(body: Order, user: Account, db: DB):
    if not demo_enabled():
        raise HTTPException(403, "Демо-оплата отключена")
    user = locked(db, user.id)
    if effective(user) != "free" and not user.plan_demo:
        raise HTTPException(409, "Демо недоступно при действующей подписке")
    grant(db, user, body.plan, 365 if body.period == "year" else 30, demo=True)
    db.commit()
    return billing(user, db)


@router.get("/admin")
def overview(user: Admin, db: DB):
    counts = select(Store.user_id, func.count(Product.id).label("n")).join(Product).group_by(Store.user_id).subquery()
    rows = db.execute(select(User, counts.c.n).outerjoin(counts, User.id == counts.c.user_id)
                      .order_by(User.id.desc()))
    return dict(users=[profile(u, n or 0) for u, n in rows],
                pending=db.scalars(select(Payment).filter_by(status="pending")
                                   .order_by(Payment.id.desc())).all())


@router.post("/admin/users/{uid}")
def change(uid: int, body: Grant, user: Admin, db: DB):
    grant(db, locked(db, uid), body.plan)
    db.commit()
    return {"ok": True}


@router.post("/admin/requests/{pid}/{decision}")
def decide(pid: int, decision: Literal["approve", "reject"], user: Admin, db: DB):
    status = "approved" if decision == "approve" else "rejected"
    payment = db.scalar(update(Payment).where(Payment.id == pid, Payment.status == "pending")
                        .values(status=status, reviewer=user.id).returning(Payment))
    if not payment:
        raise HTTPException(409, "Заявка уже закрыта или не найдена")
    if decision == "approve":
        target = locked(db, payment.user_id)
        if effective(target) == "business" and not target.plan_demo and payment.plan == "pro":
            raise HTTPException(409, "У клиента уже Бизнес. Проверьте заявку.")
        grant(db, target, payment.plan, 365 if payment.period == "year" else 30)
    db.commit()
    return {"ok": True}
