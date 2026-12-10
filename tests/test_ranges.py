"""How far back a collection goes: chunking past the networks' 31-day
limit, and manual runs that ask for a specific range."""

from datetime import date
from pathlib import Path

import httpx

from dashboard import data
from pipeline import manual, scheduler
from pipeline.adapters import referra as referra_adapter
from pipeline.collectors import clickwell
from pipeline.collectors.chunks import chunks, join_csv
from pipeline.db import RunRequest, get_session_factory, init_db
from pipeline.sources import Source

ROOT = Path(__file__).parent.parent
FIXTURE = (ROOT / "tests" / "fixtures" / "referra_scrape.json").read_bytes()


def test_ninety_days_become_three_reports_with_no_gaps():
    parts = chunks(date(2026, 9, 4), date(2026, 12, 2))
    assert [(a.isoformat(), b.isoformat()) for a, b in parts] == [
        ("2026-09-04", "2026-10-04"), ("2026-10-05", "2026-11-04"), ("2026-11-05", "2026-12-02")]
    assert chunks(date(2026, 12, 1), date(2026, 12, 2)) == [(date(2026, 12, 1), date(2026, 12, 2))]


def test_joined_exports_keep_one_header():
    assert join_csv([b"a,b\n1,2\n", b"a,b\n3,4\n", b"a,b\n"]) == b"a,b\n1,2\n3,4\n"


def test_api_collection_is_split_into_31_day_requests():
    asked = []

    def handler(request):
        asked.append((request.url.params["from"], request.url.params["to"]))
        return httpx.Response(200, json={"data": [], "next_page": None})

    clickwell.collect("http://cw", "key", date(2026, 9, 4), date(2026, 12, 2),
                      transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert asked == [("2026-09-04", "2026-10-04"), ("2026-10-05", "2026-11-04"),
                     ("2026-11-05", "2026-12-02")]


def test_manual_run_collects_as_far_back_as_asked(tmp_path, monkeypatch):
    engine = data.get_engine(f"sqlite:///{tmp_path / 'r.db'}", read_only=False)
    init_db(engine)
    sessions = get_session_factory(engine)
    asked = []

    def fetch(days=7):
        asked.append(days)
        return FIXTURE

    source = Source("referra", fetch, referra_adapter.parse, "application/json")
    monkeypatch.setattr(manual, "BY_NAME", {"referra": source})
    monkeypatch.setattr(scheduler, "RULES_DIR", str(ROOT / "rules"))

    scheduler.run_once(sessions, source)                 # first collection: a month
    data.request_run(engine, "referra", "run", days=90)  # then someone asks for 90 days

    class Now:
        def add_job(self, func, args=(), **_):
            func(*args)
    manual.poll(Now(), sessions)

    assert asked == [31, 90]
    with sessions() as s:
        req = s.query(RunRequest).one()
    assert (req.status, req.days) == ("done", 90)
