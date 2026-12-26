"""Simulated payment provider.

It misbehaves on purpose, in the ways that make payment integrations hard. No network,
no card data and no real provider are involved.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from .models import ProviderCharge


class Scenario(StrEnum):
    APPROVE = "approve"
    DECLINE = "decline"
    # Fails with a 503 before charging, then recovers on the second attempt.
    FLAKY = "flaky"
    # Always fails before charging.
    OUTAGE = "outage"
    # Charges the customer, but every response is lost.
    LOST_RESPONSE = "lost_response"


class ProviderUnavailable(Exception):
    """The provider rejected the call before doing anything (HTTP 503)."""


class ProviderTimeout(Exception):
    """No response arrived. The charge may or may not exist."""


@dataclass(frozen=True)
class Charge:
    reference: str
    merchant_ref: str
    amount_cents: int
    currency: str
    approved: bool


class SimulatedProvider:
    def __init__(self, sessions: sessionmaker):
        self._sessions = sessions

    def charge(
        self,
        merchant_ref: str,
        amount_cents: int,
        currency: str,
        scenario: Scenario,
        attempt: int,
    ) -> Charge:
        if scenario is Scenario.OUTAGE or (scenario is Scenario.FLAKY and attempt == 1):
            raise ProviderUnavailable("503 from provider")

        charge = self._create_once(
            merchant_ref, amount_cents, currency, scenario is not Scenario.DECLINE
        )
        if scenario is Scenario.LOST_RESPONSE:
            raise ProviderTimeout("no response from provider")
        return charge

    def find(self, merchant_ref: str) -> Charge | None:
        with self._sessions() as session:
            row = session.scalar(
                select(ProviderCharge).where(
                    ProviderCharge.merchant_ref == merchant_ref
                )
            )
            return _to_charge(row) if row else None

    def _create_once(
        self, merchant_ref: str, amount_cents: int, currency: str, approved: bool
    ) -> Charge:
        """Like most real providers, one merchant reference maps to one charge."""
        if existing := self.find(merchant_ref):
            return existing
        with self._sessions() as session:
            row = ProviderCharge(
                reference=f"sim_{uuid.uuid4().hex[:16]}",
                merchant_ref=merchant_ref,
                amount_cents=amount_cents,
                currency=currency,
                status="approved" if approved else "declined",
            )
            session.add(row)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                return self.find(merchant_ref)
            return _to_charge(row)


def _to_charge(row: ProviderCharge) -> Charge:
    return Charge(
        row.reference,
        row.merchant_ref,
        row.amount_cents,
        row.currency,
        row.status == "approved",
    )
