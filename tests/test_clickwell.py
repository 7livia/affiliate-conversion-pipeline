"""Clickwell: API pages, timestamps with offsets, plans, refunds."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from pipeline.adapters.clickwell import AdapterError, parse
from pipeline.engine import apply_rules, load_rules
from pipeline.engine.rules import load_fx

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def decisions():
    rows = parse((FIXTURES / "clickwell_pull.json").read_bytes())
    result, unknown = apply_rules(rows, load_rules(ROOT / "rules"),
                                  load_fx(ROOT / "rules"))
    assert unknown == []
    return {d.row.conversion_id: d for d in result}


def test_rows_from_every_page_are_read():
    rows = parse((FIXTURES / "clickwell_pull.json").read_bytes())
    assert len(rows) == 6


def test_one_customer_can_have_two_paid_events(decisions):
    assert decisions["cw_1"].type == "lead"
    assert decisions["cw_1"].revenue_usd == Decimal("120.00")
    assert decisions["cw_2"].type == "sale"
    assert decisions["cw_2"].revenue_usd == Decimal("400.00")


def test_offset_timestamps_land_on_the_brands_own_day(decisions):
    # 02:30 New York on Nov 21 is 23:30 on Nov 20 in Los Angeles.
    assert decisions["cw_3"].local_date == date(2026, 11, 20)
    # 18:30 New York on Nov 20 is 00:30 on Nov 21 in Berlin.
    assert decisions["cw_4"].local_date == date(2026, 11, 21)


def test_revenue_depends_on_plan_and_is_converted_to_usd(decisions):
    d = decisions["cw_4"]
    assert d.type == "sale"
    assert (d.original_amount, d.original_currency) == (Decimal("60"), "EUR")
    assert d.revenue_usd == Decimal("64.80")  # 60 EUR at the demo rate 1.08


def test_refund_is_reversed(decisions):
    assert decisions["cw_5"].type == "reversed"
    assert decisions["cw_5"].revenue_usd == Decimal("0.00")


def test_free_trial_is_not_payable(decisions):
    assert decisions["cw_6"].type == "ignored"
    assert decisions["cw_6"].rule_applied.startswith("trial")


def test_unexpected_api_shape_fails_loudly():
    with pytest.raises(AdapterError):
        parse(b'{"results": []}')
