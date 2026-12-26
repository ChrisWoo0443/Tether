import hashlib
import hmac
import time


def sign_payload(secret: str, timestamp: int, body: bytes) -> str:
    """Return `t=<unix_ts>,v1=<hmac_sha256(secret, f"{ts}.{body}")>`."""
    signed = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def parse_signature_header(header: str) -> tuple[int, str]:
    parts: dict[str, str] = {}
    for item in header.split(","):
        if "=" not in item:
            raise ValueError("malformed signature header")
        key, value = item.split("=", 1)
        parts[key.strip()] = value.strip()
    if "t" not in parts or "v1" not in parts:
        raise ValueError("signature header missing t or v1")
    return int(parts["t"]), parts["v1"]


def verify_signature(
    secret: str,
    header: str,
    body: bytes,
    *,
    tolerance_seconds: int = 300,
    now: int | None = None,
) -> bool:
    try:
        timestamp, digest = parse_signature_header(header)
    except (ValueError, TypeError):
        return False
    current = int(time.time()) if now is None else now
    if abs(current - timestamp) > tolerance_seconds:
        return False
    expected = sign_payload(secret, timestamp, body)
    _, expected_digest = parse_signature_header(expected)
    return hmac.compare_digest(digest, expected_digest)
