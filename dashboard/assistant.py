"""An optional assistant that answers questions about the numbers in plain
words, using the Claude API.

Off unless ANTHROPIC_API_KEY is set (it costs money per question). It only
sees a compact summary of the data the person is viewing, never the raw
database, and it's told to say so when the answer isn't in that summary.
"""

import os
from datetime import date, timedelta

import pandas as pd

MODEL = os.environ.get("ASSISTANT_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = 600

SYSTEM = """You answer questions from account managers at an affiliate marketing company \
about their conversion numbers. Use only the data provided. If the answer isn't in it, \
say so and suggest which dashboard page would show it (Daily report, Brands, Forecast, \
Alerts, Find a conversion, Tracking, System status). Be brief: two to five sentences, \
plain words, numbers with units. Revenue is in USD. Days are each brand's local day. \
"Paid" means counted leads and sales; "reversed" means cancelled or rejected later."""


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def context(days: pd.DataFrame, alerts: pd.DataFrame, brands: list[str], today: date,
            window: int = 30) -> str:
    """The data the assistant may use: daily totals per brand for the last
    `window` days, and recent alerts, as compact CSV text."""
    start = today - timedelta(days=window)
    d = days[(days["brand"].isin(brands)) & (days["day"] >= start)].copy()
    d["revenue"] = d["revenue"].round(2)
    parts = [f"Today is {today:%A %d %B %Y}. Brands in view: {', '.join(brands)}.",
             "Daily totals per brand (day, brand, paid, revenue_usd, reversed):",
             d[["day", "brand", "paid", "revenue", "reversed"]]
             .sort_values(["brand", "day"]).to_csv(index=False)]
    if alerts is not None and not alerts.empty:
        parts += ["Recent alerts (day, about, message):",
                  alerts[["day", "subject", "message"]].to_csv(index=False)]
    return "\n".join(parts)


def ask(question: str, data_text: str, history: list[dict] | None = None,
        client=None) -> str:
    """One answer. `history` is the earlier questions and answers in this
    conversation, as [{"role": ..., "content": ...}]."""
    if client is None:
        import anthropic  # only loaded when the assistant is switched on
        client = anthropic.Anthropic()
    messages = [*(history or []),
                {"role": "user", "content": f"<data>\n{data_text}\n</data>\n\n{question}"}]
    response = client.messages.create(model=MODEL, max_tokens=MAX_TOKENS, system=SYSTEM,
                                      messages=messages)
    return "".join(block.text for block in response.content if block.type == "text").strip()
