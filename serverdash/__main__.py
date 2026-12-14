"""Command line: python -m serverdash [--host 0.0.0.0] [--port 8800] | --set-password"""
from __future__ import annotations

import argparse
import getpass
import socket
import sys

from . import __version__, auth
from .settings import settings


def prompt_password() -> None:
    print("Choose the password you'll use to sign in to the dashboard.")
    while True:
        pw = getpass.getpass("New password (10+ characters): ")
        if len(pw) < 10:
            print("  Too short, use at least 10 characters.")
            continue
        if getpass.getpass("Repeat it: ") != pw:
            print("  The passwords didn't match, try again.")
            continue
        break
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    auth.set_password(pw)
    print(f"Password saved to {settings.auth_file}")


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "this-machine-ip"


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m serverdash", description="Server Dashboard")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on; 0.0.0.0 opens it to other devices on your network")
    parser.add_argument("--port", type=int, default=8800)
    parser.add_argument("--set-password", action="store_true", help="set or change the sign-in password and exit")
    args = parser.parse_args()

    if args.set_password:
        prompt_password()
        return

    host, port = args.host, args.port
    if not auth.password_is_set():
        if not sys.stdin.isatty():
            sys.exit("No password set yet. Run:  python -m serverdash --set-password")
        prompt_password()

    import uvicorn

    shown = lan_ip() if host == "0.0.0.0" else host
    print(f"\n  Server Dashboard {__version__}")
    print(f"  Open  http://{shown}:{port}  in your browser")
    print(f"  Data  {settings.data_dir}\n")
    uvicorn.run("serverdash.app:app", host=host, port=port, log_level="warning", proxy_headers=True)


if __name__ == "__main__":
    main()
