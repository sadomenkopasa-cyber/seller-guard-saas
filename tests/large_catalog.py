"""Run explicitly with pytest -s tests/large_catalog.py. Uses the isolated test database."""
import time
from io import BytesIO
from zipfile import ZipFile
from test_api import client, register


def test_large_catalog(client):
    register(client, "large")
    n = 50000
    def csv(name, header, make):
        return name+".csv", (header+"\n"+"\n".join(make(i) for i in range(n))).encode()
    files = dict(
        goods=csv("goods","Артикул;Название;Себестоимость;Выкуп;Налог",
                  lambda i:f"X{i:05};Товар {i} {'т'*50};{300 if i%2 else 850};90;6"),
        prices=csv("prices","Артикул;Цена;Скидка продавца;Плановая скидка",
                   lambda i:f"X{i:05};1000;5;10"),
        fees=csv("fees","Артикул;КВВ;Логистика;Возврат",lambda i:f"X{i:05};12;30;20"))
    for run in range(2):
        t=time.perf_counter()
        response=client.post("/api/products/import/batch",files=files,data={"market":"WB"})
        print("import",run,round(time.perf_counter()-t,2),response.status_code,response.text[:160],flush=True)
        assert response.status_code==200
        assert response.json()["updated" if run else "added"]==n
    t=time.perf_counter()
    page=client.get("/api/desk?scope=campaign&page=1000").json()
    print("last page",round(time.perf_counter()-t,3),page["counts"],flush=True)
    assert page["page"]==1000 and len(page["items"])==50 and page["found"]==n
    assert page["counts"]["good"]==page["counts"]["bad"]==25000
    assert client.get("/api/desk?q=ТОВАР%2049999").json()["found"]==1
    assert client.get("/api/desk?category=bad&size=100").json()["found"]==25000
    body=dict(values=dict(tax=6,buyout=90,acquiring=1.5,ads=0,packaging=3,basis="seller",target=15),
              fields=["packaging"])
    assert client.patch("/api/desk/bulk",json=dict(body,selection=dict(scope="catalog",category="bad"))).json()["updated"]==25000
    body["values"]["packaging"]=7
    assert client.patch("/api/desk/bulk",json=body).json()["updated"]==n
    assert client.get("/api/desk?page=1000").json()["lines"][-1]["values"]["packaging"]==7
    t=time.perf_counter()
    xlsx=client.get("/api/desk/export.xlsx?scope=catalog")
    assert xlsx.status_code==200
    with ZipFile(BytesIO(xlsx.content)) as archive:
        assert archive.read("xl/worksheets/sheet2.xml").count(b"<row ")==n+2
    print("export",round(time.perf_counter()-t,2),len(xlsx.content),flush=True)
