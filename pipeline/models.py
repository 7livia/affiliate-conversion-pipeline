"""The common row format every adapter produces.

Each network exports different columns. Adapters translate them into
SourceRow, so the rules engine only ever sees one shape of data.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class SourceRow:
    source: str               # e.g. "partnerhive"
    conversion_id: str        # the network's own ID for this conversion
    event_time: datetime      # always timezone-aware
    brand: str
    event: str                # the network's event name, e.g. "New Lead"
    click_id: str | None
    status: str               # approved | pending | rejected (network wording)
    payout: Decimal | None
    currency: str | None
    sale_amount: Decimal | None
    # Anything network-specific (sub IDs etc.), available to rules by name.
    extra: dict[str, str] = field(default_factory=dict)
