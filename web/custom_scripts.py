import fcntl
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from stat import S_IFDIR, S_IFREG
from tempfile import NamedTemporaryFile

from .releases import STATE

MAX_SCRIPT_BYTES = 128 * 1024
MAX_SCRIPTS = 32
SCRIPT_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\.sh")
SCRIPT_STORE = STATE / "custom-scripts.json"
BOOT_HOOK = Path(__file__).with_name("pxe-custom-scripts.sh")


def load_scripts():
    try:
        return json.loads(SCRIPT_STORE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


@contextmanager
def edit_scripts():
    with (STATE / ".custom-scripts-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        scripts = load_scripts()
        yield scripts
        with NamedTemporaryFile(dir=STATE, prefix=".custom-scripts-", delete=False) as pending:
            path = Path(pending.name)
            try:
                pending.write(json.dumps(scripts, ensure_ascii=False).encode("utf-8"))
                pending.flush()
                os.fsync(pending.fileno())
                path.replace(SCRIPT_STORE)
            finally:
                path.unlink(missing_ok=True)


def script_archive(scripts):
    """Build the newc cpio suffix Linux unpacks after the image's initramfs."""
    archive = bytearray()

    def add(name, mode, content=b"", links=1):
        name = name.encode("ascii") + b"\0"
        fields = (0, mode, 0, 0, links, 0, len(content), 0, 0, 0, 0, len(name), 0)
        archive.extend(b"070701" + "".join(f"{field:08x}" for field in fields).encode("ascii"))
        archive.extend(name)
        archive.extend(b"\0" * (-len(archive) % 4))
        archive.extend(content)
        archive.extend(b"\0" * (-len(archive) % 4))

    add("andraser-pxe-scripts", S_IFDIR | 0o700, links=2)
    for name, content in sorted(scripts.items()):
        add(f"andraser-pxe-scripts/{name}", S_IFREG | 0o600, content.encode("utf-8"))
    add("andraser-pxe-setup", S_IFREG | 0o755, BOOT_HOOK.read_bytes())
    # initramfs-tools sources conf.d at boot and runs init-bottom via its generated ORDER.
    add("conf/conf.d/zz-andraser-pxe-scripts", S_IFREG | 0o644,
        b"mkdir -p /scripts/init-bottom\n"
        b"printf '\\n/andraser-pxe-setup || true\\n' >> /scripts/init-bottom/ORDER\n")
    add("TRAILER!!!", 0)
    return bytes(archive)
