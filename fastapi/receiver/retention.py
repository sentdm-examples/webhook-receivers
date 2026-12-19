import asyncio
import logging
import threading
import time
from datetime import UTC, datetime, timedelta

from .db import connect, format_time

BATCH_SIZE = 1000
PAUSE_SECONDS = 0.005

logger = logging.getLogger("uvicorn.error")


def cutoff_for(days: int) -> str:
    return format_time(datetime.now(UTC) - timedelta(days=days))


def prune_batch(database_path: str, cutoff: str) -> int:
    con = connect(database_path)
    try:
        cursor = con.execute(
            "DELETE FROM events WHERE seq IN "
            "(SELECT seq FROM events WHERE received_at < ? ORDER BY received_at LIMIT ?)",
            (cutoff, BATCH_SIZE),
        )
        return cursor.rowcount
    finally:
        con.close()


def prune(database_path: str, days: int, stop: threading.Event | None = None) -> None:
    if days <= 0:
        return
    cutoff = cutoff_for(days)
    while not (stop and stop.is_set()) and prune_batch(database_path, cutoff) == BATCH_SIZE:
        time.sleep(PAUSE_SECONDS)


def prune_first_batch(database_path: str, days: int) -> None:
    if days <= 0:
        return
    try:
        prune_batch(database_path, cutoff_for(days))
    except Exception as exc:
        logger.error("Retention failed: %s", exc)


async def prune_in_background(database_path: str, days: int) -> None:
    stop = threading.Event()
    try:
        while True:
            try:
                await asyncio.to_thread(prune, database_path, days, stop)
            except Exception as exc:
                logger.error("Retention failed: %s", exc)
            await asyncio.sleep(3600)
    finally:
        stop.set()
