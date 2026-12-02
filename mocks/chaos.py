"""Switchable misbehavior for the mock networks.

CHAOS=off     everything works perfectly (used by tests)
CHAOS=normal  occasional failures, like real networks (the default)
CHAOS=high    frequent failures, to watch the pipeline cope
"""

import os
import random

LEVEL = os.environ.get("CHAOS", "normal").lower()
_SCALE = {"off": 0.0, "normal": 1.0, "high": 3.0}.get(LEVEL, 1.0)


def chance(base_probability: float) -> bool:
    """True with base_probability (scaled by the chaos level, capped at 90%)."""
    return random.random() < min(base_probability * _SCALE, 0.9)


def enabled() -> bool:
    return _SCALE > 0
