import fcntl
import json
import os
from contextlib import contextmanager, suppress
from tempfile import NamedTemporaryFile

from .releases import STATE

PENDING = {"queued", "building", "importing"}
JOB = STATE / "build.json"
LOG = STATE / "build.log"


def lock_file(name):
    fd = os.open(STATE / name, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    return os.fdopen(fd, "rb")


@contextmanager
def queue_lock():
    with lock_file(".build-queue-lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def worker_online():
    try:
        with (STATE / ".build-worker-lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def status():
    try:
        fd = os.open(JOB, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as job:
        return json.loads(job.read(8192))


def save(job):
    with NamedTemporaryFile(dir=STATE, prefix=".build-", delete=False) as pending:
        path = STATE / os.path.basename(pending.name)
        try:
            pending.write(json.dumps(job).encode("utf-8"))
            pending.flush()
            os.fchmod(pending.fileno(), 0o644)
            os.fsync(pending.fileno())
            path.replace(JOB)
        finally:
            path.unlink(missing_ok=True)


def log_tail():
    with suppress(FileNotFoundError):
        with LOG.open("rb") as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - 32768))
            return log.read(32768).decode("utf-8", errors="replace")
    return ""
