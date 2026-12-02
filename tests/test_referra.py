"""Referra: scraped table text, account timezone, money formats,
repeat orders and minimum order values."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from pipeline.adapters.referra import AdapterError, parse
from pipeline.engine import apply_rules, load_rules
from pipeline.engine.rules import load_fx

ROOT = Path(__file__).parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "referra_scrape.json"


@pytest.fixture(scope="module")
def decisions():
    rows = parse(FIXTURE.read_bytes())
    result, unknown = apply_rules(rows, load_rules(ROOT / "rules"),
                                  load_fx(ROOT / "rules"))
    assert unknown == []
    return {d.row.conversion_id: d for d in result}


def test_lead_counted(decisions):
    assert decisions["RF-1"].type == "lead"
    assert decisions["RF-1"].revenue_usd == Decimal("150.00")


def test_disqualified_lead_is_reversed(decisions):
    assert decisions["RF-2"].type == "reversed"


def test_account_timezone_is_applied_before_brand_timezone(decisions):
    # 23:30 on Nov 19 in Chicago is 22:30 on Nov 19 in Denver...
    assert decisions["RF-3"].local_date == date(2026, 11, 19)
    # ...while 18:30 on Nov 20 in Chicago is 00:30 on Nov 21 in London.
    assert decisions["RF-6"].local_date == date(2026, 11, 21)


def test_repeat_order_from_same_customer_is_not_paid(decisions):
    assert decisions["RF-4"].type == "sale"
    assert decisions["RF-5"].type == "ignored"
    assert "duplicate of RF-4" in decisions["RF-5"].rule_applied


def test_money_with_symbols_and_thousands_separators(decisions):
    assert decisions["RF-6"].row.sale_amount == Decimal("1035.50")
    assert decisions["RF-4"].revenue_usd == Decimal("44.45")  # £35 at 1.27


def test_order_under_minimum_is_not_paid(decisions):
    assert decisions["RF-7"].type == "ignored"
    assert decisions["RF-7"].rule_applied.startswith("under_minimum")


def test_order_exactly_at_minimum_is_paid(decisions):
    assert decisions["RF-8"].type == "sale"


def test_cancelled_order_is_reversed(decisions):
    assert decisions["RF-9"].type == "reversed"


def test_reordered_columns_still_parse():
    doc = json.loads(FIXTURE.read_text())
    order = list(reversed(range(len(doc["headers"]))))
    doc["headers"] = [doc["headers"][i] for i in order]
    doc["rows"] = [[row[i] for i in order] for row in doc["rows"]]
    rows = parse(json.dumps(doc).encode())
    assert rows[0].conversion_id == "RF-1"
    assert rows[0].brand == "Brightroof"


def test_missing_column_fails_loudly():
    doc = json.loads(FIXTURE.read_text())
    doc["headers"][0] = "Reference"
    with pytest.raises(AdapterError, match="missing columns"):
        parse(json.dumps(doc).encode())
