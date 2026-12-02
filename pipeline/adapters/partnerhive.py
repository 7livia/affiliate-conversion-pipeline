"""Turns a Partnerhive CSV export into SourceRows."""

import csv
import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from pipeline.errors import PermanentError
from pipeline.models import SourceRow

SOURCE = "partnerhive"

REQUIRED_COLUMNS = {
    "Conversion ID", "Date (UTC)", "Advertiser", "Event", "Click ID",
    "Status", "Payout", "Currency", "Sale Amount",
}


class AdapterError(PermanentError):
    """The export doesn't look like what we expect (e.g. the portal changed)."""


def _decimal(value: str) -> Decimal | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise AdapterError(f"Not a number: {value!r}") from exc


def parse(content: bytes) -> list[SourceRow]:
    text = content.decode("utf-8-sig")  # tolerate a BOM, which Excel adds
    reader = csv.DictReader(io.StringIO(text))

    missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
    if missing:
        # Fail loudly: a silent empty result is the worst outcome.
        raise AdapterError(f"Export is missing columns: {sorted(missing)}")

    rows = []
    for line_no, r in enumerate(reader, start=2):
        try:
            # Partnerhive reports in UTC, so we attach UTC explicitly.
            when = datetime.strptime(r["Date (UTC)"], "%Y-%m-%d %H:%M:%S")
        except ValueError as exc:
            raise AdapterError(f"Line {line_no}: bad date {r['Date (UTC)']!r}") from exc
        rows.append(SourceRow(
            source=SOURCE,
            conversion_id=r["Conversion ID"].strip(),
            event_time=when.replace(tzinfo=timezone.utc),
            brand=r["Advertiser"].strip(),
            event=r["Event"].strip(),
            click_id=r["Click ID"].strip() or None,
            status=r["Status"].strip().lower(),
            payout=_decimal(r["Payout"]),
            currency=r["Currency"].strip().upper() or None,
            sale_amount=_decimal(r["Sale Amount"]),
            extra={
                "sub1": (r.get("Adv Sub 1") or "").strip(),
                "sub2": (r.get("Adv Sub 2") or "").strip(),
            },
        ))
    return rows
