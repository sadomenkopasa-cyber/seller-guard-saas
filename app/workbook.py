"""Build a downloadable workbook without changing the source files or marketplace."""
from io import BytesIO
from decimal import Decimal
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell as Cell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select

from .sheet_guard import formula_prefix
from .db import TemplateData, CampaignLine, Product
from .economics import evaluate, inputs, reduced, cents, adjusted

WB_HEADERS = ["Бренд", "Предмет", "Артикул\nпоставщика", "Номенклатура", "Последний\nбаркод",
              "Плановая цена для акции", "Текущая розничная цена", "Загружаемая цена для участия в акции",
              "Текущая скидка на сайте, %", "Загружаемая скидка для участия в акции",
              "Текущая скидка по промокоду, %"]


def append(sheet, values, color=None):
    cells = []
    for value in values:
        cell = Cell(sheet, value=value)
        if isinstance(cell.value, str):
            cell.data_type = "s"
            if formula_prefix(value):
                cell.quotePrefix = True  # Preserve SKU bytes as literal cell text.
        elif isinstance(cell.value, Decimal):
            cell.number_format = '#,##0.00'
        cells.append(cell)
    if color:
        cells[3].font = color
    sheet.append(cells)
    return cells


def format_sheet(sheet, headers):
    sheet.freeze_panes = "C2"
    cells = []
    for i, title in enumerate(headers, 1):
        col = get_column_letter(i)
        sheet.column_dimensions[col].width = min(45, max(19, len(title) + 3))
        cell = Cell(sheet, value=title)
        cells.append(cell)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="175B51")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[1].height = 38
    sheet.append(cells)


def corrected_file(db, rows, default, mode, scope, uid):
    wb = scope == "campaign" and not db.scalar(select(CampaignLine.product_id).join(Product).where(
        CampaignLine.store_id == uid, (Product.market != "WB") | CampaignLine.plan_price.is_(None)).limit(1))
    book = Workbook(write_only=True)
    upload = book.create_sheet()
    upload.title = "Отчёт по скидкам для акции" if wb else "Цены"
    format_sheet(upload, WB_HEADERS if wb else ["Площадка", "Артикул", "Цена в акции, ₽", "Скидка, %"])
    decisions = book.create_sheet("Решения")
    format_sheet(decisions, ["Артикул", "Товар", "Площадка", "Решение", "Причина", "Цена в акции, ₽",
                             "Прибыль, ₽", "Маржа, %", "Безопасная цена, ₽", "Цена к загрузке, ₽",
                             "Макс. скидка, %", "Цель, %", "Лимит просадки, %"])
    metadata = {r.product_id:r for r in db.scalars(select(TemplateData).where(
        TemplateData.product_id.in_(select(CampaignLine.product_id).where(CampaignLine.store_id==uid))))} if wb else {}
    fonts = [Font(bold=True, color=c) for c in ("B63848","11745F")]
    revenue = profit = margins = Decimal(0)
    priced = calculated = 0
    count = 1
    for p, offer in rows:
        count += 1
        x = inputs(p, default, offer)
        r = evaluate(p, offer, x, **mode, detail=True)
        sku = offer.sku if offer else p.sku
        safe, maximum = r.get("safe"), r.get("maximum")
        reason = {"missing": "Нет закупки", "incomplete": "Не хватает данных",
                  "good": "Условия выполнены", "bad": "Просадка прибыли" if r.get("meets") else "Ниже цели"}[r["status"]]
        corrected = r["status"] == "bad"
        price = r["price"] if r["status"] == "good" else None
        discount = x["promo"]
        if corrected and maximum is not None:
            discount = maximum
            price = reduced(x["price"], discount, r["whole"])
        if wb and price is not None:
            base = x["price"] if corrected or (p.terms and p.terms.scenario_base) else offer.offer_base or x["price"]
            if adjusted(p,x) and not corrected and reduced(base, discount, True) != price:
                # A WB integer discount may not encode an exact safe price on the old base.
                base, discount = price, Decimal(0)
            if price > offer.plan_price:
                price, reason = None, "Цена выше плана WB"
            elif reduced(base, discount, True) != price:
                price, reason = None, "Проверить цену и скидку WB"
        # Keep one row per selected item. Leave upload inputs blank for exclusions.
        if wb:
            meta = metadata.get(p.id)
            brand = meta.brand if meta else p.name.partition(" · ")[0] if " · " in p.name else None
            barcode = meta.barcode if meta else None
            nm = offer.nm_id or ""
            append(upload, [brand, p.details.subject if p.details else None, (meta and meta.supplier) or sku,
                            int(nm) if nm.isdigit() and len(nm) <= 15 and not nm.startswith("0") else nm,
                            barcode, offer.plan_price, p.price, base if price is not None else None,
                            x["discount"], discount if price is not None else None, offer.coupon])
        else:
            append(upload, [p.market, sku, price, discount if price is not None else None])
        if r["price"] is not None:
            revenue += r["price"]
            priced += 1
        if r.get("profit") is not None:
            profit += r["profit"]
            margins += r["margin"]
            calculated += 1
        action = "Исключить" if price is None else "Исправить" if corrected else "Участвовать"
        append(decisions, [sku, p.name, p.market, action, reason, r["price"], r.get("profit"),
                           cents(r["margin"]) if r.get("margin") is not None else None,
                           safe, price, maximum, x["target"], mode["limit"] if mode["strict"] else None], fonts[int(bool(price))])
    decisions.auto_filter.ref = f"A1:M{count}"
    # Totals are outside the autofilter and use unrounded per-item margins.
    totals = ["Итого", f"Выручка · {priced} шт.", None, "Прибыль и маржа", f"{calculated} из {count-1}",
              revenue if priced else None, profit if calculated else None,
              cents(margins / calculated) if calculated else None] + [None] * 5
    cells = []
    for value in totals:
        cell = Cell(decisions, value=value)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="175B51")
        cell.alignment = Alignment(vertical="center")
        if isinstance(value, Decimal):
            cell.number_format = '#,##0.00'
        cells.append(cell)
    decisions.row_dimensions[count+1].height = 26
    decisions.append(cells)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()
