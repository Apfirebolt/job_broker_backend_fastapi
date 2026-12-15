import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI

from scheduler.engine import broker_tick

logger = logging.getLogger("job_broker.scheduler")

TICK_INTERVAL_SECONDS = 1  # Set to 1 second for testing/development (default: 5)


async def _background_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(broker_tick)
        except Exception as exc:
            logger.exception("Error during broker_tick: %s", exc)
        await asyncio.sleep(TICK_INTERVAL_SECONDS)


@asynccontextmanager
async def scheduler_lifespan(app: FastAPI):
    task = asyncio.create_task(_background_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass