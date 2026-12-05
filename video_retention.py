
"""Delete expired RAD-2 videos safely from PostgreSQL."""

import logging
import os

from db.connection import get_connection

logger = logging.getLogger("rad2.video_retention")

DEFAULT_KEEP_DAYS = 30


def get_video_keep_days() -> int:
    """Read and validate the configured retention period."""
    raw = os.getenv(
        "RAD2_VIDEO_KEEP_DAYS",
        str(DEFAULT_KEEP_DAYS),
    )

    try:
        days = int(raw)
    except ValueError as exc:
        raise ValueError(
            "RAD2_VIDEO_KEEP_DAYS must be an integer."
        ) from exc

    if not 1 <= days <= 3650:
        raise ValueError(
            "RAD2_VIDEO_KEEP_DAYS must be between 1 and 3650."
        )

    return days


def cleanup_expired_videos() -> dict:
    """Expire event references, then remove unreferenced MP4s.

    Both operations run in one PostgreSQL transaction.
    Camera/final events may share the same video_key.
    """
    keep_days = get_video_keep_days()

    with get_connection() as conn:
        # 1. Expire only events older than the retention period.
        expired = conn.execute(
            """
            UPDATE public.events
            SET
                video = FALSE,
                video_key = NULL,
                video_bytes = NULL,
                video_duration_s = NULL,
                video_trigger_s = NULL,
                video_uploaded_at = NULL,
                updated_at = NOW()
            WHERE video_key IS NOT NULL
              AND video_uploaded_at IS NOT NULL
              AND video_uploaded_at
                  < NOW() - (%s * INTERVAL '1 day')
            RETURNING id
            """,
            (keep_days,),
        ).fetchall()

        # 2. Remove MP4 files only when NO event references them.
        # The foreign key provides additional protection.
        deleted = conn.execute(
            """
            DELETE FROM public.event_videos AS v
            WHERE NOT EXISTS (
                SELECT 1
                FROM public.events AS e
                WHERE e.video_key = v.video_key
            )
            RETURNING v.video_key
            """
        ).fetchall()

    result = {
        "keep_days": keep_days,
        "expired_events": len(expired),
        "deleted_videos": len(deleted),
    }

    logger.info("Video retention cleanup: %s", result)
    return result