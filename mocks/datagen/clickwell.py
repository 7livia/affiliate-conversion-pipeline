"""Fake conversion data for the Clickwell network (API only).

Clickwell reports timestamps in its account timezone (New York) with the
UTC offset included, e.g. "2026-11-20T09:15:00-05:00".
"""

import random
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from mocks.datagen import clickspace, pace

OUR_CLICK_PREFIX = "7f"
OTHER_PREFIXES = ["3a", "5c", "9e", "b2", "d4"]
ACCOUNT_TZ = ZoneInfo("America/New_York")

ADVERTISERS = {
    "Helio Homes": 4101,
    "Lingola": 4102,
}


class _Builder:
    def __init__(self, rng):
        self.rng = rng
        self.rows = []
        self._next_id = 500001

    def click_id(self, ours=True, cut_short=False):
        """Ours: a real click from the tracker (see clickspace). Not ours:
        another affiliate's click, which the tracker has never seen."""
        if ours:
            return clickspace.Ours(cut_short)
        prefix = self.rng.choice(OTHER_PREFIXES)
        return prefix + "".join(self.rng.choices("0123456789abcdef", k=14))

    def random_time(self, day):
        start = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)
        return start + timedelta(seconds=self.rng.randint(0, 86399))

    def add(self, when, advertiser, event, click_id, status, amount, currency,
            metadata=None):
        click_id = clickspace.resolve(click_id, advertiser, when, self.rng)
        self.rows.append({
            "id": f"cw_{self._next_id}",
            "created_at": when.astimezone(ACCOUNT_TZ).isoformat(),
            "advertiser": {"id": ADVERTISERS[advertiser], "name": advertiser},
            "event_type": event,
            "click_id": click_id,
            "status": status,
            "payout": {"amount": amount, "currency": currency},
            "metadata": metadata or {},
            "_when": when,
        })
        self._next_id += 1


def _status(b, when, now, reversed_rate=0.0):
    if now - when < timedelta(days=1):
        return "pending"
    return "reversed" if b.rng.random() < reversed_rate else "approved"


def _helio(b, days, now):
    """Solar: $120 per lead, plus $400 when the installation is completed."""
    for day in days:
        for _ in range(b.rng.randint(3, 6)):
            when = b.random_time(day)
            if when > now:
                continue
            click = b.click_id(ours=b.rng.random() > 0.2)
            b.add(when, "Helio Homes", "lead", click,
                  _status(b, when, now, 0.06), "120.00", "USD")
            if b.rng.random() < 0.25:
                installed = when + timedelta(days=b.rng.randint(5, 20),
                                             seconds=b.rng.randint(0, 86399))
                if installed <= now:
                    b.add(installed, "Helio Homes", "installation_completed",
                          click, "approved", "400.00", "USD",
                          {"system_kw": str(b.rng.choice([4, 6, 8, 10]))})


def _lingola(b, days, now):
    """Language app: trials are free; the first payment pays by plan.
    A refund within 14 days changes the payment's status to "reversed"."""
    for day in days:
        for _ in range(b.rng.randint(4, 8)):
            when = b.random_time(day)
            if when > now:
                continue
            click = b.click_id(ours=b.rng.random() > 0.15)
            b.add(when, "Lingola", "trial_started", click, "approved",
                  "0.00", "EUR")
            if b.rng.random() < 0.35:
                paid = when + timedelta(days=7, seconds=b.rng.randint(0, 7200))
                if paid <= now:
                    plan = b.rng.choice(["monthly", "monthly", "annual"])
                    amount = "20.00" if plan == "monthly" else "60.00"
                    b.add(paid, "Lingola", "subscription_started", click,
                          _status(b, paid, now, 0.1), amount, "EUR",
                          {"plan": plan})


