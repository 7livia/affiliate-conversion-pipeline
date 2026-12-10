"""Loads and validates the per-brand YAML rules files.

Validation happens up front, so a typo in a rules file fails with a clear
message at startup instead of silently miscounting conversions later.
"""

import hashlib
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ConversionType = Literal["lead", "sale", "reversed", "ignored"]


class Strict(BaseModel):
    # Unknown keys are errors, so "stauts:" can't slip through unnoticed.
    model_config = ConfigDict(extra="forbid")


class Condition(Strict):
    """Every key given must match. Omitted keys match anything."""
    event: str | list[str] | None = None
    status: str | list[str] | None = None
    # Extra fields from the adapter (e.g. sub1) that must equal a value.
    fields: dict[str, str] = Field(default_factory=dict)
    # Matches when the order value is known and below this amount.
    sale_amount_below: Decimal | None = None


class Revenue(Strict):
    """Exactly one way of working out revenue."""
    fixed: Decimal | None = None             # a set amount per conversion
    percent_of_sale: Decimal | None = None   # e.g. 30 means 30% of sale amount
    from_payout: bool = False                # use the network's payout column
    currency: str = "USD"

    @model_validator(mode="after")
    def exactly_one(self):
        chosen = [self.fixed is not None, self.percent_of_sale is not None,
                  self.from_payout]
        if sum(chosen) != 1:
            raise ValueError("revenue needs exactly one of: fixed, "
                             "percent_of_sale, from_payout")
        return self


class Dedupe(Strict):
    field: str                     # e.g. "sub2" (hashed phone number)
    keep: Literal["first"] = "first"


class Rule(Strict):
    name: str
    when: Condition = Field(default_factory=Condition)
    then: ConversionType
    reason: str | None = None
    revenue: Revenue | None = None
    dedupe: Dedupe | None = None


class ClickIds(Strict):
    ours_prefix: str
    # What to do with a conversion that has no click ID at all.
    missing: Literal["count_and_flag", "ignore"] = "count_and_flag"


class BrandRules(Strict):
    brand: str
    source: str
    vertical: str
    timezone: str
    click_ids: ClickIds
    rules: list[Rule]
    # Send postbacks to the tracker for this brand's paid conversions.
    postbacks: bool = True

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value):
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class FxRates(Strict):
    """Fixed demo exchange rates: 1 unit of currency = rate USD."""
    to_usd: dict[str, Decimal]


def load_rules(rules_dir: str | Path) -> dict[tuple[str, str], BrandRules]:
    """Load every brand file in rules_dir, keyed by (source, brand)."""
    loaded = {}
    for path in sorted(Path(rules_dir).glob("*.yaml")):
        if path.name.startswith("_"):
            continue  # shared files such as _fx.yaml
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            brand_rules = BrandRules.model_validate(data)
        except (ValueError, yaml.YAMLError) as exc:
            raise ValueError(f"Invalid rules file {path.name}:\n{exc}") from exc
        loaded[(brand_rules.source, brand_rules.brand)] = brand_rules
    return loaded


def load_fx(rules_dir: str | Path) -> FxRates:
    path = Path(rules_dir) / "_fx.yaml"
    return FxRates.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def rules_fingerprint(rules_dir: str | Path) -> str:
    """Changes whenever any rules file is added, removed or edited."""
    h = hashlib.sha256()
    for path in sorted(Path(rules_dir).glob("*.yaml")):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()
