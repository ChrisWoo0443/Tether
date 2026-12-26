import random


def backoff_base_seconds(attempt: int) -> float:
    """Exponential backoff capped at 300s: min(5 * 2^attempt, 300)."""
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    return float(min(5 * (2**attempt), 300))


def compute_backoff_seconds(
    attempt: int,
    *,
    jitter_seconds: float | None = None,
    max_jitter_seconds: float = 1.0,
    rng: random.Random | None = None,
) -> float:
    """Backoff delay after a failed attempt, plus non-negative jitter."""
    base = backoff_base_seconds(attempt)
    if jitter_seconds is None:
        source = rng if rng is not None else random
        jitter_seconds = source.uniform(0.0, max_jitter_seconds)
    if jitter_seconds < 0:
        raise ValueError("jitter must be >= 0")
    return base + jitter_seconds
