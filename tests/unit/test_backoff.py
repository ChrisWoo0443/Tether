import random

import pytest

from app.backoff import backoff_base_seconds, compute_backoff_seconds


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        (0, 5),
        (1, 10),
        (2, 20),
        (3, 40),
        (4, 80),
        (5, 160),
        (6, 300),
        (7, 300),
        (12, 300),
    ],
)
def test_backoff_base_caps_at_300(attempt: int, expected: int) -> None:
    assert backoff_base_seconds(attempt) == expected


def test_backoff_rejects_negative_attempt() -> None:
    with pytest.raises(ValueError):
        backoff_base_seconds(-1)


def test_compute_backoff_adds_bounded_jitter() -> None:
    rng = random.Random(0)
    delay = compute_backoff_seconds(2, max_jitter_seconds=1.0, rng=rng)
    assert 20.0 <= delay <= 21.0


def test_compute_backoff_uses_explicit_jitter() -> None:
    assert compute_backoff_seconds(1, jitter_seconds=0.25) == 10.25


def test_compute_backoff_rejects_negative_jitter() -> None:
    with pytest.raises(ValueError):
        compute_backoff_seconds(1, jitter_seconds=-0.1)
