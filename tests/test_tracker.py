"""Clicks, postbacks and reconciliation. The tracker is either the real
mock app (through FastAPI's test client) or a scripted fake for failures."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from dashboard import data
from mocks.datagen import clickspace
from pipeline import tracker
from pipeline.adapters import referra as referra_adapter
from pipeline.db import Click, Conversion, Postback, Run, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.engine.rules import load_fx
from pipeline.ingest import run_source

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "referra_scrape.json"
RULES = load_rules(ROOT / "rules")


# ---------- the shared click space ----------

def test_clicks_are_the_same_wherever_they_are_computed():
    assert clickspace.click("Forkful", 1234) == clickspace.click("Forkful", 1234)
    assert clickspace.click_id("Forkful", 1234) != clickspace.click_id("Greenbasket", 1234)


def test_a_conversion_picks_a_real_click_from_the_days_before():
    import random
    when = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
    cid = clickspace.pick("Brightroof", when, random.Random(1))
    recent = {c["click_id"] for c in clickspace.clicks_between(
        "Brightroof", when - clickspace.MAX_CLICK_AGE - timedelta(hours=1), when)}
    assert cid in recent


# ---------- the mock tracker ----------

@pytest.fixture
def tracker_app(monkeypatch):
    monkeypatch.setenv("CHAOS", "off")
    from mocks import chaos
    monkeypatch.setattr(chaos, "_SCALE", 0.0)
    from mocks.tracker import app as tracker_module
    tracker_module.POSTBACKS.clear()
    return TestClient(tracker_module.app, headers={"X-Api-Key": "tl_demo_key"})


def test_tracker_records_once_and_rejects_unknown_clicks(tracker_app):
    cid = clickspace.click_id("Forkful", clickspace.index_at("Forkful", datetime.now(timezone.utc)) - 5)
    send = lambda c, tx: tracker_app.get("/postback", params={  # noqa: E731
        "click_id": c, "event": "sale", "payout": 44.45, "txid": tx})
    assert send(cid, "t1").json() == {"status": "ok"}
    assert send(cid, "t1").json() == {"status": "duplicate"}
    assert send(cid[:-1], "t2").status_code == 404      # cut short


# ---------- pipeline: clicks ----------

@pytest.fixture
def sessions(tmp_path):
    engine = data.get_engine(f"sqlite:///{tmp_path / 't.db'}", read_only=False)
    init_db(engine)
    return get_session_factory(engine)


def test_first_click_collection_backfills_then_only_refreshes(sessions, tracker_app):
    tracker.collect_clicks(sessions, client=tracker_app, sleep=lambda s: None)
    with sessions() as s:
        first = s.query(Click).count()
        oldest = min(c for c in s.scalars(select(Click.clicked_at)))
    assert first > 20000                       # 45 days of clicks for 9 brands
    assert oldest.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc) - timedelta(days=40)

    run_id = tracker.collect_clicks(sessions, client=tracker_app, sleep=lambda s: None)
    with sessions() as s:
        assert s.get(Run, run_id).rows_received < 5000   # only the last 3 days
        assert s.query(Click).count() >= first


# ---------- pipeline: postbacks ----------

def scripted(*codes):
    """A fake tracker answering each postback with the next status code."""
    replies = iter(codes)
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        code = next(replies)
        return httpx.Response(code, json={"status": "ok" if code == 200 else "error"})
    return httpx.Client(base_url="http://tracker", transport=httpx.MockTransport(handler)), seen


def load_conversions(sessions):
    rules, fx = RULES, load_fx(ROOT / "rules")
    run_source(sessions, "referra", lambda: FIXTURE.read_bytes(), referra_adapter.parse,
               "application/json", rules, fx)


NOW = datetime(2026, 11, 26, tzinfo=timezone.utc)


def test_paid_conversions_get_postbacks_and_resends_are_harmless(sessions):
    load_conversions(sessions)
    planned = tracker.plan_postbacks(sessions, RULES, now=NOW)
    assert planned["planned"] == 5                   # RF-1, RF-3, RF-4, RF-6, RF-8
    assert tracker.plan_postbacks(sessions, RULES, now=NOW)["planned"] == 0

    client, seen = scripted(*[200] * 5)
    assert tracker.send_postbacks(sessions, client=client, now=NOW)["sent"] == 5
    assert {p["txid"] for p in seen} >= {"referra:RF-4:sale", "referra:RF-1:lead"}


def test_tracker_outage_is_retried_later_and_unknown_clicks_fail(sessions):
    load_conversions(sessions)
    tracker.plan_postbacks(sessions, RULES, now=NOW)
    client, _ = scripted(503, 404, 200, 200, 200)
    counts = tracker.send_postbacks(sessions, client=client, now=NOW)
    assert counts == {"sent": 3, "retrying": 1, "failed": 1}
    with sessions() as s:
        retry = s.scalars(select(Postback).where(Postback.status == "pending")).one()
        failed = s.scalars(select(Postback).where(Postback.status == "failed")).one()
    assert retry.next_attempt_at.replace(tzinfo=timezone.utc) == NOW + timedelta(minutes=1)
    assert "doesn't know this click" in failed.note

    # Not due yet: nothing is sent. A minute later it goes through.
    assert tracker.send_postbacks(sessions, client=scripted()[0], now=NOW)["sent"] == 0
    client, _ = scripted(200)
    assert tracker.send_postbacks(sessions, client=client,
                                  now=NOW + timedelta(minutes=2))["sent"] == 1


def test_reversal_is_reported_only_for_what_was_sent(sessions):
    load_conversions(sessions)
    tracker.plan_postbacks(sessions, RULES, now=NOW)
    client, _ = scripted(*[200] * 5)
    tracker.send_postbacks(sessions, client=client, now=NOW)
    with sessions() as s:   # Forkful cancels RF-4 after we reported it
        conv = s.scalars(select(Conversion).where(Conversion.conversion_key == "RF-4")).one()
        conv.type = "reversed"
        s.commit()
    tracker.plan_postbacks(sessions, RULES, now=NOW)
    with sessions() as s:
        reversal = s.scalars(select(Postback).where(Postback.event == "reversal")).one()
    assert float(reversal.payout_usd) == -44.45


def test_brand_with_postbacks_switched_off_gets_none(sessions):
    load_conversions(sessions)
    rules = {k: (r.model_copy(update={"postbacks": False}) if r.brand == "Forkful" else r)
             for k, r in RULES.items()}
    tracker.plan_postbacks(sessions, rules, now=NOW)
    with sessions() as s:
        brands = {b for b in s.scalars(select(Conversion.brand).join(
            Postback, Postback.conversion_id == Conversion.id))}
    assert "Forkful" not in brands and "Brightroof" in brands


# ---------- reconciliation ----------

def test_cut_short_click_ids_are_found_and_explained(sessions):
    load_conversions(sessions)
    full = "7fdddddddddddddd"   # RF-4's click, but say the network cut it short
    with sessions() as s:
        s.add(Click(click_id=full + "e", brand="Forkful",
                    clicked_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
                    traffic_source="Google", gclid="g1"))
        s.commit()
    engine = sessions.kw["bind"]
    missing = data.missing_from_tracker(engine, datetime(2026, 11, 1).date(),
                                        datetime(2026, 11, 30).date(),
                                        {r.brand: r.click_ids.ours_prefix for r in RULES.values()})
    row = missing[missing["conversion_key"] == "RF-4"].iloc[0]
    assert row["full_click"] == full + "e"


def test_offline_conversion_file_is_in_upload_format(sessions):
    load_conversions(sessions)
    with sessions() as s:
        s.add(Click(click_id="7fdddddddddddddd", brand="Forkful",
                    clicked_at=datetime(2026, 11, 19, tzinfo=timezone.utc),
                    traffic_source="Google", gclid="Cj0KCQiAtest"))
        s.commit()
    text = data.offline_conversions(sessions.kw["bind"], datetime(2026, 11, 1).date(),
                                    datetime(2026, 11, 30).date(), "google")
    lines = text.splitlines()
    assert lines[0] == "Parameters:TimeZone=+0000"
    assert lines[1].startswith("Google Click ID,Conversion Name")
    assert lines[2].startswith("Cj0KCQiAtest,Forkful - Sale,2026-11-20 12:00:00,44.45,USD")


def test_brand_converting_far_below_its_usual_rate_is_flagged(sessions):
    from datetime import date
    start, end = date(2026, 11, 20), date(2026, 11, 26)

    def day_of(d, clicks, paid):
        with sessions() as s:
            for i in range(clicks):
                s.add(Click(click_id=f"7f{d:%m%d}{i:06d}", brand="Forkful",
                            clicked_at=datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc),
                            traffic_source="Google"))
            for i in range(paid):
                s.add(Conversion(source="referra", brand="Forkful",
                                 conversion_key=f"X{d:%m%d}{i}", type="sale",
                                 rule_applied="first_order", local_date=d, raw_report_id=1,
                                 event_time=datetime(d.year, d.month, d.day, 13,
                                                     tzinfo=timezone.utc), history=[]))
            s.commit()

    for n in range(14):                     # two normal weeks: 10% of clicks convert
        day_of(start - timedelta(days=14 - n), 100, 10)
    for n in range(7):                      # this week: only 2%
        day_of(start + timedelta(days=n), 100, 2)

    rates = data.click_rates(sessions.kw["bind"], start, end).set_index("brand")
    assert rates.loc["Forkful", "usual_rate"] == pytest.approx(0.10)
    assert rates.loc["Forkful", "rate"] == pytest.approx(0.02)
    assert bool(rates.loc["Forkful", "low"])


def test_backfill_survives_errors_on_individual_pages(sessions, tracker_app):
    """Regression: one temporary error on any page used to restart the whole
    collection, so a 45-day backfill (dozens of pages) almost never finished."""
    calls = {"n": 0}
    real_get = tracker_app.get

    def flaky_get(url, **kw):
        calls["n"] += 1
        if calls["n"] % 3 == 0:                # every third request fails once
            return httpx.Response(503, json={"error": "temporarily_unavailable"})
        return real_get(url, **kw)

    tracker_app.get = flaky_get
    run_id = tracker.collect_clicks(sessions, client=tracker_app, sleep=lambda s: None)
    with sessions() as s:
        run = s.get(Run, run_id)
    assert run.status == "succeeded" and run.attempts == 1
    assert run.rows_received > 20000


def test_reconciliation_on_a_day_with_nothing_to_check(sessions):
    """Regression: with no conversions in the period, the Tracking page
    crashed with KeyError: 'click_id'."""
    load_conversions(sessions)
    with sessions() as s:
        s.add(Click(click_id="7fzzzz", brand="Forkful",
                    clicked_at=datetime(2026, 11, 1, tzinfo=timezone.utc), traffic_source="Google"))
        s.commit()
    quiet_day = datetime(2026, 11, 28).date()
    missing = data.missing_from_tracker(sessions.kw["bind"], quiet_day, quiet_day,
                                        {r.brand: r.click_ids.ours_prefix for r in RULES.values()})
    assert missing.empty and "click_id" in missing.columns
