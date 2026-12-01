"""Worker entry point. For now: connect, create tables, stay alive."""

import logging
import time

from sqlalchemy import inspect

from pipeline.db import get_engine, init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("worker")

HEARTBEAT_SECONDS = 60


def main():
    engine = get_engine()
    init_db(engine)
    tables = sorted(inspect(engine).get_table_names())
    log.info("Database ready. Tables: %s", ", ".join(tables))

    # Placeholder for the scheduler, which arrives in stage 2.
    while True:
        log.info("Worker alive, waiting for the scheduler to be built.")
        time.sleep(HEARTBEAT_SECONDS)


if __name__ == "__main__":
    main()
