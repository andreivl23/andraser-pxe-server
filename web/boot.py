import os
from ipaddress import IPv4Address
from pathlib import Path

from flask import Flask, Response, abort, render_template, request, send_file

from .collector import collector
from .custom_scripts import load_scripts, script_archive
from .releases import ARTIFACTS, release_path, ready_release, selected_release
from .workflow_routes import client as workflow_client

app = Flask(__name__)
app.register_blueprint(collector)
app.register_blueprint(workflow_client)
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
    path = directory / artifact
    if artifact == "initrd.img" and request.args.get("scripts") == "1":
        scripts = load_scripts()
        if scripts:
            return initrd_with_scripts(path, script_archive(scripts))
    return send_file(path, mimetype="application/octet-stream", conditional=True)


def initrd_with_scripts(path, archive):
    # Keep one initrd for the Linux EFI stub. Linux unpacks the appended cpio itself.
    initrd = path.open("rb")
    size = os.fstat(initrd.fileno()).st_size
    padding = b"\0" * (-size % 4)

    def chunks():
        yield from iter(lambda: initrd.read(1024 * 1024), b"")
        yield padding
        yield archive

    response = Response(chunks(), mimetype="application/octet-stream", headers={
        "Cache-Control": "no-store",
        "Content-Length": str(size + len(padding) + len(archive)),
    })
    response.call_on_close(initrd.close)
    return response


@app.get("/debian-shimx64.efi")
def shim():
    return send_file(SHIM, mimetype="application/octet-stream")
