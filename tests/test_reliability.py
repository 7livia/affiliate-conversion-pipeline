"""Retries, error kinds and the Clickwell API's bad days.

Nothing here really waits: a fake sleep records the delays instead.
"""

from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, select

from pipeline.adapters import clickwell as clickwell_adapter
from pipeline.collectors import clickwell
from pipeline.db import Run, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.engine.rules import load_fx
from pipeline.errors import PermanentError, TemporaryError
from pipeline.ingest import run_source
from pipeline.retry import RetriesExhausted, with_retries

ROOT = Path(__file__).parent.parent


class FakeSleep:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


def flaky(*outcomes):
    """A function that raises or returns each outcome in turn."""
    it = iter(outcomes)

    def fn():
        value = next(it)
        if isinstance(value, Exception):
            raise value
        return value
    return fn


# ---------- the retry helper ----------

def test_temporary_error_is_retried_until_it_works():
    sleep = FakeSleep()
    fn = flaky(TemporaryError("503"), TemporaryError("timeout"), "data")
    assert with_retries(fn, attempts=3, base_delay=10, sleep=sleep) == ("data", 3)
    assert len(sleep.calls) == 2


def test_waits_grow_but_stay_capped():
    sleep = FakeSleep()
    fn = flaky(*[TemporaryError("x")] * 5, "ok")
    with_retries(fn, attempts=6, base_delay=10, max_delay=30, sleep=sleep)
    assert all(5 <= s <= 30 for s in sleep.calls)


def test_gives_up_after_the_last_attempt():
    fn = flaky(*[TemporaryError("down")] * 3)
    with pytest.raises(RetriesExhausted) as info:
        with_retries(fn, attempts=3, sleep=FakeSleep())
    assert info.value.attempts == 3


def test_permanent_error_is_never_retried():
    sleep = FakeSleep()
    with pytest.raises(PermanentError):
        with_retries(flaky(PermanentError("bad password"), "data"), sleep=sleep)
    assert sleep.calls == []


def test_bugs_are_never_retried():
    sleep = FakeSleep()
    with pytest.raises(KeyError):
        with_retries(flaky(KeyError("oops"), "data"), sleep=sleep)
    assert sleep.calls == []


# ---------- Clickwell API failures ----------

def api(responses):
    """A fake Clickwell answering with each (status, body, headers) in turn."""
    it = iter(responses)

    def handler(request):
        status, body, headers = next(it)
        return httpx.Response(status, json=body, headers=headers)
    return httpx.MockTransport(handler)


PAGE_1 = {"data": [], "page": 1, "per_page": 50, "total": 0, "next_page": 2}
PAGE_2 = {"data": [], "page": 2, "per_page": 50, "total": 0, "next_page": None}


def test_rate_limit_waits_as_long_as_the_api_asks():
    sleep = FakeSleep()
    transport = api([(200, PAGE_1, {}),
                     (429, {"error": "rate_limited"}, {"Retry-After": "3"}),
                     (200, PAGE_2, {})])
    clickwell.collect("http://cw", "key", date(2026, 11, 1), date(2026, 11, 7),
                      transport=transport, sleep=sleep)
    assert sleep.calls == [3.0]


def test_server_error_on_one_page_is_retried_without_losing_others():
    sleep = FakeSleep()
    transport = api([(200, PAGE_1, {}), (500, {"error": "internal"}, {}),
                     (200, PAGE_2, {})])
    raw = clickwell.collect("http://cw", "key", date(2026, 11, 1), date(2026, 11, 7),
                            transport=transport, sleep=sleep)
    assert raw.count(b'"page": ') == 2
    assert len(sleep.calls) == 1


def test_rejected_api_key_is_permanent():
    with pytest.raises(PermanentError):
        clickwell.collect("http://cw", "wrong", date(2026, 11, 1), date(2026, 11, 7),
                          transport=api([(401, {"error": "invalid_api_key"}, {})]),
                          sleep=FakeSleep())


def test_api_that_keeps_failing_becomes_a_temporary_error():
    transport = api([(503, {}, {})] * clickwell.REQUEST_ATTEMPTS)
    with pytest.raises(TemporaryError):
        clickwell.collect("http://cw", "key", date(2026, 11, 1), date(2026, 11, 7),
                          transport=transport, sleep=FakeSleep())


# ---------- how failures are recorded ----------

@pytest.fixture
def sessions():
    engine = create_engine("sqlite://")
    init_db(engine)
    return get_session_factory(engine)


def run(sessions, fetch):
    run_source(sessions, "clickwell", fetch, clickwell_adapter.parse,
               "application/json", load_rules(ROOT / "rules"), load_fx(ROOT / "rules"),
               sleep=FakeSleep())
    with sessions() as s:
        return s.scalars(select(Run).order_by(Run.id.desc())).first()


def test_run_recovered_after_retries_records_its_attempts(sessions):
    good = b'{"pages": [{"data": []}]}'
    r = run(sessions, flaky(TemporaryError("503"), good))
    assert (r.status, r.attempts, r.error_kind) == ("succeeded", 2, None)


def test_run_out_of_retries_is_recorded_as_temporary(sessions):
    r = run(sessions, flaky(*[TemporaryError("503")] * 3))
    assert (r.status, r.attempts, r.error_kind) == ("failed", 3, "temporary")


def test_layout_change_is_recorded_as_permanent_without_retrying(sessions):
    r = run(sessions, flaky(b'{"results": []}'))
    assert (r.status, r.attempts, r.error_kind) == ("failed", 1, "permanent")


def test_alert_after_three_failures_in_a_row(sessions, caplog):
    for _ in range(3):
        run(sessions, flaky(PermanentError("bad password")))
    assert "ALERT" in caplog.text


def test_duplicate_check_across_runs_with_stored_times(sessions):
    """Regression: a repeat order checked against one already in the
    database used to crash when the database returned times without a
    timezone. Found by running the pipeline against misbehaving mocks."""
    import json
    from pipeline.adapters import referra as referra_adapter

    doc = json.loads((ROOT / "tests" / "fixtures" / "referra_scrape.json").read_text())
    first = dict(doc, rows=[r for r in doc["rows"] if r[0] != "RF-5"])
    second = doc  # now includes RF-5, the repeat order for cu_repeat01

    for content in (first, second):
        run_source(sessions, "referra", lambda c=content: json.dumps(c).encode(),
                   referra_adapter.parse, "application/json",
                   load_rules(ROOT / "rules"), load_fx(ROOT / "rules"), sleep=FakeSleep())

    from pipeline.db import Conversion
    with sessions() as s:
        runs = [r.status for r in s.scalars(select(Run).order_by(Run.id))]
        repeat = s.scalars(select(Conversion).where(Conversion.conversion_key == "RF-5")).one()
    assert runs == ["succeeded", "succeeded"]
    assert repeat.type == "ignored" and "duplicate of RF-4" in repeat.rule_applied
