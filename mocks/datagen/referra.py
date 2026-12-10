"""Fake conversion data for the Referra network.

Referra shows commissions as formatted money ("£35.00", "$150.00") and
reports every order, including repeat orders from the same customer.
"""

import random
from datetime import datetime, time, timedelta, timezone

from mocks.datagen import clickspace, pace

OUR_CLICK_PREFIX = "7f"
OTHER_PREFIXES = ["3a", "5c", "9e", "b2", "d4"]


class _Builder:
    def __init__(self, rng):
        self.rng = rng
        self.rows = []
        self._next_id = 30001

    def click_id(self, ours=True, cut_short=False):
        """Ours: a real click from the tracker (see clickspace). Not ours:
        another affiliate's click, which the tracker has never seen."""
        if ours:
            return clickspace.Ours(cut_short)
        prefix = self.rng.choice(OTHER_PREFIXES)
        return prefix + "".join(self.rng.choices("0123456789abcdef", k=14))

    def customer(self):
        return "cu_" + "".join(self.rng.choices("0123456789abcdef", k=8))

    def random_time(self, day):
        start = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)
        return start + timedelta(seconds=self.rng.randint(0, 86399))

    def add(self, when, merchant, action, click_id, status, commission,
            currency, order_value=None, customer=None):
        click_id = clickspace.resolve(click_id, merchant, when, self.rng)
        self.rows.append({
            "ref": f"RF-{self._next_id}",
            "when": when,
            "merchant": merchant,
            "action": action,
            "sub_id": click_id,
            "status": status,
            "commission": commission,
            "currency": currency,
            "order_value": order_value,
            "customer": customer,
        })
        self._next_id += 1


def _status(b, when, now, bad_word, bad_rate):
    if now - when < timedelta(days=2):
        return "Pending"
    return bad_word if b.rng.random() < bad_rate else "Confirmed"


def _brightroof(b, days, now):
    """Solar: $150 per lead; leads can be disqualified later."""
    for day in days:
        for _ in range(b.rng.randint(4, 7)):
            when = b.random_time(day)
            if when <= now:
                b.add(when, "Brightroof", "Lead", b.click_id(b.rng.random() > 0.2),
                      _status(b, when, now, "Disqualified", 0.12), "150.00", "USD")


def _forkful(b, days, now):
    """Meal kits: £35 for a customer's first order only.
    Repeat orders are reported too, at £0.00 commission."""
    customers = []
    for day in days:
        for _ in range(b.rng.randint(5, 9)):
            when = b.random_time(day)
            if when > now:
                continue
            value = f"{b.rng.uniform(30, 80):.2f}"
            if customers and b.rng.random() < 0.3:
                cust, click = b.rng.choice(customers)
                b.add(when, "Forkful", "Sale", click, "Confirmed", "0.00",
                      "GBP", value, cust)
            else:
                cust, click = b.customer(), b.click_id(b.rng.random() > 0.15)
                customers.append((cust, click))
                b.add(when, "Forkful", "Sale", click,
                      _status(b, when, now, "Cancelled", 0.06), "35.00", "GBP",
                      value, cust)


def _greenbasket(b, days, now):
    """Meal kits: £30 per first order, but only if the order is £25+.
    Nine days ago its checkout broke for two days: no orders at all."""
    broken = {(now - timedelta(days=9)).date(), (now - timedelta(days=8)).date()}
    for day in days:
        if day in broken:
            continue
        for _ in range(b.rng.randint(4, 7)):
            when = b.random_time(day)
            if when <= now:
                b.add(when, "Greenbasket", "Sale", b.click_id(b.rng.random() > 0.15),
                      _status(b, when, now, "Cancelled", 0.06), "30.00", "GBP",
                      f"{b.rng.uniform(18, 70):.2f}", b.customer())


