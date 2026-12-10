"""The optional assistant: off without a key, and it only sends a summary."""

from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd

from dashboard import assistant

TODAY = date(2026, 12, 10)


def days():
    return pd.DataFrame([{"day": TODAY - timedelta(days=n), "brand": b, "paid": n % 4,
                          "revenue": 10.0 * n, "reversed": 0}
                         for n in range(60) for b in ("SunForge Solar", "Parlo")])


def test_off_without_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert not assistant.enabled()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert assistant.enabled()


def test_context_is_only_the_brands_in_view_for_30_days():
    text = assistant.context(days(), pd.DataFrame(), ["Parlo"], TODAY)
    assert "SunForge" not in text
    assert str(TODAY - timedelta(days=30)) in text
    assert str(TODAY - timedelta(days=31)) not in text


def test_ask_sends_data_and_history():
    sent = {}

    class Messages:
        def create(self, **kwargs):
            sent.update(kwargs)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=" Fine. ")])

    client = SimpleNamespace(messages=Messages())
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    assert assistant.ask("How is Parlo?", "DATA", history, client=client) == "Fine."
    assert sent["messages"][:2] == history
    assert "DATA" in sent["messages"][-1]["content"]
    assert sent["model"] == assistant.MODEL and sent["system"] == assistant.SYSTEM
