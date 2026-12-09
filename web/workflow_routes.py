import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from flask import Blueprint, abort, current_app, request

from .collector import DATABASE, EVENT_TYPE
from .workflows import MAX_SOURCE, NAME, database, enqueue, public_run

admin = Blueprint("workflow_admin", __name__, url_prefix="/api/workflows")
client = Blueprint("workflow_client", __name__, url_prefix="/api/v1/workflows")
RUN_KEY = re.compile(r"[a-f0-9]{64}")
SECRET = re.compile(r"WORKFLOW_SECRET_[A-Z0-9_]+")


@client.after_request
def private_response(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@client.errorhandler(400)
@client.errorhandler(403)
@client.errorhandler(404)
@client.errorhandler(409)
@client.errorhandler(413)
@client.errorhandler(415)
@client.errorhandler(503)
def client_error(error):
    return {"error": error.description}, error.code


@admin.errorhandler(sqlite3.Error)
@client.errorhandler(sqlite3.Error)
def database_error(error):
    current_app.logger.error("Workflow storage error", exc_info=error)
    return {"error": "Workflow storage is unavailable."}, 503


def body(limit=8192):
    request.max_content_length = limit
    value = request.get_json()
    if not isinstance(value, dict):
        abort(400, "Expected a JSON object.")
    return value


def named(value, pattern=NAME):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def connection_config(config):
    kind = config.get("kind")
    url = config.get("url")
    secret = config.get("secret", "")
    if kind not in ("llm", "mcp", "http", "snipe") or not isinstance(url, str):
        abort(400, "Choose a connection type and URL.")
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or any(char.isspace() for char in url)):
            raise ValueError
        parts.port
    except ValueError:
        abort(400, "Enter an HTTP or HTTPS URL without user info, query or fragment.")
    if secret and not named(secret, SECRET):
        abort(400, "Use a WORKFLOW_SECRET_ environment variable name for the token.")
    result = {"kind": kind, "url": url.rstrip("/"), "secret": secret}
    if kind == "llm":
        model = config.get("model")
        if not isinstance(model, str) or not model.strip() or len(model) > 256:
            abort(400, "Enter the model ID.")
        result["model"] = model.strip()
    if kind == "mcp":
        tools = config.get("tools")
        if not isinstance(tools, list) or not tools or not all(
            isinstance(tool, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", tool) for tool in tools
        ):
            abort(400, "List the MCP tools this workflow connection can call during planning.")
        result["tools"] = tools
    if kind == "snipe":
        fields = config.get("fields", [])
        if not isinstance(fields, list) or not all(
            isinstance(field, str) and re.fullmatch(r"_snipeit_[a-z0-9_]{1,120}", field) for field in fields
        ):
            abort(400, "Use Snipe-IT custom field API keys in the fields list.")
        result["fields"] = fields
        for key in ("create_model_id", "create_status_id"):
            value = config.get(key)
            if value is not None and (type(value) is not int or value < 1):
                abort(400, "Asset creation IDs must be positive integers.")
            result[key] = value
        if bool(result["create_model_id"]) != bool(result["create_status_id"]):
            abort(400, "Set both creation IDs to enable asset creation.")
    return result


@admin.get("")
def settings():
    with database() as db:
        return {
            table: {row["name"]: json.loads(row["config"]) for row in db.execute(f"SELECT * FROM {table} ORDER BY name")}
            for table in ("connections", "workflows")
        }


@admin.post("/connections/<name>")
def save_connection(name):
    if not named(name):
        abort(400, "Use a lowercase connection name.")
    config = connection_config(body())
    with database() as db:
        db.execute("INSERT OR REPLACE INTO connections VALUES (?, ?)", (name, json.dumps(config)))
    return {"name": name}


@admin.post("/definitions/<name>")
def save_workflow(name):
    if not named(name):
        abort(400, "Use a lowercase workflow name.")
    config = body(MAX_SOURCE * 6 + 8192)
    source = config.get("source")
    event_type = config.get("event_type")
    connections = config.get("connections")
    enabled = config.get("client_enabled")
    automatic = config.get("automatic", False)
    if (not isinstance(source, str) or not source or not named(event_type, EVENT_TYPE)
            or not isinstance(connections, list) or not all(named(item) for item in connections)
            or not isinstance(enabled, bool) or not isinstance(automatic, bool) or (enabled and automatic)):
        abort(400, "Supply the script, event type, connections and choose one trigger mode.")
    try:
        if len(source.encode()) > MAX_SOURCE:
            abort(413, "Workflow script exceeds 128 KiB.")
        compile(source, "<workflow>", "exec")
    except (SyntaxError, ValueError, RecursionError, UnicodeError):
        abort(400, "The workflow script has invalid Python syntax.")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        available = {row["name"] for row in db.execute("SELECT name FROM connections")}
        if set(connections) - available:
            abort(400, "Choose existing connections.")
        previous = db.execute("SELECT config FROM workflows WHERE name = ?", (name,)).fetchone()
        config = {"source": source, "event_type": event_type, "connections": connections,
                  "client_enabled": enabled, "automatic": automatic}
        db.execute("INSERT OR REPLACE INTO workflows VALUES (?, ?)", (name, json.dumps(config)))
        if automatic:
            if previous is None or json.loads(previous["config"])["event_type"] != event_type:
                db.execute("DELETE FROM automatic WHERE name = ?", (name,))
            db.execute("INSERT OR IGNORE INTO automatic VALUES (?, ?)", (name, last_event_id()))
        else:
            db.execute("DELETE FROM automatic WHERE name = ?", (name,))
    return {"name": name}


def last_event_id():
    if not DATABASE.exists():
        return 0
    with closing(sqlite3.connect(f"{DATABASE.as_uri()}?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone() is None:
            return 0
        return db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


def get_event(value):
    try:
        event_id = str(UUID(value))
    except (AttributeError, TypeError, ValueError):
        abort(400, "Supply the collector event UUID.")
    if not DATABASE.exists():
        abort(404, "Collector event is unavailable.")
    with closing(sqlite3.connect(f"{DATABASE.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone() is None:
            abort(404, "Collector event is unavailable.")
        row = db.execute("SELECT * FROM events WHERE event_id = ?", (event_id,)).fetchone()
        if row is None:
            abort(404, "Collector event is unavailable.")
        return dict(row, data=json.loads(row["data"]))


def run_owner():
    auth = request.authorization
    if not auth or auth.type != "bearer" or not named(auth.token, RUN_KEY):
        abort(403, "Supply a client-generated 64-character hexadecimal run token.")
    return hashlib.sha256(auth.token.encode()).hexdigest()


def start(name, owner, dry_run):
    event = get_event(body().get("event_id"))
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT * FROM runs WHERE workflow = ? AND event_id = ? AND owner = ? AND dry_run = ?
        """, (name, event["event_id"], owner, dry_run)).fetchone()
        if row:
            return public_run(row), 200
        row = db.execute("SELECT config FROM workflows WHERE name = ?", (name,)).fetchone()
        definition = json.loads(row["config"]) if row else None
        if not definition or (not dry_run and not definition["client_enabled"]):
            abort(404, "Workflow is unavailable.")
        if event["type"] != definition["event_type"]:
            abort(409, "Workflow does not accept this event type.")
        return public_run(enqueue(db, name, definition, event, owner, dry_run)), 202


@client.post("/<name>/runs")
def start_client(name):
    return start(name, run_owner(), False)


@admin.post("/definitions/<name>/test")
def start_test(name):
    # A new dry run can test the same event again after a workflow edit.
    return start(name, "admin:" + uuid4().hex, True)


@admin.get("/runs")
def recent_runs():
    with database() as db:
        return {"runs": [public_run(row) for row in db.execute("SELECT * FROM runs ORDER BY created DESC LIMIT 30")]}


def owned_run(db, run_id, owner):
    row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None or (owner != "admin" and not hmac.compare_digest(row["owner"], owner)):
        abort(404, "Workflow run is unavailable.")
    return row


@client.get("/runs/<run_id>")
def run_status(run_id):
    owner = run_owner()
    with database() as db:
        return public_run(owned_run(db, run_id, owner))


def respond(run_id, owner):
    decision = body().get("decision")
    if decision not in ("apply", "skip"):
        abort(400, "Choose apply or skip.")
    if decision == "apply" and owner != "admin":
        expected = os.environ.get("WORKFLOW_OPERATOR_TOKEN", "")
        supplied = request.headers.get("X-Workflow-Operator", "")
        if len(expected) < 24 or not hmac.compare_digest(expected.encode(), supplied.encode()):
            abort(403, "Inventory changes require an operator token or approval in the admin UI.")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = owned_run(db, run_id, owner)
        if decision == row["decision"]:
            return public_run(row)
        if public_run(row)["state"] != "waiting":
            abort(409, "This run has no active proposal.")
        state = "approved" if decision == "apply" else "skipped"
        db.execute("UPDATE runs SET state = ?, decision = ? WHERE id = ?", (state, decision, run_id))
        return public_run(owned_run(db, run_id, owner))


@client.post("/runs/<run_id>/response")
def client_response(run_id):
    return respond(run_id, run_owner())


@admin.post("/runs/<run_id>/response")
def admin_response(run_id):
    return respond(run_id, "admin")
