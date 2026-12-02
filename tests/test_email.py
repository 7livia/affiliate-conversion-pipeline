"""Kestrel Energy's emailed reports: formats, subjects, corrections,
and safe re-ingestion. Emails are built with the same code the mock
brand mailer uses, so tests and demo stay in step."""

import base64
import json
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from mocks.datagen import kestrel
from pipeline.adapters.kestrel_email import (
    TZ, AdapterError, parse, report_date_from_subject)
from pipeline.db import Conversion, Run, get_session_factory, init_db
from pipeline.engine import apply_rules, load_rules
from pipeline.engine.rules import load_fx
from pipeline.ingest import run_source

ROOT = Path(__file__).parent.parent
DAY = date(2026, 11, 24)


def bundle(*messages) -> bytes:
    return json.dumps({"messages": [
        {"uid": i, "raw": base64.b64encode(m.as_bytes()).decode()}
        for i, m in enumerate(messages, start=1)
    ]}).encode()


def sent_on(day):
    return datetime(day.year, day.month, day.day, 6, 0, tzinfo=TZ)


@pytest.mark.parametrize("subject, expected", [
    ("Daily Report 24/11", DAY),
    ("Daily report – Nov 24", DAY),
    ("Kestrel appointments 2026-11-24", DAY),
    ("CORRECTED: Daily Report 24/11", DAY),
])
def test_report_date_from_every_subject_style(subject, expected):
    assert report_date_from_subject(subject, sent_on(DAY + timedelta(days=1))) == expected


def test_subject_without_year_across_new_year():
    sent = sent_on(date(2027, 1, 1))
    assert report_date_from_subject("Daily Report 31/12", sent) == date(2026, 12, 31)


def test_csv_and_html_reports_give_identical_rows():
    rows = kestrel.appointments_for(DAY)
    from_csv = parse(bundle(kestrel.build_report(DAY, rows)))
    from_html = parse(bundle(kestrel.build_report(DAY, rows, as_html=True)))
    strip = lambda rs: [(r.conversion_id, r.event_time, r.click_id, r.status) for r in rs]
    assert strip(from_csv) == strip(from_html)
    assert len(from_csv) == len(rows)


def test_unrelated_mail_is_ignored():
    rows = parse(bundle(*kestrel.unrelated_messages(DAY)))
    assert rows == []


def test_corrected_report_wins_even_if_plain_resend_arrives_later():
    rows = kestrel.appointments_for(DAY)
    fixed = kestrel.corrected(rows)
    parsed = parse(bundle(
        kestrel.build_report(DAY, rows),
        kestrel.build_report(DAY, fixed, is_corrected=True),
        kestrel.build_report(DAY, rows),  # e.g. the mailer restarted
    ))
    assert [r.conversion_id for r in parsed] == [r["Appointment ID"] for r in fixed]


def test_kept_is_paid_and_no_show_is_not():
    rows = parse(bundle(kestrel.build_report(DAY, kestrel.appointments_for(DAY))))
    decisions, unknown = apply_rules(rows, load_rules(ROOT / "rules"),
                                     load_fx(ROOT / "rules"))
    assert unknown == []
    for d in decisions:
        if not d.row.click_id or d.row.click_id.startswith("7f"):
            expected = "lead" if d.row.status == "kept" else "ignored"
            assert d.type == expected
            assert d.local_date == DAY


def test_report_without_data_fails_loudly():
    msg = kestrel.build_report(DAY, kestrel.appointments_for(DAY))
    msg.clear_content()
    msg.set_content("Sorry, forgot the attachment!")
    with pytest.raises(AdapterError, match="No CSV attachment"):
        parse(bundle(msg))


def test_correction_replaces_earlier_report_in_the_database():
    """End to end through ingestion: the corrected report flips a kept
    appointment to a no-show and removes a row entered twice."""
    engine = create_engine("sqlite://")
    init_db(engine)
    sessions = get_session_factory(engine)
    rules, fx = load_rules(ROOT / "rules"), load_fx(ROOT / "rules")

    day = next(d for d in (DAY - timedelta(days=n) for n in range(30))
               if sum(r["Outcome"] == "Kept" and r["Click Ref"].startswith("7f")
                      for r in kestrel.appointments_for(d)) >= 2)
    rows = kestrel.appointments_for(day)
    first = bundle(kestrel.build_report(day, rows))
    second = bundle(kestrel.build_report(day, rows),
                    kestrel.build_report(day, kestrel.corrected(rows), is_corrected=True))

    run = partial(run_source, sessions, "email", parse=parse,
                  content_type="application/json", rules=rules, fx=fx,
                  replaces_report_dates=True)
    run(fetch=lambda: first)
    with sessions() as s:
        kept_before = s.scalars(select(Conversion).where(Conversion.type == "lead")).all()
    run(fetch=lambda: second)
    run(fetch=lambda: second)  # same mailbox again: nothing changes

    with sessions() as s:
        runs = [r.status for r in s.scalars(select(Run).order_by(Run.id))]
        assert runs == ["succeeded", "succeeded", "unchanged"]
        convs = {c.conversion_key: c for c in s.scalars(select(Conversion))}
        removed_id = rows[-1]["Appointment ID"]
        assert convs[removed_id].rule_applied.startswith("removed:")
        assert convs[removed_id].type == "ignored"
        flipped = [c for c in convs.values() if c.history and c.type == "ignored"
                   and c.conversion_key != removed_id]
        assert len(flipped) == 1 and flipped[0].history[-1]["type"] == "lead"
        leads_after = [c for c in convs.values() if c.type == "lead"]
        assert len(leads_after) < len(kept_before)
