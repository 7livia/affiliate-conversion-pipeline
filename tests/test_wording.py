"""The dashboard speaks plain language. These pin down the sentences."""

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from dashboard import wording as w
from pipeline.engine import load_rules

RULES = load_rules(Path(__file__).parent.parent / "rules")
FORKFUL = RULES[("referra", "Forkful")]
SUNFORGE = RULES[("partnerhive", "SunForge Solar")]


@pytest.mark.parametrize("recorded, type_, rules, expected", [
    ("click_ids: belongs to another affiliate", "ignored", FORKFUL,
     "Not ours: the click came from another affiliate."),
    ("first_order: duplicate of RF-4 (same customer)", "ignored", FORKFUL,
     "Repeat from the same customer (the first one was RF-4). Only the first one is paid."),
    ("lead: duplicate of PH-1 (same sub2)", "ignored", SUNFORGE,
     "Repeat from the same phone number (the first one was PH-1). Only the first one is paid."),
    ("first_order", "sale", FORKFUL, "Paid sale at £35.00 per sale."),
    ("cancelled: order cancelled", "reversed", FORKFUL, "Order cancelled."),
    ("not_homeowner: not a homeowner, so not payable", "ignored", SUNFORGE,
     "Not a homeowner, so not payable."),
    ("no rule matched event 'Refund' / status 'confirmed'", "ignored", FORKFUL,
     "A “Refund” with status “confirmed” isn't something Forkful pays for."),
])
def test_decisions_become_sentences(recorded, type_, rules, expected):
    assert w.explain(recorded, type_, rules) == expected


def test_missing_click_id_flag_adds_a_note():
    text = w.explain("first_order [flag: no click ID]", "sale", FORKFUL)
    assert text.startswith("Paid sale at £35.00 per sale.")
    assert "worth checking with the advertiser" in text


def test_how_we_count_reads_like_the_rules_file():
    lines = w.how_we_count(SUNFORGE)
    assert lines[0] == "Days are counted in Phoenix time."
    assert ("“New Lead” events where homeowner is “no” → Not counted "
            "(not a homeowner, so not payable).") in lines
    assert any("Only the first per phone number is paid" in line for line in lines)


def test_amounts_dates_and_times_are_human():
    assert w.money(1035.5, "GBP") == "£1,035.50"
    assert w.money(None) == "—"
    assert w.day(date(2026, 11, 30)) == "Mon 30 Nov"
    assert w.city("America/Los_Angeles") == "Los Angeles"
    assert w.joined(["Brightroof", "Forkful", "Greenbasket"]) == "Brightroof, Forkful and Greenbasket"
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert w.ago(datetime(2026, 12, 3, 11, 45, tzinfo=timezone.utc), now) == "15 min ago"


@pytest.mark.parametrize("kind, error, fragment", [
    ("permanent", "PermanentError: Login rejected: check the password", "login was refused"),
    ("permanent", "AdapterError: Table is missing columns: ['Sub ID']", "changed its website"),
    ("temporary", "Gave up after 3 attempts: 503", "keeps trying automatically"),
    ("permanent", "Rules files are invalid: forkful.yaml", "rules file has a mistake"),
    ("unexpected", "TypeError: oops", "inside the system itself"),
])
def test_problems_say_what_to_do(kind, error, fragment):
    assert fragment in w.problem(kind, error)
