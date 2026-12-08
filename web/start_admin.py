import os
import socket
from ipaddress import IPv4Address


def main():
    address = IPv4Address(os.environ["PXE_ADDRESS"])
    interface = os.environ["PXE_INTERFACE"]
    if address.is_unspecified or not interface or "\0" in interface:
        raise SystemExit("Admin UI requires a specific PXE address and interface.")

    # Linux can otherwise accept packets destined for a local address on another NIC.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, os.fsencode(interface) + b"\0")
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((str(address), 8081))
        listener.set_inheritable(True)
        os.execvp("gunicorn", [
            "gunicorn", "--bind", f"fd://{listener.fileno()}", "--threads", "4", "web.admin:app",
        ])


if __name__ == "__main__":
    main()
