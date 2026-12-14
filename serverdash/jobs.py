"""Background jobs: each one runs a script on one server and keeps its output.

Jobs that change a server (updates, installs) run one at a time per server,
so two apt runs never fight over the dpkg lock. Output is streamed to the
browser and saved under data/logs/.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from pathlib import Path
from typing import Callable

from . import ssh
from .store import read_json, write_json

MAX_LINES = 20_000
KEEP_JOBS = 200


class Job:
    def __init__(self, server: dict, action: str, title: str, params: dict) -> None:
        self.id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        self.server_id = server["id"]
        self.server_name = server["name"]
        self.action = action
        self.title = title
        self.params = params
        self.status = "queued"  # queued | running | success | failed
        self.exit_code: int | None = None
        self.created_at = time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.lines: list[str] | None = []
        self.subscribers: set[asyncio.Queue] = set()
        self.finished = asyncio.Event()

    @property
    def done(self) -> bool:
        return self.status in ("success", "failed")

    def meta(self) -> dict:
        return {
            "id": self.id, "server_id": self.server_id, "server_name": self.server_name,
            "action": self.action, "title": self.title, "params": self.params,
            "status": self.status, "exit_code": self.exit_code,
            "created_at": self.created_at, "started_at": self.started_at, "finished_at": self.finished_at,
        }

    @classmethod
    def from_meta(cls, m: dict) -> "Job":
        job = cls.__new__(cls)
        for k, v in m.items():
            setattr(job, k, v)
        if job.status in ("queued", "running"):
            job.status, job.exit_code = "failed", -1  # dashboard restarted while it ran
        job.lines = None  # loaded from disk on demand
        job.subscribers = set()
        job.finished = asyncio.Event()
        job.finished.set()
        return job


class JobManager:
    def __init__(self, data_dir: Path, on_finish: Callable[[Job], None] | None = None) -> None:
        self.history_path = data_dir / "jobs.json"
        self.log_dir = data_dir / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.on_finish = on_finish
        self.jobs: dict[str, Job] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.tasks: set[asyncio.Task] = set()
        for m in read_json(self.history_path, []):
            job = Job.from_meta(m)
            self.jobs[job.id] = job

    # ---- public API

    def submit(self, server: dict, action: str, title: str, script: str, params: dict | None = None) -> Job:
        job = Job(server, action, title, params or {})
        self.jobs[job.id] = job
        task = asyncio.create_task(self._run(job, server, script))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        self._persist()
        return job

    def recent(self, limit: int = 100) -> list[Job]:
        return sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)[:limit]

    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid)

    def lines(self, job: Job) -> list[str]:
        if job.lines is None:
            path = self.log_dir / f"{job.id}.log"
            try:
                job.lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except FileNotFoundError:
                job.lines = ["(log file not found)"]
        return job.lines

    async def wait(self, job: Job) -> Job:
        await job.finished.wait()
        return job

    def busy_servers(self) -> set[str]:
        return {j.server_id for j in self.jobs.values() if not j.done}

    # ---- internals

    def _emit(self, job: Job, event: tuple) -> None:
        for q in list(job.subscribers):
            q.put_nowait(event)

    def _append(self, job: Job, text: str) -> None:
        assert job.lines is not None
        if len(job.lines) >= MAX_LINES:
            if len(job.lines) == MAX_LINES:
                job.lines.append("... output truncated ...")
                self._emit(job, ("line", len(job.lines) - 1, job.lines[-1]))
            return
        job.lines.append(text)
        self._emit(job, ("line", len(job.lines) - 1, text))

    async def _run(self, job: Job, server: dict, script: str) -> None:
        lock = self.locks.setdefault(server["id"], asyncio.Lock())
        if lock.locked():
            self._append(job, f"Waiting for another job on {server['name']} to finish...")
        async with lock:
            job.status, job.started_at = "running", time.time()
            self._emit(job, ("status", job.status))
            self._append(job, f"$ ssh {server['user']}@{server['host']}  [{job.title}]")
            try:
                code = await ssh.stream(server, script, lambda line: self._append(job, line))
            except ssh.SSHUnavailable as e:
                self._append(job, f"ERROR: {e}")
                code = 127
            except Exception as e:  # keep the dashboard alive whatever happens
                self._append(job, f"ERROR: {type(e).__name__}: {e}")
                code = 1
            if code == 255:
                self._append(job, "ERROR: SSH connection failed or was lost (exit code 255).")
            job.exit_code = code
            job.status = "success" if code == 0 else "failed"
            job.finished_at = time.time()
            self._append(job, f"--- {job.status.upper()} (exit code {code}) in {job.finished_at - job.started_at:.0f}s ---")
        self._save_log(job)
        job.finished.set()
        self._emit(job, ("end", job.status, job.exit_code))
        self._persist()
        if self.on_finish:
            try:
                self.on_finish(job)
            except Exception:
                pass

    def _save_log(self, job: Job) -> None:
        path = self.log_dir / f"{job.id}.log"
        path.write_text("\n".join(job.lines or []) + "\n", encoding="utf-8")

    def _persist(self) -> None:
        ordered = sorted(self.jobs.values(), key=lambda j: j.created_at)
        if len(ordered) > KEEP_JOBS:
            for old in ordered[:-KEEP_JOBS]:
                if old.done:
                    self.jobs.pop(old.id, None)
                    (self.log_dir / f"{old.id}.log").unlink(missing_ok=True)
            ordered = sorted(self.jobs.values(), key=lambda j: j.created_at)
        # free memory for older finished jobs; their logs stay on disk
        for old in ordered[:-30]:
            if old.done:
                old.lines = None
        write_json(self.history_path, [j.meta() for j in ordered])
