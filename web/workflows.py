import json
import re
import sqlite3
import time
from uuid import uuid4
from contextlib import contextmanager
from pathlib import Path

ROOT = Path("/var/lib/andraser-workflows")
SOCKET = Path("/run/andraser-workflows/runner.sock")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
MAX_SOURCE = 128 * 1024
MAX_MESSAGE = 2 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (name TEXT PRIMARY KEY, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workflows (name TEXT PRIMARY KEY, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS automatic (name TEXT PRIMARY KEY, after_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    workflow TEXT NOT NULL,
    event_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    dry_run INTEGER NOT NULL,
    definition TEXT NOT NULL,
    event TEXT NOT NULL,
    state TEXT NOT NULL,
    output TEXT,
    decision TEXT,
    created REAL NOT NULL,
    expires REAL,
    UNIQUE (workflow, event_id, owner, dry_run)
);
CREATE INDEX IF NOT EXISTS run_queue ON runs (state, created);
"""


@contextmanager
def database():
    db = sqlite3.connect(ROOT / "workflows.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
        with db:
            yield db
    finally:
        db.close()


def enqueue(db, name, definition, event, owner, dry_run):
    allowed = set(definition["connections"])
    definition = dict(definition, connections={
        row["name"]: json.loads(row["config"])
        for row in db.execute("SELECT * FROM connections") if row["name"] in allowed
    })
    run_id = uuid4().hex
    db.execute("""
        INSERT INTO runs (id, workflow, event_id, owner, dry_run, definition, event, state, created)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)
    """, (run_id, name, event["event_id"], owner, dry_run, json.dumps(definition), json.dumps(event), time.time()))
    return db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()


def public_run(row):
    state = row["state"]
    if state == "waiting" and row["expires"] <= time.time():
        state = "expired"
    return {
        "id": row["id"], "workflow": row["workflow"], "event_id": row["event_id"],
        "state": state, "dry_run": bool(row["dry_run"]), "decision": row["decision"],
        "output": json.loads(row["output"]) if row["output"] else None,
    }


def send_message(stream, message):
    encoded = json.dumps(message, allow_nan=False).encode()
    if len(encoded) > MAX_MESSAGE:
        raise ValueError("Workflow message is too large.")
    stream.write(encoded + b"\n")
    stream.flush()


def receive_message(stream):
    line = stream.readline(MAX_MESSAGE + 2)
    if not line.endswith(b"\n") or len(line) > MAX_MESSAGE + 1:
        raise ValueError("Workflow message missing or too large.")
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("Expected a workflow message object.")
    return data
