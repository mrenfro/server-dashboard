"""Things the dashboard does on its own while it runs:

* Monitor  - checks every server every few minutes and sends alerts when something changes
* Rollout  - installs updates one server at a time, rebooting if needed and checking the
             server is healthy before moving on; stops at the first problem
* Scheduler - starts a rollout on the days and time you chose
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path

from .store import read_json, write_json

REBOOT_WAIT = int(os.environ.get("SERVERDASH_REBOOT_WAIT", "600"))   # seconds to wait for a server to come back
HEALTH_WAIT = int(os.environ.get("SERVERDASH_HEALTH_WAIT", "180"))   # seconds to wait for services to be healthy
POLL = int(os.environ.get("SERVERDASH_POLL", "15"))                  # seconds between checks while waiting
QUIET_AFTER_REBOOT = 600                                             # no offline/service alerts this long after a reboot
SEVERITY = {"ok": 0, "info": 1, "warn": 2, "bad": 3}
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def check_url(url: str, timeout: float = 10) -> tuple[bool, str]:
    """A health check only needs to know the site answers, so self-signed certificates are accepted."""
    req = urllib.request.Request(url, headers={"User-Agent": "serverdash-healthcheck"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl._create_unverified_context()) as r:
            return (r.status < 400), f"answered {r.status}"
    except urllib.error.HTTPError as e:
        return False, f"answered {e.code} {e.reason}"
    except (urllib.error.URLError, OSError) as e:
        return False, f"didn't answer ({getattr(e, 'reason', e)})"


def count_upgraded(lines: list[str]) -> int:
    total = 0
    for line in lines:
        m = re.search(r"(\d+) upgraded, (\d+) newly installed", line)
        if m:
            total += int(m.group(1)) + int(m.group(2))
    return total


class Monitor:
    def __init__(self, ctx, data_dir: Path) -> None:
        self.ctx = ctx
        self.path = data_dir / "monitor_state.json"
        self.state: dict = read_json(self.path, {})
        self.last_check = 0.0
        self.lock = asyncio.Lock()

    async def loop(self) -> None:
        await asyncio.sleep(int(os.environ.get("SERVERDASH_MONITOR_DELAY", "60")))
        while True:
            try:
                await self.check_all()
            except Exception as e:  # keep monitoring whatever happens
                print(f"monitor error: {type(e).__name__}: {e}")
            override = os.environ.get("SERVERDASH_MONITOR_SECONDS")
            await asyncio.sleep(int(override) if override else self.ctx.config.alerts["interval_min"] * 60)

    def _quiet(self, sid: str) -> bool:
        return time.time() - self.ctx.recent_reboots.get(sid, 0) < QUIET_AFTER_REBOOT

    async def check_all(self) -> list[dict]:
        async with self.lock:
            servers = self.ctx.servers.all()
            results = await asyncio.gather(*(self._check(s) for s in servers))
            events = [e for r in results for e in r]
            for sid in list(self.state):
                if not self.ctx.servers.get(sid):
                    del self.state[sid]
            write_json(self.path, self.state)
            self.last_check = time.time()
        if events:
            await self._send(events)
        return events

    async def _check(self, server: dict) -> list[dict]:
        rules = self.ctx.config.alerts["rules"]
        sid, name = server["id"], server["name"]
        s = self.state.setdefault(sid, {})
        events: list[dict] = []
        st = await self.ctx.get_status(server, force=True)

        if not st.get("online"):
            s["fails"] = s.get("fails", 0) + 1
            if s["fails"] >= 2 and not s.get("offline") and not self._quiet(sid):
                s["offline"] = True
                if rules.get("offline"):
                    events.append({"level": "bad", "kind": "offline", "title": f"{name} is not responding",
                                   "text": st.get("error", "")})
            return events
        if s.get("offline"):
            s["offline"] = False
            if rules.get("offline"):
                events.append({"level": "ok", "kind": "offline", "title": f"{name} is back online", "text": ""})
        s["fails"] = 0

        sec = int(st.get("security_updates", 0))
        if rules.get("security_updates") and sec > s.get("sec", 0):
            sched = self.ctx.config.schedule
            extra = ""
            if sched.get("enabled") and sid in sched.get("servers", []):
                extra = f" They'll be installed automatically {describe_next(sched)}."
            events.append({"level": "warn", "kind": "security_updates",
                           "title": f"{name}: {sec} security update{'s' if sec != 1 else ''} waiting",
                           "text": "Install them from the Updates page." + extra})
        s["sec"] = sec

        thr = int(rules.get("disk_percent") or 0)
        if thr and st.get("disk_total"):
            pct = st["disk_used"] / st["disk_total"] * 100
            if pct >= thr and not s.get("disk_hot"):
                s["disk_hot"] = True
                events.append({"level": "bad" if pct >= 95 else "warn", "kind": "disk",
                               "title": f"{name}: disk {pct:.0f}% full",
                               "text": "Free up space soon: old logs, Docker images (docker image prune) or unused packages."})
            elif pct < thr - 3:
                s["disk_hot"] = False

        rb = bool(st.get("reboot_required"))
        if rules.get("reboot_required") and rb and not s.get("reboot"):
            events.append({"level": "info", "kind": "reboot", "title": f"{name} needs a reboot",
                           "text": "Updates are installed but need a restart to take effect."})
        s["reboot"] = rb

        if rules.get("service_down"):
            svc = await self.ctx.services(server, self.ctx.config.watch_services)
            if svc is not None:
                prev = s.get("services", {})
                alerted = set(s.get("down_alerted", []))
                now = {n: v["state"] for n, v in svc["services"].items()}
                for n, state in now.items():
                    if prev.get(n) == "active" and state in ("failed", "inactive"):
                        if not self._quiet(sid):
                            events.append({"level": "bad", "kind": "service", "title": f"{n} stopped on {name}",
                                           "text": f"The service is now {state}. Restart it from the Health page."})
                            alerted.add(n)
                    elif state == "active" and n in alerted:
                        events.append({"level": "ok", "kind": "service", "title": f"{n} is running again on {name}",
                                       "text": ""})
                        alerted.discard(n)
                s["services"] = now
                s["down_alerted"] = sorted(alerted)
        return events

    async def _send(self, events: list[dict]) -> None:
        level = max((e["level"] for e in events), key=lambda lv: SEVERITY[lv])
        if len(events) == 1:
            e = events[0]
            await self.ctx.notifier.notify(e["title"], e["text"] or e["title"], e["level"], e["kind"])
            return
        lines = [f"• {e['title']}" + (f": {e['text']}" if e["text"] and e["level"] in ("bad",) else "") for e in events]
        await self.ctx.notifier.notify(f"{len(events)} things need attention", "\n".join(lines), level, "digest")


def next_run(sched: dict, now: dt.datetime | None = None) -> dt.datetime | None:
    if not sched.get("enabled") or not sched.get("days"):
        return None
    now = now or dt.datetime.now()
    hh, mm = map(int, sched["time"].split(":"))
    for add in range(0, 8):
        day = now + dt.timedelta(days=add)
        cand = day.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand.weekday() in sched["days"] and cand >= now - dt.timedelta(minutes=0):
            if add == 0 and sched.get("last_run_date") == now.date().isoformat():
                continue
            return cand
    return None


def describe_next(sched: dict) -> str:
    n = next_run(sched)
    if not n:
        return ""
    today = dt.date.today()
    if n.date() == today:
        day = "today"
    elif n.date() == today + dt.timedelta(days=1):
        day = "tomorrow"
    else:
        day = f"on {DAY_NAMES[n.weekday()]}"
    return f"{day} at {n.strftime('%H:%M')}"


class Rollout:
    def __init__(self, ctx, data_dir: Path) -> None:
        self.ctx = ctx
        self.path = data_dir / "rollouts.json"
        self.history: list[dict] = read_json(self.path, [])
        for r in self.history:
            if r.get("result") == "running":
                r["result"] = "stopped"
                r["summary"] = "The dashboard restarted while this was running."
        self.current: dict | None = None
        self.stop_requested = False
        self.rebooting: set[str] = set()
        self.task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.current is not None

    def start(self, trigger: str) -> dict:
        if self.running:
            raise RuntimeError("Automatic updates are already running")
        sched = self.ctx.config.schedule
        order = [sid for sid in sched.get("servers", []) if self.ctx.servers.get(sid)]
        if not order:
            raise RuntimeError("Choose which servers to include first")
        self.stop_requested = False
        rec = {
            "id": time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2),
            "trigger": trigger, "started_at": time.time(), "finished_at": None, "result": "running",
            "mode": sched["mode"], "reboot": sched["reboot"], "summary": "",
            "servers": [{"id": sid, "name": self.ctx.servers.get(sid)["name"], "state": "waiting",
                         "message": "", "jobs": []} for sid in order],
        }
        self.current = rec
        self.history.insert(0, rec)
        del self.history[20:]
        self._save()
        self.task = asyncio.create_task(self._run(rec, dict(sched)))
        return rec

    def _save(self) -> None:
        write_json(self.path, self.history)

    async def _run(self, rec: dict, sched: dict) -> None:
        failed_at = None
        try:
            for i, step in enumerate(rec["servers"]):
                if self.stop_requested:
                    for rest in rec["servers"][i:]:
                        rest.update(state="skipped", message="Stopped by you before this server")
                    rec["result"] = "stopped"
                    break
                ok = await self._one(step, sched)
                self._save()
                if not ok:
                    failed_at = step
                    for rest in rec["servers"][i + 1:]:
                        rest.update(state="skipped", message=f"Not updated because {step['name']} had a problem")
                    rec["result"] = "failed"
                    break
            else:
                rec["result"] = "success"
        except Exception as e:
            rec["result"] = "failed"
            rec["summary"] = f"Unexpected error: {type(e).__name__}: {e}"
        finally:
            rec["finished_at"] = time.time()
            if not rec["summary"]:
                done = sum(1 for s in rec["servers"] if s["state"] == "done")
                if rec["result"] == "success":
                    rec["summary"] = f"All {done} server{'s' if done != 1 else ''} updated and healthy."
                elif rec["result"] == "stopped":
                    rec["summary"] = f"Stopped by you after {done} server{'s' if done != 1 else ''}."
                else:
                    rec["summary"] = f"Stopped at {failed_at['name']}: {failed_at['message']}" if failed_at else "Stopped."
            self.current = None
            self._save()
            await self._report(rec)

    async def _report(self, rec: dict) -> None:
        if not self.ctx.config.alerts["rules"].get("rollout"):
            return
        lines = [f"• {s['name']}: {s['message'] or s['state']}" for s in rec["servers"]]
        if rec["result"] == "success":
            title, level = "Automatic updates finished", "ok"
        elif rec["result"] == "stopped":
            title, level = "Automatic updates stopped", "warn"
        else:
            bad = next((s["name"] for s in rec["servers"] if s["state"] == "failed"), "")
            title, level = f"Automatic updates stopped at {bad}" if bad else "Automatic updates failed", "bad"
        await self.ctx.notifier.notify(title, rec["summary"] + "\n\n" + "\n".join(lines), level, "rollout")

    async def _one(self, step: dict, sched: dict) -> bool:
        ctx = self.ctx
        server = ctx.servers.get(step["id"])
        if not server:
            step.update(state="skipped", message="Removed from the dashboard")
            return True
        step["state"] = "running"
        step["message"] = "Checking it's online"
        self._save()
        st = await ctx.get_status(server, force=True)
        if not st.get("online"):
            step.update(state="failed", message=f"Not responding ({st.get('error', '')})")
            return False

        watch = ctx.config.watch_services
        svc = await ctx.services(server, watch)
        before = {n for n, v in (svc or {}).get("services", {}).items() if v["state"] == "active"}

        step["message"] = "Installing updates"
        self._save()
        params = {"full": sched.get("full", False), "snaps": sched.get("snaps", True),
                  "autoremove": sched.get("autoremove", True), "security_only": sched["mode"] == "security",
                  "source": "schedule"}
        job = ctx.submit(server, "upgrade", params)
        step["jobs"].append(job.id)
        await ctx.jobs.wait(job)
        if job.status != "success":
            step.update(state="failed", message="The update failed. Open its log in Activity.")
            return False
        n = count_upgraded(ctx.jobs.lines(job))
        notes = [f"{n} package{'s' if n != 1 else ''} updated" if n else "nothing to update"]

        st = await ctx.get_status(server, force=True)
        if sched.get("reboot") == "if-needed" and st.get("reboot_required"):
            step["message"] = "Rebooting"
            self._save()
            old_boot = st.get("boot_id", "")
            self.rebooting.add(server["id"])
            try:
                rj = ctx.submit(server, "reboot", {"source": "schedule"})
                step["jobs"].append(rj.id)
                await ctx.jobs.wait(rj)
                if rj.status != "success":
                    step.update(state="failed", message="The reboot command failed. Open its log in Activity.")
                    return False
                back = await self._wait_back(server, old_boot)
            finally:
                self.rebooting.discard(server["id"])
            if not back:
                wait = f"{REBOOT_WAIT // 60} minutes" if REBOOT_WAIT >= 120 else f"{REBOOT_WAIT} seconds"
                step.update(state="failed", message=f"Didn't come back within {wait} of rebooting")
                return False
            notes.append("rebooted")

        step["message"] = "Checking it's healthy"
        self._save()
        ok, why = await self._healthy(server, before)
        if not ok:
            step.update(state="failed", message=why)
            return False
        notes.append("healthy")
        step.update(state="done", message=", ".join(notes).capitalize())
        return True

    async def _wait_back(self, server: dict, old_boot: str) -> bool:
        started = time.time()
        await asyncio.sleep(min(POLL, 20))
        while time.time() - started < REBOOT_WAIT:
            st = await self.ctx.get_status(server, force=True)
            if st.get("online"):
                if old_boot and st.get("boot_id") and st["boot_id"] != old_boot:
                    return True
                if not old_boot and st.get("uptime_s", 10**9) < time.time() - started + 60:
                    return True
            await asyncio.sleep(POLL)
        return False

    async def _healthy(self, server: dict, before: set[str]) -> tuple[bool, str]:
        url = self.ctx.config.health.get(server["id"], {}).get("url", "")
        deadline = time.time() + HEALTH_WAIT
        why = ""
        while True:
            why = ""
            if before:
                svc = await self.ctx.services(server, sorted(before))
                if svc is None:
                    why = "Couldn't check its services"
                else:
                    down = sorted(n for n in before if svc["services"].get(n, {}).get("state") != "active")
                    if down:
                        why = f"{', '.join(down)} {'is' if len(down) == 1 else 'are'} not running after the update"
            if not why and url:
                ok, msg = await asyncio.to_thread(check_url, url)
                if not ok:
                    why = f"{url} {msg}"
            if not why:
                return True, ""
            if time.time() >= deadline:
                return False, why
            await asyncio.sleep(POLL)


class Scheduler:
    def __init__(self, ctx) -> None:
        self.ctx = ctx

    async def loop(self) -> None:
        while True:
            await asyncio.sleep(20)
            try:
                self.tick()
            except Exception as e:
                print(f"scheduler error: {type(e).__name__}: {e}")

    def tick(self, now: dt.datetime | None = None) -> bool:
        sched = self.ctx.config.schedule
        if not sched.get("enabled") or self.ctx.rollout.running:
            return False
        now = now or dt.datetime.now()
        if now.weekday() not in sched.get("days", []):
            return False
        hh, mm = map(int, sched["time"].split(":"))
        start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        today = now.date().isoformat()
        # Only start inside a one-hour window, so a dashboard that was switched off doesn't update hours late.
        if start <= now < start + dt.timedelta(hours=1) and sched.get("last_run_date") != today:
            self.ctx.config.mark_run(today)
            self.ctx.rollout.start("schedule")
            return True
        return False
