from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

Money = Annotated[Decimal, Field(ge=0, lt=10**10, decimal_places=2)]
Percent = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]


class Item(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", from_attributes=True)
    market: Literal["WB", "Ozon"]
    sku: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    cost: Money
    tax: Percent
    logistics: Money
    buyout: Percent = Field(gt=0)
    price: Money | None = Field(default=None, gt=0)
    commission: Percent | None = None

    @field_validator("market", mode="before")
    @classmethod
    def normalize(cls, value):
        name = str(value).strip().lower()
        return {"ozon": "Ozon", "озон": "Ozon", "wildberries": "WB",
                "вб": "WB", "wb": "WB"}.get(name, value)

    @field_validator("name", "sku")
    @classmethod
    def valid_text(cls, value):
        if "\x00" in value:
            raise ValueError("Недопустимый символ")
        return value


class Snapshot(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    current: Money | None
    discount: Percent | None
    stock: int | None
    tariff: Percent | None
    synced: int | None
    needs_cost: bool
    active: bool


class DetailInput(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", str_strip_whitespace=True)
    category: str | None = Field(None, max_length=200)
    subject: str | None = Field(None, max_length=200)
    discount: Percent | None = None
    promo: Percent | None = None
    returns: Money | None = None
    current: Money | None = Field(default=None, gt=0)


class EditItem(Item):
    details: DetailInput | None = None


class DetailOut(DetailInput):
    missing: list[str]


class ItemOut(Item):
    details: DetailOut | None = None
    live: Snapshot | None = None
    id: int


COLUMNS = dict(market="Площадка", sku="Артикул", name="Название", cost="Себестоимость закупки",
               tax="Налог %", logistics="Базовая логистика", buyout="Процент выкупа %",
               price="Цена до акции", commission="Комиссия %")


def demo_items():
    goods = [
        ("Рюкзак городской 20 л", 1190, 3490, 125, 87),
        ("Термокружка 450 мл", 390, 1290, 75, 96),
        ("Худи оверсайз графит", 1150, 2990, 105, 63),
        ("Наушники беспроводные", 950, 2690, 75, 90),
        ("Набор контейнеров 5 шт.", 420, 1190, 105, 95),
        ("Коврик для йоги", 610, 1690, 155, 94),
        ("Сумка кросс-боди", 730, 2490, 95, 74),
        ("Светильник настольный", 820, 2190, 115, 93),
        ("Костюм спортивный", 1800, 4590, 125, 56),
        ("Плед хлопковый", 790, 2390, 140, 89),
        ("Кабель USB-C 2 м", 145, 590, 50, 97),
        ("Весы кухонные", 540, 1390, 85, 94),
        ("Футболка базовая", 410, 1190, 75, 69),
        ("Органайзер для белья", 260, 850, 90, 92),
        ("Бутылка для воды 1 л", 315, 990, 78, 93),
    ]
    for index, (name, cost, price, shipping, buyout) in enumerate(goods, 1):
        yield Item(market="WB" if index % 2 else "Ozon", sku=f"SG-{index:04}", name=name,
                   cost=cost, price=price, logistics=shipping, buyout=buyout, tax=6,
                   commission=18 if index % 2 else 16)
