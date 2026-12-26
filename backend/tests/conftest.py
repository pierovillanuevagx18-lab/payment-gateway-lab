import os
import tempfile

# Set before the app is imported. CI points this at PostgreSQL instead.
os.environ.setdefault("PAY_DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
os.environ["PAY_BACKOFF_SECONDS"] = "0"

import pytest
from fastapi.testclient import TestClient

from app.db import Base, engine
from app.main import app


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def pay(client):
    def send(key="order-0001", **overrides):
        body = {
            "amount_cents": 12_990,
            "currency": "PEN",
            "description": "Order 1",
            "scenario": "approve",
        } | overrides
        return client.post("/payments", json=body, headers={"Idempotency-Key": key})

    return send
