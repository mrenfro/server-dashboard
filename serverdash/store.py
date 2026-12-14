"""Small JSON-file stores: the server list and the specs of containers the dashboard created."""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import Any


class ValidationError(ValueError):
    pass


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, data: Any) -> None:
    """Atomic write; the file is created with 0600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]*$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_.\-]*$")


def clean_server(data: dict, defaults: dict | None = None) -> dict:
    d = dict(defaults or {})
    d.update({k: v for k, v in data.items() if v is not None})
    name = str(d.get("name", "")).strip()
    host = str(d.get("host", "")).strip()
    user = str(d.get("user", "")).strip()
    key = str(d.get("identity_file", "") or "").strip()
    try:
        port = int(d.get("port") or 22)
    except (TypeError, ValueError):
        raise ValidationError("Port must be a number")
    if not name or len(name) > 40 or any(c in name for c in "\r\n\t"):
        raise ValidationError("Give the server a name (up to 40 characters)")
    if not host or len(host) > 253 or not HOST_RE.match(host):
        raise ValidationError("Host must be a hostname or IP address")
    if not user or len(user) > 32 or not USER_RE.match(user):
        raise ValidationError("SSH user must be a valid Linux user name")
    if not 1 <= port <= 65535:
        raise ValidationError("Port must be between 1 and 65535")
    if len(key) > 400 or any(c in key for c in "\r\n\0"):
        raise ValidationError("Key path is not valid")
    webmin = str(d.get("webmin_url", "") or "").strip()
    if webmin and (len(webmin) > 300 or not re.match(r"^https?://[^\s\"'<>]+$", webmin)):
        raise ValidationError("Webmin address should look like https://192.168.1.10:10000")
    return {"name": name, "host": host, "port": port, "user": user, "identity_file": key, "webmin_url": webmin}


class ServerStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.servers: list[dict] = read_json(path, [])

    def _save(self) -> None:
        write_json(self.path, self.servers)

    def all(self) -> list[dict]:
        return list(self.servers)

    def get(self, sid: str) -> dict | None:
        return next((s for s in self.servers if s["id"] == sid), None)

    def add(self, data: dict) -> dict:
        server = clean_server(data)
        server["id"] = secrets.token_hex(4)
        self.servers.append(server)
        self._save()
        return server

    def update(self, sid: str, data: dict) -> dict | None:
        for i, s in enumerate(self.servers):
            if s["id"] == sid:
                updated = clean_server(data, defaults=s)
                updated["id"] = sid
                self.servers[i] = updated
                self._save()
                return updated
        return None

    def delete(self, sid: str) -> bool:
        before = len(self.servers)
        self.servers = [s for s in self.servers if s["id"] != sid]
        if len(self.servers) != before:
            self._save()
            return True
        return False


class ContainerSpecStore:
    """Remembers how the dashboard started each container, so it can re-create it with a newer image."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, dict]] = read_json(path, {})

    def get(self, sid: str, name: str) -> dict | None:
        return self.data.get(sid, {}).get(name)

    def names(self, sid: str) -> set[str]:
        return set(self.data.get(sid, {}))

    def put(self, sid: str, spec: dict) -> None:
        self.data.setdefault(sid, {})[spec["name"]] = spec
        write_json(self.path, self.data)

    def remove(self, sid: str, name: str) -> None:
        if self.data.get(sid, {}).pop(name, None) is not None:
            write_json(self.path, self.data)

    def drop_server(self, sid: str) -> None:
        if self.data.pop(sid, None) is not None:
            write_json(self.path, self.data)
