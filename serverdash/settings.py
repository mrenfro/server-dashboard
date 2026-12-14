from __future__ import annotations

import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent


class Settings:
    """Runtime settings, read from environment variables.

    SERVERDASH_DATA       folder for servers.json, auth.json, job logs (default: ./data next to the code)
    SERVERDASH_SSH        ssh client binary (default: ssh)
    SERVERDASH_SSH_KEY    default private key used for servers that don't set one
                          (default: ~/.ssh/serverdash_ed25519 if it exists)
    SERVERDASH_SSH_USER   default login user suggested when adding a server (default: serverdash)
    SERVERDASH_SESSION_HOURS  how long a login lasts (default: 72)
    """

    def __init__(self) -> None:
        self.data_dir = Path(os.environ.get("SERVERDASH_DATA", PROJECT_DIR / "data")).expanduser().resolve()
        self.ssh_binary = os.environ.get("SERVERDASH_SSH", "ssh")
        self.default_user = os.environ.get("SERVERDASH_SSH_USER", "serverdash")
        self.session_hours = int(os.environ.get("SERVERDASH_SESSION_HOURS", "72"))

    @property
    def default_key(self) -> str:
        if "SERVERDASH_SSH_KEY" in os.environ:
            return os.environ["SERVERDASH_SSH_KEY"]
        key = Path("~/.ssh/serverdash_ed25519").expanduser()
        return str(key) if key.exists() else ""

    @property
    def auth_file(self) -> Path:
        return self.data_dir / "auth.json"


settings = Settings()
