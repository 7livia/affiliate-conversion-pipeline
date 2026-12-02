"""Worker entry point: collect from every source on a fixed interval.

Stage 5 replaces this simple loop with a proper scheduler.
"""

import logging
import os
import time

from sqlalchemy import inspect

from pipeline.db import get_engine, get_session_factory, init_db
from pipeline.engine.rules import load_fx, load_rules
from pipeline.ingest import run_source
from pipeline.sources import SOURCES

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("worker")

RULES_DIR = os.environ.get("RULES_DIR", "rules")
INTERVAL_MINUTES = int(os.environ.get("COLLECT_INTERVAL_MINUTES", "30"))


def main():
    engine = get_engine()
    init_db(engine)
    tables = sorted(inspect(engine).get_table_names())
    log.info("Database ready. Tables: %s", ", ".join(tables))

    rules = load_rules(RULES_DIR)
    fx = load_fx(RULES_DIR)
    log.info("Loaded rules for: %s",
             ", ".join(f"{b} ({s})" for s, b in sorted(rules)))
    session_factory = get_session_factory(engine)

    while True:
        # One source failing never stops the others: run_source records
        # the failure and returns.
        for source in SOURCES:
            run_source(session_factory, source.name, source.fetch,
                       source.parse, source.content_type, rules, fx,
                       replaces_report_dates=source.replaces_report_dates)
        log.info("Next collection in %d minutes.", INTERVAL_MINUTES)
        time.sleep(INTERVAL_MINUTES * 60)


if __name__ == "__main__":
    main()
