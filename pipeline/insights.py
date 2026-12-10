"""Forecasts, reversal outlook and unusual-day detection.

Deliberately simple, explainable statistics, so an account manager can be
told in one sentence how each number was made:

- Month-end forecast: actual revenue so far, plus each remaining day
  "replayed" from a random day of the brand's last four weeks, thousands of
  times. The middle of those outcomes is the forecast; the spread is the range.
- Expected reversals: each brand's history says how often paid conversions
  get reversed and how long that usually takes. Revenue still inside that
  window is at risk, in proportion to the brand's reversal rate.
- Unusual days: daily conversion counts behave like a Poisson process, so we
  can say how likely a day this low (or high) would be by chance, and only
  speak up when it's rarer than 1 in 200. Empty days are judged as a streak:
  one empty day is normal for a small brand, several in a row are not.

All functions take and return pandas tables and do no I/O, apart from
`load_*`, which read from the database.
"""

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import select

from pipeline.db import Conversion

PAID = ("lead", "sale")
HISTORY_DAYS = 28
MIN_HISTORY_DAYS = 14
UNUSUAL = 0.005          # speak up when a day is rarer than 1 in 200


# ---------- loading ----------

def load_conversions(conn, start: date, end: date) -> pd.DataFrame:
    df = pd.read_sql(
        select(Conversion.brand, Conversion.type, Conversion.local_date,
               Conversion.event_time, Conversion.revenue_usd, Conversion.history)
        .where(Conversion.local_date >= start, Conversion.local_date <= end), conn)
    df["local_date"] = pd.to_datetime(df["local_date"]).dt.date
    df["event_time"] = pd.to_datetime(df["event_time"], utc=True)
    df["revenue_usd"] = pd.to_numeric(df["revenue_usd"]).fillna(0.0)
    return df


