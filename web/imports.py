import fcntl
import hmac
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .releases import NAME, RELEASES, STATE, ready_release

IMPORTER = Path(__file__).resolve().parents[1] / "scripts" / "import-iso.sh"


class InvalidImage(Exception):
    pass


@contextmanager
def import_lock(*, wait=False):
    with (STATE / ".import-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def import_image(stream, filename, expected="", commit=None):
    if not filename.endswith(".iso") or not NAME.fullmatch(filename[:-4]):
        raise InvalidImage("Use an .iso filename with letters, digits, dots, underscores or hyphens.")

    with TemporaryDirectory(prefix=".upload-", dir=STATE) as temporary:
        staging = Path(temporary)
        digest = sha256()
        iso = staging / filename
        with iso.open("wb") as target:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
                target.write(chunk)
        with iso.open("rb") as source:
            source.seek(16 * 2048 + 1)
            if source.read(5) != b"CD001":
                raise InvalidImage("The file is missing the ISO 9660 volume descriptor.")

        checksum = digest.hexdigest()
        if expected and not hmac.compare_digest(checksum, expected):
            raise InvalidImage("The ISO does not match the SHA-256 checksum.")
        key = f"releases/{checksum}"
        if ready_release(key):
            return {"key": key, "duplicate": True}

        extracted = staging / "extracted"
        completed = subprocess.run(
            ["sh", str(IMPORTER), str(iso)],
            env={**os.environ, "ANDRASER_IMPORT_DIR": str(extracted)},
            capture_output=True, text=True, errors="replace", check=False,
        )
        if completed.returncode:
            reason = completed.stderr.strip()
            raise InvalidImage(reason[-1500:] or "Unable to extract the andRaser boot files.")
        directory = extracted / filename[:-4]
        with (directory / "vmlinuz").open("rb") as kernel:
            kernel.seek(0x202)
            if kernel.read(4) != b"HdrS":
                raise InvalidImage("The ISO kernel is missing the x86 Linux boot header.")
        with (directory / "filesystem.squashfs").open("rb") as filesystem:
            if filesystem.read(4) != b"hsqs":
                raise InvalidImage("The ISO live filesystem is missing the SquashFS header.")
        metadata = {"filename": filename}
        if commit:
            metadata["commit"] = commit
        (directory / "release.json").write_text(json.dumps(metadata) + "\n", encoding="utf-8")
        RELEASES.mkdir(exist_ok=True)
        directory.rename(RELEASES / checksum)
        return {"key": key, "duplicate": False}


if __name__ == "__main__":
    filename, checksum, commit = sys.argv[1:]
    try:
        with import_lock(wait=True):
            print(json.dumps(import_image(sys.stdin.buffer, filename, checksum, commit)))
    except InvalidImage as error:
        sys.exit(str(error))
