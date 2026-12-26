"""What must be true when something breaks in the middle of a change."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import LedgerEntry, Payment, PaymentEvent
from app.provider import Scenario, SimulatedProvider
from app.service import PaymentService


def service(session) -> PaymentService:
    return PaymentService(session, SimulatedProvider(SessionLocal), lambda _: None)


def count(model, **filters) -> int:
    with SessionLocal() as session:
        return session.scalar(
            select(func.count()).select_from(model).filter_by(**filters)
        )


def test_an_approved_payment_posts_balanced_entries(client, pay):
    entries = pay().json()["entries"]
    assert [(e["account"], e["amount_cents"]) for e in entries] == [
        ("provider_receivable", 12_990),
        ("merchant_payable", -12_990),
    ]


@pytest.mark.parametrize("scenario", ["decline", "outage", "lost_response"])
def test_unconfirmed_money_never_reaches_the_ledger(client, pay, scenario):
    assert pay(scenario=scenario).json()["entries"] == []
    assert client.get("/ledger").json() == []


def test_if_the_ledger_fails_nothing_is_saved(client, monkeypatch):
    """Status, event and entries are one unit: a crash leaves none of them."""
    original = PaymentService._post_to_ledger

    def post_then_crash(self, payment):
        original(self, payment)
        self.session.flush()  # The rows are already in the database...
        raise RuntimeError("crash before commit")

    monkeypatch.setattr(PaymentService, "_post_to_ledger", post_then_crash)
    with SessionLocal() as session, pytest.raises(RuntimeError):
        service(session).create("order-0001", 500, "PEN", "Order", Scenario.APPROVE)

    # ...and the rollback removed them, together with the new status.
    assert count(LedgerEntry) == 0
    assert count(PaymentEvent, kind="status") == 0
    assert count(Payment, status="pending") == 1

    # The charge exists at the provider, so it can still be settled afterwards.
    monkeypatch.undo()
    with SessionLocal() as session:
        payment = session.scalar(select(Payment))
        charge = SimulatedProvider(SessionLocal).find(payment.id)
        assert service(session).apply(payment, charge, "recovery") is True
    assert count(Payment, status="approved") == 1
    assert count(LedgerEntry) == 2


def test_settling_concurrently_posts_to_the_ledger_once(client, pay):
    payment_id = pay(scenario="lost_response").json()["id"]

    def settle(_):
        with SessionLocal() as session:
            payment = session.get(Payment, payment_id)
            charge = SimulatedProvider(SessionLocal).find(payment_id)
            return service(session).apply(payment, charge, "race")

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(settle, range(6)))
    assert results.count(True) == 1
    assert count(LedgerEntry, payment_id=payment_id) == 2


def test_no_transaction_is_open_while_the_provider_answers(client):
    seen = []
    with SessionLocal() as session:
        payments = service(session)
        real_charge = payments.provider.charge

        def spy(*args):
            seen.append(session.in_transaction())
            return real_charge(*args)

        payments.provider.charge = spy
        payments.create("order-0001", 500, "PEN", "Order", Scenario.FLAKY)
    assert seen == [False, False]


def test_every_currency_in_the_ledger_adds_up_to_zero(client, pay):
    pay("order-0001")
    pay("order-0002", currency="USD", amount_cents=2_000)
    pay("order-0003", scenario="lost_response")
    client.post("/reconciliation")
    totals = {}
    for row in client.get("/ledger").json():
        totals[row["currency"]] = totals.get(row["currency"], 0) + row["amount_cents"]
    assert totals == {"PEN": 0, "USD": 0}
