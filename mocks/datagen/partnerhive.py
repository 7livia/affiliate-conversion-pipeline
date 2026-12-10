"""Fake conversion data for the Partnerhive network.

Generates realistic rows for three fictional brands, plus deliberately
planted edge cases so every rule in the rules engine gets exercised.
Data is relative to "today", so the demo always looks current.
"""

import random
from datetime import date, datetime, time, timedelta, timezone

from mocks.datagen import clickspace, pace

# Click IDs starting with this prefix are ours. Everything else belongs
# to other affiliates and must be ignored by the pipeline.
OUR_CLICK_PREFIX = "7f"
OTHER_PREFIXES = ["3a", "5c", "9e", "b2", "d4"]

COLUMNS = [
    "Conversion ID",
    "Date (UTC)",
    "Advertiser",
    "Event",
    "Click ID",
    "Status",
    "Payout",
    "Currency",
    "Sale Amount",
    "Adv Sub 1",
    "Adv Sub 2",
]


class _Builder:
    """Collects rows and hands out sequential conversion IDs."""

    def __init__(self, rng):
        self.rng = rng
        self.rows = []
        self._next_id = 100001

    def click_id(self, ours=True, cut_short=False):
        """Ours: a real click from the tracker (see clickspace). Not ours:
        another affiliate's click, which the tracker has never seen."""
        if ours:
            return clickspace.Ours(cut_short)
        prefix = self.rng.choice(OTHER_PREFIXES)
        return prefix + "".join(self.rng.choices("0123456789abcdef", k=14))

    def random_time(self, day):
        seconds = self.rng.randint(0, 86399)
        return datetime.combine(day, time(0, 0), tzinfo=timezone.utc) + timedelta(
            seconds=seconds
        )

    def status_for(self, when, now, rejected_rate=0.05):
        if now - when < timedelta(days=2):
            return "pending"
        return "rejected" if self.rng.random() < rejected_rate else "approved"

    def add(self, when, advertiser, event, click_id, status, payout, currency,
            sale_amount="", sub1="", sub2=""):
        click_id = clickspace.resolve(click_id, advertiser, when, self.rng)
        self.rows.append({
            "Conversion ID": f"PH-{self._next_id}",
            "Date (UTC)": when.strftime("%Y-%m-%d %H:%M:%S"),
            "Advertiser": advertiser,
            "Event": event,
            "Click ID": click_id,
            "Status": status,
            "Payout": payout,
            "Currency": currency,
            "Sale Amount": sale_amount,
            "Adv Sub 1": sub1,
            "Adv Sub 2": sub2,
            "_when": when,  # internal, used for filtering and sorting
        })
        self._next_id += 1


def _sunforge(b, days, now):
    """Solar leads. $180 shown per lead, but only homeowners are payable.
    Adv Sub 1 = homeowner yes/no, Adv Sub 2 = hashed phone number.
    Six days ago a local TV feature sent it three times the usual leads."""
    phones = []
    spike = (now - timedelta(days=6)).date()
    for day in days:
        n = b.rng.randint(4, 8) * (3 if day == spike else 1)
        for _ in range(n):
            when = b.random_time(day)
            if when > now:
                continue
            if phones and b.rng.random() < 0.07:
                phone = b.rng.choice(phones)  # repeat lead from same person
            else:
                phone = "ph_" + "".join(b.rng.choices("0123456789abcdef", k=8))
                phones.append(phone)
            b.add(when, "SunForge Solar", "New Lead",
                  b.click_id(ours=b.rng.random() > 0.2),
                  b.status_for(when, now), "180.00", "USD",
                  sub1="yes" if b.rng.random() < 0.8 else "no", sub2=phone)


def _parlo(b, days, now):
    """Language app. Trials are free; the first subscription payment pays
    30% of the sale amount, which the network does NOT calculate for us.
    Adv Sub 1 = plan."""
    for day in days:
        for _ in range(b.rng.randint(3, 6)):
            when = b.random_time(day)
            if when > now:
                continue
            click = b.click_id(ours=b.rng.random() > 0.15)
            b.add(when, "Parlo", "Trial Start", click, "approved", "0.00", "USD")
            if b.rng.random() < 0.4:
                paid_at = when + timedelta(days=b.rng.randint(1, 7),
                                           seconds=b.rng.randint(0, 86399))
                if paid_at <= now:
                    plan = b.rng.choice(["monthly", "annual"])
                    amount = "12.99" if plan == "monthly" else "79.99"
                    b.add(paid_at, "Parlo", "Subscription Payment", click,
                          b.status_for(paid_at, now), "", "USD",
                          sale_amount=amount, sub1=plan)


def _hearth_and_ladle(b, days, now):
    """UK meal kits. £40 per first order. Some rows arrive with no click ID."""
    for day in days:
        for _ in range(b.rng.randint(5, 10)):
            when = b.random_time(day)
            if when > now:
                continue
            roll = b.rng.random()
            if roll < 0.08:
                click = ""
            else:
                click = b.click_id(ours=roll > 0.23)
            amount = f"{b.rng.uniform(28, 75):.2f}"
            b.add(when, "Hearth & Ladle", "First Order", click,
                  b.status_for(when, now, rejected_rate=0.08), "40.00", "GBP",
                  sale_amount=amount)


