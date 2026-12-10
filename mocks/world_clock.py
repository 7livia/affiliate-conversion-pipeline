"""Runs a generator's tick() on a timer inside a mock's web server, so
new conversions keep arriving while the system runs."""

import asyncio
import logging
import os
import random
from contextlib import asynccontextmanager
from datetime import datetime, timezone

log = logging.getLogger("uvicorn.error")

TICK_SECONDS = float(os.environ.get("WORLD_TICK_SECONDS", "120"))
# 1 = realistic daily volumes. Raise it (e.g. 20) for a lively demo.
SPEED = float(os.environ.get("WORLD_SPEED", "1"))


def lifespan(rows, tick, network: str | None = None):
    """A FastAPI lifespan that ticks `rows` forward every TICK_SECONDS, and
    (with `network`) emails the network's monthly statement.
    Set WORLD_TICK_SECONDS=0 to freeze the world (used by tests)."""

    @asynccontextmanager
    async def run(app):
        task = None
        statements = None
        if network:
            from mocks.statements import statement_loop
            statements = asyncio.create_task(statement_loop(network, rows))
        if TICK_SECONDS > 0:
            async def loop():
                rng = random.Random()
                while True:
                    await asyncio.sleep(TICK_SECONDS)
                    new = tick(rows, rng, datetime.now(timezone.utc),
                               seconds=TICK_SECONDS, speed=SPEED)
                    if new:
                        log.info("World clock: %d new conversion(s)", len(new))
            task = asyncio.create_task(loop())
        yield
        for t in (task, statements):
            if t:
                t.cancel()
    return run
