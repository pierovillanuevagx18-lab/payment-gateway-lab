import hashlib
import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .models import FINAL, Account, LedgerEntry, Payment, PaymentEvent, Status, now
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
    """Every database change happens inside `transaction()`: all of it or none of it.

    No transaction stays open while we call the provider or wait to retry. That would
    hold locks and a connection for as long as someone else's API takes to answer.
    """

    def __init__(
        self,
        session: Session,
        provider: SimulatedProvider,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.session = session
        self.provider = provider
        self.sleep = sleep

    @contextmanager
    def transaction(self) -> Iterator[None]:
        try:
            yield
            self.session.commit()
        except BaseException:
            self.session.rollback()
            raise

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
        try:
            # Transaction 1: persist the intent BEFORE calling the provider. If the
            # process dies mid-call, reconciliation still has a row to investigate.
            with self.transaction():
                self.session.add(payment)
        except IntegrityError:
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
            except (ProviderUnavailable, ProviderTimeout) as error:
                may_have_charged |= isinstance(error, ProviderTimeout)
                with self.transaction():
                    self._log(payment, "attempt", f"Attempt {attempt}: {error}")
            else:
                with self.transaction():
                    self._log(
                        payment, "attempt", f"Attempt {attempt}: provider answered"
                    )
                self.apply(payment, charge, "charge")
                return
            if attempt < settings.max_attempts:
                self.sleep(settings.backoff_seconds * 2 ** (attempt - 1))

        # A timeout is not a failure. Reporting it as one invites a second payment.
        status = Status.UNKNOWN if may_have_charged else Status.FAILED
        self._transition(payment, status, None, "charge")

    def apply(self, payment: Payment, charge: Charge, source: str) -> bool:
        """Applies the provider's outcome. Safe to call more than once."""
        if (charge.amount_cents, charge.currency) != (
            payment.amount_cents,
            payment.currency,
        ):
            with self.transaction():
                self._log(payment, "mismatch", f"{source}: provider amount differs")
            raise AmountMismatch
        status = Status.APPROVED if charge.approved else Status.DECLINED
        return self._transition(payment, status, charge.reference, source)

    def _transition(
        self, payment: Payment, status: Status, reference: str | None, source: str
    ) -> bool:
        """Moves a payment only if it is not final yet.

        Status, audit event and ledger entries commit together. If any of them fails,
        none is saved and the payment can be settled again later.

        The check lives in the UPDATE, so a webhook and a reconciliation running at the
        same time cannot both win: the row lock makes the second one wait, and then it
        finds a final status.
        """
        with self.transaction():
            result = self.session.execute(
                update(Payment)
                .where(Payment.id == payment.id, Payment.status.not_in(FINAL))
                .values(status=status, provider_ref=reference, updated_at=now())
                .execution_options(synchronize_session=False)
            )
            changed = result.rowcount == 1
            if changed:
                self._log(payment, "status", f"{source}: {status}")
                if status is Status.APPROVED:
                    self._post_to_ledger(payment)
        self.session.refresh(payment)
        return changed

    def _post_to_ledger(self, payment: Payment) -> None:
        for account, sign in (
            (Account.PROVIDER_RECEIVABLE, 1),
            (Account.MERCHANT_PAYABLE, -1),
        ):
            self.session.add(
                LedgerEntry(
                    payment_id=payment.id,
                    account=account,
                    amount_cents=sign * payment.amount_cents,
                    currency=payment.currency,
                )
            )

    def balances(self) -> list[dict]:
        rows = self.session.execute(
            select(
                LedgerEntry.account,
                LedgerEntry.currency,
                func.sum(LedgerEntry.amount_cents),
            )
            .group_by(LedgerEntry.account, LedgerEntry.currency)
            .order_by(LedgerEntry.currency, LedgerEntry.account)
        )
        return [
            {"account": account, "currency": currency, "amount_cents": int(total)}
            for account, currency, total in rows
        ]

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
