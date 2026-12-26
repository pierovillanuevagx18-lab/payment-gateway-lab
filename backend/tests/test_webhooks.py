import json
import time

from app.config import settings
from app.webhooks import sign


def send(client, payment, secret=None, timestamp=None, **overrides):
    body = json.dumps(
        {
            "merchant_ref": payment["id"],
            "reference": "sim_webhook",
            "amount_cents": payment["amount_cents"],
            "currency": payment["currency"],
            "status": "approved",
        }
        | overrides
    ).encode()
    timestamp = timestamp or int(time.time())
    signature = sign(secret or settings.webhook_secret, timestamp, body)
    return client.post(
        "/webhooks/provider",
        content=body,
        headers={"X-Timestamp": str(timestamp), "X-Signature": signature},
    )


def test_webhook_settles_once_and_ignores_repeats(client, pay):
    payment = pay(scenario="lost_response").json()
    assert send(client, payment).json() == {"applied": True}
    assert send(client, payment).json() == {"applied": False}


def test_late_webhook_cannot_overwrite_a_final_status(client, pay):
    payment = pay().json()
    assert send(client, payment, status="declined").json() == {"applied": False}
    assert client.get(f"/payments/{payment['id']}").json()["status"] == "approved"


def test_wrong_signature_is_rejected(client, pay):
    payment = pay(scenario="lost_response").json()
    assert send(client, payment, secret="other").status_code == 401


def test_old_message_is_rejected(client, pay):
    payment = pay(scenario="lost_response").json()
    assert send(client, payment, timestamp=int(time.time()) - 3600).status_code == 401


def test_webhook_with_another_amount_is_rejected(client, pay):
    payment = pay(scenario="lost_response").json()
    assert send(client, payment, amount_cents=1).status_code == 409
    assert client.get(f"/payments/{payment['id']}").json()["status"] == "unknown"
