"""Networks' monthly statements: read from the inbox, stored, and compared
with what we counted."""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from mocks import statements as mock
from mocks.datagen import partnerhive as ph_data
from pipeline import statements
from pipeline.adapters import partnerhive as ph_adapter
from pipeline.db import Run, StatementLine, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.engine.rules import load_fx
from pipeline.ingest import run_source
from tests.test_email import bundle

from dashboard import data

ROOT = Path(__file__).parent.parent
MONTH = date(2026, 11, 1)
NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


def test_mock_statement_lists_approved_conversions_except_the_planted_few():
    rows = ph_data.generate(today=NOW.date())
    lines = mock.statement_lines("partnerhive", rows, MONTH)
    approved = [r for r in rows if r["Status"] == "approved"
                and MONTH <= r["_when"].date() < date(2026, 12, 1)
                and float(r["Payout"] or r["Sale Amount"] or 0) > 0
                and mock.ours(r["Click ID"])]
    left_off = [r for r in approved if mock.left_off(r["Conversion ID"])]
    assert left_off, "the demo needs at least one planted difference"
    assert len(lines) == len(approved) - len(left_off)


def test_read_newest_statement_and_compare(tmp_path):
    url = f"sqlite:///{tmp_path / 's.db'}"
    engine = data.get_engine(url)
    init_db(engine)
    sessions = get_session_factory(engine)

    rows = ph_data.generate(today=NOW.date())
    csv_bytes = ph_data_csv(rows)
    run_source(sessions, "partnerhive", lambda: csv_bytes, ph_adapter.parse, "text/csv",
               load_rules(ROOT / "rules"), load_fx(ROOT / "rules"))

    lines = mock.statement_lines("partnerhive", rows, MONTH)
    old = mock.build_statement("partnerhive", MONTH, lines[:3], sent_at=NOW - timedelta(days=1))
    new = mock.build_statement("partnerhive", MONTH, lines, sent_at=NOW)
    other = mock.build_statement("referra", MONTH, [], sent_at=NOW)
    other.replace_header("From", "Someone <someone@else.example>")
    content = bundle(old, new, other)
    statements.statements_once(sessions, fetch=lambda: content)

    with sessions() as s:
        assert s.query(StatementLine).count() == len(lines)      # newest replaced oldest
        assert s.query(Run).filter_by(source="statements").one().status == "succeeded"

    brand = next(b for b in ("SunForge Solar", "Parlo", "Hearth & Ladle")
                 if any(r["Advertiser"] == b and mock.left_off(r["Conversion ID"])
                        and r["Status"] == "approved" for r in rows))
    check = data.statement_check(engine, "partnerhive", brand, MONTH)
    missing = check["differences"]
    assert (missing["issue"] == "Counted by us, missing from the statement").any()
    assert check["received_at"] is not None
    assert data.statement_check(engine, "clickwell", brand, MONTH) is None


def ph_data_csv(rows) -> bytes:
    """Partnerhive's export, as the portal would give it."""
    import csv
    import io
    cols = [c for c in rows[0] if not c.startswith("_")]
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue().encode()


def test_subject_and_month():
    assert statements.SUBJECT.match("Partnerhive statement – November 2026")[2] == "November 2026"
    assert statements.SUBJECT.match("Partnerhive: what's new this month") is None
    assert statements.last_month(date(2026, 1, 9)) == date(2025, 12, 1)
    assert json.loads(bundle())["messages"] == []
