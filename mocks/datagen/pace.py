"""Turns "about N per day" into how many events happen in one tick, so the
live world moves at the same pace as the generated history."""

DAY_SECONDS = 86400


def expected(per_day: float, seconds: float, speed: float) -> float:
    return per_day * speed * seconds / DAY_SECONDS


def count(rng, per_day: float, seconds: float, speed: float = 1.0) -> int:
    """How many arrivals this tick: the whole part of the expected number,
    plus one more with probability equal to the fraction left over."""
    value = expected(per_day, seconds, speed)
    whole = int(value)
    return whole + (1 if rng.random() < value - whole else 0)


def happens(rng, per_day: float, seconds: float, speed: float = 1.0) -> bool:
    """Whether a once-in-a-while event happens this tick."""
    return rng.random() < min(1.0, expected(per_day, seconds, speed))
