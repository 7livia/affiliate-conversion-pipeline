"""Turns a stored Clickwell API pull into SourceRows."""

import json
from datetime import datetime
from decimal import Decimal, InvalidOperation

from pipeline.errors import PermanentError
from pipeline.models import SourceRow

SOURCE = "clickwell"


class AdapterError(PermanentError):
    pass


def _decimal(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise AdapterError(f"Not a number: {value!r}") from exc


def parse(content: bytes) -> list[SourceRow]:
    try:
        doc = json.loads(content)
        items = [item for page in doc["pages"] for item in page["data"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise AdapterError(f"Unexpected API response shape: {exc}") from exc

    rows = []
    for item in items:
        try:
            # Timestamps carry their own UTC offset ("-05:00"), so
            # fromisoformat gives an aware datetime directly.
            when = datetime.fromisoformat(item["created_at"])
            if when.tzinfo is None:
                raise AdapterError(f"{item['id']}: timestamp has no offset")
            payout = item.get("payout") or {}
            extra = {k: str(v) for k, v in (item.get("metadata") or {}).items()}
            extra["advertiser_id"] = str(item["advertiser"]["id"])
            rows.append(SourceRow(
                source=SOURCE,
                conversion_id=item["id"],
                event_time=when,
                brand=item["advertiser"]["name"],
                event=item["event_type"],
                click_id=item.get("click_id") or None,
                status=item["status"].lower(),
                payout=_decimal(payout.get("amount")),
                currency=(payout.get("currency") or "").upper() or None,
                sale_amount=None,
                extra=extra,
            ))
        except KeyError as exc:
            raise AdapterError(f"Conversion missing field {exc}") from exc
    return rows
