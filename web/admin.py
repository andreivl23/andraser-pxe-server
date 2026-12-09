import errno
import hmac
import json
import os
from tempfile import TemporaryDirectory

from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from . import builds, custom_scripts, updates
from .imports import InvalidImage, import_image, import_lock
from .releases import (
    DIGEST, LEGACY, NAME, RELEASES, activate, ready_release, recent_activation,
    selected_release, selection_lock,
)
from .workflow_routes import admin as workflow_admin

app = Flask(__name__)
app.register_blueprint(workflow_admin)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024**3
PASSWORD = os.environ.get("PXE_ADMIN_PASSWORD", "")
if len(PASSWORD) < 24:
    raise RuntimeError("Set PXE_ADMIN_PASSWORD to at least 24 characters to enable the admin UI.")



@app.before_request
def authorize():
    auth = request.authorization
    if (
        not auth or auth.type != "basic" or auth.username != "admin"
        or not hmac.compare_digest((auth.password or "").encode(), PASSWORD.encode())
    ):
        return "Authentication required.\n", 401, {"WWW-Authenticate": 'Basic realm="andRaser PXE"'}
    if request.method == "POST" and request.headers.get("X-PXE-Action") != "1":
        abort(403)


@app.after_request
def response_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(error=error.description), error.code


@app.errorhandler(OSError)
def storage_error(error):
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return jsonify(error="Release storage is full."), 507
    app.logger.error("Release storage error", exc_info=error)
    return jsonify(error="Unable to access release storage."), 500


@app.get("/")
def index():
    active = selected_release()
    images = []
    for path in sorted(RELEASES.glob("*")):
        key = f"releases/{path.name}"
        if ready_release(key):
            metadata = json.loads((path / "release.json").read_text(encoding="utf-8"))
            images.append({"key": key, "name": metadata["filename"], "digest": path.name, "commit": metadata.get("commit")})
    for path in sorted(LEGACY.glob("*")):
        key = f"legacy/{path.name}"
        if ready_release(key):
            images.append({"key": key, "name": path.name, "digest": None})
    return render_template(
        "admin.html", images=images, active=active,
        script_names=sorted(custom_scripts.load_scripts()),
        max_script_bytes=custom_scripts.MAX_SCRIPT_BYTES,
    )


@app.get("/api/scripts/<name>")
def read_script(name):
    scripts = custom_scripts.load_scripts()
    if name not in scripts:
        abort(404, "Script is unavailable.")
    return jsonify(content=scripts[name])


@app.post("/api/scripts")
def save_script():
    request.max_content_length = custom_scripts.MAX_SCRIPT_BYTES * 8
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400, "Provide a script name and content.")
    name = data.get("name")
    content = data.get("content")
    create = data.get("create")
    if not isinstance(name, str) or not custom_scripts.SCRIPT_NAME.fullmatch(name):
        abort(400, "Use a .sh filename starting with a letter or digit and containing only letters, digits, dots, underscores or hyphens.")
    if not isinstance(content, str) or not content.strip() or "\0" in content:
        abort(400, "Enter a nonempty shell script as text.")
    if not isinstance(create, bool):
        abort(400, "Specify whether to add or update the script.")

    content = content.replace("\r\n", "\n").replace("\r", "\n")
    try:
        size = len(content.encode("utf-8"))
    except UnicodeEncodeError:
        abort(400, "Scripts must be UTF-8 text.")
    if size > custom_scripts.MAX_SCRIPT_BYTES:
        abort(413, "The script exceeds the 128 KiB limit.")

    with custom_scripts.edit_scripts() as scripts:
        if create:
            if name in scripts:
                abort(409, "This script already exists. Select it to edit it.")
            if len(scripts) >= custom_scripts.MAX_SCRIPTS:
                abort(409, "The server already has 32 custom scripts.")
        elif name not in scripts:
            abort(404, "Script is unavailable.")
        scripts[name] = content
    return jsonify(name=name, content=content), 201 if create else 200


