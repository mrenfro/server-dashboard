"""Runs shell scripts on servers through the system's OpenSSH client.

Using the regular `ssh` binary means your ~/.ssh/config (aliases, ProxyJump,
ports) and known_hosts work exactly as they do in a terminal.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
from typing import Awaitable, Callable

from .settings import settings

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class SSHUnavailable(RuntimeError):
    pass


def ssh_args(server: dict, connect_timeout: int = 10) -> list[str]:
    args = [
        settings.ssh_binary,
        "-T",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={connect_timeout}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=4",
        "-o", "LogLevel=ERROR",
        "-p", str(server.get("port") or 22),
        "-l", server["user"],
    ]
    key = server.get("identity_file") or settings.default_key
    if key:
        args += ["-i", os.path.expanduser(key), "-o", "IdentitiesOnly=yes"]
    args += ["--", server["host"]]
    return args


def remote_command(script: str) -> str:
    # The remote login shell parses this string, so quote the whole script as one argument.
    return "bash -c " + shlex.quote(script)


async def _spawn(server: dict, script: str, stderr) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            *ssh_args(server),
            remote_command(script),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            limit=1024 * 1024,
        )
    except FileNotFoundError as e:
        raise SSHUnavailable(
            f"Could not find the ssh client ('{settings.ssh_binary}'). Install OpenSSH on this machine."
        ) from e


async def run(server: dict, script: str, timeout: float = 30) -> tuple[int, str, str]:
    """Run a script and capture its output. Returns (exit_code, stdout, stderr)."""
    proc = await _spawn(server, script, asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"Timed out after {int(timeout)} seconds"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def stream(server: dict, script: str, on_line: Callable[[str], Awaitable[None] | None]) -> int:
    """Run a script, calling on_line for every line of combined stdout/stderr. Returns the exit code."""
    proc = await _spawn(server, script, asyncio.subprocess.STDOUT)
    assert proc.stdout is not None
    while True:
        raw = await proc.stdout.readline()
        if not raw:
            break
        text = ANSI_RE.sub("", raw.decode("utf-8", "replace").rstrip("\n"))
        if "\r" in text:  # progress redraws: keep the final state of the line
            parts = [p for p in text.split("\r") if p.strip()]
            text = parts[-1] if parts else ""
        res = on_line(text)
        if asyncio.iscoroutine(res):
            await res
    return await proc.wait()


def explain_failure(code: int, stderr: str) -> str:
    lines = [l.strip() for l in stderr.strip().splitlines() if l.strip()]
    last = lines[-1] if lines else ""
    if code == 255:
        low = stderr.lower()
        if "permission denied" in low:
            return "SSH login refused (Permission denied). Check the user name and that the dashboard's key is in authorized_keys."
        if "host key verification failed" in low or "remote host identification has changed" in low:
            return "The server's SSH host key changed. If that's expected, remove the old entry with: ssh-keygen -R <host>"
        if "timed out" in low:
            return "Connection timed out. Is the server on and reachable from this machine?"
        if "could not resolve" in low:
            return "Could not resolve the host name."
        if "connection refused" in low:
            return "Connection refused. Is SSH running on that port?"
        if "no such file" in low and "identity" in low:
            return "The SSH key file was not found on the dashboard machine."
        return last or "SSH connection failed"
    if code == 124:
        return last or "Timed out"
    return last or f"Command failed with exit code {code}"
