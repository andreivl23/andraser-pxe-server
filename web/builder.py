import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from . import builds
from .releases import DIGEST, STATE

REPOSITORY = "https://codeberg.org/andreivl/andraser.git"
REF = os.environ.get("ANDRASER_BUILD_REF", "refs/heads/main")


def build_and_import(job, log):
    with TemporaryDirectory(prefix="andraser-build-") as directory:
        source = Path(directory)
        git = ["git", "-C", directory]
        output = {"stdout": log, "stderr": subprocess.STDOUT, "check": True}
        subprocess.run([*git, "init", "--quiet"], **output)
        subprocess.run([*git, "fetch", "--depth=1", "--no-tags", "--", REPOSITORY, REF], timeout=180, **output)
        commit = subprocess.check_output([*git, "rev-parse", "FETCH_HEAD^{commit}"], text=True).strip()
        subprocess.run([*git, "checkout", "--quiet", "--detach", commit], **output)
        job["commit"] = commit
        with builds.queue_lock():
            builds.save(job)

        subprocess.run(
            ["timeout", "--kill-after=30s", "90m", "unshare", "--mount", "--propagation", "private",
             "bash", "./live-image/build.sh"],
            cwd=source, **output,
        )
        artifacts = list((source / "dist").glob("andraser-*-amd64.iso"))
        if len(artifacts) != 1:
            raise ValueError("The build must produce one andRaser amd64 ISO.")
        iso = artifacts[0]
        checksum = Path(f"{iso}.sha256").read_text(encoding="ascii").split(maxsplit=1)[0].lower()
        if not DIGEST.fullmatch(checksum):
            raise ValueError("The build did not produce a valid SHA-256 checksum.")

        job["state"] = "importing"
        with builds.queue_lock():
            builds.save(job)
        with iso.open("rb") as stream:
            result = subprocess.run(
                ["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", "--no-new-privs",
                 sys.executable, "-m", "web.imports", iso.name, checksum, commit],
                stdin=stream, stdout=subprocess.PIPE, stderr=log, check=True, text=True,
            )
        return json.loads(result.stdout)["key"]


def run_job(job, log):
    try:
        job["release"] = build_and_import(job, log)
        job["state"] = "succeeded"
        print(f"Imported {job['release']}.", file=log, flush=True)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as error:
        print(f"Build failed: {error}", file=log, flush=True)
        job.update(state="failed", message="Build failed. See the log for details.")
    with builds.queue_lock():
        builds.save(job)


def worker():
    with builds.queue_lock():
        job = builds.status()
        if job and job["state"] in {"building", "importing"}:
            job.update(state="failed", message="The builder stopped before finishing this job.")
            builds.save(job)
    print(f"Ready to build {REF} from {REPOSITORY}", flush=True)

    while True:
        with builds.queue_lock():
            job = builds.status()
            if job and job["state"] == "queued":
                log = NamedTemporaryFile(dir=STATE, prefix=".build-log-", mode="w", encoding="utf-8", delete=False)
                os.fchmod(log.fileno(), 0o644)
                Path(log.name).replace(builds.LOG)
                job.update(state="building", ref=REF)
                builds.save(job)
            else:
                job = None
        if job:
            with log:
                run_job(job, log)
        time.sleep(2)


if __name__ == "__main__":
    with builds.lock_file(".build-worker-lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker()