def _planted_cases(b, now):
    """Edge cases that must exist in every dataset, whatever the random seed."""
    day = (now - timedelta(days=5)).date()
    midnight = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)

    # 02:30 UTC is still the previous day in Arizona (UTC-7, no daylight saving).
    b.add(midnight + timedelta(hours=2, minutes=30), "SunForge Solar", "New Lead",
          b.click_id(), "approved", "180.00", "USD", sub1="yes", sub2="ph_tzedge01")

    # The same person submits twice: only the first lead is payable.
    b.add(midnight + timedelta(hours=14), "SunForge Solar", "New Lead",
          b.click_id(), "approved", "180.00", "USD", sub1="yes", sub2="ph_dupe0001")
    b.add(midnight + timedelta(hours=16), "SunForge Solar", "New Lead",
          b.click_id(), "approved", "180.00", "USD", sub1="yes", sub2="ph_dupe0001")

    # Not a homeowner: shown with a payout, but not payable.
    b.add(midnight + timedelta(hours=11), "SunForge Solar", "New Lead",
          b.click_id(), "approved", "180.00", "USD", sub1="no", sub2="ph_renter01")

    # The network stored this click ID cut short: the tracker won't know it.
    b.add(midnight + timedelta(hours=17), "Hearth & Ladle", "First Order",
          b.click_id(cut_short=True), "approved", "40.00", "GBP", sale_amount="61.20")

    # A paid first order with no click ID: counts, but gets flagged.
    b.add(midnight + timedelta(hours=19), "Hearth & Ladle", "First Order",
          "", "approved", "40.00", "GBP", sale_amount="52.40")

    # Trial, then an annual payment three days later on the same click.
    click = b.click_id()
    b.add(midnight + timedelta(hours=9), "Parlo", "Trial Start", click,
          "approved", "0.00", "USD")
    b.add(midnight + timedelta(days=3, hours=10), "Parlo", "Subscription Payment",
          click, "approved", "", "USD", sale_amount="79.99", sub1="annual")


def generate(today=None, days_back=45, seed=7):
    """Return all Partnerhive conversions, oldest first."""
    now = datetime.now(timezone.utc)
    if today is not None:
        now = datetime.combine(today, time(12, 0), tzinfo=timezone.utc)
    days = [(now - timedelta(days=n)).date() for n in range(days_back, -1, -1)]

    b = _Builder(random.Random(seed))
    _sunforge(b, days, now)
    _parlo(b, days, now)
    _hearth_and_ladle(b, days, now)
    _planted_cases(b, now)

    b.rows.sort(key=lambda r: r["_when"])
    return b.rows



def tick(rows, rng, now, seconds=120, speed=1.0):
    """Move the world forward by `seconds`: new conversions arrive at about
    the same daily rate as the generated history, pending ones settle, and
    once in a while an approved one is rejected after the fact.
    Changes `rows` in place and returns the new rows. `speed` multiplies
    every rate (e.g. 20 for a lively demo)."""
    b = _Builder(rng)
    b._next_id = max(int(r["Conversion ID"].split("-")[1]) for r in rows) + 1
    when = lambda: now - timedelta(seconds=rng.randint(0, int(min(seconds, 3600))))

    for _ in range(pace.count(rng, 6, seconds, speed)):
        b.add(when(), "SunForge Solar", "New Lead", b.click_id(rng.random() > 0.2),
              "pending", "180.00", "USD", sub1="yes" if rng.random() < 0.8 else "no",
              sub2="ph_" + "".join(rng.choices("0123456789abcdef", k=8)))
    for _ in range(pace.count(rng, 7.5, seconds, speed)):
        b.add(when(), "Hearth & Ladle", "First Order", b.click_id(rng.random() > 0.15),
              "pending", "40.00", "GBP", sale_amount=f"{rng.uniform(28, 75):.2f}")
    for _ in range(pace.count(rng, 4.5, seconds, speed)):
        b.add(when(), "Parlo", "Trial Start", b.click_id(rng.random() > 0.15),
              "approved", "0.00", "USD")
    trials = [r for r in rows if r["Event"] == "Trial Start"
              and timedelta(days=1) < now - r["_when"] < timedelta(days=7)]
    for _ in range(pace.count(rng, 1.8, seconds, speed) if trials else 0):
        plan = rng.choice(["monthly", "annual"])
        b.add(when(), "Parlo", "Subscription Payment", rng.choice(trials)["Click ID"],
              "pending", "", "USD", sale_amount="12.99" if plan == "monthly" else "79.99",
              sub1=plan)

    for r in rows:
        if r["Status"] == "pending" and now - r["_when"] > timedelta(days=2):
            r["Status"] = "rejected" if rng.random() < 0.05 else "approved"
    recent = [r for r in rows if r["Status"] == "approved" and r["Payout"] != "0.00"
              and now - r["_when"] < timedelta(days=5)]
    if recent and pace.happens(rng, 0.5, seconds, speed):
        rng.choice(recent)["Status"] = "rejected"

    # Swap the whole list in one step, so a request reading it at the
    # same moment never sees a half-sorted list.
    rows[:] = sorted([*rows, *b.rows], key=lambda r: r["_when"])
    return b.rows