def _planted_cases(b, now):
    day = (now - timedelta(days=5)).date()
    midnight = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)

    # Brightroof: a lead whose click ID the network cut short.
    b.add(midnight + timedelta(hours=19), "Brightroof", "Lead",
          b.click_id(cut_short=True), "Confirmed", "150.00", "USD")
    # Brightroof: disqualified lead.
    b.add(midnight + timedelta(hours=16), "Brightroof", "Lead", b.click_id(),
          "Disqualified", "150.00", "USD")
    # Brightroof: 05:30 UTC is still the previous day in Denver.
    b.add(midnight + timedelta(hours=5, minutes=30), "Brightroof", "Lead",
          b.click_id(), "Confirmed", "150.00", "USD")
    # Forkful: one customer, two orders; only the first pays.
    click = b.click_id()
    b.add(midnight + timedelta(hours=12), "Forkful", "Sale", click, "Confirmed",
          "35.00", "GBP", "48.90", "cu_repeat01")
    b.add(midnight + timedelta(days=2, hours=12), "Forkful", "Sale", click,
          "Confirmed", "0.00", "GBP", "51.30", "cu_repeat01")
    # Greenbasket: £22.50 is under the minimum; exactly £25.00 counts.
    b.add(midnight + timedelta(hours=13), "Greenbasket", "Sale", b.click_id(),
          "Confirmed", "30.00", "GBP", "22.50", "cu_small001")
    b.add(midnight + timedelta(hours=14), "Greenbasket", "Sale", b.click_id(),
          "Confirmed", "30.00", "GBP", "25.00", "cu_edge0001")


def generate(today=None, days_back=45, seed=23):
    """Return all Referra conversions, newest first (as the portal shows)."""
    now = datetime.now(timezone.utc)
    if today is not None:
        now = datetime.combine(today, time(12, 0), tzinfo=timezone.utc)
    days = [(now - timedelta(days=n)).date() for n in range(days_back, -1, -1)]

    b = _Builder(random.Random(seed))
    _brightroof(b, days, now)
    _forkful(b, days, now)
    _greenbasket(b, days, now)
    _planted_cases(b, now)
    b.rows.sort(key=lambda r: r["when"], reverse=True)
    return b.rows



def tick(rows, rng, now, seconds=120, speed=1.0):
    """Move the world forward (see partnerhive.tick). Returns new rows."""
    b = _Builder(rng)
    b._next_id = max(int(r["ref"].split("-")[1]) for r in rows) + 1
    when = lambda: now - timedelta(seconds=rng.randint(0, int(min(seconds, 3600))))

    for _ in range(pace.count(rng, 5.5, seconds, speed)):
        b.add(when(), "Brightroof", "Lead", b.click_id(rng.random() > 0.2),
              "Pending", "150.00", "USD")
    for _ in range(pace.count(rng, 7, seconds, speed)):
        returning = [r for r in rows if r["merchant"] == "Forkful" and r["customer"]]
        if returning and rng.random() < 0.3:
            old = rng.choice(returning)
            b.add(when(), "Forkful", "Sale", old["sub_id"], "Confirmed", "0.00", "GBP",
                  f"{rng.uniform(30, 80):.2f}", old["customer"])
        else:
            b.add(when(), "Forkful", "Sale", b.click_id(rng.random() > 0.15), "Pending",
                  "35.00", "GBP", f"{rng.uniform(30, 80):.2f}", b.customer())
    for _ in range(pace.count(rng, 5.5, seconds, speed)):
        b.add(when(), "Greenbasket", "Sale", b.click_id(rng.random() > 0.15), "Pending",
              "30.00", "GBP", f"{rng.uniform(18, 70):.2f}", b.customer())

    for r in rows:
        if r["status"] == "Pending" and now - r["when"] > timedelta(days=2):
            r["status"] = "Confirmed"
    leads = [r for r in rows if r["merchant"] == "Brightroof" and r["status"] == "Confirmed"
             and now - r["when"] < timedelta(days=6)]
    if leads and pace.happens(rng, 0.6, seconds, speed):
        rng.choice(leads)["status"] = "Disqualified"

    rows[:] = sorted([*rows, *b.rows], key=lambda r: r["when"], reverse=True)
    return b.rows
