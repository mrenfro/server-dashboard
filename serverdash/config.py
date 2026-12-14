"""Dashboard settings kept in data/config.json: shortcuts, watched services, alerts, schedule."""
from __future__ import annotations

import copy
import re
import secrets
from pathlib import Path

from .store import ValidationError, read_json, write_json

SECRET_FIELDS = ("password", "token", "bot_token")
MASK = "••••••"

DEFAULT_SNIPPETS = [
    {"name": "Disk space", "command": "df -h -x tmpfs -x devtmpfs -x squashfs -x overlay", "root": False},
    {"name": "Memory", "command": "free -h", "root": False},
    {"name": "Top memory users", "command": "ps aux --sort=-%mem | head -n 11", "root": False},
    {"name": "Failed services", "command": "systemctl --failed --no-pager", "root": False},
    {"name": "Listening ports", "command": "ss -tuln", "root": False},
    {"name": "Recent logins", "command": "last -n 10", "root": False},
    {"name": "Uptime and load", "command": "uptime", "root": False},
]

DEFAULTS = {
    "watch_services": ["ssh", "cron", "webmin", "docker", "nginx", "fail2ban", "unattended-upgrades"],
    "snippets": [dict(s, id=f"s{i}") for i, s in enumerate(DEFAULT_SNIPPETS)],
    "alerts": {
        "channels": [],
        "interval_min": 5,
        "rules": {"offline": True, "security_updates": True, "disk_percent": 90, "reboot_required": True,
                  "service_down": True, "job_failed": True, "rollout": True},
    },
    "schedule": {
        "enabled": False, "days": [6], "time": "03:00", "mode": "security", "full": False,
        "snaps": True, "autoremove": True, "reboot": "if-needed", "servers": [], "last_run_date": "",
    },
    "health": {},  # server id -> {"url": "..."}
}