def daily(conversions: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """One row per brand per day (zeros included) from each brand's first
    day of data: paid count, revenue and reversals."""
    rows = []
    for brand, g in conversions.groupby("brand"):
        first = max(start, g["local_date"].min())
        days = pd.date_range(first, end, freq="D").date
        paid = g[g["type"].isin(PAID)]
        frame = pd.DataFrame(index=pd.Index(days, name="day"))
        frame["paid"] = paid.groupby("local_date").size()
        frame["revenue"] = paid.groupby("local_date")["revenue_usd"].sum()
        frame["reversed"] = g[g["type"] == "reversed"].groupby("local_date").size()
        frame = frame.fillna(0)
        frame["brand"] = brand
        rows.append(frame.reset_index())
    if not rows:
        return pd.DataFrame(columns=["day", "paid", "revenue", "reversed", "brand"])
    out = pd.concat(rows, ignore_index=True)
    out[["paid", "reversed"]] = out[["paid", "reversed"]].astype(int)
    return out


# ---------- month-end forecast ----------

def month_forecast(days: pd.DataFrame, today: date, sims: int = 4000,
                   seed: int = 7) -> tuple[pd.DataFrame, dict]:
    """Per brand and in total: revenue so far this month (to yesterday), and
    the likely month-end total with a range (10th to 90th percentile)."""
    rng = np.random.default_rng(seed)
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    days_left = (next_month - today).days            # today counts as remaining
    rows, totals = [], np.zeros(sims)
    total_so_far, any_forecast = 0.0, False
    for brand, g in days.groupby("brand"):
        g = g.set_index("day")
        so_far = float(g.loc[(g.index >= month_start) & (g.index < today), "revenue"].sum())
        history = g.loc[(g.index >= today - timedelta(days=HISTORY_DAYS)) & (g.index < today),
                        "revenue"].to_numpy()
        total_so_far += so_far
        row = {"brand": brand, "so_far": so_far, "days_left": days_left,
               "history_days": len(history)}
        if len(history) >= MIN_HISTORY_DAYS:
            outcomes = so_far + rng.choice(history, size=(sims, days_left)).sum(axis=1)
            totals += outcomes
            any_forecast = True
            row.update(expected=float(np.median(outcomes)),
                       low=float(np.percentile(outcomes, 10)),
                       high=float(np.percentile(outcomes, 90)),
                       per_day=float(history.mean()))
        else:
            row.update(expected=np.nan, low=np.nan, high=np.nan, per_day=np.nan)
            totals += so_far
        rows.append(row)
    table = pd.DataFrame(rows)
    total = {"so_far": total_so_far, "days_left": days_left, "month_end": next_month - timedelta(days=1)}
    if any_forecast:
        total.update(expected=float(np.median(totals)), low=float(np.percentile(totals, 10)),
                     high=float(np.percentile(totals, 90)))
    return table, total


def month_path(days: pd.DataFrame, today: date, forecast: dict) -> pd.DataFrame:
    """Cumulative revenue this month by day: actual to yesterday, then a
    straight run to the forecast's middle and range, for charting."""
    month_start = today.replace(day=1)
    actual = (days[(days["day"] >= month_start) & (days["day"] < today)]
              .groupby("day")["revenue"].sum().cumsum())
    rows = [{"day": d, "actual": v} for d, v in actual.items()]
    if "expected" in forecast:
        start_value = float(actual.iloc[-1]) if len(actual) else 0.0
        start_day = today - timedelta(days=1)
        span = (forecast["month_end"] - start_day).days
        for i in range(0, span + 1):
            f = i / span if span else 1
            rows.append({"day": start_day + timedelta(days=i),
                         "expected": start_value + f * (forecast["expected"] - start_value),
                         "low": start_value + f * (forecast["low"] - start_value),
                         "high": start_value + f * (forecast["high"] - start_value)})
    return pd.DataFrame(rows)


def month_paths_by_brand(days: pd.DataFrame, today: date, table: pd.DataFrame) -> pd.DataFrame:
    """Per brand: cumulative revenue this month (actual to yesterday), then a
    straight run to that brand's forecast and range. Long format, for charts."""
    rows = []
    for row in table.itertuples():
        brand_days = days[days["brand"] == row.brand]
        forecast = {"month_end": (today.replace(day=1) + timedelta(days=32)).replace(day=1)
                    - timedelta(days=1)}
        if not pd.isna(row.expected):
            forecast.update(expected=row.expected, low=row.low, high=row.high)
        path = month_path(brand_days, today, forecast)
        if path.empty:
            continue
        path["brand"] = row.brand
        rows.append(path)
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


# ---------- expected reversals ----------

def _reversal_lags(conversions: pd.DataFrame) -> pd.Series:
    """Days from conversion to reversal, per brand, for conversions we saw
    paid first and reversed later (the history records when)."""
    lags = []
    for row in conversions[conversions["type"] == "reversed"].itertuples():
        for h in row.history or []:
            if h.get("type") in PAID and h.get("until"):
                until = pd.Timestamp(h["until"])
                until = until if until.tzinfo else until.tz_localize("UTC")
                lags.append((row.brand, max(0.0, (until - row.event_time).total_seconds() / 86400)))
                break
    return pd.DataFrame(lags, columns=["brand", "lag"]) if lags else pd.DataFrame(columns=["brand", "lag"])


def reversal_outlook(conversions: pd.DataFrame, today: date,
                     default_window: int = 14) -> pd.DataFrame:
    """Per brand: how much paid revenue is still young enough to be
    reversed, the brand's usual reversal rate, and the revenue we should
    expect to lose."""
    lags = _reversal_lags(conversions)
    rows = []
    for brand, g in conversions.groupby("brand"):
        brand_lags = lags[lags["brand"] == brand]["lag"]
        measured = len(brand_lags) >= 5
        window = (int(min(30, max(3, math.ceil(brand_lags.quantile(0.9)))))
                  if measured else default_window)
        cutoff = today - timedelta(days=window)
        settled = g[g["local_date"] <= cutoff]
        settled_total = int(settled["type"].isin(PAID + ("reversed",)).sum())
        rate = (float((settled["type"] == "reversed").sum()) / settled_total
                if settled_total >= 20 else np.nan)
        at_risk = g[g["type"].isin(PAID) & (g["local_date"] > cutoff)]
        at_risk_revenue = float(at_risk["revenue_usd"].sum())
        rows.append({"brand": brand, "window_days": window, "window_measured": measured,
                     "at_risk": at_risk_revenue, "at_risk_count": len(at_risk),
                     "reversal_rate": rate,
                     "expected_loss": at_risk_revenue * rate if not np.isnan(rate) else np.nan})
    return pd.DataFrame(rows)


# ---------- unusual days ----------

def poisson_cdf(k: int, lam: float) -> float:
    """P(X <= k) for X ~ Poisson(lam)."""
    if k < 0:
        return 0.0
    term = total = math.exp(-lam)
    for i in range(1, k + 1):
        term *= lam / i
        total += term
    return min(1.0, total)


def unusual_days(days: pd.DataFrame, day: date, skip_brands=()) -> list[dict]:
    """Alerts for one day: a brand with far fewer (or more) paid conversions
    than usual, or a burst of reversals. Brands whose data may be incomplete
    are skipped: a missing report isn't a bad day."""
    alerts = []
    for brand, g in days.groupby("brand"):
        if brand in skip_brands:
            continue
        g = g.set_index("day")
        history = g.loc[(g.index >= day - timedelta(days=HISTORY_DAYS)) & (g.index < day)]
        if len(history) < MIN_HISTORY_DAYS or day not in g.index:
            continue
        x, lam = int(g.at[day, "paid"]), float(history["paid"].mean())
        r, rev_lam = int(g.at[day, "reversed"]), float(history["reversed"].mean())
        usual = f"a normal day has about {round(lam)}"
        # For low-volume brands one empty day isn't rare, but empty days in a
        # row are: the chance of k empty days is e^(-lam * k).
        streak = 0
        while (day - timedelta(days=streak)) in g.index and \
                g.at[day - timedelta(days=streak), "paid"] == 0:
            streak += 1
        if lam >= 1 and x == 0 and math.exp(-lam * streak) < UNUSUAL:
            span = "" if streak == 1 else f" for {streak} days in a row"
            alerts.append({"kind": "none", "subject": brand, "day": day, "severity": "warning",
                           "message": f"{brand} has had no paid conversions{span}; {usual}. "
                                      f"Worth checking the advertiser's site and tracking."})
        elif lam >= 2 and x > 0 and poisson_cdf(x, lam) < UNUSUAL:
            alerts.append({"kind": "low", "subject": brand, "day": day, "severity": "warning",
                           "message": f"{brand} had only {x} paid conversion(s); {usual}."})
        if lam >= 1 and 1 - poisson_cdf(x - 1, lam) < UNUSUAL:
            alerts.append({"kind": "high", "subject": brand, "day": day, "severity": "info",
                           "message": f"{brand} had an unusually good day: {x} paid "
                                      f"conversions; {usual}."})
        if r >= 3 and 1 - poisson_cdf(r - 1, max(rev_lam, 0.1)) < UNUSUAL:
            alerts.append({"kind": "reversals", "subject": brand, "day": day,
                           "severity": "warning",
                           "message": f"{brand} had {r} reversals; usually it's about "
                                      f"{rev_lam:.1f} a day. Worth asking the advertiser why."})
    return alerts
