import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

STATE = Path(os.environ.get("ANDRASER_STATE_DIR", "/var/lib/andraser"))
LEGACY = Path(os.environ.get("ANDRASER_LEGACY_DIR", "/srv/andraser/legacy"))
RELEASES = STATE / "releases"
ARTIFACTS = ("vmlinuz", "initrd.img", "filesystem.squashfs")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,250}")
DIGEST = re.compile(r"[a-f0-9]{64}")


def release_path(key):
    kind, _, name = key.partition("/")
    if kind == "legacy" and NAME.fullmatch(name):
        return LEGACY / name
    if kind == "releases" and DIGEST.fullmatch(name):
        return RELEASES / name
    return None


def ready_release(key):
    directory = release_path(key)
    if directory and all(
        (directory / name).is_file()
        and os.access(directory / name, os.R_OK)
        and (directory / name).stat().st_size
        for name in ARTIFACTS
    ):
        return directory
    return None


def selected_release():
    try:
        return (STATE / "active").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        legacy = os.environ.get("PXE_IMAGE", "")
        return f"legacy/{legacy}" if legacy else ""


def activate(key):
    with NamedTemporaryFile(dir=STATE, prefix=".active-", delete=False) as pointer:
        pending = Path(pointer.name)
        try:
            pointer.write((key + "\n").encode("ascii"))
            pointer.flush()
            os.fsync(pointer.fileno())
            pending.replace(STATE / "active")
        finally:
            pending.unlink(missing_ok=True)