@app.post("/api/scripts/<name>/delete")
def delete_script(name):
    with custom_scripts.edit_scripts() as scripts:
        if name not in scripts:
            abort(404, "Script is unavailable.")
        del scripts[name]
    return jsonify(deleted=name)


@app.post("/api/activate")
def change_active_release():
    data = request.get_json()
    key = data.get("key") if isinstance(data, dict) else None
    with selection_lock():
        if not isinstance(key, str) or not ready_release(key):
            abort(404, "Release is unavailable.")
        if selected_release() != key:
            activate(key)
    return jsonify(active=key)


@app.post("/api/delete")
def delete_release():
    data = request.get_json()
    key = data.get("key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key.startswith("releases/"):
        abort(404, "Only web-managed images can be removed here.")
    try:
        with import_lock(), selection_lock():
            directory = ready_release(key)
            if not directory:
                abort(404, "Release is unavailable.")
            if selected_release() == key:
                abort(409, "Activate another image before deleting the active release.")
            if recent_activation():
                abort(409, "Wait 15 minutes after switching images so current boots can finish.")
            # Remove the published name atomically before freeing the disk space.
            with TemporaryDirectory(prefix=".delete-", dir=RELEASES) as staging:
                directory.rename(os.path.join(staging, "release"))
    except BlockingIOError:
        abort(409, "An import is running. Try again when it finishes.")
    return jsonify(deleted=key)


@app.post("/api/import")
def import_iso():
    filename = request.headers.get("X-ISO-Name", "")
    if not filename.endswith(".iso") or not NAME.fullmatch(filename[:-4]):
        abort(400, "Use an .iso filename with letters, digits, dots, underscores or hyphens.")
    expected = request.headers.get("X-ISO-SHA256", "").strip().lower()
    if expected and not DIGEST.fullmatch(expected):
        abort(400, "Expected a SHA-256 checksum with 64 hexadecimal digits.")
    if request.mimetype != "application/octet-stream" or not request.content_length:
        abort(400, "Upload an ISO file with a known size.")
    if request.content_length > app.config["MAX_CONTENT_LENGTH"]:
        abort(413, "The ISO exceeds the 4 GiB upload limit.")

    try:
        with import_lock():
            result = import_image(request.stream, filename, expected)
    except BlockingIOError:
        abort(409, "An import is already running. Try again when it finishes.")
    except InvalidImage as error:
        abort(422, str(error))
    return jsonify(result), 200 if result["duplicate"] else 201


@app.get("/api/build")
def build_status():
    with builds.queue_lock():
        job = builds.status()
        return jsonify(available=builds.worker_online(), job=job, log=builds.log_tail() if job and job["state"] != "queued" else "")


@app.post("/api/build")
def queue_build():
    with builds.queue_lock():
        if updates.status()["state"] in {"queued", "checking", "building", "applying"}:
            abort(409, "Wait for the PXE server update to finish.")
        if not builds.worker_online():
            abort(503, "Start the optional builder service to build from Git.")
        job = builds.status()
        if job and job["state"] in builds.PENDING:
            abort(409, "A build is already queued or running.")
        builds.save({"state": "queued"})
    return jsonify(state="queued"), 202


@app.get("/api/update")
def update_status():
    return jsonify(updates.status())


@app.post("/api/update")
def update_server():
    with builds.queue_lock():
        status = updates.status()
        if status["state"] in {"queued", "checking", "building", "applying"}:
            abort(409, "A PXE server update is already pending.")
        if not status["available"]:
            abort(503, "Install and start the host updater to enable PXE server updates.")
        job = builds.status()
        if job and job["state"] in builds.PENDING:
            abort(409, "Wait for the andRaser image build to finish.")
        try:
            updates.request_update()
        except FileExistsError:
            abort(409, "A PXE server update is already pending.")
    return jsonify(state="queued"), 202
