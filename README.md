# Payment Gateway Lab

[![CI](https://github.com/pierovillanuevagx18-lab/payment-gateway-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/pierovillanuevagx18-lab/payment-gateway-lab/actions/workflows/ci.yml)

A payment API built to survive a provider that misbehaves: it retries, times out, answers twice or charges without telling you. You pick the failure, and the API makes sure the customer is never charged twice.

**Stack:** Python, FastAPI, SQLAlchemy, PostgreSQL, React, TypeScript, Docker, GitHub Actions.

![Panel showing a payment whose response was lost](docs/panel.png)

> The provider is simulated. The project handles no card data and no real money.

## The problem

A payment request times out. Was the customer charged? If you report a failure, they pay again. If you report success, you may ship for free. This project treats that case as a status of its own, `unknown`, and settles it by asking the provider.

## How it works

| Risk | Defense | Code |
|---|---|---|
| The customer clicks twice, or the client retries | `Idempotency-Key` with a unique constraint in the database. The second call gets the original payment | `service.py`, `create` |
| A key is reused with a different amount | Request fingerprint, answered with 409 | `service.py`, `create` |
| The provider is briefly down | Up to 3 attempts with exponential backoff, under one merchant reference | `service.py`, `_charge` |
| The charge happens but the response is lost | `unknown` status, then reconciliation | `service.py`, `reconcile` |
| The process dies in the middle of a charge | The payment is saved before calling the provider, so reconciliation finds it | `service.py`, `create` |
| A forged or replayed webhook | HMAC-SHA256 over timestamp and body, with a 5 minute window | `webhooks.py` |
| A webhook and a reconciliation run together | The status changes in a conditional `UPDATE`, so only one wins | `service.py`, `_transition` |
| The provider reports another amount | The payment is flagged and not settled | `service.py`, `apply` |

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> approved: provider confirms
    pending --> declined: provider rejects
    pending --> failed: never reached the provider
    pending --> unknown: response lost
    unknown --> approved: webhook or reconciliation
    unknown --> declined: webhook or reconciliation
    unknown --> failed: provider has no charge
```

## Run it

With Docker:

```bash
docker compose up --build
```

Open the panel at http://localhost:5173 and the API docs at http://localhost:8000/docs.

Without Docker, using SQLite:

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload

# In another terminal
cd frontend
npm install
npm run dev
```

## Try the interesting case

1. Choose **Charges, but the response is lost** and press **Pay**. The payment ends as `unknown`.
2. Press **Send the last request again**. You get the same payment, and no second charge.
3. Press **Run reconciliation**. The payment becomes `approved`.

## Tests

```bash
cd backend && pytest
cd frontend && npm test
```

The backend suite runs on SQLite and PostgreSQL in CI. It includes eight simultaneous requests with the same key, which must produce exactly one charge.

## Decisions and limits

- **Money is stored in integer cents.** The panel parses the text directly, so amounts never pass through a float.
- **Retries run inside the request.** That keeps the demo easy to follow. Under real traffic I would move them to a queue.
- **Reconciliation starts from a button.** In production it would run on a schedule, and it would wait before marking a payment as `failed`, because some providers take time to list a charge.
- **There is no authentication.** Do not expose this API as it is.
- **Tables are created on startup.** A long-lived project would use migrations.

## AI-assisted development

I built this project with Claude as a coding agent. The code, tests and documentation were generated with it, and the automated tests above check the behavior.

## Resumen en español

API de pagos con un proveedor simulado que falla a propósito. Evita cobros duplicados con claves de idempotencia, reintenta con espera creciente, valida webhooks firmados y concilia los pagos cuya respuesta se perdió. Incluye un panel en React, pruebas automáticas y Docker.
