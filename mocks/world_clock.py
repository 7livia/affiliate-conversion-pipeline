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


def lifespan(rows, tick):
    """A FastAPI lifespan that ticks `rows` forward every TICK_SECONDS.
    Set WORLD_TICK_SECONDS=0 to freeze the world (used by tests)."""

    @asynccontextmanager
    async def run(app):
        task = None
        if TICK_SECONDS > 0:
            async def loop():
                rng = random.Random()
                while True:
                    await asyncio.sleep(TICK_SECONDS)
                    new = tick(rows, rng, datetime.now(timezone.utc))
                    log.info("World clock: %d new conversion(s)", len(new))
            task = asyncio.create_task(loop())
        yield
        if task:
            task.cancel()
    return run
