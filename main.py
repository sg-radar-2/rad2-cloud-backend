import asyncio
import logging
import os
import re

import psycopg

from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI

from db.connection import check_connection
from device_events import router as device_router
from app_api import router as app_router, ApiError, api_error_handler
from photo_api import router as photo_router
from live_api import router as live_router
from rows_api import router as rows_router
from training_export_api import router as training_export_router
from video_api import router as video_router
from video_retention import cleanup_expired_videos

logger = logging.getLogger("uvicorn.error")


class _WsTokenRedactor(logging.Filter):
    """Reduce exposure of Flutter ?token= in Uvicorn access/error logs.

    Reverse proxies or external platforms may have separate access logs;
    this does not replace an eventual move to header/subprotocol auth.
    """
    _pattern = re.compile(r"([?&]token=)[^&\s\"']+", re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        redacted = self._pattern.sub(r"\1[REDACTED]", rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()
        return True


for _logger_name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_logger_name).addFilter(_WsTokenRedactor())


VIDEO_CLEANUP_INTERVAL_S = 24 * 60 * 60
VIDEO_CLEANUP_RETRY_S = 60 * 60


async def _video_retention_loop():
    """Clean up expired videos daily without blocking the API."""

    while True:
        next_interval = VIDEO_CLEANUP_INTERVAL_S

        try:
            result = await asyncio.to_thread(
                cleanup_expired_videos
            )

            logger.info(
                "Video retention cleanup completed: %s",
                result,
            )

        except asyncio.CancelledError:
            raise

        except Exception:
            logger.exception(
                "Video retention cleanup failed. "
                "Retrying in 1 hour."
            )
            next_interval = VIDEO_CLEANUP_RETRY_S

        await asyncio.sleep(next_interval)


@asynccontextmanager
async def lifespan(app: FastAPI):

    # Check PostgreSQL connectivity at startup.
    database_configured = bool(os.environ.get("DATABASE_URL"))

    if not database_configured:
        logger.warning(
            "PostgreSQL check skipped: DATABASE_URL not set"
        )

    else:
        try:
            if check_connection():
                logger.info(
                    "PostgreSQL connection OK (SELECT 1)"
                )
            else:
                logger.error(
                    "PostgreSQL check FAILED"
                )

        except (psycopg.Error, RuntimeError):
            logger.error(
                "PostgreSQL connection FAILED"
            )

    # Start video retention only when a database is configured.
    retention_task = None

    if database_configured:
        retention_task = asyncio.create_task(
            _video_retention_loop(),
            name="video-retention",
        )

    try:
        yield

    finally:
        # Stop the periodic task when the server shuts down.
        if retention_task is not None:
            retention_task.cancel()

            with suppress(asyncio.CancelledError):
                await retention_task

app = FastAPI(
    title="RAD-2 Cloud Backend",
    version="0.1.0",
    lifespan=lifespan
)
app.include_router(device_router)
app.include_router(app_router)
app.add_exception_handler(ApiError, api_error_handler)
app.include_router(photo_router)
app.include_router(live_router)
app.include_router(rows_router)
app.include_router(training_export_router)
app.include_router(video_router)

@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "rad2-cloud"
    }
