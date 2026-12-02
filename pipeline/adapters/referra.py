"""Turns a scraped Referra table into SourceRows.

Columns are found by their header text, not their position, so a portal
that reorders columns still parses, and one that drops a column fails loudly.
"""

import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from pipeline.errors import PermanentError
from pipeline.models import SourceRow

SOURCE = "referra"
REQUIRED = ["Ref", "Time", "Merchant", "Action", "Sub ID", "Status",
            "Commission", "Order value", "Customer"]
CURRENCY_SYMBOLS = {"£": "GBP", "$": "USD", "€": "EUR"}
EMPTY = {"", "—", "-"}


class AdapterError(PermanentError):
    pass


def _money(text: str) -> tuple[Decimal | None, str | None]:
    """'£1,035.50' -> (Decimal('1035.50'), 'GBP')"""
    text = text.strip()
    if text in EMPTY:
        return None, None
    currency = CURRENCY_SYMBOLS.get(text[0])
    if currency is None:
        raise AdapterError(f"Unknown currency in {text!r}")
    try:
        return Decimal(text[1:].replace(",", "")), currency
    except InvalidOperation as exc:
        raise AdapterError(f"Not an amount: {text!r}") from exc


def parse(content: bytes) -> list[SourceRow]:
    try:
        doc = json.loads(content)
        tz = ZoneInfo(doc["account_timezone"])
        headers = [h.strip() for h in doc["headers"]]
    except (ValueError, KeyError) as exc:
        raise AdapterError(f"Unexpected scrape shape: {exc}") from exc

    missing = [h for h in REQUIRED if h not in headers]
    if missing:
        raise AdapterError(f"Table is missing columns: {missing}")
    col = {h: headers.index(h) for h in REQUIRED}

    rows = []
    for n, cells in enumerate(doc["rows"], start=1):
        if len(cells) != len(headers):
            raise AdapterError(f"Row {n} has {len(cells)} cells, expected {len(headers)}")
        get = lambda name: cells[col[name]].strip()

        try:
            # Displayed in the account timezone with no offset, so we attach
            # it. (In the one repeated hour when clocks go back, this picks
            # the first occurrence; minute precision is all Referra shows.)
            local = datetime.strptime(get("Time"), "%d/%m/%Y %H:%M")
        except ValueError as exc:
            raise AdapterError(f"Row {n}: bad time {get('Time')!r}") from exc

        commission, currency = _money(get("Commission"))
        order_value, _ = _money(get("Order value"))
        sub_id = get("Sub ID")
        customer = get("Customer")

        rows.append(SourceRow(
            source=SOURCE,
            conversion_id=get("Ref"),
            event_time=local.replace(tzinfo=tz),
            brand=get("Merchant"),
            event=get("Action"),
            click_id=None if sub_id in EMPTY else sub_id,
            status=get("Status").lower(),
            payout=commission,
            currency=currency,
            sale_amount=order_value,
            extra={"customer": "" if customer in EMPTY else customer},
        ))
    return rows
