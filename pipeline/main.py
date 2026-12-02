"""Worker entry point: collect from each source on a fixed interval.

Stage 5 replaces this simple loop with a proper scheduler.
"""

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from functools import partial

from sqlalchemy import inspect

from pipeline.adapters import partnerhive as partnerhive_adapter
from pipeline.collectors import partnerhive as partnerhive_collector
from pipeline.db import get_engine, get_session_factory, init_db
from pipeline.engine.rules import load_fx, load_rules
from pipeline.ingest import run_source

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("worker")

RULES_DIR = os.environ.get("RULES_DIR", "rules")
INTERVAL_MINUTES = int(os.environ.get("COLLECT_INTERVAL_MINUTES", "30"))
WINDOW_DAYS = 7  # conversions change after the fact, so re-pull a week


def fetch_partnerhive():
    end = datetime.now(timezone.utc).date()  # Partnerhive dates are UTC
    start = end - timedelta(days=WINDOW_DAYS - 1)
    return partnerhive_collector.collect(
        base_url=os.environ["PARTNERHIVE_URL"],
        username=os.environ["PARTNERHIVE_USERNAME"],
        password=os.environ["PARTNERHIVE_PASSWORD"],
        start=start,
        end=end,
    )


def main():
    engine = get_engine()
    init_db(engine)
    tables = sorted(inspect(engine).get_table_names())
    log.info("Database ready. Tables: %s", ", ".join(tables))

    rules = load_rules(RULES_DIR)
    fx = load_fx(RULES_DIR)
    log.info("Loaded rules for: %s", ", ".join(b for _, b in sorted(rules)))
    session_factory = get_session_factory(engine)

    run_partnerhive = partial(
        run_source, session_factory, "partnerhive", fetch_partnerhive,
        partnerhive_adapter.parse, "text/csv", rules, fx,
    )

    while True:
        run_partnerhive()
        log.info("Next collection in %d minutes.", INTERVAL_MINUTES)
        time.sleep(INTERVAL_MINUTES * 60)


if __name__ == "__main__":
    main()
