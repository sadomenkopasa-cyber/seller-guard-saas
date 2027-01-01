"""Resource budgets for the shared product and sales readers."""
import csv
from io import StringIO
from pathlib import PurePosixPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from fastapi import HTTPException

MB = 1024**2
UNPACKED = 256 * MB
MAX_RATIO = 200
MAX_PARTS = 2048
MAX_FIELDS = 256
MAX_TEXT = 32767


def reject_large():
    raise HTTPException(413, "Слишком сложная таблица. Разделите файл или сохраните данные в CSV.")


def check_excel(stream):
    stream.seek(0)
    if stream.read(4) != b"PK\x03\x04":
        raise HTTPException(422, "Содержимое не соответствует XLSX")
    with ZipFile(stream) as book:
        parts = book.infolist()
        if len(parts) > MAX_PARTS or sum(p.file_size for p in parts) > UNPACKED:
            reject_large()
        names = {p.filename for p in parts}
        if len(names) != len(parts) or not {"[Content_Types].xml", "xl/workbook.xml"} <= names:
            raise HTTPException(422, "Неверная структура XLSX")
        if sum(n.startswith("xl/worksheets/") and n.endswith(".xml") for n in names) > 64:
            reject_large()
        total = 0
        for part in parts:
            path = PurePosixPath(part.filename)
            if (part.flag_bits & 1 or path.is_absolute() or ".." in path.parts
                    or "\\" in part.filename or part.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
                    or path.name.lower() == "vbaproject.bin"):
                raise HTTPException(422, "Выберите обычную книгу XLSX без макросов и пароля")
            if part.file_size > MAX_RATIO * max(part.compress_size, 1):
                reject_large()
            is_sheet = part.filename.startswith("xl/worksheets/")
            if not is_sheet and part.file_size > (32 if part.filename=="xl/sharedStrings.xml" else 8)*MB:
                reject_large()
            # Bound actual decompression and verify CRC, including shared strings and styles.
            with book.open(part) as src:
                tail = b""
                while block := src.read(128 * 1024):
                    total += len(block)
                    if total > UNPACKED:
                        reject_large()
                    if part.filename.lower().endswith((".xml",".rels")):
                        xml = tail + block.replace(b"\0", b"")  # UTF-16 metadata is valid in Excel.
                        if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                            raise HTTPException(422, "Загрузите XLSX без XML-объявлений DTD и сущностей")
                        tail = xml[-12:]
    stream.seek(0)


def csv_lines(text):
    while line := text.readline(262145):
        if len(line) > 262144:
            reject_large()
        if any(c in line for c in ("\0", "\x01", "\x02", "\x03", "\x04", "\x1a")):
            raise HTTPException(422, "Ожидается текстовый CSV")
        yield line


def checked_rows(rows):
    # Budget expanded values as shared strings can be referenced repeatedly.
    work = 0
    for row in rows:
        if len(row) > MAX_FIELDS:
            reject_large()
        work += 128 + 16 * len(row)
        for value in row:
            if isinstance(value, str):
                if len(value) > MAX_TEXT:
                    reject_large()
                work += len(value) * 2
        if work > UNPACKED:
            reject_large()
        yield row


def formula_prefix(value):
    return isinstance(value, str) and (value.startswith(("\t", "\r", "\n"))
        or value.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")))


def csv_template(rows):
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    for row in rows:
        writer.writerow(["'" + v if formula_prefix(v) else v for v in row])
    return "\ufeff" + output.getvalue()
