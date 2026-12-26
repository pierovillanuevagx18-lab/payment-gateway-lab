import hashlib
import json
import time
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .models import FINAL, Payment, PaymentEvent, Status, now
from .provider import (
    Charge,
    ProviderTimeout,
    ProviderUnavailable,
    Scenario,
    SimulatedProvider,
)


class IdempotencyConflict(Exception):
    """The same key was reused with a different request."""


class AmountMismatch(Exception):
    """The provider reports a different amount or currency than ours."""


def fingerprint(**fields) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


class PaymentService:
    def __init__(
        self,
        session: Session,
        provider: SimulatedProvider,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.session = session
        self.provider = provider
        self.sleep = sleep

    def create(
        self,
        key: str,
        amount_cents: int,
        currency: str,
        description: str,
        scenario: Scenario,
    ) -> tuple[Payment, bool]:
        """Returns the payment and whether this call created it."""
        request_hash = fingerprint(
            amount_cents=amount_cents,
            currency=currency,
            description=description,
            scenario=scenario,
        )
        payment = Payment(
            idempotency_key=key,
            request_hash=request_hash,
            amount_cents=amount_cents,
            currency=currency,
            description=description,
        )
        self.session.add(payment)
        try:
            # Persist the intent BEFORE calling the provider. If the process dies
            # mid-call, reconciliation still has a row to investigate.
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            existing = self.session.scalar(
                select(Payment).where(Payment.idempotency_key == key)
            )
            if existing is None:
                raise
            if existing.request_hash != request_hash:
                raise IdempotencyConflict from None
            return existing, False

        self._charge(payment, scenario)
        return payment, True

    def _charge(self, payment: Payment, scenario: Scenario) -> None:
        may_have_charged = False
        for attempt in range(1, settings.max_attempts + 1):
            try:
                charge = self.provider.charge(
                    payment.id,
                    payment.amount_cents,
                    payment.currency,
                    scenario,
                    attempt,
                )
            except ProviderUnavailable as error:
                self._log(payment, "attempt", f"Attempt {attempt}: {error}")
            except ProviderTimeout as error:
                may_have_charged = True
                self._log(payment, "attempt", f"Attempt {attempt}: {error}")
            else:
                self._log(payment, "attempt", f"Attempt {attempt}: provider answered")
                self.apply(payment, charge, "charge")
                return
            self.session.commit()
            if attempt < settings.max_attempts:
                self.sleep(settings.backoff_seconds * 2 ** (attempt - 1))

        # A timeout is not a failure. Reporting it as one invites a second payment.
        if may_have_charged:
            self._transition(payment, Status.UNKNOWN, None, "charge")
        else:
            self._transition(payment, Status.FAILED, None, "charge")

    def apply(self, payment: Payment, charge: Charge, source: str) -> bool:
        """Applies the provider's outcome. Safe to call more than once."""
        if (charge.amount_cents, charge.currency) != (
            payment.amount_cents,
            payment.currency,
        ):
            self._log(payment, "mismatch", f"{source}: provider amount differs")
            self.session.commit()
            raise AmountMismatch
        status = Status.APPROVED if charge.approved else Status.DECLINED
        return self._transition(payment, status, charge.reference, source)

    def _transition(
        self, payment: Payment, status: Status, reference: str | None, source: str
    ) -> bool:
        """Moves a payment only if it is not final yet.

        The check lives in the UPDATE, so a webhook and a reconciliation running at the
        same time cannot both win.
        """
        self.session.flush()
        result = self.session.execute(
            update(Payment)
            .where(Payment.id == payment.id, Payment.status.not_in(FINAL))
            .values(status=status, provider_ref=reference, updated_at=now())
            .execution_options(synchronize_session=False)
        )
        changed = result.rowcount == 1
        if changed:
            self._log(payment, "status", f"{source}: {status}")
        self.session.commit()
        self.session.refresh(payment)
        return changed

    def reconcile(
        self, stale_after: timedelta = timedelta(minutes=1)
    ) -> dict[str, int]:
        """Settles payments with no confirmed outcome by asking the provider."""
        pending = self.session.scalars(
            select(Payment).where(
                (Payment.status == Status.UNKNOWN)
                | (
                    (Payment.status == Status.PENDING)
                    & (Payment.created_at < now() - stale_after)
                )
            )
        ).all()
        summary = {"checked": len(pending), "settled": 0, "mismatched": 0}
        for payment in pending:
            charge = self.provider.find(payment.id)
            if charge is None:
                changed = self._transition(
                    payment, Status.FAILED, None, "reconciliation"
                )
            else:
                try:
                    changed = self.apply(payment, charge, "reconciliation")
                except AmountMismatch:
                    summary["mismatched"] += 1
                    continue
            summary["settled"] += changed
        return summary

    def _log(self, payment: Payment, kind: str, detail: str) -> None:
        self.session.add(PaymentEvent(payment_id=payment.id, kind=kind, detail=detail))
