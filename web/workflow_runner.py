import os
import resource
import signal
import socketserver
import subprocess
import sys
from contextlib import redirect_stdout

from .workflows import SOCKET, receive_message, send_message


class Connections:
    def __init__(self, inbound, outbound):
        self.inbound = inbound
        self.outbound = outbound

    def call(self, connection, operation, **arguments):
        send_message(self.outbound, {
            "call": connection, "operation": operation, "arguments": arguments,
        })
        reply = receive_message(self.inbound)
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["value"]


def run_script():
    resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2, 256 * 1024**2))
    inbound, outbound = sys.stdin.buffer, sys.stdout.buffer
    job = receive_message(inbound)
    namespace = {"__name__": "uploaded_workflow"}
    try:
        with redirect_stdout(sys.stderr):
            exec(compile(job["source"], "<uploaded workflow>", "exec"), namespace)
            result = namespace["plan"](job["event"], Connections(inbound, outbound))
        send_message(outbound, {"result": result})
    except Exception as error:
        send_message(outbound, {"script_error": type(error).__name__})


class Runner(socketserver.BaseRequestHandler):
    def handle(self):
        with subprocess.Popen(
            [sys.executable, "-m", "web.workflow_runner", "--script"],
            stdin=self.request, stdout=self.request, stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            try:
                process.wait(timeout=180)
            except subprocess.TimeoutExpired:
                pass
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def main():
    SOCKET.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(SOCKET), Runner) as server:
        SOCKET.chmod(0o600)
        server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1:] == ["--script"]:
        run_script()
    else:
        main()
