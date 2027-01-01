"""Reconcile against the local WB workbooks using independent column positions and integer cents."""
from decimal import Decimal
from pathlib import Path
from openpyxl import load_workbook
import pytest

from test_api import client, register


ROOT = Path(__file__).resolve().parents[1] / "test_wb"


def exports():
    result = {}
    sheets = {"goods": "расчет", "prices": "Отчёт по скидкам для акции", "fees": "Sheet1"}
    for f in ROOT.glob("*.xlsx"):
        if f.name.startswith("~$"):
            continue
        book = load_workbook(f, read_only=True, data_only=True)
        for k, sheet in sheets.items():
            if sheet in book.sheetnames:
                result[k] = (f, list(book[sheet].values))
        book.close()
    return result


@pytest.mark.skipif(not ROOT.is_dir(), reason="Private test_wb folder is not distributed")
def test_wb_snapshot(client):
    files = exports()
    assert len(files) == 3
    costs = files["goods"][1][1:]
    promo = files["prices"][1][2:]
    fees = {r[1]: r[2:] for r in files["fees"][1][1:]}
    register(client, "real-exports")
    payload = {}
    for kind, (f, rows) in files.items():
        payload[kind] = (f.name,f.read_bytes())
        meta = client.post("/api/products/import/inspect", data={"kind":kind},files={"file":payload[kind]}).json()
        assert meta["header_row"] == (2 if kind=="prices" else 1)
        assert not meta["needs_sku"]
    def upload():
        r = client.post("/api/products/import/batch",data={"market":"WB"},files=payload)
        assert r.status_code == 200,r.text[:300]
        return r.json()

    first = upload()
    print("New / updated / missing / tariffs:", first["added"], first["updated"],
          len(first["incomplete"]), first["category_matches"])
    data = client.get("/api/campaign").json()
    print("Dashboard:", data["counts"])
    items = {p["id"]:p for p in client.get("/api/products").json()}
    assert first["updated"]==0
    assert len(items)==first["added"]==1679
    assert len(data["lines"]) == len(promo)==433
    assert len(first["incomplete"])==8 and first["category_matches"]==433
    assert len({r["nm_id"] for r in data["lines"]})==433
    profit_total = 0
    count = dict(total=0,good=0,bad=0,missing=0,incomplete=0)
    for line,row in zip(data["lines"],promo,strict=True):
        count["total"] += 1
        assert line["nm_id"]==str(row[3])
        assert line["sku"]==row[2].replace(" ","")
        item = items[line["id"]]
        rate,shipping = fees[row[1]]
        assert row[5] == row[7]*(100-row[9])//100
        assert Decimal(line["price"]) == row[5]
        assert Decimal(item["logistics"]) == shipping
        assert Decimal(item["commission"]) == rate
        assert Decimal(item["details"]["discount"])==row[8]
        assert Decimal(line["discount"])==row[9]
        assert Decimal(line["base"])==row[7]
        matches = [r for r in costs if r[3]==row[3]] or [r for r in costs if str(r[2])==row[2]]
        if not matches and row[4]:
            matches = [r for r in costs if str(r[4])==row[4]]
        if not matches:
            assert line["status"]=="missing" and "profit" not in line
            count["missing"] += 1
            continue
        assert len(matches)==1
        cost = round(matches[0][5]*100)
        assert Decimal(item["cost"])*100 == cost
        profit = row[5]*(100-rate)-shipping*100-cost-(3*row[5]+1)//2
        profit_total += profit
        assert Decimal(str(line["profit"]))*100==profit
        assert abs(float(line["margin"]) - profit/row[5]) < 1e-8
        decision = "good" if profit>=row[5]*15 else "bad"
        assert line["status"] == decision
        count[decision]+=1
    assert profit_total == 9632495
    assert count==data["counts"]==dict(total=433,good=301,bad=124,missing=8,incomplete=0)
    from io import BytesIO
    for strict, size in [(False, 301), (True, 24)]:
        assert client.put("/api/desk/mode",json=dict(strict=strict,limit=15)).status_code==200
        audited = client.get("/api/campaign").json()
        assert audited["counts"]["good"]==size
        response = client.get("/api/desk/export.xlsx")
        assert response.status_code==200
        book = load_workbook(BytesIO(response.content), read_only=True)
        rows = list(book.worksheets[0].values)
        decisions = list(book["Решения"].values)[1:]
        assert decisions.pop()[0]=="Итого"
        assert rows[0]==files["prices"][1][1]
        assert len(decisions)==433 and len(rows)==434
        allowed = []
        for decision, line, row in zip(decisions, audited["lines"], promo, strict=True):
            if line["status"]=="missing":
                assert decision[3]=="Исключить" and decision[8] is None
                continue
            fee, shipping = fees[row[1]]
            cost = round(float(items[line["id"]]["cost"])*100)
            def unit(price):
                return price*(100-fee)-shipping*100-cost-(price*3+1)//2
            old = unit(row[6]*(100-row[8])//100)
            def eligible(price):
                return unit(price)>=price*15 and (not strict or unit(price)*100>=old*85)
            assert eligible(decision[8]) and not eligible(decision[8]-1)
            if eligible(row[5]):
                allowed.append(tuple(None if v=="" else v for v in row))
                assert decision[3]=="Участвовать" and decision[9]==row[5]
            else:
                assert decision[3]=="Исключить" and decision[9] is None
        assert [r for r in rows[1:] if r[7] is not None]==allowed
        assert all(r[9] is None for r in rows[1:] if r[7] is None)
        for category in ("good","bad","missing"):
            args=dict(promo_only=True,category=category)
            page=client.get("/api/desk",params=args).json()
            subset=load_workbook(BytesIO(client.get("/api/desk/export.xlsx",params=args).content),read_only=True)
            selected=list(subset.worksheets[0].values)[1:]
            analytics=list(subset["Решения"].values)
            assert len(selected)==page["found"]==page["counts"][category]
            assert len(analytics)==len(selected)+2 and analytics[-1][0]=="Итого"
            assert [str(r[3]) for r in selected]==[str(r["nm_id"]) for r in audited["lines"] if r["status"]==category]
            subset.close()
        book.close()
    client.put("/api/desk/mode",json=dict(strict=False,limit=15))
    repeated = upload()
    assert repeated["added"]==0 and repeated["updated"]==1679
    assert client.get("/api/campaign").json()["counts"]==count
    client.patch("/api/settings",json={"threshold":25})
    assert client.get("/api/campaign").json()["counts"]["good"] < count["good"]
    register(client, "another-owner")
    assert client.get("/api/campaign").json()["lines"]==[]


def test_floor_threshold_and_duplicate(client):
    register(client, "boundary")
    files = {
        "goods": ("goods.csv", "Артикул;Название;Себестоимость\nX;Товар;63,50".encode()),
        "prices": ("prices.csv", ("Артикул;Плановая цена для акции;Загружаемая цена для участия в акции;"
                                  "Загружаемая скидка для участия в акции\nX;100;129;22\nX;100;129;22").encode()),
        "fees": ("fees.csv", "Артикул;КВВ;Логистика\nX;10;10".encode()),
    }
    res = client.post("/api/products/import/batch", data={"market":"WB"},files=files)
    assert res.json()["duplicates"] == 1
    row, = client.get("/api/campaign").json()["lines"]
    assert row["status"]=="good" and Decimal(str(row["margin"]))==15
    client.patch("/api/settings",json={"threshold":15.01})
    assert client.get("/api/campaign").json()["counts"]["good"]==0
