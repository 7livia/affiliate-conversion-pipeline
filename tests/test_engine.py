"""Each planted edge case gets its own readable test.

Run with:  pytest
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from pipeline.adapters.partnerhive import AdapterError, parse
from pipeline.engine import apply_rules, load_rules
from pipeline.engine.rules import load_fx

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def result():
    rows = parse((FIXTURES / "partnerhive_sunforge.csv").read_bytes())
    rules = load_rules(ROOT / "rules")
    fx = load_fx(ROOT / "rules")
    decisions, unknown = apply_rules(rows, rules, fx)
    return {d.row.conversion_id: d for d in decisions}, unknown


def test_normal_lead_is_counted_at_fixed_revenue(result):
    d = result[0]["PH-1"]
    assert d.type == "lead"
    assert d.revenue_usd == Decimal("180.00")
    assert d.rule_applied.startswith("lead")


def test_other_affiliates_click_is_ignored(result):
    d = result[0]["PH-2"]
    assert d.type == "ignored"
    assert "another affiliate" in d.rule_applied


def test_missing_click_id_still_counts_but_is_flagged(result):
    d = result[0]["PH-3"]
    assert d.type == "lead"
    assert "no click ID" in d.rule_applied


def test_non_homeowner_is_not_payable(result):
    d = result[0]["PH-4"]
    assert d.type == "ignored"
    assert d.revenue_usd is None
    assert d.rule_applied.startswith("not_homeowner")


def test_same_phone_twice_counts_only_the_first(result):
    decisions = result[0]
    assert decisions["PH-5"].type == "lead"
    assert decisions["PH-6"].type == "ignored"
    assert "duplicate of PH-5" in decisions["PH-6"].rule_applied


def test_duplicate_detected_across_runs():
    rows = [r for r in parse((FIXTURES / "partnerhive_sunforge.csv").read_bytes())
            if r.conversion_id == "PH-6"]
    rules, fx = load_rules(ROOT / "rules"), load_fx(ROOT / "rules")
    earlier = datetime(2026, 11, 20, 19, 0, tzinfo=timezone.utc)
    decisions, _ = apply_rules(rows, rules, fx,
                               first_seen={("SunForge Solar", "ph_dupe"): (earlier, "PH-5")})
    assert decisions[0].type == "ignored"


def test_early_utc_hours_fall_on_previous_day_in_arizona(result):
    d = result[0]["PH-7"]  # 02:30 UTC on Nov 21 is 19:30 on Nov 20 in Phoenix
    assert d.local_date == date(2026, 11, 20)


def test_rejected_lead_is_reversed_with_zero_revenue(result):
    d = result[0]["PH-8"]
    assert d.type == "reversed"
    assert d.revenue_usd == Decimal("0.00")


def test_brand_without_rules_file_is_skipped(result):
    assert [r.conversion_id for r in result[1]] == ["PH-9"]


def test_portal_change_fails_loudly():
    with pytest.raises(AdapterError, match="missing columns"):
        parse(b"Conversion ID,When,Advertiser\nPH-1,2026-11-20,SunForge Solar\n")


def test_rules_file_typo_is_rejected(tmp_path):
    (tmp_path / "bad.yaml").write_text(
        "brand: X\nsource: partnerhive\nvertical: solar\n"
        "timezone: America/Phoenix\nclick_ids: {ours_prefix: '7f'}\n"
        "rules:\n  - name: lead\n    when: {stauts: approved}\n    then: lead\n"
    )
    with pytest.raises(ValueError, match="bad.yaml"):
        load_rules(tmp_path)
