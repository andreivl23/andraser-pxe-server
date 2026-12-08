import os
import time
from pathlib import Path

STATE = Path(os.environ.get("ANDRASER_UPDATE_DIR", "/run/andraser-pxe-update"))
REQUEST = STATE / "requests" / "update"


def status():
    try:
        available = time.time() - (STATE / "heartbeat").stat().st_mtime < 60
        parts = (STATE / "status").read_text(encoding="ascii").strip().split(" ", 1)
    except FileNotFoundError:
        return {"available": False, "state": "idle"}
    state = parts[0]
    if REQUEST.exists():
        state = "queued"
    return {"available": available, "state": state, "detail": parts[1] if len(parts) == 2 else ""}


def request_update():
    fd = os.open(REQUEST, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
