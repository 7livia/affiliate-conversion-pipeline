"""The dashboard's queries, plus a smoke test of the page itself."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from dashboard import data
from mocks.datagen import kestrel
from pipeline.adapters import kestrel_email
from pipeline.adapters import referra as referra_adapter
from pipeline.db import Conversion, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.engine.rules import load_fx
from pipeline.errors import PermanentError
from pipeline.ingest import run_source
from tests.test_email import bundle

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "referra_scrape.json"


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite:///{tmp_path / 'dash.db'}"
    engine = data.get_engine(url)
    init_db(engine)
    sessions = get_session_factory(engine)
    rules, fx = load_rules(ROOT / "rules"), load_fx(ROOT / "rules")
    run_source(sessions, "referra", lambda: FIXTURE.read_bytes(), referra_adapter.parse,
               "application/json", rules, fx)

    def broken():
        raise PermanentError("Login rejected")
    for _ in range(3):
        run_source(sessions, "partnerhive", broken, None, "text/csv", rules, fx)
    return url


def add_inbox(url):
    """A read of the reports inbox: the past week's emails."""
    engine = data.get_engine(url)
    rules, fx = load_rules(ROOT / "rules"), load_fx(ROOT / "rules")
    inbox = bundle(*kestrel.backfill_messages(date.today()))
    run_source(get_session_factory(engine), "email", lambda: inbox, kestrel_email.parse,
               "application/json", rules, fx, replaces_report_dates=True)


def test_brand_table_counts_and_revenue(db_url):
    engine = data.get_engine(db_url)
    df = data.conversions(engine, date(2026, 11, 1), date(2026, 11, 30),
                          data.brand_verticals(ROOT / "rules"))
    table = data.brand_table(df).set_index("brand")
    assert table.loc["Forkful", "sales"] == 2          # RF-4 and RF-6
    assert table.loc["Forkful", "ignored"] == 1        # RF-5, the repeat order
    assert table.loc["Greenbasket", "reversed"] == 1   # RF-9, cancelled
    assert table.loc["Brightroof", "vertical"] == "solar"
    assert table.loc["Brightroof", "revenue_usd"] == pytest.approx(300.0)


def test_source_health_counts_failures_in_a_row(db_url):
    health = {s["source"]: s for s in data.source_health(data.get_engine(db_url))}
    assert health["partnerhive"]["failures_in_a_row"] == 3
    assert health["partnerhive"]["error_kind"] == "permanent"
    assert health["referra"]["status"] == "succeeded"
    assert health["referra"]["last_ok"] is not None
    assert health["clickwell"]["status"] is None       # never ran


def test_original_row_shows_what_the_network_reported(db_url):
    engine = data.get_engine(db_url)
    hit = data.search(engine, "RF-6")
    detail = data.conversion_detail(engine, int(hit.iloc[0]["id"]))
    c = detail["conversion"]
    row = data.original_row(engine, detail["raw_report"]["id"], c["source"],
                            c["brand"], c["conversion_key"])
    assert row["sale_amount"] == "1035.50"
    assert row["extra.customer"] == "cu_bigorder"


def test_inbox_view_lists_every_email(db_url):
    assert data.last_inbox_read(data.get_engine(db_url)) is None
    add_inbox(db_url)
    inbox = data.last_inbox_read(data.get_engine(db_url))
    emails = inbox["emails"]
    reports = [e for e in emails if e["outcome"].startswith("Used:")]
    assert len(reports) == 7                              # one per day, last week
    assert {e.get("format") for e in reports} >= {"Excel attachment"}
    assert sum(e["outcome"].startswith("Replaced") for e in emails) == 1   # corrected day
    assert any(e["outcome"].endswith("not a report subject") for e in emails)
    assert [e["sent"] for e in emails] == sorted((e["sent"] for e in emails), reverse=True)


def test_search_by_click_id(db_url):
    hits = data.search(data.get_engine(db_url), "7fdddd")
    assert set(hits["conversion_key"]) == {"RF-4", "RF-5"}


def _fix_segmented_controls(monkeypatch):
    """Streamlit's test harness (1.50) mishandles single-choice segmented
    controls: it treats the selected value "All" as the list ["A", "l", "l"].
    The real app is unaffected; this corrects the harness only."""
    from streamlit.testing.v1 import element_tree as et

    def indices(self):
        value = self.value
        values = value if isinstance(value, (list, tuple)) else ([] if value is None else [value])
        return [self.options.index(self.format_func(v)) for v in values]
    monkeypatch.setattr(et.ButtonGroup, "indices", property(indices))


def test_every_page_renders_without_errors(db_url, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    _fix_segmented_controls(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("RULES_DIR", str(ROOT / "rules"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")   # shows the assistant (not called)
    at = testing.AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception

    # Daily report: the fixture's dates are in November 2026.
    at.button_group(key="report_period").set_value("Custom").run()
    at.date_input(key="report_dates").set_value((date(2026, 11, 1), date(2026, 11, 30))).run()
    assert not at.exception
    revenue = next(m for m in at.metric if m.label == "Revenue")
    # 2 Brightroof leads at $150, 2 Forkful orders at £35 ($44.45), 1 Greenbasket at £30 ($38.10)
    assert revenue.value == "$427.00"
    assert at.text_input(key="assistant_q")          # the optional assistant is on

    # Brands: a sales-only brand shows no "Paid leads" tile.
    at.session_state["brand"] = "Forkful"
    at.switch_page("views/brands.py").run()
    at.button_group(key="brand_period").set_value("Custom").run()
    at.date_input(key="brand_dates").set_value((date(2026, 11, 1), date(2026, 11, 30))).run()
    assert not at.exception
    assert [m.label for m in at.metric] == ["Paid sales", "Revenue", "Reversed"]

    # Find a conversion: one match opens straight away, explained in words.
    at.switch_page("views/find.py").run()
    at.text_input(key="find_text").set_value("RF-5").run()
    assert not at.exception
    assert "Repeat from the same customer" in at.info[0].value

    # A miss explains what period has been collected, and how to go further back.
    at.text_input(key="find_text").set_value("RF-99999").run()
    assert not at.exception
    page_text = " ".join(m.value for m in at.markdown)
    assert "older than what's been collected" in page_text
    assert "Referra:" in page_text

    # System status: three failed logins in a row need attention, with a run button,
    # and the emails read from the reports inbox.
    add_inbox(db_url)
    at.switch_page("views/status.py").run()
    assert not at.exception
    assert any(e.value == "Needs attention" for e in at.error)
    assert any("Reports inbox" in m.value for m in at.markdown)
    at.button(key="run_partnerhive").click().run()
    assert not at.exception
    assert at.button(key="run_partnerhive").disabled   # requested, waiting for the worker

    # Run & recalculate shows the request.
    at.switch_page("views/runs.py").run()
    assert not at.exception

    # Forecast and Alerts, with the digest preview.
    at.switch_page("views/forecast.py").run()
    assert not at.exception
    assert any(m.label.endswith("so far") for m in at.metric)
    # Every brand is listed, each saying why it has no forecast yet.
    forecast_table = at.dataframe[0].value
    assert len(forecast_table) == 9
    assert set(forecast_table["Vertical"]) == {"Solar", "Language apps", "Meal kits"}
    at.switch_page("views/alerts.py").run()
    assert not at.exception

    # Tracking, before any clicks have been collected.
    at.switch_page("views/tracking.py").run()
    assert not at.exception
    assert "No clicks collected" in at.info[0].value
