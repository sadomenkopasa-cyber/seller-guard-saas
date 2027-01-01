import os
import secrets
import time
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import ConfigDict, BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .plans import first_admin
from . import limits
from .db import production
from .schedule import new_watch
from .db import Login, Store, User, secret, session

router = APIRouter(prefix="/api/auth")
DB = Annotated[Session, Depends(session)]
KEY = secret("JWT_SECRET")
if len(KEY) < 32:
    raise RuntimeError("JWT_SECRET должен содержать минимум 32 символа")
COOKIE = "sg_session"
LIFETIME = 12 * 3600
ISSUER = "sellerguard"
AUDIENCE = "seller-dashboard"
hasher = PasswordHasher()
dummy = hasher.hash(secrets.token_hex(16))


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


def start_session(user, db, response, request):
    now = int(time.time())
    sid = secrets.token_hex(24)
    db.execute(delete(Login).where(Login.expires <= now))
    db.add(Login(id=sid, user_id=user.id, expires=now + LIFETIME))
    db.commit()
    token = jwt.encode({"jti": sid, "sub": str(user.id), "iat": now, "nbf": now,
                        "iss": ISSUER, "aud": AUDIENCE,
                        "exp": now + LIFETIME}, KEY, algorithm="HS256")
    response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True,
                        secure=production() or os.getenv("COOKIE_SECURE") == "1", samesite="lax")
    result = {"email": user.email}
    # Keep ordinary standalone sessions HttpOnly. Embedded clients opt in at login.
    if request.headers.get("x-sellerguard-auth", "").lower() == "bearer":
        result.update(access_token=token, token_type="Bearer")
    return result


def get_login(request: Request, db: DB):
    token = request.cookies.get(COOKIE, "")
    if "authorization" in request.headers:
        scheme, _, token = request.headers["authorization"].partition(" ")
        if scheme.casefold() != "bearer" or not token or len(token)>4096 or not token.isascii():
            return None
    try:
        payload = jwt.decode(token, KEY, algorithms=["HS256"],
                             issuer=ISSUER, audience=AUDIENCE,
                             options={"require": ["jti", "sub", "exp", "iat", "nbf", "iss", "aud"]})
    except jwt.InvalidTokenError:
        return None
    login = db.get(Login, payload["jti"])
    if (login and login.expires == payload["exp"] and login.expires > time.time()
            and 0 < payload["exp"] - payload["iat"] <= LIFETIME and str(login.user_id) == payload["sub"]):
        return login


def current_user(request: Request, db: DB):
    login = get_login(request, db)
    if not login:
        raise HTTPException(401, "Войдите в аккаунт")
    user = db.get(User, login.user_id)
    if user is None:
        raise HTTPException(401, "Войдите в аккаунт")
    if group := limits.ROUTES.get(request.scope["route"].path):
        limits.consume(request, group, user.id)
    return user


Account = Annotated[User, Depends(current_user)]


def current_store(request: Request, user: Account, db: DB):
    requested = request.headers.get("X-Store-Id") or request.query_params.get("store_id")
    q = select(Store).where(Store.user_id == user.id)
    if requested is not None:
        if not requested.isascii() or not requested.isdecimal() or len(requested) > 10:
            raise HTTPException(422, "Проверьте магазин")
        q = q.where(Store.id == int(requested))
    store = db.scalar(q.order_by(Store.id).limit(1))
    if store is None:
        raise HTTPException(404, "Магазин не найден")
    return store


CurrentStore = Annotated[Store, Depends(current_store)]


@router.post("/register", status_code=201)
def register(body: Credentials, db: DB, response: Response, request: Request):
    limits.consume(request, "register", body.email.casefold())
    user = User(email=body.email.lower(), password_hash=hasher.hash(body.password))
    db.add(user)
    try:
        db.flush()
        first_admin(db, user)
        store = Store(user_id=user.id)
        db.add(store)
        db.flush()
        watch = new_watch(store.id)
        watch.hours, watch.weekly = 0, False
        db.add(watch)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Этот email уже зарегистрирован. Войдите в аккаунт.")
    return start_session(user, db, response, request)


@router.post("/login")
def login(body: Credentials, db: DB, response: Response, request: Request):
    limits.consume(request, "login", body.email.casefold())
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    try:
        hasher.verify(user.password_hash if user else dummy, body.password)
    except VerificationError:
        raise HTTPException(401, "Неверный email или пароль")
    if not user:
        raise HTTPException(401, "Неверный email или пароль")
    return start_session(user, db, response, request)


@router.get("/me")
def me(request: Request, db: DB):
    login = get_login(request, db)
    return {"email": db.get(User, login.user_id).email if login else None}


@router.post("/logout")
def logout(request: Request, response: Response, db: DB):
    if login := get_login(request, db):
        db.delete(login)
        db.commit()
    response.delete_cookie(COOKIE)
    return {"ok": True}
