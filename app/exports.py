"""Read heterogeneous seller exports without assuming the first row is a header."""
import csv
from functools import lru_cache
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import TextIOWrapper
import codecs
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from itertools import islice
import re
import unicodedata
from .sheet_guard import check_excel, checked_rows, csv_lines, MAX_FIELDS

from fastapi import HTTPException
from openpyxl import load_workbook
from pydantic import TypeAdapter

from .catalog import COLUMNS, Item

EXTRA = {
    "category": "Категория", "subject": "Предмет", "discount": "Скидка продавца",
    "promo": "Плановая скидка", "returns": "Стоимость возврата", "current": "Текущая цена",
}
LABELS = {"quantity": "Остаток, шт.", "daily": "Средние продажи в день, шт.", **COLUMNS, **EXTRA, "plan_price": "Плановая цена для акции",
          "offer_base": "Загружаемая цена для участия в акции",
          "coupon": "Текущая скидка по промокоду, %"}
ALIASES = {
    "quantity": "остаток|остатки|остатки шт|остаток на складе|остаток на складе шт|доступно к продаже|доступно к продаже шт|количество на складе|остатки на складах|stock",
    "daily": "средние продажи в день|среднедневные продажи|продажи в день|среднедневные продажи шт|daily sales",
    "market": "маркетплейс|магазин|marketplace|мп",
    "seller": "артикул продавца|артикул поставщика|артикул селлера|ваш артикул|offer id|offerid|vendor code|vendorcode|seller sku|seller article|код продавца|артикул продавца offer id|артикул продавца seller sku",
    "sku": "артикул|код товара|артикул товара|арт|арт продавца|код артикула|article",
    "external": "id товара|ид товара|артикул wb|артикул вб|артикул wildberries|номенклатура|номер номенклатуры|nm id|nmid|код номенклатуры|wb id|ozon id|ozon product id|product id|идентификатор товара",
    "barcode": "sku|ozon sku|sku ozon|ozon sku id|sku id|артикул ozon|fbo sku|fbs sku|баркод|штрихкод|штрих код",
    "name": "название товара|наименование|наименование товара|товар|наименование номенклатуры|product name|product title|title",
    "category": "категория предмет|предмет категория|категория товара|категория товаров|группа товаров|category name|тип товара|тип|категория ozon",
    "subject": "предмет wb|название предмета|наименование предмета|предмет товара|предмет на wb|subject name",
    "cost": "себестоимость|себестоимость товара|закупка|закупочная стоимость|закупочная себестоимость|цена закупки|стоимость закупки|закупочная цена|закупочная цена товара|закуп|purchase price|purchase cost|cost price",
    "buyout": "выкуп|доля выкупа|выкупа|процент выкупов|процент выкупа товара|выкупаемость|выкуплено|средний процент выкупа|buyout rate",
    "tax": "ставка налога|налоговая ставка|налог с продаж|налоги|усн|налог усн|tax rate",
    "price": "цена|базовая цена|цена до скидки|цена без скидки|цена продавца|текущая цена без скидки|цена до скидок|розничная цена|цена до скидки продавца|цена до применения скидки|цена продавца до скидки|цена без скидок|цена до акции|base price",
    "current": "актуальная цена|цена продажи|цена сейчас|цена со скидкой|цена со скидкой продавца|текущая цена со скидкой|текущая цена со скидкой продавца|цена со скидкой без спп|цена после скидки|ваша цена|цена с учетом скидки|current price|sale price",
    "discount": "скидка|текущая скидка|текущая скидка продавца|скидка селлера|seller discount|скидка на товар|действующая скидка",
    "promo": "скидка в акции|плановая скидка в акцию|плановая скидка в акции|планируемая скидка|план скидки|акционная скидка|скидка по акции|скидка для акции|скидка на акцию|скидка в акцию|скидка по плану|плановая скидка продавца|плановая скидка на акцию|плановая скидка по акции|скидка по акции план|скидка для участия в акции|новая скидка|promo discount|план скидка",
    "commission": "квв|квв wb|комиссия маркетплейса|комиссия мп|комиссия площадки|процент комиссии|процент комиссии маркетплейса|комиссия wb|комиссия ozon|комиссия fbo|комиссия за продажу|вознаграждение|вознаграждение ozon|ставка комиссии|commission rate|комиссия fbw|квв fbo|квв fbw|комиссия маркетплейса fbo|комиссия за продажу fbo|комиссия за продажу со склада ozon|процент квв|процент комиссии мп",
    "logistics": "логистика|базовая стоимость логистики|стоимость логистики|логистика базовая|логистика до клиента|логистика до покупателя|стоимость доставки|доставка|тариф логистики|прямая логистика|логистика за единицу|shipping",
    "returns": "возврат|возвраты|цена возврата|стоимость обратной логистики|обратная логистика|логистика возврата|возврат товара|тариф возврата|стоимость возврата товара|return cost|логистика обратно|возврат от покупателя|обратная доставка|обработка возврата",
}
IDENTIFIERS = ("seller", "sku", "external", "barcode")
TARIFFS = ("commission", "logistics", "returns")
PRICE = ("price", "current", "discount", "promo", "plan_price", "offer_base", "coupon")
PERCENT = {"discount", "promo", "coupon", "commission", "buyout", "tax"}
CAT = ("category", "subject")
market_adapter = TypeAdapter(Item.model_fields["market"].annotation)


