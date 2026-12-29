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
    rows = [ROW, {}, None, ROW, dict(ROW, amount="11"), dict(ROW, external_id="r2")]
    response = api.post("/transactions/bulk", headers=A, json=rows)
    assert [r["status"] for r in response.json()] == [
        "created", "invalid", "invalid", "duplicate", "conflict", "created"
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
