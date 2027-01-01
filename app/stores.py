"""Store ownership and the one-time transfer from the account-scoped schema."""
import time
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from .auth import Account, DB
from .billing import locked
from .db import Base, Store
from .plans import effective, PLANS, denied
from .schedule import new_watch

router = APIRouter(prefix="/api/stores")


def rebuild_sqlite(conn, table):
    # Identifiers here come exclusively from the declarative schema.
    quote = conn.dialect.identifier_preparer.quote
    name = quote(table.name)
    temp = quote("_migrate_" + table.name)
    ddl = str(CreateTable(table).compile(dialect=conn.dialect))
    conn.exec_driver_sql(ddl.replace("CREATE TABLE " + name, "CREATE TABLE " + temp, 1))
    columns = ", ".join(quote(c.name) for c in table.columns)
    old = ", ".join(quote("user_id" if c.name == "store_id" else c.name) for c in table.columns)
    conn.exec_driver_sql(f"INSERT INTO {temp} ({columns}) SELECT {old} FROM {name}")
    conn.exec_driver_sql(f"DROP TABLE {name}")
    conn.exec_driver_sql(f"ALTER TABLE {temp} RENAME TO {name}")
    for index in table.indexes:
        index.create(conn)


def migrate(engine):
    sqlite = engine.dialect.name == "sqlite"
    with engine.connect() as conn:
        if sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            schema = inspect(conn)
            legacy = [t for t in Base.metadata.sorted_tables if "store_id" in t.c and
                      "user_id" in {c["name"] for c in schema.get_columns(t.name)}]
            if legacy:
                # The original owner IDs become the primary stores' IDs, including gaps.
                conn.execute(text("""
                    INSERT INTO stores (id,user_id,name,marketplace,wb_key,ozon_key,ozon_client,telegram)
                    SELECT id,id,'Основной магазин','Оба',wb_key,ozon_key,ozon_client,telegram FROM users
                """))
                for table in legacy:
                    if sqlite:
                        rebuild_sqlite(conn, table)
                    else:
                        quote = conn.dialect.identifier_preparer.quote
                        name = quote(table.name)
                        for fk in schema.get_foreign_keys(table.name):
                            if fk["constrained_columns"] == ["user_id"]:
                                conn.exec_driver_sql(f"ALTER TABLE {name} DROP CONSTRAINT {quote(fk['name'])}")
                        conn.exec_driver_sql(f"ALTER TABLE {name} RENAME COLUMN user_id TO store_id")
                        conn.exec_driver_sql(f"ALTER TABLE {name} ADD FOREIGN KEY (store_id) REFERENCES stores(id) ON DELETE CASCADE")
                if not sqlite:
                    conn.execute(text("SELECT setval(pg_get_serial_sequence('stores','id'), coalesce(max(id),1), count(*)>0) FROM stores"))
                conn.execute(text("UPDATE users SET wb_key=NULL,ozon_key=NULL,ozon_client=NULL,telegram=NULL"))
                if sqlite and conn.exec_driver_sql("PRAGMA foreign_key_check").first():
                    raise RuntimeError("Нарушена целостность при переносе магазинов")
            conn.commit()
        finally:
            conn.rollback()
            if sqlite:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")


class NewStore(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    marketplace: Literal["WB","Ozon","Оба"] = "Оба"


def describe(store):
    return dict(id=store.id, name=store.name, marketplace=store.marketplace)


@router.get("")
def stores(user: Account, db: DB):
    items = db.scalars(select(Store).filter_by(user_id=user.id).order_by(Store.id))
    return dict(items=[describe(s) for s in items], limit=PLANS[effective(user)]["stores"])


@router.post("", status_code=201)
def create(body: NewStore, user: Account, db: DB):
    user = locked(db, user.id)
    code = effective(user)
    limit = PLANS[code]["stores"]
    names = db.scalars(select(Store.name).filter_by(user_id=user.id)).all()
    if limit is not None and len(names) >= limit:
        denied(f"На вашем тарифе доступно магазинов: {limit}.", "pro" if code=="free" else "business")
    if body.name.casefold() in {n.casefold() for n in names}:
        raise HTTPException(409,"Магазин с таким именем уже есть")
    store = Store(user_id=user.id, **body.model_dump())
    db.add(store)
    try:
        db.flush()
        watch = new_watch(store.id)
        watch.hours = {"business":1, "pro":4, "free":0}[code]
        watch.weekly = code != "free"
        watch.next_audit = int(time.time()) + watch.hours*3600
        db.add(watch)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409,"Проверьте название магазина") from None
    return describe(store)
