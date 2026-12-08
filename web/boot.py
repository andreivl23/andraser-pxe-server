import os
from ipaddress import IPv4Address
from pathlib import Path

from flask import Flask, Response, abort, render_template, send_file

from .releases import ARTIFACTS, release_path, ready_release, selected_release

app = Flask(__name__)
app.jinja_env.keep_trailing_newline = True
ADDRESS = IPv4Address(os.environ["PXE_ADDRESS"])
BASE_URL = f"http://{ADDRESS}:8080"
SHIM = Path("/srv/andraser/debian-shimx64.efi")


@app.get("/health")
def health():
    return "OK\n"


@app.get("/boot.ipxe")
def boot_script():
    key = selected_release()
    if ready_release(key):
        script = render_template("boot.ipxe", base=f"{BASE_URL}/{key}", server=BASE_URL)
    else:
        script = "#!ipxe\necho No andRaser release available.\nexit\n"
    return Response(script, mimetype="text/plain", headers={"Cache-Control": "no-store"})


@app.get("/<kind>/<release>/<artifact>")
def image_artifact(kind, release, artifact):
    directory = release_path(f"{kind}/{release}")
    if not directory or artifact not in ARTIFACTS or not (directory / artifact).is_file():
        abort(404)
    return send_file(directory / artifact, mimetype="application/octet-stream", conditional=True)


@app.get("/debian-shimx64.efi")
def shim():
    return send_file(SHIM, mimetype="application/octet-stream")