def plain(value):
    return unicodedata.normalize("NFKC", str(value)).strip()


def canonical(value):
    return " ".join(plain(value).casefold().replace("ё", "е").split())


def header(value):
    name = re.sub(r"[\W_]+", " ", canonical(value)).strip()
    return re.sub(r"(?:\s+(?:руб(?:лей|ля)?|р|rub|процент(?:ов)?|за шт|шт|в|обязательное поле))+$", "", name)


FIELDS = {header(label): k for k, label in LABELS.items()}
FIELDS.update({k: k for k in LABELS})
for key, labels in ALIASES.items():
    FIELDS.update({header(label): key for label in labels.split("|")})


# The sheet name is only a preference when the expected fields also match.
WB_LAYOUTS = {
    "goods": ("расчет", {"seller", "external", "barcode", "subject", "cost"}),
    "prices": ("отчёт по скидкам для акции", {"external", "plan_price", "offer_base", "promo"}),
    "fees": ("sheet1", {"category", "subject", "commission", "logistics"}),
}
WB_FIELDS = {
    "бренд": "brand", "предмет": "subject", "артикул поставщика": "seller",
    "номенклатура": "external", "баркод": "barcode", "последний баркод": "barcode",
    "текущая розничная цена": "price", "текущая скидка на сайте": "discount",
    "загружаемая скидка для участия в акции": "promo",
    "процент комиссии": "commission", "стоимость логистики за ед товара": "logistics",
}
FIELDS.update(WB_FIELDS)


def normalize_sku(value):
    return re.sub(r"\.0+$", "", "".join(plain(value).split()))


@lru_cache(maxsize=4096)
def amount(key, raw):
    if isinstance(raw, bool) or len(str(raw)) > 80:
        raise ValueError()
    text = re.sub(r"(?:руб(?:лей|ля)?\.?|р\.?|₽|rub|%)$", "", "".join(plain(raw).lower().split()))
    if "," in text and "." in text:
        text = text.replace("," if text.rfind(".") > text.rfind(",") else ".", "")
    val = Decimal(text.replace(",", "."))
    if key in ("quantity", "daily"):
        if (not val.is_finite() or not 0 <= val <= 999999999 or
                val != val.quantize(Decimal("1" if key == "quantity" else ".0001"))):
            raise ValueError()
        return int(val) if key == "quantity" else val
    val = val.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    if not val.is_finite() or not 0 <= val < 10**10:
        raise ValueError()
    if (key in PERCENT and val > 100) or (key in ("buyout", "price", "current", "plan_price", "offer_base") and not val):
        raise ValueError()
    return val


HEADER_ROWS = 15
MAX_COLS = MAX_FIELDS
TITLES = {"goods": "Файл 1", "prices": "Файл 2", "fees": "Файл 3", "single": "Файл"}
PAYLOAD = {"prices": (*PRICE, "quantity", "daily"), "goods": ("quantity", "daily", "cost", "tax", "buyout"), "fees": TARIFFS, "single": LABELS}
TOTAL = re.compile(r"^(?:итого|итог|всего|общий итог|подытог|grand total|total)(?:$|[\s:,.])")
SEPARATOR = re.compile(r"^[\s_*=#~—–‒−.·•-]+$")


