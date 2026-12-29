from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.schema import CreateSchema, DropSchema

import main
from database import settings

A = {"X-API-Key": "test-a"}
B = {"X-API-Key": "test-b"}
SUPPORT = {"X-API-Key": "test-support"}
ROW = dict(external_id="r1", client_ref="c1", kind="deposit",
           amount="10.20", currency="USD", effective_date="2024-01-01")


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(settings, "ledger_keys", {
        "test-a": ("a", "one", "write"), "test-b": ("b", "two", "write"),
        "test-support": ("a", "three", "read"),
    })
    schema = "test_" + uuid4().hex
    engine = main.engine.execution_options(schema_translate_map={None: schema})
    with engine.begin() as db:
        db.execute(CreateSchema(schema))
    monkeypatch.setattr(main, "engine", engine)
    try:
        with TestClient(main.app) as client:
            yield client
    finally:
        with engine.begin() as db:
            db.execute(DropSchema(schema, cascade=True))


def test_partial_batch(api):
    rows = [ROW, {}, None, dict(ROW, external_id="bad\x00id"), ROW, dict(ROW, amount="11"), dict(ROW, external_id="r2")]
    response = api.post("/transactions/bulk", headers=A, json=rows)
    assert [r["status"] for r in response.json()] == [
        "created", "invalid", "invalid", "invalid", "duplicate", "conflict", "created"
    ]
    assert api.post("/transactions", headers=B, json=ROW).json()["status"] == "created"


def test_bad_inputs(api):
    for change in [
        {"amount": "-1"}, {"amount": 0}, {"amount": "0.001"}, {"amount": 1.01},
        {"currency": "XYZ"}, {"effective_date": "2999-01-01"}, {"tenant": "b"},
        {"kind": "transfer"}, {"kind": "transfer", "destination": "c1"},
    ]:
        assert api.post("/transactions", headers=A, json=ROW | change).status_code == 422
    assert api.post("/transactions", json=ROW).status_code == 401
    assert api.post("/transactions", headers=SUPPORT, json=ROW).status_code == 403


def test_concurrent_retries(api):
    start = Barrier(6, timeout=10)

    def submit(_):
        start.wait()
        return api.post("/transactions", headers=A, json=ROW).json()

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(submit, range(6)))
    assert len({r["id"] for r in results}) == 1
    assert sum(r["status"] == "created" for r in results) == 1


def test_history_and_summary(api):
    rows = [ROW, dict(ROW, external_id="2", amount="0.10", kind="fee"),
            dict(ROW, external_id="3", kind="transfer", amount="2", destination="c2"),
            dict(ROW, external_id="4", kind="withdrawal", effective_date="2024-02-01"),
            dict(ROW, external_id="5", currency="EUR")]
    assert api.post("/transactions/bulk", headers=A, json=rows).is_success
    path = "/clients/c1/"
    assert api.get(path + "balance", headers=B).json() == {}
    assert api.get(path + "transactions", headers=B).json() == []
    assert api.get(path + "transactions", headers=SUPPORT).status_code == 403
    assert api.get(path + "balance", headers=SUPPORT).json() == {"USD": "-2.10", "EUR": "10.20"}
    assert api.get(path + "balance?as_of=2024-01-31", headers=A).json()["USD"] == "8.10"
    assert api.get("/clients/c2/balance", headers=A).json() == {"USD": "2.00"}
    report = api.get(path + "summary?year=2024&month=1", headers=A).json()
    assert report["USD"] == dict(inflows="10.20", fees="0.10", outflows="2.00", net_change="8.10")


def test_reversal_preserves_history(api):
    entry = api.post("/transactions", headers=A, json=ROW).json()["id"]
    url = f"/transactions/{entry}/reverse"
    payload = {"external_id": "undo"}
    assert api.post(url, headers=B, json=payload).status_code == 404
    undo = api.post(url, headers=A, json=payload).json()
    assert api.post(url, headers=A, json=payload).json()["status"] == "duplicate"
    assert api.post(url, headers=A, json={"external_id": "again"}).status_code == 409
    assert api.get("/clients/c1/balance", headers=A).json() == {"USD": "0.00"}
    history = api.get("/clients/c1/transactions", headers=A).json()
    assert [r["id"] for r in history] == [undo["id"], entry]
    assert history[0]["reversal_of"] == entry
    assert history[0]["actor"] == "one"


def test_transfer_reversal_retry_next_day(api, monkeypatch):
    from datetime import date
    transfer = dict(ROW, kind="transfer", destination="c2")
    entry = api.post("/transactions", headers=A, json=transfer).json()["id"]
    url = f"/transactions/{entry}/reverse"
    monkeypatch.setattr(main, "today", lambda: date(2024, 1, 2))
    assert api.post(url, headers=A, json={"external_id": "undo"}).json()["status"] == "created"
    monkeypatch.setattr(main, "today", lambda: date(2024, 1, 3))
    assert api.post(url, headers=A, json={"external_id": "undo"}).json()["status"] == "duplicate"
    for ref in ("c1", "c2"):
        assert api.get(f"/clients/{ref}/balance", headers=A).json() == {"USD": "0.00"}


def test_amount_boundaries_and_conflict(api):
    assert api.post("/transactions", headers=A, json=ROW).is_success
    for amount in ["1e9", "NaN", "1.000", "10000000000000000.00", "0.00"]:
        assert api.post("/transactions", headers=A, json=dict(ROW, amount=amount)).status_code == 422
    assert api.post("/transactions", headers=A, json=dict(ROW, amount="12")).status_code == 409
    assert api.get("/clients/c1/balance", headers=A).json() == {"USD": "10.20"}
