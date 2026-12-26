import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now(UTC)


class Status(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"
    # The provider never confirmed the outcome: the customer may have been charged.
    UNKNOWN = "unknown"
    # The provider confirmed that no charge exists.
    FAILED = "failed"


FINAL = {Status.APPROVED, Status.DECLINED, Status.FAILED}


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    # The unique constraint, not application code, is what stops concurrent duplicates.
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    amount_cents: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    description: Mapped[str] = mapped_column(String(140))
    status: Mapped[str] = mapped_column(String(12), default=Status.PENDING, index=True)
    provider_ref: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now, onupdate=now
    )
    events: Mapped[list["PaymentEvent"]] = relationship(
        order_by="PaymentEvent.id", cascade="all, delete-orphan"
    )
    entries: Mapped[list["LedgerEntry"]] = relationship(
        order_by="LedgerEntry.id", cascade="all, delete-orphan"
    )


class PaymentEvent(Base):
    """Append-only trail: every attempt, webhook and correction for a payment."""

    __tablename__ = "payment_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    detail: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Account(StrEnum):
    # What the provider owes us, and what we owe the merchant.
    PROVIDER_RECEIVABLE = "provider_receivable"
    MERCHANT_PAYABLE = "merchant_payable"


class LedgerEntry(Base):
    """Double-entry bookkeeping: the entries of a payment always add up to zero."""

    __tablename__ = "ledger_entries"
    # A second posting for the same payment is impossible, even with a bug above.
    __table_args__ = (UniqueConstraint("payment_id", "account"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"))
    account: Mapped[str] = mapped_column(String(24), index=True)
    amount_cents: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))


class ProviderCharge(Base):
    """Ledger of the *simulated* provider. The payment service never reads this table
    directly; it goes through the provider client, as it would with a real API."""

    __tablename__ = "sim_provider_charges"

    reference: Mapped[str] = mapped_column(String(40), primary_key=True)
    merchant_ref: Mapped[str] = mapped_column(String(36), unique=True)
    amount_cents: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(12))
