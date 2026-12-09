import fcntl
import json
import logging
import socket
import sqlite3
import time
from contextlib import closing

from . import workflow_connections as connections
from .collector import DATABASE
from .workflows import NAME, ROOT, SOCKET, database, enqueue, receive_message, send_message

log = logging.getLogger(__name__)


def queue_automatic():
    if not DATABASE.exists():
        return
    with database() as db, closing(sqlite3.connect(f"{DATABASE.as_uri()}?mode=ro", uri=True)) as collector:
        db.execute("BEGIN IMMEDIATE")
        collector.row_factory = sqlite3.Row
        if collector.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone() is None:
            return
        definitions = db.execute("""
            SELECT name, after_id, config FROM automatic JOIN workflows USING (name)
        """).fetchall()
        for row in definitions:
            definition = json.loads(row["config"])
            events = collector.execute("""
                SELECT * FROM events WHERE id > ? AND type = ? ORDER BY id LIMIT 20
            """, (row["after_id"], definition["event_type"])).fetchall()
            for event in events:
                if db.execute("""
                    SELECT 1 FROM runs WHERE workflow = ? AND event_id = ? AND owner = 'automatic'
                """, (row["name"], event["event_id"])).fetchone() is None:
                    enqueue(db, row["name"], definition, dict(event, data=json.loads(event["data"])), "automatic", False)
            if events:
                db.execute("UPDATE automatic SET after_id = ? WHERE name = ?", (events[-1]["id"], row["name"]))


def claim():
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE runs SET state = 'expired' WHERE state IN ('waiting', 'approved') AND expires <= ?", (time.time(),))
        run = db.execute("""
            SELECT * FROM runs WHERE state IN ('approved', 'queued')
            ORDER BY state, created LIMIT 1
        """).fetchone()
        if run:
            state = "applying" if run["state"] == "approved" else "planning"
            db.execute("UPDATE runs SET state = ? WHERE id = ?", (state, run["id"]))
        return run


def plan(run, definition):
    profiles = definition["connections"]
    with socket.socket(socket.AF_UNIX) as runner:
        runner.settimeout(180)
        runner.connect(str(SOCKET))
        with runner.makefile("rb") as inbound, runner.makefile("wb") as outbound:
            send_message(outbound, {"source": definition["source"], "event": json.loads(run["event"])})
            for _ in range(32):
                message = receive_message(inbound)
                if "result" in message:
                    break
                if "script_error" in message:
                    error = message["script_error"]
                    if isinstance(error, str) and NAME.fullmatch(error.lower()):
                        log.warning("Workflow %s script raised %s", run["id"], error)
                    raise ValueError("Script failed.")
                try:
                    value = connections.call(profiles[message["call"]], message["operation"], message["arguments"])
                    send_message(outbound, {"value": value})
                except Exception as error:
                    status = getattr(error, "code", None)
                    detail = f"HTTP {status}" if type(status) is int else type(error).__name__
                    log.warning("Connection call failed for run %s (%s)", run["id"], detail)
                    send_message(outbound, {"error": "Assigned connection call failed."})
            else:
                raise ValueError("Too many connection calls.")

    result = message["result"]
    summary = result["summary"]
    if not isinstance(summary, str) or not 0 < len(summary) <= 8192:
        raise ValueError("A workflow result needs a summary of up to 8192 characters.")
    output = {"summary": summary}
    if "proposal" not in result:
        return "completed", output, None
    proposal = result["proposal"]
    config = profiles[proposal["connection"]]
    connections.validate_proposal(config, proposal)
    output["proposal"] = {
        key: proposal[key] for key in ("connection", "action", "serial", "changes", "asset_id", "asset_tag")
        if key in proposal
    }
    if proposal["action"] == "create":
        output["proposal"].update(model_id=config["create_model_id"], status_id=config["create_status_id"])
    if run["dry_run"]:
        return "completed", output, None
    return "waiting", output, time.time() + 15 * 60


def process(run):
    applying = run["state"] == "approved"
    try:
        definition = json.loads(run["definition"])
        if applying:
            output = json.loads(run["output"])
            proposal = output["proposal"]
            state, message = connections.apply(definition["connections"][proposal["connection"]], proposal)
            output["message"] = message
            expires = None
        else:
            state, output, expires = plan(run, definition)
    except Exception as error:
        log.warning("Workflow %s failed (%s)", run["id"], type(error).__name__)
        state = "unknown" if applying else "failed"
        output = json.loads(run["output"]) if applying else {}
        output["message"] = (
            "The write outcome could not be verified. Check inventory before retrying." if applying
            else "The workflow script or an assigned connection failed. Check the workflow service log."
        )
        expires = None
    with database() as db:
        db.execute("UPDATE runs SET state = ?, output = ?, expires = ? WHERE id = ?",
                   (state, json.dumps(output), expires, run["id"]))
    log.info("Workflow %s: %s", run["id"], state)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with (ROOT / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Replanning is safe after a restart. An interrupted remote write has an unknown outcome.
        with database() as db:
            db.execute("UPDATE runs SET state = 'queued' WHERE state = 'planning'")
            db.execute("UPDATE runs SET state = 'unknown' WHERE state = 'applying'")
        while True:
            if not SOCKET.is_socket():
                time.sleep(2)
                continue
            try:
                queue_automatic()
                run = claim()
                if run:
                    process(run)
                else:
                    time.sleep(1)
            except sqlite3.Error:
                log.exception("Workflow storage is unavailable")
                # Restart so the durable planning and applying states can be reconciled.
                raise SystemExit(1) from None


if __name__ == "__main__":
    main()
