"""Short-lived signed review cards. Only publication receipts persist."""
import hashlib
import time
from typing import Literal

import jwt
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ForeignKey, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from . import assistant, plans, review_feed as feed
from .api import cipher
from .outbound import mask
from .auth import CurrentStore as Account, DB
from .db import Base, secret

router = APIRouter(prefix="/api/reviews")
Market = Literal["WB", "Ozon"]
SIGNING_KEY = secret("REVIEW_SIGNING_KEY")


class ReviewKey(Base):
    __tablename__ = "review_keys"
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    encrypted: Mapped[str]


class Receipt(Base):
    __tablename__ = "review_publications"
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    external: Mapped[str] = mapped_column(primary_key=True)
    status: Mapped[str]
    created: Mapped[int]


def settings(db, uid):
    fields = {}
    for market in ("WB", "Ozon"):
        row = db.get(ReviewKey, (uid, market))
        fields[market.lower()+"_reply_saved"] = bool(row)
        fields[market.lower()+"_reply_mask"] = mask(cipher, row.encrypted) if row else None
    return fields


def configure(db, uid, body):
    for market in ("WB", "Ozon"):
        field = market.lower()+"_reply_key"
        if field not in body.model_fields_set:
            continue
        key = getattr(body, field)
        if key:
            if not body.reply_confirmed:
                raise HTTPException(422, "Подтвердите отдельное право публиковать ответы на отзывы.")
            db.merge(ReviewKey(store_id=uid, market=market, encrypted=cipher.encrypt(key.encode()).decode()))
        elif saved := db.get(ReviewKey, (uid, market)):
            db.delete(saved)


def keys(db, user, market):
    main = user.wb_key if market == "WB" else user.ozon_key
    extra = db.get(ReviewKey, (user.id, market))
    reply = extra.encrypted if extra else None
    version = hashlib.sha256(repr((main, reply, user.ozon_client if market == "Ozon" else None)).encode()).hexdigest()
    return main, reply, version


@router.get("/{market}")
def recent(market: Market, user: Account, db: DB, unanswered: bool = True):
    user.require_market(market)
    plans.paid(user)
    main, reply, version = keys(db, user, market)
    db.commit()

    def read(key):
        with feed.connection(user, market, key) as client:
            if market == "WB":
                return feed.wildberries(client, unanswered)
            if main and main != key:
                with feed.connection(user, market, main) as catalog:
                    return feed.ozon(client, unanswered, catalog)
            return feed.ozon(client, unanswered, client)

    try:
        rows = read(main or reply)
    except HTTPException as exc:
        if not (main and reply and exc.status_code == 403):
            raise
        rows = read(reply)
    receipts = {r.external:r.status for r in db.scalars(select(Receipt).filter_by(
        store_id=user.id, market=market).where(Receipt.external.in_([r["external"] for r in rows])))}
    items = []
    for row in rows:
        status = "sent" if row["answered"] else receipts.get(row["external"])
        if unanswered and status == "sent":
            continue
        proof = jwt.encode(dict(**row, uid=user.id, market=market, version=version,
                                exp=int(time.time())+3600), SIGNING_KEY, algorithm="HS256")
        items.append(dict(**row, proof=proof, status=status))
    return dict(items=items, can_send=bool(reply))


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proof: str = Field(min_length=1, max_length=60000)


class Generate(Card):
    tone: Literal["care","business","friendly"] = "care"


class Publish(Card):
    model_config = ConfigDict(str_strip_whitespace=True)
    text: str = Field(min_length=2, max_length=5000)
    confirmed: Literal[True]


def verify(db, user, market, proof):
    user.require_market(market)
    plans.paid(user)
    try:
        row = jwt.decode(proof, SIGNING_KEY, algorithms=["HS256"], options={"require":["exp"]})
    except jwt.InvalidTokenError:
        raise HTTPException(422, "Обновите список отзывов. Карточка недействительна или устарела.") from None
    _, reply, version = keys(db, user, market)
    if row["uid"] != user.id or row["market"] != market or row["version"] != version:
        raise HTTPException(403, "Изменился аккаунт или ключ. Обновите отзывы.")
    if row["answered"] or db.get(Receipt, (user.id, market, row["external"])):
        raise HTTPException(409, "Ответ уже есть или отправка ещё не подтверждена. Проверьте кабинет площадки.")
    return row, reply


@router.post("/{market}/generate")
def generate(market: Market, body: Generate, user: Account, db: DB):
    row, _ = verify(db, user, market, body.proof)
    stars = row["rating"]
    data = dict(name=row["name"], market=market, tone=body.tone, review=row["text"] or "Только оценка",
                rating="positive" if stars == 5 else "negative" if stars <= 2 else "neutral")
    return assistant.compose(db, user.id, data, False)


@router.post("/{market}/send")
def send(market: Market, body: Publish, user: Account, db: DB):
    row, reply = verify(db, user, market, body.proof)
    if not reply:
        raise HTTPException(403, "Добавьте отдельный ключ для ответов в интеграциях или скопируйте текст.")
    rid = row["external"]
    db.commit()
    with feed.connection(user, market, reply) as client:
        if feed.already_answered(client, market, rid):
            raise HTTPException(409, "На площадке уже есть ответ продавца. Обновите отзывы.")
        receipt = Receipt(store_id=user.id, market=market, external=rid, created=int(time.time()), status="pending")
        db.add(receipt)
        try:
            db.commit()  # Unique claim precedes the external write, including concurrent submissions.
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Отправка уже зарегистрирована.") from None
        try:
            feed.publish(client, market, rid, body.text)
        except HTTPException as exc:
            if exc.status_code in (403, 422, 429):
                db.delete(receipt)
                db.commit()
                raise
            raise HTTPException(502, "Статус отправки неизвестен. Повтор заблокирован. Проверьте ответ на площадке.") from None
        receipt.status = "sent"
        db.commit()
    return {"sent": True}
