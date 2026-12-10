"""Manual runs: the dashboard asks, the worker does it, the request records
what happened. Nothing here starts a browser or a real scheduler."""

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from dashboard import data
from pipeline import manual, scheduler
from pipeline.adapters import referra as referra_adapter
from pipeline.db import Run, RunRequest, get_session_factory, init_db
from pipeline.errors import PermanentError
from pipeline.sources import Source

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "referra_scrape.json"


class FakeScheduler:
    """Records jobs instead of running them later; run() runs them now."""

    def __init__(self):
        self.jobs = []

    def add_job(self, func, args=(), **_):
        self.jobs.append((func, args))

    def run(self):
        jobs, self.jobs = self.jobs, []
        for func, args in jobs:
            func(*args)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    engine = data.get_engine(url, read_only=False)
    init_db(engine)
    sessions = get_session_factory(engine)
    working = Source("referra", lambda **_: FIXTURE.read_bytes(),
                     referra_adapter.parse, "application/json")
    monkeypatch.setattr(manual, "BY_NAME", {"referra": working})
    monkeypatch.setattr(manual, "SOURCES", [working])
    monkeypatch.setattr(scheduler, "RULES_DIR", str(ROOT / "rules"))
    return engine, sessions, working


def requests(sessions):
    with sessions() as s:
        return s.scalars(select(RunRequest).order_by(RunRequest.id)).all()


def test_request_is_picked_up_and_records_its_run(setup):
    engine, sessions, _ = setup
    assert data.request_run(engine, "referra", "run")
    fake = FakeScheduler()
    manual.poll(fake, sessions)
    assert requests(sessions)[0].status == "queued"
    fake.run()

    req = requests(sessions)[0]
    assert req.status == "done" and req.run_id is not None
    with sessions() as s:
        assert s.get(Run, req.run_id).status == "succeeded"


def test_double_click_queues_only_one_request(setup):
    engine, sessions, _ = setup
    assert data.request_run(engine, "referra", "run")
    assert not data.request_run(engine, "referra", "run")
    assert len(requests(sessions)) == 1


def test_failed_run_marks_the_request_failed_with_the_reason(setup, monkeypatch):
    engine, sessions, working = setup

    def refused(**_):
        raise PermanentError("Login rejected: check the username and password.")
    monkeypatch.setattr(manual, "BY_NAME", {"referra": working._replace(fetch=refused)
                                            if hasattr(working, "_replace") else
                                            Source("referra", refused, working.parse,
                                                   working.content_type)})
    data.request_run(engine, "referra", "run")
    fake = FakeScheduler()
    manual.poll(fake, sessions)
    fake.run()
    req = requests(sessions)[0]
    assert req.status == "failed" and "Login rejected" in req.note


def test_recalculate_request_reports_how_many_changed(setup):
    engine, sessions, _ = setup
    data.request_run(engine, "referra", "run")
    fake = FakeScheduler()
    manual.poll(fake, sessions)
    fake.run()
    data.request_run(engine, "referra", "reprocess")
    manual.poll(fake, sessions)
    fake.run()
    req = requests(sessions)[-1]
    assert req.status == "done" and req.note == "0 conversion(s) changed."


def test_unfinished_requests_are_retried_after_a_restart(setup):
    engine, sessions, _ = setup
    data.request_run(engine, "referra", "run")
    manual.poll(FakeScheduler(), sessions)      # queued, then the worker "dies"
    manual.recover(sessions)
    req = requests(sessions)[0]
    assert req.status == "pending" and "restarted" in req.note


def test_manual_and_scheduled_runs_never_overlap(setup):
    _, sessions, working = setup
    lock = scheduler.LOCKS.setdefault("referra", __import__("threading").Lock())
    with lock:  # a scheduled run is in progress
        assert scheduler.run_once(sessions, working, wait=False) is None
    assert scheduler.run_once(sessions, working, wait=False) is not None


def test_changed_rules_are_applied_to_everything_collected(setup, tmp_path):
    import shutil
    engine, sessions, working = setup
    rules_dir = tmp_path / "rules"
    shutil.copytree(ROOT / "rules", rules_dir)

    manual.watch_rules(sessions, str(rules_dir))          # nothing collected yet
    assert requests(sessions) == []

    scheduler.run_once(sessions, working)                 # collect something
    manual.watch_rules(sessions, str(rules_dir))          # same rules: nothing to do
    assert requests(sessions) == []

    path = rules_dir / "greenbasket.yaml"                  # someone edits a rule
    path.write_text(path.read_text().replace("sale_amount_below: 25", "sale_amount_below: 20"))
    manual.watch_rules(sessions, str(rules_dir))
    manual.watch_rules(sessions, str(rules_dir))          # checked again: still one request
    reqs = requests(sessions)
    assert [(r.source, r.action, r.requested_by) for r in reqs] == [
        ("all", "reprocess", "rules change")]


def test_a_broken_rules_file_does_not_trigger_a_recalculation(setup, tmp_path):
    import shutil
    engine, sessions, working = setup
    rules_dir = tmp_path / "rules"
    shutil.copytree(ROOT / "rules", rules_dir)
    manual.watch_rules(sessions, str(rules_dir))
    scheduler.run_once(sessions, working)
    (rules_dir / "forkful.yaml").write_text("brand: Forkful\nrules: [oops\n")
    manual.watch_rules(sessions, str(rules_dir))
    assert requests(sessions) == []


def test_first_start_after_an_upgrade_recalculates_existing_data(setup):
    """A system that collected data before rules were tracked can't know
    which rules were applied, so it recalculates once to be safe."""
    engine, sessions, working = setup
    scheduler.run_once(sessions, working)
    manual.watch_rules(sessions, str(ROOT / "rules"))
    assert [(r.action, r.requested_by) for r in requests(sessions)] == [
        ("reprocess", "rules change")]


def test_preview_rules_changes_nothing_and_reports_the_difference(tmp_path, capsys):
    """Lowering Greenbasket's minimum order is previewed, not applied."""
    import shutil

    from pipeline import cli
    from pipeline.adapters import referra as referra_adapter
    from pipeline.db import Conversion, get_session_factory, init_db
    from pipeline.engine import load_rules
    from pipeline.engine.rules import load_fx
    from pipeline.ingest import run_source

    root = Path(__file__).parent.parent
    engine = data.get_engine(f"sqlite:///{tmp_path / 'p.db'}", read_only=False)
    init_db(engine)
    sessions = get_session_factory(engine)
    run_source(sessions, "referra",
               lambda: (root / "tests/fixtures/referra_scrape.json").read_bytes(),
               referra_adapter.parse, "application/json",
               load_rules(root / "rules"), load_fx(root / "rules"))
    with sessions() as s:
        before = sorted((c.conversion_key, c.type) for c in s.query(Conversion))

    edited = tmp_path / "rules"
    shutil.copytree(root / "rules", edited)
    text = (edited / "greenbasket.yaml").read_text()
    (edited / "greenbasket.yaml").write_text(text.replace("sale_amount_below: 25", "sale_amount_below: 1"))
    assert cli.preview_rules(sessions, str(edited)) == 0
    out = capsys.readouterr().out
    assert "Greenbasket" in out and "Nothing was saved" in out

    with sessions() as s:
        assert sorted((c.conversion_key, c.type) for c in s.query(Conversion)) == before
