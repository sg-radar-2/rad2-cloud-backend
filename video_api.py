
"""RAD-2 MP4 upload API using PostgreSQL storage."""

import hashlib
import hmac
import math
import os
import re

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    Query,
    Request,
    Response,
)

from datetime import datetime, timedelta, timezone

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    Query,
    Request,
)

from app_api import ApiError, require_app_device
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


@router.get("/api/events/{event_id}/video")
def get_event_video_link(
    event_id: int,
    device_id: str = Depends(require_app_device),
) -> dict:
    """Issue a temporary playback URL for an authorized app."""

    # The signing secret must never be exposed to Flutter.
    signing_key = os.getenv("RAD2_VIDEO_SIGNING_KEY")

    if not signing_key:
        raise ApiError(
            503,
            "video_signing_not_configured",
            "Video signing key is not configured.",
        )

    # Check that the event belongs to the paired device.
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT
                video,
                video_key,
                video_bytes,
                video_duration_s,
                video_trigger_s
            FROM events
            WHERE id = %s
              AND device_id = %s
            """,
            (event_id, device_id),
        ).fetchone()

    if row is None:
        raise ApiError(
            404,
            "not_found",
            "Event not found.",
        )

    (
        has_video,
        video_key,
        video_bytes,
        duration_s,
        trigger_s,
    ) = row

    if not has_video or not video_key:
        raise ApiError(
            404,
            "no_video",
            "This event has no video.",
        )

    # The URL remains valid for two hours.
    expires_at = datetime.now(timezone.utc) + timedelta(hours=2)
    expires = int(expires_at.timestamp())

    # Signed message: cloud_event_id.expiration_timestamp
    message = f"{event_id}.{expires}"

    signature = hmac.new(
        signing_key.encode("utf-8"),
        message.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()

    token = f"{message}.{signature}"

    return {
        "url": f"/api/videos/{token}.mp4",
        "expires_at": expires_at.isoformat(),
        "bytes": video_bytes,
        "duration_s": duration_s,
        "trigger_s": trigger_s,
    }


def _parse_video_range(
    range_header: str | None,
    size: int,
) -> tuple[int, int, bool] | None:
    """Parse one HTTP byte range. None means unsatisfiable."""

    if range_header is None:
        return 0, size - 1, False

    # Multiple byte ranges are intentionally unsupported.
    if len(range_header) > 100:
        return None

    match = re.fullmatch(
        r"bytes=([0-9]*)-([0-9]*)",
        range_header.strip(),
    )

    if match is None:
        return None

    first, last = match.groups()

    if not first and not last:
        return None

    if not first:
        # Suffix range: bytes=-500
        suffix_length = int(last)

        if suffix_length <= 0:
            return None

        start = max(0, size - suffix_length)
        end = size - 1

    else:
        start = int(first)

        if start >= size:
            return None

        if last:
            end = int(last)

            if end < start:
                return None

            end = min(end, size - 1)
        else:
            end = size - 1

    return start, end, True


def _verify_video_token(token: str) -> int:
    """Verify HMAC signature and expiration."""

    signing_key = os.getenv("RAD2_VIDEO_SIGNING_KEY")

    if not signing_key:
        raise ApiError(
            503,
            "video_signing_not_configured",
            "Video signing key is not configured.",
        )

    match = re.fullmatch(
        r"([1-9][0-9]{0,18})\.([1-9][0-9]{0,12})\.([0-9a-f]{64})",
        token,
    )

    if match is None:
        raise ApiError(
            403, "invalid_video_link", "Invalid video link."
        )

    event_id_text, expires_text, received_signature = (
        match.groups()
    )

    message = f"{event_id_text}.{expires_text}"

    expected_signature = hmac.new(
        signing_key.encode("utf-8"),
        message.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(
        received_signature,
        expected_signature,
    ):
        raise ApiError(
            403, "invalid_video_link", "Invalid video signature."
        )

    if int(expires_text) <= int(
        datetime.now(timezone.utc).timestamp()
    ):
        raise ApiError(
            403, "expired_video_link", "Video link has expired."
        )

    return int(event_id_text)


@router.head("/api/videos/{token}.mp4")
@router.get("/api/videos/{token}.mp4")
def serve_signed_video(
    token: str,
    request: Request,
) -> Response:
    """Serve MP4 bytes with signed access and HTTP Range support."""

    # A signed URL is the authorization for this endpoint.
    # Flutter must not send its Bearer token here.
    event_id = _verify_video_token(token)

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT
                e.video,
                e.video_key,
                v.size_bytes
            FROM events e
            LEFT JOIN event_videos v
                ON v.video_key = e.video_key
            WHERE e.id = %s
            """,
            (event_id,),
        ).fetchone()

        if (
            row is None
            or not row[0]
            or not row[1]
            or row[2] is None
        ):
            raise ApiError(
                404, "no_video", "Video not found."
            )

        video_key = row[1]
        total_bytes = int(row[2])

        if total_bytes <= 0:
            raise ApiError(
                404, "no_video", "Video is empty."
            )

        # Range applies to GET. HEAD returns metadata only.
        range_header = (
            request.headers.get("range")
            if request.method == "GET"
            else None
        )

        byte_range = _parse_video_range(
            range_header,
            total_bytes,
        )

        common_headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        }

        if byte_range is None:
            return Response(
                status_code=416,
                headers={
                    **common_headers,
                    "Content-Range": f"bytes */{total_bytes}",
                },
            )

        start, end, partial = byte_range
        length = end - start + 1
        status_code = 206 if partial else 200

        headers = {
            **common_headers,
            "Content-Length": str(length),
            "Content-Disposition": 'inline; filename="event.mp4"',
        }

        if partial:
            headers["Content-Range"] = (
                f"bytes {start}-{end}/{total_bytes}"
            )

        # HEAD should not load the actual MP4 bytes.
        if request.method == "HEAD":
            return Response(
                status_code=200,
                headers=headers,
                media_type="video/mp4",
            )

        # PostgreSQL BYTEA positions start at 1, not 0.
        result = conn.execute(
            """
            SELECT substring(
                video_data FROM %s FOR %s
            )
            FROM event_videos
            WHERE video_key = %s
            """,
            (start + 1, length, video_key),
        ).fetchone()

        if result is None or result[0] is None:
            raise ApiError(
                404, "no_video", "Video not found."
            )

        video_part = bytes(result[0])

    return Response(
        content=video_part,
        status_code=status_code,
        media_type="video/mp4",
        headers=headers,
    )
