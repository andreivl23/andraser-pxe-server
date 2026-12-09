"""Run inside the PXE image with disposable collector, workflow and socket volumes."""

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

os.environ["PXE_ADMIN_PASSWORD"] = "mock-admin-password-1234567"
os.environ["PXE_ADDRESS"] = "127.0.0.1"
os.environ["WORKFLOW_OPERATOR_TOKEN"] = "mock-operator-token-1234567"

from web.admin import app as admin_app
from web.boot import app as boot_app
from web.workflow_worker import claim, process, queue_automatic
from web.workflows import SOCKET, database

asset = {"id": 42, "serial": "S123", "asset_tag": "A123", "model": {"name": "EliteBook"},
         "custom_fields": {"RAM": {"field": "_snipeit_ram_1", "value": "4 GB"}}}
writes = []


class API(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, value, status=200, session=False):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if session:
            self.send_header("Mcp-Session-Id", "mock-session")
        self.end_headers()
        if value is not None:
            self.wfile.write(json.dumps(value).encode())

    def read(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def do_GET(self):
        if self.path == "/api/v1/hardware/byserial/S123":
            self.send({"total": 1, "rows": [asset]})
        elif self.path.startswith("/api/v1/hardware/by"):
            self.send({"status": "error", "payload": None})
        else:
            self.send({}, 404)

    def do_PATCH(self):
        assert self.path == "/api/v1/hardware/42"
        writes.append(self.read())
        self.send({"status": "success"})

    def do_DELETE(self):
        assert self.path == "/mcp"
        assert self.headers["Mcp-Session-Id"] == "mock-session"
        self.send(None, 204)

    def do_POST(self):
        data = self.read()
        if self.path == "/api/v1/hardware":
            writes.append(data)
            self.send({"status": "success"})
            return
        if self.path == "/v1/chat/completions":
            assert data["model"] == "Qwen4-35B-A3B"
            assert "SERIAL" not in data["messages"][-1]["content"]
            self.send({"choices": [{"message": {"content": "Review completed."}}]})
            return
        assert self.path == "/mcp"
        if data["method"] == "initialize":
            self.send({"jsonrpc": "2.0", "id": data["id"], "result": {"protocolVersion": "2025-03-26"}}, session=True)
        elif data["method"] == "notifications/initialized":
            assert self.headers["Mcp-Session-Id"] == "mock-session"
            self.send(None, 202)
        else:
            assert data["params"]["name"] == "read_inventory"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            reply = {"jsonrpc": "2.0", "id": data["id"], "result": {"content": [{"text": "MCP works"}]}}
            self.wfile.write(b"data: " + json.dumps(reply).encode() + b"\n\n")


def check(response, status):
    assert response.status_code == status, (response.status_code, response.data[:400])
    return response.get_json()


def main():
    admin = admin_app.test_client()
    client = boot_app.test_client()
    credentials = ("admin", os.environ["PXE_ADMIN_PASSWORD"])
    bearer = {"Authorization": "Bearer " + uuid4().hex + uuid4().hex}
    saved = "/api/workflows"
    public = "/api/v1/workflows"

    def admin_post(path, value, code=200):
        return check(admin.post(saved + path, json=value, auth=credentials,
                                headers={"X-PXE-Action": "1"}), code)

    def post_event(serial="S123", asset_tag="A123", kind="system.info"):
        event = {"event_id": str(uuid4()), "type": kind, "device_id": serial,
                 "data": {"serial": serial, "model": "EliteBook", "ram": "8 GB", "asset_tag": asset_tag}}
        return check(client.post("/api/v1/events", json=event), 201)["event_id"]

    def start(event, code=202):
        return check(client.post(public + "/inventory-check/runs",
                                 json={"event_id": event}, headers=bearer), code)

    def run_next():
        run = claim()
        assert run
        process(run)

    def status(run):
        return check(client.get(public + "/runs/" + run, headers=bearer), 200)

    def response(run, decision, code=200, operator=False):
        headers = dict(bearer)
        if operator:
            headers["X-Workflow-Operator"] = os.environ["WORKFLOW_OPERATOR_TOKEN"]
        return check(client.post(f"{public}/runs/{run}/response", json={"decision": decision}, headers=headers), code)

    assert admin.get("/").status_code == 401
    assert b"Workflow scripts" in admin.get("/", auth=credentials).data
    event = post_event()
    api = ThreadingHTTPServer(("127.0.0.1", 0), API)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{api.server_port}"
    admin_post("/connections/inventory", {
        "kind": "snipe", "url": base + "/api/v1", "fields": ["_snipeit_ram_1"],
        "create_model_id": 7, "create_status_id": 8,
    })
    admin_post("/connections/local-qwen", {"kind": "llm", "url": base + "/v1", "model": "Qwen4-35B-A3B"})
    admin_post("/connections/catalog", {"kind": "mcp", "url": base + "/mcp", "tools": ["read_inventory"]})
    source = Path("/tmp/snipe-inventory.py").read_text()
    wrapped = source + """

original = plan
def plan(event, connections):
    assert connections.call("catalog", "read_inventory")["content"][0]["text"] == "MCP works"
    return original(event, connections)
"""
    admin_post("/definitions/inventory-check", {
        "source": wrapped, "event_type": "system.info",
        "connections": ["inventory", "local-qwen", "catalog"], "client_enabled": True,
    })
    dry = admin_post("/definitions/inventory-check/test", {"event_id": event}, 202)
    run_next()
    assert not writes
    history = check(admin.get(saved + "/runs", auth=credentials), 200)["runs"]
    assert history[0]["id"] == dry["id"] and history[0]["state"] == "completed"
    assert history[0]["output"]["proposal"]["asset_id"] == 42

    run = start(event)["id"]
    assert start(event, 200)["id"] == run
    wrong_owner = {"Authorization": "Bearer " + uuid4().hex + uuid4().hex}
    check(client.get(public + "/runs/" + run, headers=wrong_owner), 404)
    run_next()
    assert status(run)["state"] == "waiting"
    response(run, "apply", 403)
    assert response(run, "apply", operator=True)["state"] == "approved"
    assert response(run, "apply", operator=True)["state"] == "approved"
    run_next()
    assert status(run)["state"] == "applied"
    assert writes == [{"_snipeit_ram_1": "8 GB"}]
    response(run, "apply", operator=True)
    assert claim() is None

    stale = start(post_event())["id"]
    run_next()
    asset["custom_fields"]["RAM"]["value"] = "16 GB"
    admin_post(f"/runs/{stale}/response", {"decision": "apply"})
    run_next()
    assert status(stale)["state"] == "stale" and len(writes) == 1

    create = start(post_event("MISSING", "NEW"))["id"]
    run_next()
    assert status(create)["output"]["proposal"]["model_id"] == 7
    response(create, "apply", operator=True)
    run_next()
    assert status(create)["state"] == "applied"
    assert writes[1] == {"serial": "MISSING", "asset_tag": "NEW", "model_id": 7, "status_id": 8}

    expired = start(post_event())["id"]
    run_next()
    with database() as db:
        db.execute("UPDATE runs SET expires = 0 WHERE id = ?", (expired,))
    assert status(expired)["state"] == "expired"
    response(expired, "apply", 409, operator=True)

    admin_post("/definitions/battery-observation", {
        "source": "def plan(event, connections): return {'summary': 'Battery sample saved.'}",
        "event_type": "battery.sample", "connections": [], "client_enabled": False, "automatic": True,
    })
    old = post_event(kind="battery.sample")
    queue_automatic()
    queue_automatic()
    run_next()
    assert claim() is None
    history = check(admin.get(saved + "/runs", auth=credentials), 200)["runs"]
    assert history[0]["event_id"] == old and history[0]["state"] == "completed"
    print("Workflow approval, isolation by run token, dry run, stale check, asset creation, MCP and automatic trigger passed.")


with subprocess.Popen(["python3", "-m", "web.workflow_runner"]) as runner:
    try:
        for _ in range(50):
            if SOCKET.is_socket():
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("Runner did not start.")
        main()
    finally:
        runner.terminate()