def excel_rows(sheet):
    # Limit the preview without materializing the rest of the workbook.
    for row in sheet.iter_rows(max_col=min(sheet.max_column or MAX_COLS, MAX_COLS)):
        result = []
        for cell in row:
            v = cell.value
            fmt = cell.number_format or ""
            if isinstance(v, bool):
                v = str(v)
            elif isinstance(v, (int, float)):
                if "%" in fmt:
                    v = round(v * 100, 8)
                elif isinstance(v, int) and re.fullmatch("0{2,40}", fmt):
                    v = str(v).zfill(len(fmt))
            result.append(v)
        yield result


@dataclass
class Header:
    line: int
    columns: list[str]
    fields: list[str | None]
    score: tuple
    by_category: bool
    sheet: str | None

    def preview(self):
        ids = [i for i, key in enumerate(self.fields) if key in IDENTIFIERS]
        return {"header_row": self.line, "columns": self.columns, "detected": ids,
                "needs_sku": not ids and not self.by_category, "sheet": self.sheet}


def detect(rows, kind, sheet=None):
    """Rank the header independently of whether a product code was recognized."""
    best = None
    for line, row in enumerate(islice(rows, HEADER_ROWS), 1):
        columns = [plain(v)[:200] if v is not None else "" for v in row[:MAX_COLS]]
        while columns and not columns[-1]:
            columns.pop()
        if sum(bool(c) for c in columns) < 2:
            continue
        labels = [header(v) for v in columns]
        fields = [FIELDS.get(v) for v in labels]
        # Only the assortment uses VAT-inclusive price as procurement cost.
        if (kind in ("goods", "single") and "цена с ндс" in labels and "cost" not in fields
                and {"seller", "external", "barcode", "subject"}.issubset(fields)):
            fields[labels.index("цена с ндс")] = "cost"
        keys = set(fields) - {None}
        # If all labels are unfamiliar, still allow manual code selection
        # on a plausible multi-column text header. Known labels always win.
        if not keys and sum(any(c.isalpha() for c in col) for col in columns) < 2:
            continue
        group = kind == "fees" and bool(keys.intersection(CAT))
        usable = keys.intersection(PAYLOAD[kind])
        if kind == "goods":
            usable |= keys.intersection(("name", *CAT))
        # Count matched columns, including distinct IDs such as SKU and barcode.
        # Ties favor a relevant table with a key, then the earliest row.
        layout, signature = WB_LAYOUTS.get(kind, WB_LAYOUTS["goods"])
        priority = 0
        if signature.issubset(keys):
            priority = 2 if canonical(sheet) == canonical(layout) else 1
        score = (priority, sum(k is not None for k in fields), len(usable),
                 int(group or bool(keys.intersection(IDENTIFIERS))), len(keys),
                 sum(bool(c) for c in columns) if not keys else 0)
        if best is None or score > best.score:
            best = Header(line, columns, fields, score, group, sheet)
    return best


def csv_encoding(stream):
    stream.seek(0)
    bom = stream.read(2)
    stream.seek(0)
    if bom in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        for block in iter(lambda: stream.read(131072), b""):
            decoder.decode(block)
        decoder.decode(b"", final=True)
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "cp1251"
    finally:
        stream.seek(0)


@contextmanager
def table(file, kind, detector=detect):
    filename = (file.filename or "").lower()
    if not filename.endswith((".xlsx", ".csv")):
        raise HTTPException(422, "Выберите файл .csv или .xlsx")
    if (file.size or 0) > 100 * 1024**2:
        raise HTTPException(413, "Допускается до 100 МБ")
    data = file.file
    data.seek(0)
    try:
        with ExitStack() as stack:
            if filename.endswith(".xlsx"):
                check_excel(data)
                book = load_workbook(data, read_only=True, data_only=True, keep_links=False)
                stack.callback(book.close)
                sources = [(s.title, lambda sheet=s: excel_rows(sheet)) for s in book.worksheets]
            else:
                if data.read(4).startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"%PDF")):
                    raise HTTPException(422, "Содержимое не соответствует CSV")
                text = TextIOWrapper(data, encoding=csv_encoding(data), newline="")
                stack.callback(text.detach)
                def reader(sep):
                    text.seek(0)
                    return csv.reader(csv_lines(text), delimiter=sep, strict=True)
                sources = [(None, lambda sep=sep: reader(sep))
                           for sep in (";", "\t", ",", "|")]
            best, factory = None, None
            for sheet, source in sources:
                try:
                    candidate = detector(checked_rows(source()), kind, sheet)
                except csv.Error:
                    continue
                if candidate and (not best or candidate.score > best.score):
                    best, factory = candidate, source
            if best is None:
                raise HTTPException(422, "Не найдены заголовки в первых 15 строках. Проверьте столбцы файла.")
            yield best, enumerate(islice(checked_rows(factory()), best.line, None), best.line + 1)
    except HTTPException as exc:
        raise HTTPException(exc.status_code, f"{TITLES[kind]} · {exc.detail}") from exc
    except Exception as exc:
        raise HTTPException(422, f"{TITLES[kind]} · не удалось прочитать таблицу. Проверьте формат CSV или XLSX.") from exc


