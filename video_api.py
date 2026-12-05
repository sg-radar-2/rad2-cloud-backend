
"""RAD-2 MP4 upload API using PostgreSQL storage."""

import hashlib
import math

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Header,
    Query,
    Request,
)

from app_api import ApiError
from db.connection import get_connection
from photo_api import _device_auth

router = APIRouter(tags=["videos"])

MAX_VIDEO_BYTES = 20 * 1024 * 1024


@router.post("/api/device/events/{edge_event_id}/video")
async def upload_event_video(
    edge_event_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    duration_s: float | None = Query(default=None),
    trigger_s: float | None = Query(default=None),
    x_device_key: str | None = Header(
        default=None,
        alias="X-Device-Key",
    ),
) -> dict:
    # 1. Authenticate Raspberry Pi.
    device_id = _device_auth(x_device_key)

    if edge_event_id < 1:
        raise ApiError(
            400, "bad_event_id", "Invalid edge_event_id."
        )

    # 2. Validate optional video metadata.
    if duration_s is not None:
        if not math.isfinite(duration_s) or duration_s <= 0:
            raise ApiError(
                400, "bad_duration", "Invalid video duration."
            )

    if trigger_s is not None:
        if not math.isfinite(trigger_s) or trigger_s < 0:
            raise ApiError(
                400, "bad_trigger", "Invalid trigger time."
            )

    if (
        duration_s is not None
        and trigger_s is not None
        and trigger_s > duration_s
    ):
        raise ApiError(
            400, "bad_trigger",
            "Trigger time exceeds video duration.",
        )

    # 3. Require raw MP4 bytes.
    content_type = (
        request.headers.get("content-type", "")
        .split(";", 1)[0]
        .strip()
        .lower()
    )

    if content_type != "video/mp4":
        raise ApiError(
            415,
            "unsupported_media_type",
            "Content-Type must be video/mp4.",
        )

    content_length = request.headers.get("content-length")

    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise ApiError(
                400, "bad_content_length",
                "Invalid Content-Length.",
            )

        if declared_size < 0:
            raise ApiError(
                400, "bad_content_length",
                "Invalid Content-Length.",
            )

        if declared_size > MAX_VIDEO_BYTES:
            raise ApiError(
                413, "video_too_large", "Video exceeds 20MB."
            )

    # 4. Read the raw video with a strict 20MB limit.
    data = bytearray()

    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_VIDEO_BYTES:
            raise ApiError(
                413, "video_too_large", "Video exceeds 20MB."
            )

        data.extend(chunk)

    video_bytes = bytes(data)

    # Basic MP4 format check; not a full codec validation.
    if (
        len(video_bytes) < 12
        or video_bytes[4:8] != b"ftyp"
    ):
        raise ApiError(
            400, "invalid_mp4", "Invalid MP4 header."
        )

    # 5. Identify identical MP4 files by SHA-256.
    sha256 = hashlib.sha256(video_bytes).hexdigest()

    video_key = (
        f"pg:videos/{device_id}/{sha256}.mp4"
    )

    # 6. Store video and update the related Cloud Event.
    with get_connection() as conn:
        event_row = conn.execute(
            """
            SELECT id, video_key, video
            FROM events
            WHERE device_id = %s
              AND edge_event_id = %s
            FOR UPDATE
            """,
            (device_id, edge_event_id),
        ).fetchone()

        if event_row is None:
            raise ApiError(
                404,
                "not_found",
                "Upload the Event before its video.",
            )

        cloud_event_id = int(event_row[0])
        previous_video_key = event_row[1]
        previous_video = bool(event_row[2])

        changed = (
            previous_video_key != video_key
            or not previous_video
        )

        # Same hash -> one stored file, even for camera/final.
        conn.execute(
            """
            INSERT INTO event_videos (
                video_key,
                video_data,
                sha256,
                size_bytes
            )
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (video_key) DO NOTHING
            """,
            (
                video_key,
                video_bytes,
                sha256,
                len(video_bytes),
            ),
        )

        # Keep existing metadata if a retry omits it.
        conn.execute(
            """
            UPDATE events
            SET
                video = TRUE,
                video_key = %s,
                video_bytes = %s,
                video_duration_s = COALESCE(
                    %s, video_duration_s
                ),
                video_trigger_s = COALESCE(
                    %s, video_trigger_s
                ),
                video_uploaded_at = NOW(),
                updated_at = NOW()
            WHERE id = %s
              AND device_id = %s
            """,
            (
                video_key,
                len(video_bytes),
                duration_s,
                trigger_s,
                cloud_event_id,
                device_id,
            ),
        )

    # 7. Publish the updated Event after DB commit.
    from live_api import publish_stored_event

    background_tasks.add_task(
        publish_stored_event,
        cloud_event_id,
        device_id,
    )

    return {
        "ok": True,
        "id": cloud_event_id,
        "edge_event_id": edge_event_id,
        "bytes": len(video_bytes),
        "changed": changed,
    }