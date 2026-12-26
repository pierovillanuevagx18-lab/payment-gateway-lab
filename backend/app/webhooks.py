import hashlib
import hmac
import time


def sign(secret: str, timestamp: int, body: bytes) -> str:
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def is_valid(
    secret: str, timestamp: str, body: bytes, signature: str, tolerance: int
) -> bool:
    """Checks the signature and rejects old messages, which limits replays."""
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - sent_at) > tolerance:
        return False
    expected = sign(secret, sent_at, body)
    return hmac.compare_digest(expected.encode(), signature.encode())