CHANNEL_FIELDS = {
    "ntfy": ["server", "topic", "token"],
    "telegram": ["bot_token", "chat_id"],
    "discord": ["url"],
    "slack": ["url"],
    "webhook": ["url"],
    "email": ["host", "port", "security", "username", "password", "from_addr", "to_addr"],
}
URL_RE = re.compile(r"^https?://[^\s\"'<>]+$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        stored = read_json(path, {})
        self.data = copy.deepcopy(DEFAULTS)
        for key, value in stored.items():
            if isinstance(value, dict) and isinstance(self.data.get(key), dict) and key != "health":
                self.data[key].update(value)
                if key == "alerts":
                    self.data[key]["rules"] = {**DEFAULTS["alerts"]["rules"], **value.get("rules", {})}
            else:
                self.data[key] = value

    def save(self) -> None:
        write_json(self.path, self.data)

    # ---- watched services
    @property
    def watch_services(self) -> list[str]:
        return list(self.data["watch_services"])

    def set_watch_services(self, names: list[str]) -> None:
        self.data["watch_services"] = names
        self.save()

    # ---- command shortcuts
    @property
    def snippets(self) -> list[dict]:
        return list(self.data["snippets"])

    def add_snippet(self, name: str, command: str, root: bool) -> dict:
        name = name.strip()
        if not name or len(name) > 40:
            raise ValidationError("Give the shortcut a name (up to 40 characters)")
        if len(self.data["snippets"]) >= 40:
            raise ValidationError("You can keep up to 40 shortcuts")
        snip = {"id": secrets.token_hex(3), "name": name, "command": command, "root": bool(root)}
        self.data["snippets"].append(snip)
        self.save()
        return snip

    def delete_snippet(self, sid: str) -> None:
        self.data["snippets"] = [s for s in self.data["snippets"] if s["id"] != sid]
        self.save()

    # ---- alerts
    @property
    def alerts(self) -> dict:
        return self.data["alerts"]

    def alerts_public(self) -> dict:
        a = copy.deepcopy(self.data["alerts"])
        for ch in a["channels"]:
            for f in SECRET_FIELDS:
                if ch.get(f):
                    ch[f] = MASK
        return a

    def set_alerts(self, data: dict) -> dict:
        old = {c["id"]: c for c in self.data["alerts"]["channels"]}
        channels = []
        for raw in (data.get("channels") or [])[:10]:
            ch = clean_channel(raw)
            prev = old.get(ch.get("id", ""))
            for f in SECRET_FIELDS:
                if ch.get(f) == MASK:
                    ch[f] = (prev or {}).get(f, "")
            if not ch.get("id"):
                ch["id"] = secrets.token_hex(4)
            channels.append(ch)
        rules_in = data.get("rules") or {}
        rules = dict(self.data["alerts"]["rules"])
        for k in ("offline", "security_updates", "reboot_required", "service_down", "job_failed", "rollout"):
            if k in rules_in:
                rules[k] = bool(rules_in[k])
        if "disk_percent" in rules_in:
            try:
                pct = int(rules_in["disk_percent"] or 0)
            except (TypeError, ValueError):
                raise ValidationError("Disk warning level must be a number")
            if pct and not 50 <= pct <= 99:
                raise ValidationError("Disk warning level should be between 50 and 99 percent (or 0 for off)")
            rules["disk_percent"] = pct
        try:
            interval = int(data.get("interval_min", self.data["alerts"]["interval_min"]))
        except (TypeError, ValueError):
            raise ValidationError("Check interval must be a number of minutes")
        if not 1 <= interval <= 60:
            raise ValidationError("Check every 1 to 60 minutes")
        self.data["alerts"] = {"channels": channels, "rules": rules, "interval_min": interval}
        self.save()
        return self.alerts_public()

    # ---- schedule + health checks
    @property
    def schedule(self) -> dict:
        return self.data["schedule"]

    @property
    def health(self) -> dict:
        return self.data["health"]

    def set_schedule(self, data: dict, known_servers: set[str]) -> dict:
        s = dict(self.data["schedule"])
        s["enabled"] = bool(data.get("enabled", s["enabled"]))
        days = data.get("days", s["days"])
        if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
            raise ValidationError("Pick the days to run on")
        if s["enabled"] and not days:
            raise ValidationError("Pick at least one day")
        s["days"] = sorted(set(days))
        t = str(data.get("time", s["time"]))
        if not TIME_RE.match(t):
            raise ValidationError("Time should look like 03:00")
        s["time"] = t
        mode = data.get("mode", s["mode"])
        if mode not in ("security", "all"):
            raise ValidationError("Unknown update mode")
        s["mode"] = mode
        for k in ("full", "snaps", "autoremove"):
            if k in data:
                s[k] = bool(data[k])
        reboot = data.get("reboot", s["reboot"])
        if reboot not in ("never", "if-needed"):
            raise ValidationError("Unknown reboot option")
        s["reboot"] = reboot
        order = data.get("servers", s["servers"])
        if not isinstance(order, list):
            raise ValidationError("servers must be a list")
        s["servers"] = [str(x) for x in dict.fromkeys(order) if str(x) in known_servers]
        if s["enabled"] and not s["servers"]:
            raise ValidationError("Include at least one server")
        health = data.get("health")
        if isinstance(health, dict):
            clean = {}
            for sid, h in health.items():
                if sid not in known_servers or not isinstance(h, dict):
                    continue
                url = str(h.get("url") or "").strip()
                if url and (len(url) > 400 or not URL_RE.match(url)):
                    raise ValidationError(f"Health check address '{url}' should start with http:// or https://")
                clean[sid] = {"url": url}
            self.data["health"] = clean
        self.data["schedule"] = s
        self.save()
        return s

    def mark_run(self, date: str) -> None:
        self.data["schedule"]["last_run_date"] = date
        self.save()

    def drop_server(self, sid: str) -> None:
        self.data["schedule"]["servers"] = [x for x in self.data["schedule"]["servers"] if x != sid]
        self.data["health"].pop(sid, None)
        self.save()


def clean_channel(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError("Bad alert channel")
    t = raw.get("type")
    if t not in CHANNEL_FIELDS:
        raise ValidationError("Unknown alert channel type")
    ch = {"id": str(raw.get("id") or "")[:16], "type": t, "enabled": raw.get("enabled", True) is not False,
          "name": str(raw.get("name") or t.capitalize()).strip()[:40]}
    for f in CHANNEL_FIELDS[t]:
        ch[f] = str(raw.get(f) or "").strip()[:500]
    if t == "ntfy":
        ch["server"] = ch["server"] or "https://ntfy.sh"
        if not URL_RE.match(ch["server"]):
            raise ValidationError("ntfy server should start with https://")
        if not re.match(r"^[A-Za-z0-9_\-]{1,64}$", ch["topic"]):
            raise ValidationError("ntfy topic: letters, numbers, '-' and '_' only. Pick something hard to guess.")
    elif t == "telegram":
        if not ch["bot_token"] or not ch["chat_id"]:
            raise ValidationError("Telegram needs a bot token and a chat ID")
    elif t in ("discord", "slack", "webhook"):
        if not URL_RE.match(ch["url"]):
            raise ValidationError("Webhook address should start with https://")
    elif t == "email":
        if not ch["host"] or not ch["to_addr"] or not ch["from_addr"]:
            raise ValidationError("Email needs an SMTP server, a from address and a to address")
        try:
            port = int(ch["port"] or 587)
        except ValueError:
            raise ValidationError("SMTP port must be a number")
        ch["port"] = str(port)
        ch["security"] = ch["security"] if ch["security"] in ("starttls", "ssl", "none") else "starttls"
    return ch
