import errno
import hmac
import json
import os

from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from . import builds
from .imports import InvalidImage, import_image, import_lock
from .releases import (
    DIGEST, LEGACY, NAME, RELEASES, activate, ready_release, selected_release,
)

app = Flask(__name__)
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
    return render_template("admin.html", images=images, active=active)


@app.post("/api/activate")
def change_active_release():
    data = request.get_json()
    key = data.get("key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not ready_release(key):
        abort(404, "Release is unavailable.")
    activate(key)
    return jsonify(active=key)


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
        if not builds.worker_online():
            abort(503, "Start the optional builder service to build from Git.")
        job = builds.status()
        if job and job["state"] in builds.PENDING:
            abort(409, "A build is already queued or running.")
        builds.save({"state": "queued"})
    return jsonify(state="queued"), 202
