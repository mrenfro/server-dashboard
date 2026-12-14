"""Sends alerts to phones and inboxes: ntfy, Telegram, Discord, Slack, any webhook, or email."""
from __future__ import annotations

import asyncio
import json
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Callable

from .store import read_json, write_json

PRIORITY = {"ok": 3, "info": 3, "warn": 4, "bad": 5}
NTFY_TAGS = {"ok": "white_check_mark", "info": "information_source", "warn": "warning", "bad": "rotating_light"}
EMOJI = {"ok": "✅", "info": "ℹ️", "warn": "⚠️", "bad": "🔴"}


class NotifyError(Exception):
    pass


def _post_json(url: str, payload: dict, headers: dict | None = None, timeout: float = 12) -> None:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "serverdash", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(4000)
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode("utf-8", "replace").strip()
        raise NotifyError(f"HTTP {e.code} {e.reason}{': ' + detail if detail else ''}")
    except urllib.error.URLError as e:
        raise NotifyError(f"Couldn't connect: {e.reason}")
    except OSError as e:
        raise NotifyError(str(e))


def send(channel: dict, title: str, message: str, level: str = "info") -> None:
    """Blocking send to one channel. Raises NotifyError with a readable reason."""
    t = channel["type"]
    if t == "ntfy":
        headers = {"Authorization": f"Bearer {channel['token']}"} if channel.get("token") else None
        _post_json(channel.get("server", "https://ntfy.sh").rstrip("/"), {
            "topic": channel["topic"], "title": title, "message": message,
            "priority": PRIORITY.get(level, 3), "tags": [NTFY_TAGS.get(level, "information_source")],
        }, headers)
    elif t == "telegram":
        _post_json(f"https://api.telegram.org/bot{channel['bot_token']}/sendMessage", {
            "chat_id": channel["chat_id"], "text": f"{EMOJI.get(level, '')} {title}\n\n{message}",
            "disable_web_page_preview": True,
        })
    elif t == "discord":
        _post_json(channel["url"], {"content": f"{EMOJI.get(level, '')} **{title}**\n{message}"[:1900]})
    elif t == "slack":
        _post_json(channel["url"], {"text": f"{EMOJI.get(level, '')} *{title}*\n{message}"})
    elif t == "webhook":
        _post_json(channel["url"], {"title": title, "message": message, "level": level,
                                    "source": "serverdash", "time": int(time.time())})
    elif t == "email":
        msg = EmailMessage()
        msg["Subject"] = f"[Server Dashboard] {title}"
        msg["From"] = channel["from_addr"]
        msg["To"] = channel["to_addr"]
        msg.set_content(message + "\n\n-- Server Dashboard")
        host, port, sec = channel["host"], int(channel.get("port") or 587), channel.get("security", "starttls")
        try:
            if sec == "ssl":
                smtp = smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context())
            else:
                smtp = smtplib.SMTP(host, port, timeout=15)
                if sec == "starttls":
                    smtp.starttls(context=ssl.create_default_context())
            with smtp:
                if channel.get("username"):
                    smtp.login(channel["username"], channel.get("password", ""))
                smtp.send_message(msg)
        except (smtplib.SMTPException, OSError) as e:
            raise NotifyError(f"Email failed: {e}")
    else:
        raise NotifyError(f"Unknown channel type {t}")


class Notifier:
    """Sends to every enabled channel and keeps a short history for the Setup page."""

    def __init__(self, data_dir: Path, get_alerts_config: Callable[[], dict]) -> None:
        self.log_path = data_dir / "alerts_log.json"
        self.get_config = get_alerts_config
        self.history: list[dict] = read_json(self.log_path, [])
        self.channel_status: dict[str, dict] = {}

    async def send_one(self, channel: dict, title: str, message: str, level: str) -> str | None:
        try:
            await asyncio.to_thread(send, channel, title, message, level)
            self.channel_status[channel["id"]] = {"ok": True, "at": time.time(), "error": ""}
            return None
        except Exception as e:  # never let an alert failure break the dashboard
            err = str(e) or type(e).__name__
            self.channel_status[channel["id"]] = {"ok": False, "at": time.time(), "error": err}
            return err

    async def notify(self, title: str, message: str, level: str = "info", kind: str = "") -> dict:
        channels = [c for c in self.get_config().get("channels", []) if c.get("enabled", True)]
        errors = {}
        results = await asyncio.gather(*(self.send_one(c, title, message, level) for c in channels))
        for c, err in zip(channels, results):
            if err:
                errors[c["name"]] = err
        self.history.insert(0, {"at": time.time(), "title": title, "message": message, "level": level,
                                "kind": kind, "sent_to": len(channels) - len(errors), "errors": errors})
        del self.history[50:]
        write_json(self.log_path, self.history)
        return {"sent": len(channels) - len(errors), "errors": errors}