def _planted_cases(b, now):
    day = (now - timedelta(days=5)).date()
    midnight = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)

    # Helio: one customer, two paid events (lead, then installation).
    click = b.click_id()
    b.add(midnight + timedelta(hours=15), "Helio Homes", "lead", click,
          "approved", "120.00", "USD")
    b.add(midnight + timedelta(days=3, hours=17), "Helio Homes",
          "installation_completed", click, "approved", "400.00", "USD",
          {"system_kw": "8"})

    # Helio: a lead whose click ID the network cut short.
    b.add(midnight + timedelta(hours=18), "Helio Homes", "lead",
          b.click_id(cut_short=True), "approved", "120.00", "USD")

    # Helio: 07:30 UTC is still the previous day in Los Angeles.
    b.add(midnight + timedelta(hours=7, minutes=30), "Helio Homes", "lead",
          b.click_id(), "approved", "120.00", "USD")

    # Lingola: 23:30 UTC is already the next day in Berlin.
    b.add(midnight + timedelta(hours=23, minutes=30), "Lingola",
          "subscription_started", b.click_id(), "approved", "60.00", "EUR",
          {"plan": "annual"})

    # Lingola: refunded subscription.
    b.add(midnight + timedelta(hours=10), "Lingola", "subscription_started",
          b.click_id(), "reversed", "20.00", "EUR", {"plan": "monthly"})


def generate(today=None, days_back=45, seed=11):
    """Return all Clickwell conversions, oldest first."""
    now = datetime.now(timezone.utc)
    if today is not None:
        now = datetime.combine(today, time(12, 0), tzinfo=timezone.utc)
    days = [(now - timedelta(days=n)).date() for n in range(days_back, -1, -1)]

    b = _Builder(random.Random(seed))
    _helio(b, days, now)
    _lingola(b, days, now)
    _planted_cases(b, now)
    b.rows.sort(key=lambda r: r["_when"])
    return b.rows



def tick(rows, rng, now, seconds=120, speed=1.0):
    """Move the world forward (see partnerhive.tick). Returns new rows."""
    b = _Builder(rng)
    b._next_id = max(int(r["id"].split("_")[1]) for r in rows) + 1
    when = lambda: now - timedelta(seconds=rng.randint(0, int(min(seconds, 3600))))

    for _ in range(pace.count(rng, 4.5, seconds, speed)):
        b.add(when(), "Helio Homes", "lead", b.click_id(rng.random() > 0.2),
              "pending", "120.00", "USD")
    for _ in range(pace.count(rng, 6, seconds, speed)):
        b.add(when(), "Lingola", "trial_started", b.click_id(rng.random() > 0.15),
              "approved", "0.00", "EUR")
    leads = [r for r in rows if r["event_type"] == "lead" and r["status"] == "approved"
             and now - r["_when"] > timedelta(days=5)]
    for _ in range(pace.count(rng, 1.1, seconds, speed) if leads else 0):
        b.add(when(), "Helio Homes", "installation_completed", rng.choice(leads)["click_id"],
              "approved", "400.00", "USD", {"system_kw": str(rng.choice([4, 6, 8, 10]))})
    trials = [r for r in rows if r["event_type"] == "trial_started"
              and timedelta(days=7) < now - r["_when"] < timedelta(days=9)]
    for _ in range(pace.count(rng, 2.1, seconds, speed) if trials else 0):
        plan = rng.choice(["monthly", "monthly", "annual"])
        b.add(when(), "Lingola", "subscription_started", rng.choice(trials)["click_id"],
              "pending", "20.00" if plan == "monthly" else "60.00", "EUR", {"plan": plan})

    for r in rows:
        if r["status"] == "pending" and now - r["_when"] > timedelta(days=1):
            r["status"] = "approved"
    refundable = [r for r in rows if r["event_type"] == "subscription_started"
                  and r["status"] == "approved" and now - r["_when"] < timedelta(days=14)]
    if refundable and pace.happens(rng, 0.3, seconds, speed):
        rng.choice(refundable)["status"] = "reversed"

    rows[:] = sorted([*rows, *b.rows], key=lambda r: r["_when"])
    return b.rows
