"""Single-admin password login with server-side sessions."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from .settings import settings
from .store import read_json, write_json

ITERATIONS = 600_000
COOKIE_NAME = "serverdash_session"


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(digest))
    except Exception:
        return False


def password_is_set() -> bool:
    return bool(read_json(settings.auth_file, {}).get("password_hash"))


def set_password(password: str) -> None:
    write_json(settings.auth_file, {"password_hash": hash_password(password)})


def stored_hash() -> str:
    return read_json(settings.auth_file, {}).get("password_hash", "")


class Sessions:
    def __init__(self) -> None:
        self._sessions: dict[str, float] = {}

    def create(self) -> str:
        self._purge()
        token = secrets.token_urlsafe(32)
        self._sessions[token] = time.time() + settings.session_hours * 3600
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        exp = self._sessions.get(token)
        if exp is None:
            return False
        if exp < time.time():
            self._sessions.pop(token, None)
            return False
        return True

    def revoke(self, token: str | None) -> None:
        if token:
            self._sessions.pop(token, None)

    def _purge(self) -> None:
        now = time.time()
        for t in [t for t, e in self._sessions.items() if e < now]:
            del self._sessions[t]


class LoginLimiter:
    """At most 5 failed logins per client IP in 15 minutes."""

    WINDOW = 15 * 60
    MAX_FAILURES = 5

    def __init__(self) -> None:
        self._fails: dict[str, deque] = defaultdict(deque)

    def _trim(self, ip: str) -> deque:
        q = self._fails[ip]
        cutoff = time.time() - self.WINDOW
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def retry_after(self, ip: str) -> int:
        q = self._trim(ip)
        if len(q) >= self.MAX_FAILURES:
            return int(q[0] + self.WINDOW - time.time()) + 1
        return 0

    def failed(self, ip: str) -> None:
        self._trim(ip).append(time.time())

    def succeeded(self, ip: str) -> None:
        self._fails.pop(ip, None)
