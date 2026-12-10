"""The world clock, reprocessing stored raw reports, and scheduled runs."""

import json
import random
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from mocks.datagen import clickwell as cw_data
from mocks.datagen import kestrel
from mocks.datagen import partnerhive as ph_data
from mocks.datagen import referra as rf_data
from pipeline import scheduler
from pipeline.adapters import kestrel_email
from pipeline.adapters import referra as referra_adapter
from pipeline.db import Conversion, Run, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.engine.rules import load_fx
from pipeline.ingest import reprocess_source, run_source
from pipeline.sources import Source
from tests.test_email import bundle

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "referra_scrape.json"


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://")
    init_db(engine)
    return get_session_factory(engine)


# ---------- world clock ----------

@pytest.mark.parametrize("module, id_key, status_key, pending", [
    (ph_data, "Conversion ID", "Status", "pending"),
    (cw_data, "id", "status", "pending"),
    (rf_data, "ref", "status", "Pending"),
])
def test_world_clock_adds_rows_and_settles_old_pending_ones(module, id_key, status_key, pending):
    rows = module.generate()
    before = len(rows)
    rng = random.Random(3)
    now = datetime.now(timezone.utc)
    # Two simulated days in hourly ticks.
    added = sum(len(module.tick(rows, rng, now + timedelta(hours=i), seconds=3600))
                for i in range(48))
    assert added > 0 and len(rows) == before + added
    ids = [r[id_key] for r in rows]
    assert len(ids) == len(set(ids)), "conversion IDs must stay unique"
    when = "when" if module is rf_data else "_when"
    stale = [r for r in rows if r[status_key] == pending
             and now - r[when] > timedelta(days=3)]
    assert stale == []


@pytest.mark.parametrize("module", [ph_data, cw_data, rf_data])
def test_world_clock_runs_at_the_same_pace_as_the_history(module):
    """Regression: the first world clock added in an hour what the history
    has in a week, so today dwarfed every earlier day on the dashboard."""
    rows = module.generate()
    rng = random.Random(9)
    now = datetime.now(timezone.utc)
    per_day = sum(len(module.tick(rows, rng, now + timedelta(minutes=2 * i)))
                  for i in range(720 * 2)) / 2
    assert 8 <= per_day <= 30


# ---------- reprocessing ----------

def test_reprocess_applies_a_changed_rule_without_collecting(sessions, tmp_path):
    rules_dir = tmp_path / "rules"
    shutil.copytree(ROOT / "rules", rules_dir)
    content = FIXTURE.read_bytes()
    run_source(sessions, "referra", lambda: content, referra_adapter.parse,
               "application/json", load_rules(rules_dir), load_fx(rules_dir))

    # The business lowers Greenbasket's minimum order from £25 to £20.
    path = rules_dir / "greenbasket.yaml"
    path.write_text(path.read_text().replace("sale_amount_below: 25",
                                             "sale_amount_below: 20"))
    counts = reprocess_source(sessions, "referra", referra_adapter.parse,
                              load_rules(rules_dir), load_fx(rules_dir))

    with sessions() as s:
        order = s.scalars(select(Conversion).where(Conversion.conversion_key == "RF-7")).one()
        statuses = [r.status for r in s.scalars(select(Run).order_by(Run.id))]
    assert order.type == "sale"                      # £22.50 now qualifies
    assert order.history[-1]["type"] == "ignored"    # and history shows the change
    assert counts["changed"] == 1
    assert statuses == ["succeeded", "reprocessed"]


def test_reprocessing_twice_changes_nothing(sessions):
    content = FIXTURE.read_bytes()
    rules, fx = load_rules(ROOT / "rules"), load_fx(ROOT / "rules")
    run_source(sessions, "referra", lambda: content, referra_adapter.parse,
               "application/json", rules, fx)
    first = reprocess_source(sessions, "referra", referra_adapter.parse, rules, fx)
    second = reprocess_source(sessions, "referra", referra_adapter.parse, rules, fx)
    assert first["changed"] == second["changed"] == 0
    assert second["new"] == 0


def test_reprocess_does_not_revive_rows_removed_by_a_correction(sessions):
    day = datetime(2026, 11, 24).date()
    rows = kestrel.appointments_for(day)
    rules, fx = load_rules(ROOT / "rules"), load_fx(ROOT / "rules")
    for content in (bundle(kestrel.build_report(day, rows)),
                    bundle(kestrel.build_report(day, rows),
                           kestrel.build_report(day, kestrel.corrected(rows),
                                                is_corrected=True))):
        run_source(sessions, "email", lambda c=content: c, kestrel_email.parse,
                   "application/json", rules, fx, replaces_report_dates=True)

    reprocess_source(sessions, "email", kestrel_email.parse, rules, fx,
                     replaces_report_dates=True)
    with sessions() as s:
        removed = s.scalars(select(Conversion).where(
            Conversion.conversion_key == rows[-1]["Appointment ID"])).one()
    assert removed.rule_applied.startswith("removed:")


# ---------- scheduled runs ----------

def test_broken_rules_file_fails_the_run_instead_of_the_worker(sessions, tmp_path, monkeypatch):
    shutil.copytree(ROOT / "rules", tmp_path / "rules")
    (tmp_path / "rules" / "forkful.yaml").write_text("brand: Forkful\nrules: [oops\n")
    monkeypatch.setattr(scheduler, "RULES_DIR", str(tmp_path / "rules"))

    source = Source("referra", lambda: FIXTURE.read_bytes(),
                    referra_adapter.parse, "application/json")
    scheduler.run_once(sessions, source)

    with sessions() as s:
        run = s.scalars(select(Run)).one()
    assert (run.status, run.error_kind) == ("failed", "permanent")
    assert "Rules files are invalid" in run.error


def test_each_source_can_have_its_own_interval(monkeypatch):
    monkeypatch.setenv("INTERVAL_CLICKWELL", "5")
    assert scheduler.interval_for("clickwell") == 5
    assert scheduler.interval_for("partnerhive") == 15


def test_the_reports_inbox_is_read_once_a_day(monkeypatch):
    from pipeline import settings
    assert settings.daily_time("email") == ("07:00", "America/Chicago")
    assert settings.daily_time("clickwell") is None
    assert settings.schedule_text("email") == "Read once a day at 07:00 Chicago time"
    assert settings.stale_after("email").total_seconds() == 26 * 3600
    monkeypatch.setenv("EMAIL_CHECK_TIME", "08:30")
    assert settings.schedule_text("email") == "Read once a day at 08:30 Chicago time"
