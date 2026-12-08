import errno
import fcntl
import hmac
import json
import os
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .releases import (
    DIGEST, LEGACY, NAME, RELEASES, STATE, activate, ready_release, selected_release,
)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024**3
PASSWORD = os.environ.get("PXE_ADMIN_PASSWORD", "")
if len(PASSWORD) < 24:
    raise RuntimeError("Set PXE_ADMIN_PASSWORD to at least 24 characters to enable the admin UI.")

IMPORTER = Path(__file__).resolve().parents[1] / "scripts" / "import-iso.sh"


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
            images.append({"key": key, "name": metadata["filename"], "digest": path.name})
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

    with (STATE / ".import-lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            abort(409, "An import is already running. Try again when it finishes.")
        with TemporaryDirectory(prefix=".upload-", dir=STATE) as staging:
            return stage_release(Path(staging), filename, expected)


def stage_release(staging, filename, expected):
    digest = sha256()
    iso = staging / filename
    with iso.open("wb") as target:
        for chunk in iter(lambda: request.stream.read(1024 * 1024), b""):
            digest.update(chunk)
            target.write(chunk)
    with iso.open("rb") as source:
        source.seek(16 * 2048 + 1)
        if source.read(5) != b"CD001":
            abort(422, "The uploaded file is missing the ISO 9660 volume descriptor.")

    checksum = digest.hexdigest()
    if expected and not hmac.compare_digest(checksum, expected):
        abort(422, "The uploaded ISO does not match the SHA-256 checksum.")
    key = f"releases/{checksum}"
    if ready_release(key):
        return jsonify(key=key, duplicate=True)

    extracted = staging / "extracted"
    completed = subprocess.run(
        ["sh", str(IMPORTER), str(iso)],
        env={**os.environ, "ANDRASER_IMPORT_DIR": str(extracted)},
        capture_output=True, text=True, errors="replace", check=False,
    )
    if completed.returncode:
        reason = completed.stderr.strip()
        abort(422, reason[-1500:] or "Unable to extract the andRaser boot files.")
    directory = extracted / filename[:-4]
    with (directory / "vmlinuz").open("rb") as kernel:
        kernel.seek(0x202)
        if kernel.read(4) != b"HdrS":
            abort(422, "The ISO kernel is missing the x86 Linux boot header.")
    with (directory / "filesystem.squashfs").open("rb") as filesystem:
        if filesystem.read(4) != b"hsqs":
            abort(422, "The ISO live filesystem is missing the SquashFS header.")
    (directory / "release.json").write_text(
        json.dumps({"filename": filename}) + "\n", encoding="utf-8"
    )
    RELEASES.mkdir(exist_ok=True)
    directory.rename(RELEASES / checksum)
    return jsonify(key=key, duplicate=False), 201
