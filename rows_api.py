"""Raspberry Pi final-event radar rows upload API."""

import hashlib

from fastapi import APIRouter, Header, Request

from app_api import ApiError
from db.connection import get_connection
from photo_api import _device_auth

router = APIRouter(tags=["training"])

MAX_ROWS_BYTES = 5 * 1024 * 1024


@router.post("/api/device/events/{edge_event_id}/rows")
async def upload_event_rows(
    edge_event_id: int,
    request: Request,
    x_device_key: str | None = Header(
        default=None,
        alias="X-Device-Key",
    ),
) -> dict:
    # 1. Authenticate the Raspberry Pi.
    device_id = _device_auth(x_device_key)

    if edge_event_id < 1:
        raise ApiError(400, "bad_event_id", "Invalid edge_event_id.")

    # 2. Require raw gzip bytes, not multipart or JSON.
    content_type = (
        request.headers.get("content-type", "")
        .split(";", 1)[0]
        .strip()
        .lower()
    )

    if content_type != "application/gzip":
        raise ApiError(
            415,
            "unsupported_media_type",
            "Content-Type must be application/gzip.",
        )

    content_length = request.headers.get("content-length")

    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise ApiError(400, "bad_content_length", "Invalid Content-Length.")

        if declared_size < 0:
            raise ApiError(400, "bad_content_length", "Invalid Content-Length.")

        if declared_size > MAX_ROWS_BYTES:
            raise ApiError(413, "rows_too_large", "Rows exceed 5MB.")

    # 3. Read bytes with a strict size limit.
    data = bytearray()

    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_ROWS_BYTES:
            raise ApiError(413, "rows_too_large", "Rows exceed 5MB.")

        data.extend(chunk)

    if len(data) < 2 or data[:2] != b"\x1f\x8b":
        raise ApiError(400, "invalid_gzip", "Invalid gzip header.")

    # Do not decompress or parse the radar JSON.
    raw_bytes = bytes(data)
    sha256 = hashlib.sha256(raw_bytes).hexdigest()

    # 4. Find the existing final event.
    with get_connection() as conn:
        event_row = conn.execute(
            """
            SELECT id, kind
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
                "Upload the Event before its radar rows.",
            )

        cloud_event_id = int(event_row[0])
        event_kind = event_row[1]

        if event_kind != "final":
            raise ApiError(
                400,
                "not_final",
                "Radar rows are accepted only for final events.",
            )

        # 5. Avoid rewriting identical data on retries.
        old_row = conn.execute(
            """
            SELECT sha256
            FROM event_rows
            WHERE event_id = %s
            """,
            (cloud_event_id,),
        ).fetchone()

        changed = old_row is None or old_row[0] != sha256

        if changed:
            conn.execute(
                """
                INSERT INTO event_rows (
                    event_id,
                    data,
                    sha256,
                    size_bytes
                )
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (event_id)
                DO UPDATE SET
                    data = EXCLUDED.data,
                    sha256 = EXCLUDED.sha256,
                    size_bytes = EXCLUDED.size_bytes,
                    uploaded_at = NOW()
                """,
                (
                    cloud_event_id,
                    raw_bytes,
                    sha256,
                    len(raw_bytes),
                ),
            )

    return {
        "ok": True,
        "id": cloud_event_id,
        "edge_event_id": edge_event_id,
        "bytes": len(raw_bytes),
        "changed": changed,
    }