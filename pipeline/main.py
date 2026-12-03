"""Worker entry point: prepare the database, then hand over to the scheduler."""

import logging

from sqlalchemy import inspect

from pipeline.db import get_engine, get_session_factory, init_db
from pipeline.scheduler import load_current_rules, start

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
log = logging.getLogger("worker")


def main():
    engine = get_engine()
    init_db(engine)
    tables = sorted(inspect(engine).get_table_names())
    log.info("Database ready. Tables: %s", ", ".join(tables))

    # Check the rules once at startup so a typo is reported immediately.
    rules, _ = load_current_rules()
    log.info("Rules found for: %s", ", ".join(f"{b} ({s})" for s, b in sorted(rules)))

    start(get_session_factory(engine))


if __name__ == "__main__":
    main()
