from app.signing import parse_signature_header, sign_payload, verify_signature


def test_sign_payload_format_and_stability() -> None:
    body = b'{"id":"evt_1"}'
    header = sign_payload("whsec_test", 1_700_000_000, body)
    timestamp, digest = parse_signature_header(header)
    assert timestamp == 1_700_000_000
    assert header.startswith("t=1700000000,v1=")
    assert len(digest) == 64
    assert sign_payload("whsec_test", 1_700_000_000, body) == header


def test_sign_payload_changes_with_secret_body_or_timestamp() -> None:
    body = b'{"ok":true}'
    base = sign_payload("secret-a", 100, body)
    assert sign_payload("secret-b", 100, body) != base
    assert sign_payload("secret-a", 101, body) != base
    assert sign_payload("secret-a", 100, b'{"ok":false}') != base


def test_verify_signature_accepts_valid_header() -> None:
    body = b'{"hello":"world"}'
    header = sign_payload("super-secret", 1_700_000_100, body)
    assert verify_signature("super-secret", header, body, now=1_700_000_100)


def test_verify_signature_rejects_tampering_and_expiry() -> None:
    body = b'{"hello":"world"}'
    header = sign_payload("super-secret", 1_700_000_100, body)
    assert not verify_signature("wrong-secret", header, body, now=1_700_000_100)
    assert not verify_signature("super-secret", header, b'{"hello":"mars"}', now=1_700_000_100)
    assert not verify_signature(
        "super-secret",
        header,
        body,
        now=1_700_000_100 + 301,
        tolerance_seconds=300,
    )
    assert not verify_signature("super-secret", "not-a-signature", body, now=1_700_000_100)
