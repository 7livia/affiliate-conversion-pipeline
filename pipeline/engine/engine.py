"""The rules engine: turns SourceRows into Decisions.

Pure logic, no database or network, which keeps it easy to test.
Every Decision records which rule produced it.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from pipeline.engine.rules import BrandRules, Condition, FxRates, Revenue
from pipeline.models import SourceRow

CENTS = Decimal("0.01")


@dataclass
class Decision:
    row: SourceRow
    type: str                       # lead | sale | reversed | ignored
    rule_applied: str
    local_date: date
    revenue_usd: Decimal | None = None
    original_amount: Decimal | None = None
    original_currency: str | None = None
    dedupe_key: str | None = None


def _matches(cond: Condition, row: SourceRow) -> bool:
    def one_of(expected, actual):
        if expected is None:
            return True
        options = [expected] if isinstance(expected, str) else expected
        return actual.lower() in (o.lower() for o in options)

    if not one_of(cond.event, row.event):
        return False
    if not one_of(cond.status, row.status):
        return False
    if cond.sale_amount_below is not None and (
        row.sale_amount is None or row.sale_amount >= cond.sale_amount_below
    ):
        return False
    return all(
        row.extra.get(key, "").lower() == value.lower()
        for key, value in cond.fields.items()
    )


def _revenue(rev: Revenue, row: SourceRow, fx: FxRates):
    """Return (amount in its own currency, currency)."""
    if rev.fixed is not None:
        return rev.fixed, rev.currency
    if rev.percent_of_sale is not None:
        if row.sale_amount is None:
            return None, rev.currency
        return row.sale_amount * rev.percent_of_sale / 100, rev.currency
    return row.payout, (row.currency or rev.currency)


def _to_usd(amount: Decimal | None, currency: str, fx: FxRates) -> Decimal | None:
    if amount is None:
        return None
    if currency == "USD":
        return amount.quantize(CENTS, ROUND_HALF_UP)
    if currency not in fx.to_usd:
        raise ValueError(f"No exchange rate for {currency}")
    return (amount * fx.to_usd[currency]).quantize(CENTS, ROUND_HALF_UP)


def apply_rules(
    rows: list[SourceRow],
    rules: dict[tuple[str, str], BrandRules],
    fx: FxRates,
    first_seen: dict[tuple[str, str], tuple[datetime, str]] | None = None,
) -> tuple[list[Decision], list[SourceRow]]:
    """Classify rows. Returns (decisions, rows for brands with no rules file).

    first_seen maps (brand, dedupe key) -> (event_time, conversion_id) of the
    earliest counted conversion already stored, so duplicates are caught
    across runs, not only within one file.
    """
    first_seen = dict(first_seen or {})
    decisions, unknown = [], []

    for row in sorted(rows, key=lambda r: r.event_time):
        brand = rules.get((row.source, row.brand))
        if brand is None:
            unknown.append(row)
            continue

        local_date = row.event_time.astimezone(brand.tz).date()

        def decide(type_, reason, **kw):
            decisions.append(Decision(row, type_, reason, local_date, **kw))

        # 1. Is this conversion ours?
        flag = ""
        if not row.click_id:
            if brand.click_ids.missing == "ignore":
                decide("ignored", "click_ids: no click ID")
                continue
            flag = " [flag: no click ID]"
        elif not row.click_id.startswith(brand.click_ids.ours_prefix):
            decide("ignored", "click_ids: belongs to another affiliate")
            continue

        # 2. First matching rule wins.
        rule = next((r for r in brand.rules if _matches(r.when, row)), None)
        if rule is None:
            decide("ignored", f"no rule matched event {row.event!r} / "
                              f"status {row.status!r}" + flag)
            continue
        label = f"{rule.name}" + (f": {rule.reason}" if rule.reason else "")

        # 3. Duplicates: only the first conversion per key is counted.
        dedupe_key = None
        if rule.dedupe:
            value = row.extra.get(rule.dedupe.field, "")
            if value:
                dedupe_key = value
                seen = first_seen.get((row.brand, value))
                if seen and seen[1] != row.conversion_id and seen[0] <= row.event_time:
                    decide("ignored",
                           f"{rule.name}: duplicate of {seen[1]} "
                           f"(same {rule.dedupe.field})" + flag,
                           dedupe_key=dedupe_key)
                    continue
                if not seen or row.event_time < seen[0]:
                    first_seen[(row.brand, value)] = (row.event_time, row.conversion_id)

        # 4. Revenue.
        amount, currency = None, None
        if rule.revenue:
            amount, currency = _revenue(rule.revenue, row, fx)
        revenue_usd = _to_usd(amount, currency, fx) if currency else None
        if rule.then == "reversed":
            revenue_usd = Decimal("0.00")
        elif rule.then == "ignored":
            revenue_usd = None

        decide(rule.then, label + flag, revenue_usd=revenue_usd,
               original_amount=amount, original_currency=currency,
               dedupe_key=dedupe_key)

    return decisions, unknown
