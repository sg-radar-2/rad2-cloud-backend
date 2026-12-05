
"""Export labeled RAD-2 radar rows as a training dataset ZIP."""

import json
import os
import secrets
import tempfile
import zipfile

from datetime import datetime, timezone

from fastapi import APIRouter, Header
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row

from app_api import ApiError
from db.connection import get_connection

router = APIRouter(tags=["training"])


def _require_admin(x_admin_key: str | None) -> None:
    expected = os.getenv("RAD2_ADMIN_KEY")

    if not expected:
        raise ApiError(
            503, "admin_not_configured",
            "Admin Key is not configured.",
        )

    if not x_admin_key or not secrets.compare_digest(
        x_admin_key, expected
    ):
        raise ApiError(401, "unauthorized", "Invalid Admin Key.")


def _iso(value):
    return value.isoformat() if value is not None else None


def _load_training_rows(since, until):
    sql = """
        WITH ranked_labels AS (
            SELECT
                e.device_id,
                e.id AS label_event_id,
                e.person_key,
                e.label,
                e.labeled_at,
                ROW_NUMBER() OVER (
                    PARTITION BY
                        e.device_id,
                        (e.person_key IS NULL),
                        COALESCE(e.person_key, e.id::text)
                    ORDER BY
                        e.labeled_at DESC NULLS LAST,
                        e.id DESC
                ) AS label_rank
            FROM events e
            WHERE e.label IS NOT NULL
              AND BTRIM(e.label) <> ''
              AND (
                  e.person_key IS NOT NULL
                  OR e.kind = 'final'
              )
    """

    params = []

    if since is not None:
        sql += " AND e.labeled_at >= %s"
        params.append(since)

    if until is not None:
        sql += " AND e.labeled_at <= %s"
        params.append(until)

    sql += """
        )
        SELECT
            l.device_id,
            l.person_key,
            l.label,
            l.label_event_id,
            l.labeled_at,
            f.id AS final_id,
            f.edge_event_id,
            f.situation,
            f.prob,
            f.model,
            f.started_at,
            f.ended_at,
            f.data AS rows_data
        FROM ranked_labels l
        LEFT JOIN LATERAL (
            SELECT
                e.id,
                e.edge_event_id,
                e.situation,
                e.prob,
                e.model,
                e.started_at,
                e.ended_at,
                r.data
            FROM events e
            LEFT JOIN event_rows r
                ON r.event_id = e.id
            WHERE e.device_id = l.device_id
              AND e.kind = 'final'
              AND (
                  (
                      l.person_key IS NOT NULL
                      AND e.person_key = l.person_key
                  )
                  OR (
                      l.person_key IS NULL
                      AND e.id = l.label_event_id
                  )
              )
            ORDER BY e.id DESC
            LIMIT 1
        ) f ON TRUE
        WHERE l.label_rank = 1
        ORDER BY l.device_id, l.label_event_id
    """

    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()


@router.get("/api/admin/training/export")
def export_training(
    since: datetime | None = None,
    until: datetime | None = None,
    x_admin_key: str | None = Header(
        default=None,
        alias="X-Admin-Key",
    ),
):
    _require_admin(x_admin_key)

    for value in (since, until):
        if value is not None and (
            value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise ApiError(
                400, "bad_datetime",
                "since/until must include a timezone.",
            )

    if since is not None and until is not None and since > until:
        raise ApiError(
            400, "bad_range",
            "since must not be later than until.",
        )

    records = _load_training_rows(since, until)

    labels = []
    missing_rows = []

    # Keep large exports off the Python heap when possible.
    output = tempfile.SpooledTemporaryFile(
        max_size=8 * 1024 * 1024,
        mode="w+b",
    )

    try:
        with zipfile.ZipFile(
            output, mode="w",
            compression=zipfile.ZIP_STORED,
        ) as archive:
            for record in records:
                final_id = record["final_id"]
                data = record["rows_data"]

                if final_id is None or data is None:
                    missing_rows.append(
                        record["person_key"]
                        or f"legacy:{record['label_event_id']}"
                    )
                    continue

                final_id = int(final_id)
                rows_path = f"rows/{final_id}.json.gz"

                # Preserve the exact original gzip bytes.
                archive.writestr(rows_path, bytes(data))

                labels.append({
                    "final_id": final_id,
                    "edge_event_id": record["edge_event_id"],
                    "person_key": record["person_key"],
                    "label": record["label"],
                    "label_event_id": record["label_event_id"],
                    "labeled_at": _iso(record["labeled_at"]),
                    "situation": record["situation"],
                    "prob": record["prob"],
                    "model": record["model"],
                    "started_at": _iso(record["started_at"]),
                    "ended_at": _iso(record["ended_at"]),
                    "rows": rows_path,
                })

            manifest = {
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "since": _iso(since),
                "until": _iso(until),
                "count": len(labels),
                "missing_rows": missing_rows,
            }

            archive.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2),
            )

            jsonl = "".join(
                json.dumps(item, ensure_ascii=False) + "\n"
                for item in labels
            )
            archive.writestr("labels.jsonl", jsonl)

        output.seek(0)

    except Exception:
        output.close()
        raise

    def stream_zip():
        try:
            while chunk := output.read(64 * 1024):
                yield chunk
        finally:
            output.close()

    return StreamingResponse(
        stream_zip(),
        media_type="application/zip",
        headers={
            "Content-Disposition":
                'attachment; filename="training_dataset.zip"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
