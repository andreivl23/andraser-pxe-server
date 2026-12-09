import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from flask import Blueprint, current_app, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

collector = Blueprint("collector", __name__)
DATABASE = Path("/var/lib/andraser-collector/events.sqlite3")
MAX_EVENT_BYTES = 128 * 1024
EVENT_TYPE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
EVENT_FIELDS = {"event_id", "type", "device_id", "run_id", "data"}


def valid_identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value.isprintable()
        and value == value.strip()
    )


@collector.post("/api/v1/events")
def receive_event():
    if request.mimetype != "application/json":
        return {"error": "Use Content-Type: application/json."}, 415

    # Read one extra byte to detect oversized uploads without a Content-Length.
    request.max_content_length = MAX_EVENT_BYTES + 1
    try:
        body = request.get_data()
        if len(body) > MAX_EVENT_BYTES:
            raise RequestEntityTooLarge
        event = current_app.json.loads(body)
    except RequestEntityTooLarge:
        return {"error": "Event exceeds 128 KiB."}, 413
    except (BadRequest, ValueError, RecursionError):
        return {"error": "Request body must be valid JSON."}, 400

    if not isinstance(event, dict) or event.keys() - EVENT_FIELDS:
        return {"error": "Expected an event object with event_id, type, device_id, data, and optional run_id."}, 400

    try:
        event_id = str(UUID(event.get("event_id")))
    except (AttributeError, TypeError, ValueError):
        return {"error": "event_id must be a UUID."}, 400

    event_type = event.get("type")
    device_id = event.get("device_id")
    run_id = event.get("run_id")
    if not isinstance(event_type, str) or not EVENT_TYPE.fullmatch(event_type):
        return {"error": "type must be 1–64 lowercase letters, digits, dots, underscores or hyphens, starting with a letter or digit."}, 400
    if not valid_identifier(device_id) or ("run_id" in event and not valid_identifier(run_id)):
        return {"error": "device_id and optional run_id must be 1–128 printable characters without surrounding whitespace."}, 400
    if not isinstance(event.get("data"), dict):
        return {"error": "data must be a JSON object."}, 400

    try:
        data = json.dumps(event["data"], sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, RecursionError):
        return {"error": "data must contain valid JSON values."}, 400

    try:
        record_id, created = store_event(event_id, event_type, device_id, run_id, data)
    except sqlite3.Error:
        current_app.logger.exception("Could not save collector event")
        return {"error": "Event storage is unavailable."}, 503

    if record_id is None:
        return {"error": "event_id was already used for a different event."}, 409
    return {"id": record_id, "event_id": event_id}, 201 if created else 200


def store_event(event_id, event_type, device_id, run_id, data):
    received_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE,
                received_at TEXT NOT NULL,
                type TEXT NOT NULL,
                device_id TEXT NOT NULL,
                run_id TEXT,
                data TEXT NOT NULL
            )
        """)
        values = (event_type, device_id, run_id, data)
        inserted = db.execute("""
            INSERT INTO events (event_id, received_at, type, device_id, run_id, data)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO NOTHING
        """, (event_id, received_at, *values))
        if inserted.rowcount:
            return inserted.lastrowid, True

        record_id, *stored = db.execute("""
            SELECT id, type, device_id, run_id, data FROM events WHERE event_id = ?
        """, (event_id,)).fetchone()
        return (record_id if tuple(stored) == values else None), False
