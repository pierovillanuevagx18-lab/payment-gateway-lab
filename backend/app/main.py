from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import webhooks
from .config import settings
from .db import Base, SessionLocal, engine, get_session
from .models import Payment
from .provider import Charge, Scenario, SimulatedProvider
from .service import AmountMismatch, IdempotencyConflict, PaymentService


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Payment Gateway Lab", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "Idempotency-Key"],
    expose_headers=["Idempotent-Replayed"],
)


def get_service(session: Annotated[Session, Depends(get_session)]) -> PaymentService:
    return PaymentService(session, SimulatedProvider(SessionLocal))


Service = Annotated[PaymentService, Depends(get_service)]


class PaymentIn(BaseModel):
    # Money travels as integer cents. Floats lose money.
    amount_cents: int = Field(gt=0, le=100_000_000)
    currency: Literal["PEN", "USD"] = "PEN"
    description: str = Field(min_length=1, max_length=140)
    scenario: Scenario = Scenario.APPROVE


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    amount_cents: int
    currency: str
    description: str
    status: str
    provider_ref: str | None
    created_at: datetime


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    detail: str
    created_at: datetime


class EntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    account: str
    amount_cents: int
    currency: str


class PaymentDetail(PaymentOut):
    events: list[EventOut]
    entries: list[EntryOut]


class WebhookIn(BaseModel):
    merchant_ref: str
    reference: str = Field(max_length=40)
    amount_cents: int
    currency: str
    status: Literal["approved", "declined"]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/payments", status_code=201, response_model=PaymentDetail)
def create_payment(
    data: PaymentIn,
    response: Response,
    service: Service,
    idempotency_key: Annotated[str, Header(min_length=8, max_length=100)],
):
    try:
        payment, created = service.create(idempotency_key, **data.model_dump())
    except IdempotencyConflict:
        raise HTTPException(
            409, "Idempotency-Key was already used with a different request"
        ) from None
    if not created:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return payment


@app.get("/payments", response_model=list[PaymentOut])
def list_payments(service: Service, limit: int = 50):
    return service.session.scalars(
        select(Payment)
        .order_by(Payment.created_at.desc())
        .limit(max(1, min(limit, 100)))
    ).all()


@app.get("/payments/{payment_id}", response_model=PaymentDetail)
def get_payment(payment_id: str, service: Service):
    payment = service.session.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(404, "Payment not found")
    return payment


@app.post("/reconciliation")
def reconcile(service: Service) -> dict[str, int]:
    return service.reconcile()


@app.get("/ledger", response_model=list[EntryOut])
def ledger(service: Service):
    """Balance per account. For each currency, the total is always zero."""
    return service.balances()


async def raw_body(request: Request) -> bytes:
    return await request.body()


@app.post("/webhooks/provider")
def provider_webhook(
    body: Annotated[bytes, Depends(raw_body)],
    service: Service,
    x_timestamp: Annotated[str, Header()],
    x_signature: Annotated[str, Header()],
) -> dict[str, bool]:
    # Verify the raw bytes first; parse only what we trust.
    if not webhooks.is_valid(
        settings.webhook_secret,
        x_timestamp,
        body,
        x_signature,
        settings.webhook_tolerance_seconds,
    ):
        raise HTTPException(401, "Invalid signature")
    try:
        event = WebhookIn.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid payload") from None

    payment = service.session.get(Payment, event.merchant_ref)
    if payment is None:
        raise HTTPException(404, "Payment not found")
    charge = Charge(
        event.reference,
        event.merchant_ref,
        event.amount_cents,
        event.currency,
        event.status == "approved",
    )
    try:
        return {"applied": service.apply(payment, charge, "webhook")}
    except AmountMismatch:
        raise HTTPException(409, "Amount does not match the payment") from None
