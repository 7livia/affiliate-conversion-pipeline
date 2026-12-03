"""The dashboard's queries, plus a smoke test of the page itself."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from dashboard import data
from pipeline.adapters import referra as referra_adapter
from pipeline.db import Conversion, get_session_factory, init_db
from pipeline.engine import load_rules
from pipeline.engine.rules import load_fx
from pipeline.errors import PermanentError
from pipeline.ingest import run_source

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


def test_search_by_click_id(db_url):
    hits = data.search(data.get_engine(db_url), "7fdddd")
    assert set(hits["conversion_key"]) == {"RF-4", "RF-5"}


def test_dashboard_pages_render_without_errors(db_url, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("RULES_DIR", str(ROOT / "rules"))
    at = testing.AppTest.from_file(str(ROOT / "dashboard" / "app.py"), default_timeout=60)
    at.run()
    # The fixture's dates are in November 2026; widen the range to include them.
    at.sidebar.date_input[0].set_value((date(2026, 11, 1), date.today())).run()
    assert not at.exception
    assert any(m.label == "Revenue (USD)" for m in at.metric)
    for page in ("Source health", "Conversion lookup"):
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, page
    assert any("failed runs in a row" in e.value for e in
               at.sidebar.radio[0].set_value("Source health").run().error)
