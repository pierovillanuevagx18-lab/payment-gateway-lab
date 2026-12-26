from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Payment, ProviderCharge, now
from app.provider import Scenario, SimulatedProvider
from app.service import PaymentService


def charges() -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(ProviderCharge))


@pytest.mark.parametrize(
    ("scenario", "status", "expected_charges"),
    [
        ("approve", "approved", 1),
        ("decline", "declined", 1),
        ("flaky", "approved", 1),
        ("outage", "failed", 0),
        ("lost_response", "unknown", 1),
    ],
)
def test_each_scenario_ends_in_the_right_status(
    pay, scenario, status, expected_charges
):
    response = pay(scenario=scenario)
    assert response.status_code == 201
    assert response.json()["status"] == status
    assert charges() == expected_charges


def test_same_key_replays_instead_of_charging_again(pay):
    first, second = pay(), pay()
    assert second.status_code == 200
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.json()["id"] == first.json()["id"]
    assert charges() == 1


def test_same_key_with_another_amount_is_rejected(pay):
    pay()
    assert pay(amount_cents=1).status_code == 409
    assert charges() == 1


def test_concurrent_duplicates_create_one_charge(pay):
    with ThreadPoolExecutor(8) as pool:
        responses = list(pool.map(lambda _: pay(), range(8)))
    assert sorted(r.status_code for r in responses) == [200] * 7 + [201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert charges() == 1


def test_reconciliation_recovers_a_lost_response(client, pay):
    payment_id = pay(scenario="lost_response").json()["id"]
    assert client.post("/reconciliation").json() == {
        "checked": 1,
        "settled": 1,
        "mismatched": 0,
    }
    assert client.get(f"/payments/{payment_id}").json()["status"] == "approved"
    assert client.post("/reconciliation").json()["checked"] == 0
    assert charges() == 1


def test_reconciliation_closes_a_payment_the_provider_never_saw(client):
    """The process died between saving the intent and calling the provider."""
    with SessionLocal() as session:
        orphan = Payment(
            idempotency_key="crashed-1",
            request_hash="x",
            amount_cents=500,
            currency="PEN",
            description="Crash",
            created_at=now() - timedelta(minutes=5),
        )
        session.add(orphan)
        session.commit()
        payment_id = orphan.id
    client.post("/reconciliation")
    assert client.get(f"/payments/{payment_id}").json()["status"] == "failed"


def test_reconciliation_leaves_in_flight_payments_alone(client):
    with SessionLocal() as session:
        session.add(
            Payment(
                idempotency_key="in-flight",
                request_hash="x",
                amount_cents=500,
                currency="PEN",
                description="Now",
            )
        )
        session.commit()
    assert client.post("/reconciliation").json()["checked"] == 0


def test_amount_mismatch_is_flagged_and_not_settled(client, pay):
    payment_id = pay(scenario="lost_response").json()["id"]
    with SessionLocal() as session:
        session.scalar(select(ProviderCharge)).amount_cents = 1
        session.commit()
    assert client.post("/reconciliation").json()["mismatched"] == 1
    payment = client.get(f"/payments/{payment_id}").json()
    assert payment["status"] == "unknown"
    assert payment["events"][-1]["kind"] == "mismatch"


def test_retries_back_off_exponentially(client, monkeypatch):
    monkeypatch.setattr("app.service.settings.backoff_seconds", 0.2)
    waits = []
    with SessionLocal() as session:
        service = PaymentService(session, SimulatedProvider(SessionLocal), waits.append)
        service.create("order-0001", 100, "PEN", "Order", Scenario.OUTAGE)
    assert waits == [0.2, 0.4]


@pytest.mark.parametrize("amount", [0, -5, 10.5])
def test_invalid_amounts_are_rejected(pay, amount):
    assert pay(amount_cents=amount).status_code == 422


def test_idempotency_key_is_required(client):
    body = {"amount_cents": 100, "description": "No key"}
    assert client.post("/payments", json=body).status_code == 422
