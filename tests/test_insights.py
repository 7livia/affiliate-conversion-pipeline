"""Forecasts, reversal outlook, unusual days, alerts, the digest, and the
first-collection backfill."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import select

from dashboard import data
from pipeline import alerts, digest, insights, scheduler
from pipeline.db import Alert, Conversion, Digest, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.sources import BACKFILL_DAYS, Source

ROOT = Path(__file__).parent.parent
RULES = load_rules(ROOT / "rules")
TODAY = date(2026, 11, 20)


def days_frame(brand, counts, revenue_each=10.0, reversed_counts=None, end=TODAY):
    """A daily table ending the day before `end`, oldest first."""
    n = len(counts)
    days = [end - timedelta(days=n - i) for i in range(n)]
    return pd.DataFrame({"day": days, "paid": counts,
                         "revenue": [c * revenue_each for c in counts],
                         "reversed": reversed_counts or [0] * n, "brand": brand})


# ---------- statistics ----------

def test_poisson_tail_probabilities():
    assert insights.poisson_cdf(0, 6) == pytest.approx(0.00248, abs=1e-5)
    assert insights.poisson_cdf(6, 6) == pytest.approx(0.6063, abs=1e-4)
    assert insights.poisson_cdf(-1, 3) == 0.0


def test_steady_brand_forecast_is_exact_and_tight():
    # $50 every day for four weeks; 19 days of November done, 11 to go.
    frame = days_frame("Forkful", [5] * 28)
    table, total = insights.month_forecast(frame, TODAY)
    row = table.iloc[0]
    assert row["so_far"] == pytest.approx(19 * 50)
    assert row["expected"] == pytest.approx(30 * 50)
    assert row["low"] == row["high"] == pytest.approx(30 * 50)


def test_new_brand_gets_no_forecast_until_it_has_two_weeks():
    table, total = insights.month_forecast(days_frame("Lingola", [3] * 10), TODAY)
    assert pd.isna(table.iloc[0]["expected"])
    assert "expected" not in total


def test_a_dead_day_is_flagged_and_a_normal_one_is_not():
    frame = days_frame("Greenbasket", [6] * 28 + [0, 6], end=TODAY + timedelta(days=2))
    dead, normal = TODAY, TODAY + timedelta(days=1)
    flagged = insights.unusual_days(frame, dead)
    assert [a["kind"] for a in flagged] == ["none"]
    assert "no paid conversions" in flagged[0]["message"]
    assert insights.unusual_days(frame, normal) == []


def test_small_brand_one_empty_day_is_normal_but_two_are_not():
    frame = days_frame("Greenbasket", [3] * 28 + [0, 0], end=TODAY + timedelta(days=2))
    assert insights.unusual_days(frame, TODAY) == []             # e^-3: 1 in 20
    second = insights.unusual_days(frame, TODAY + timedelta(days=1))
    assert "for 2 days in a row" in second[0]["message"]         # e^-6: 1 in 400


def test_unusually_good_day_and_reversal_burst():
    frame = days_frame("SunForge Solar", [6] * 28 + [21], reversed_counts=[0] * 28 + [5],
                       end=TODAY + timedelta(days=1))
    kinds = {a["kind"] for a in insights.unusual_days(frame, TODAY)}
    assert kinds == {"high", "reversals"}


def test_brand_whose_network_is_behind_is_not_flagged():
    frame = days_frame("Greenbasket", [6] * 28 + [0], end=TODAY + timedelta(days=1))
    assert insights.unusual_days(frame, TODAY, skip_brands={"Greenbasket"}) == []


def test_reversal_outlook_uses_the_brands_own_history():
    rows = []
    for n in range(60):                       # settled history: 1 in 5 reversed
        day = TODAY - timedelta(days=30 + n)
        when = pd.Timestamp(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc))
        reversed_ = n % 5 == 0
        rows.append({"brand": "Brightroof", "type": "reversed" if reversed_ else "lead",
                     "local_date": day, "event_time": when, "revenue_usd": 0.0 if reversed_ else 150.0,
                     "history": ([{"type": "lead",
                                   "until": (when.to_pydatetime() + timedelta(days=4)).isoformat()}]
                                 if reversed_ else [])})
    for n in range(4):                        # four fresh leads still at risk
        day = TODAY - timedelta(days=n)
        rows.append({"brand": "Brightroof", "type": "lead", "local_date": day,
                     "event_time": pd.Timestamp(datetime(day.year, day.month, day.day,
                                                         tzinfo=timezone.utc)),
                     "revenue_usd": 150.0, "history": []})
    out = insights.reversal_outlook(pd.DataFrame(rows), TODAY).iloc[0]
    assert out["window_days"] == 4            # reversals here take 4 days
    assert out["reversal_rate"] == pytest.approx(0.2)
    assert out["at_risk"] == 600.0
    assert out["expected_loss"] == pytest.approx(120.0)


# ---------- alerts and digest, against a database ----------

@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("DIGEST_TIMEZONE", "UTC")
    engine = data.get_engine(f"sqlite:///{tmp_path / 'i.db'}", read_only=False)
    init_db(engine)
    sessions = get_session_factory(engine)
    with sessions() as s:                      # Greenbasket: 6 sales a day, none yesterday
        for n in range(1, 31):
            day = TODAY - timedelta(days=n)
            for i in range(0 if n == 1 else 6):
                s.add(Conversion(source="referra", brand="Greenbasket",
                                 conversion_key=f"G{n}-{i}", type="sale",
                                 rule_applied="first_order", local_date=day, raw_report_id=1,
                                 event_time=datetime(day.year, day.month, day.day, 12,
                                                     tzinfo=timezone.utc),
                                 revenue_usd=38.10, history=[]))
        s.commit()
    return sessions


def test_alert_checks_store_each_alert_once(sessions):
    assert alerts.check(sessions, RULES, today=TODAY) == 1
    assert alerts.check(sessions, RULES, today=TODAY) == 0
    with sessions() as s:
        alert = s.scalars(select(Alert)).one()
    assert (alert.kind, alert.subject, alert.day) == ("none", "Greenbasket",
                                                     TODAY - timedelta(days=1))


def test_digest_reports_yesterday_and_records_the_send(sessions, monkeypatch):
    monkeypatch.setenv("DIGEST_SMTP_HOST", "mail.test")
    alerts.check(sessions, RULES, today=TODAY)
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def send_message(self, msg):
            sent.append(msg)

    record = digest.send(sessions, RULES, day=TODAY - timedelta(days=2), smtp=FakeSMTP)
    assert record.status == "sent"
    msg = sent[0]
    assert msg["Subject"] == "Conversions for Wed 18 Nov: 6 paid, $228.60"
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "Greenbasket" in html and "$228.60" in html

    # Yesterday's digest carries yesterday's alert.
    yesterday = digest.build(sessions, RULES, day=TODAY - timedelta(days=1))
    assert any("no paid conversions" in a["message"] for a in yesterday["alerts"])


def test_failed_send_is_recorded_not_raised(sessions, monkeypatch):
    monkeypatch.setenv("DIGEST_SMTP_HOST", "mail.test")

    def refuse(*args, **kwargs):
        raise ConnectionRefusedError("mail server down")

    record = digest.send(sessions, RULES, day=TODAY - timedelta(days=2), smtp=refuse)
    assert record.status == "failed" and "mail server down" in record.error
    with sessions() as s:
        assert s.scalars(select(Digest)).one().status == "failed"


# ---------- first collection backfills a month ----------

def test_first_collection_backfills_a_month_then_a_week(sessions, monkeypatch):
    monkeypatch.setattr(scheduler, "RULES_DIR", str(ROOT / "rules"))
    asked = []
    fixture = (ROOT / "tests" / "fixtures" / "referra_scrape.json").read_bytes()

    def fetch(days=7):
        asked.append(days)
        return fixture

    from pipeline.adapters import referra as referra_adapter
    source = Source("referra", fetch, referra_adapter.parse, "application/json")
    scheduler.run_once(sessions, source)
    scheduler.run_once(sessions, source)
    assert asked == [BACKFILL_DAYS, 7]