def inspect_file(file, kind):
    with table(file, kind) as (info, _):
        return info.preview()


def extract(row, fields, kind, line):
    """Check identity and service markers *before* validating money and percentages."""
    cells = [(key, value) for key, v in zip(fields, row) if v is not None and (value := plain(v))]
    cells = [(k, v) for k, v in cells if not SEPARATOR.fullmatch(v)]
    if not cells or TOTAL.match(canonical(cells[0][1])):
        return None
    ids, values, numbers = {}, {}, {}
    for key, value in cells:
        if key in IDENTIFIERS:
            if TOTAL.match(canonical(value)):
                return None
            sku = normalize_sku(value)
            if sku:
                ids.setdefault(key, []).append(sku)
                if kind == "prices" and key == "seller":
                    values.setdefault("_supplier", value)
        elif key in ("market", "name", "brand", *CAT):
            values.setdefault(key, value)
        elif key in PAYLOAD[kind]:
            numbers.setdefault(key, value)
    aliases = list(dict.fromkeys(x for key in IDENTIFIERS for x in ids.get(key, [])))
    if not aliases:
        if kind != "fees" or not numbers or not values.keys() & set(CAT):
            return None
        if any(TOTAL.match(canonical(values[k])) for k in CAT if k in values):
            return None
    if len(cells) == 1 or (kind in ("fees", "prices") and not numbers):
        return None
    if any(len(s)>80 or "\x00" in s for s in aliases):
        raise HTTPException(422, f"Строка {line} · неверный артикул")
    if any(len(v)>200 or "\x00" in v for v in values.values()):
        raise HTTPException(422, f"Строка {line} · проверьте длину текста")
    for key, raw in numbers.items():
        try:
            values[key] = amount(key, raw)
        except (ValueError, InvalidOperation):
            raise HTTPException(422, f"Строка {line} · проверьте поле «{LABELS[key]}»")
    if kind in ("goods", "prices"):
        values["_codes"] = ids
    return aliases, values


def read(file, kind, market, sku_column=None, warnings=None):
    rows = stream_rows(file, kind, market, sku_column, warnings)
    return rows if kind == "fees" else list(rows)


def stream_rows(file, kind, market, sku_column, warnings):
    found, skipped, examples = False, 0, []
    with table(file, kind) as (info, rows):
        fields = info.fields.copy()
        if sku_column is not None:
            if not 0 <= sku_column < len(fields):
                raise HTTPException(422, "Выбранного столбца нет в файле. Выберите артикул заново.")
            fields = [None if k in IDENTIFIERS else k for k in fields]
            fields[sku_column] = "seller"
        elif info.preview()["needs_sku"]:
            raise HTTPException(422, "Выберите столбец с артикулом в окне импорта.")
        labels = [(i,header(col)) for i,col in enumerate(info.columns) if col]
        for line, row in rows:
            repeated = all(i < len(row) and header(row[i]) == label for i,label in labels)
            parsed = None if repeated else extract(row, fields, kind, line)
            if not parsed:
                skipped += 1
                if len(examples) < 8:
                    examples.append(line)
                continue
            aliases, values = parsed
            selected = market
            if kind == "single" and values.get("market"):
                try:
                    selected = market_adapter.validate_python(Item.normalize(values["market"]))
                except ValueError:
                    raise HTTPException(422, f"Строка {line} · укажите WB или Ozon")
            if not selected:
                raise HTTPException(422, "Выберите площадку WB или Ozon")
            values.pop("market", None)
            found = True
            yield selected, aliases, values
        if not found:
            raise HTTPException(422, "Нет строк с данными. Проверьте столбец артикула и назначение файла.")
        if skipped and warnings is not None:
            warnings.append({"file": TITLES[kind], "skipped": skipped, "lines": examples})
