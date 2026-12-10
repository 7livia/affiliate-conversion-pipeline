"""The clicks our comparison sites send to advertisers, shared by every mock.

Clicks are deterministic: click number n for a brand happens at a fixed time
and has a fixed ID. So the tracker and every network can agree on which
clicks exist without sharing any state, even though they run in separate
containers and keep generating new data.

Networks report conversions on real clicks from here, apart from a few
deliberately broken ones (a click ID cut short, as CRMs sometimes do) that
reconciliation should catch.
"""

import hashlib
import math
from datetime import datetime, timedelta, timezone

EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)
OUR_PREFIX = "7f"

CLICKS_PER_DAY = {
    "SunForge Solar": 70, "Brightroof": 60, "Helio Homes": 55, "Kestrel Energy": 50,
    "Lingola": 90, "Parlo": 70, "Forkful": 80, "Greenbasket": 65, "Hearth & Ladle": 85,
}
VERTICAL = {
    "SunForge Solar": "solar", "Brightroof": "solar", "Helio Homes": "solar",
    "Kestrel Energy": "solar", "Lingola": "language", "Parlo": "language",
    "Forkful": "meal-kits", "Greenbasket": "meal-kits", "Hearth & Ladle": "meal-kits",
}
LANDING = {"solar": "/best-solar-installers", "language": "/best-language-apps",
           "meal-kits": "/meal-kit-delivery-uk"}
CAMPAIGNS = ["Brand terms", "Generic", "Comparison", "Competitor"]
# How far back a conversion's click can be (a sale days after the click).
MAX_CLICK_AGE = timedelta(days=3)
CUT_SHORT_RATE = 0.01


def _gap(brand: str) -> float:
    return 86400 / CLICKS_PER_DAY[brand]


def _hash(brand: str, i: int) -> bytes:
    return hashlib.sha256(f"{brand}|{i}".encode()).digest()


def index_at(brand: str, when: datetime) -> int:
    """Index of the last click slot that started at or before `when`."""
    return math.floor((when - EPOCH).total_seconds() / _gap(brand))


def click_id(brand: str, i: int) -> str:
    return OUR_PREFIX + _hash(brand, i).hex()[:14]


def click(brand: str, i: int) -> dict:
    """Everything the tracker knows about one click."""
    h = _hash(brand, i)
    gap = _gap(brand)
    when = EPOCH + timedelta(seconds=i * gap + (h[8] / 256) * gap)
    google = h[9] < 180          # about 70% Google, 30% Microsoft (Bing)
    vertical = VERTICAL[brand]
    return {
        "click_id": click_id(brand, i),
        "clicked_at": when,
        "brand": brand,
        "traffic_source": "Google" if google else "Bing",
        "gclid": ("Cj0KCQiA" + h[10:24].hex()) if google else None,
        "msclkid": None if google else h[10:26].hex(),
        "campaign": f"{vertical.replace('-', ' ').title()} · {CAMPAIGNS[h[26] % 4]}",
        "landing_page": LANDING[vertical],
        "device": "mobile" if h[27] < 150 else "desktop",
    }


def clicks_between(brand: str, start: datetime, end: datetime) -> list[dict]:
    """All of a brand's clicks with start <= clicked_at < end."""
    out = []
    for i in range(index_at(brand, start), index_at(brand, end) + 1):
        c = click(brand, i)
        if start <= c["clicked_at"] < end:
            out.append(c)
    return out


def pick(brand: str, when: datetime, rng) -> str:
    """A real click for a conversion at `when`: one from the few days before."""
    last = index_at(brand, when) - 1
    first = index_at(brand, when - MAX_CLICK_AGE)
    return click_id(brand, rng.randint(first, max(first, last)))


class Ours:
    """Placeholder for one of our clicks inside a generator. It becomes a
    real tracker click the first time it's used (when the brand and time
    are known) and stays the same click after that, so a trial and its
    later payment share a click, as they should."""

    def __init__(self, cut_short: bool = False):
        self.value = None
        self.cut_short = cut_short

    def resolve(self, brand: str, when: datetime, rng) -> str:
        if self.value is None:
            self.value = pick(brand, when, rng)
            if self.cut_short or rng.random() < CUT_SHORT_RATE:
                self.value = self.value[:-1]   # the network stored it cut short
        return self.value


def resolve(value, brand: str, when: datetime, rng):
    return value.resolve(brand, when, rng) if isinstance(value, Ours) else value


def is_known(value: str, now: datetime | None = None, days: int = 60) -> bool:
    """Does the tracker have this click? (Used by the mock tracker.)"""
    return value in known_clicks(now, days)


_known_cache: dict = {"until": None, "ids": set()}


def known_clicks(now: datetime | None = None, days: int = 60) -> set[str]:
    """IDs of every click in the last `days`, cached for ten minutes."""
    now = now or datetime.now(timezone.utc)
    cache = _known_cache
    if cache["until"] is None or now > cache["until"] or now < cache["until"] - timedelta(minutes=10):
        start = now - timedelta(days=days)
        ids = set()
        for brand in CLICKS_PER_DAY:
            for i in range(index_at(brand, start), index_at(brand, now) + 1):
                ids.add(click_id(brand, i))
        cache["ids"], cache["until"] = ids, now + timedelta(minutes=10)
    return cache["ids"]
