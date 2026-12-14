"""HTTP API and static web UI."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__, auth, catalog, remote, ssh
from .automation import Monitor, Rollout, Scheduler, describe_next, next_run
from .config import ConfigStore, clean_channel
from .jobs import Job, JobManager
from .notify import Notifier
from .settings import settings
from .store import ContainerSpecStore, ServerStore, ValidationError

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATUS_TTL = 20  # seconds a status result is reused


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status, self.message = status, message


# ---------------------------------------------------------------- state

servers = ServerStore(settings.data_dir / "servers.json")
specs = ContainerSpecStore(settings.data_dir / "containers.json")
sessions = auth.Sessions()
limiter = auth.LoginLimiter()
config = ConfigStore(settings.data_dir / "config.json")
status_cache: dict[str, tuple[float, dict]] = {}
status_inflight: dict[str, asyncio.Task] = {}
recent_reboots: dict[str, float] = {}
_bg_tasks: set[asyncio.Task] = set()


def _job_finished(job: Job) -> None:
    status_cache.pop(job.server_id, None)
    if job.action == "reboot" and job.status == "success":
        recent_reboots[job.server_id] = time.time()
    if (job.status != "success" and job.action != "command" and job.params.get("source") != "schedule"
            and config.alerts["rules"].get("job_failed") and ctx.notifier):
        task = asyncio.get_running_loop().create_task(ctx.notifier.notify(
            f"{job.title} failed on {job.server_name}",
            "Open Activity in the dashboard to see the log.", "bad", "job"))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    if job.status != "success":
        return
    if job.action in ("docker_run", "docker_update") and job.params.get("spec"):
        specs.put(job.server_id, job.params["spec"])
    elif job.action == "docker_action" and job.params.get("op") == "remove":
        specs.remove(job.server_id, job.params.get("name", ""))


jobs: JobManager | None = None


def job_manager() -> JobManager:
    assert jobs is not None
    return jobs


# ---------------------------------------------------------------- helpers

def api(handler):
    """Wraps an endpoint: requires login, blocks cross-site writes, turns errors into JSON."""

    async def wrapper(request: Request) -> Response:
        if not sessions.valid(request.cookies.get(auth.COOKIE_NAME)):
            return JSONResponse({"error": "Please sign in"}, status_code=401)
        if request.method != "GET" and request.headers.get("x-requested-with") != "serverdash":
            return JSONResponse({"error": "Missing request header"}, status_code=403)
        try:
            return await handler(request)
        except ApiError as e:
            return JSONResponse({"error": e.message}, status_code=e.status)
        except ValidationError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except ssh.SSHUnavailable as e:
            return JSONResponse({"error": str(e)}, status_code=500)

    return wrapper


async def body(request: Request) -> dict:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ApiError(400, "Request body must be JSON")
    if not isinstance(data, dict):
        raise ApiError(400, "Request body must be a JSON object")
    return data


def server_or_404(sid: str) -> dict:
    s = servers.get(sid)
    if not s:
        raise ApiError(404, "Server not found")
    return s


def public_server(s: dict) -> dict:
    return {k: s.get(k, "") for k in ("id", "name", "host", "port", "user", "identity_file", "webmin_url")}


async def quick(server: dict, script: str, timeout: float = 30) -> str:
    """Run a read-only script and return stdout, or raise a friendly error."""
    code, out, err = await ssh.run(server, script, timeout=timeout)
    if code != 0:
        raise ApiError(502, f"{server['name']}: {ssh.explain_failure(code, err)}")
    return out


async def fetch_status(server: dict) -> dict:
    started = time.time()
    try:
        code, out, err = await ssh.run(server, remote.STATUS, timeout=25)
    except ssh.SSHUnavailable as e:
        return {"online": False, "error": str(e), "checked_at": time.time()}
    if "ok=1" in out:
        data = remote.parse_status(out)
        data.update(online=True, error="", checked_at=time.time(), latency_ms=int((time.time() - started) * 1000))
        return data
    return {"online": False, "error": ssh.explain_failure(code, err), "checked_at": time.time()}


async def get_status(server: dict, force: bool = False) -> dict:
    sid = server["id"]
    cached = status_cache.get(sid)
    if cached and not force and time.time() - cached[0] < STATUS_TTL:
        return cached[1]
    task = status_inflight.get(sid)
    if task is None:
        task = asyncio.create_task(fetch_status(server))
        status_inflight[sid] = task
        task.add_done_callback(lambda _t, sid=sid: status_inflight.pop(sid, None))
    data = await asyncio.shield(task)
    status_cache[sid] = (time.time(), data)
    return data


async def services_for(server: dict, names: list[str]) -> dict | None:
    """Status of the given systemd services, or None if the server couldn't be asked."""
    if not names:
        return {"services": {}, "failed": []}
    try:
        code, out, _ = await ssh.run(server, remote.services_status(names), timeout=25)
    except ssh.SSHUnavailable:
        return None
    return remote.parse_services(out) if code == 0 else None


class Context:
    """What the background automation needs from the app."""

    def __init__(self) -> None:
        self.servers = servers
        self.config = config
        self.recent_reboots = recent_reboots
        self.notifier: Notifier | None = None
        self.monitor: Monitor | None = None
        self.rollout: Rollout | None = None

    @property
    def jobs(self) -> JobManager:
        return job_manager()

    async def get_status(self, server: dict, force: bool = False) -> dict:
        return await get_status(server, force)

    async def services(self, server: dict, names: list[str]) -> dict | None:
        return await services_for(server, names)

    def submit(self, server: dict, action: str, params: dict) -> Job:
        title, script, remembered = build_job(action, params, server)
        if params.get("source"):
            remembered["source"] = params["source"]
            title += " (automatic)"
        return job_manager().submit(server, action, title, script, remembered)


ctx = Context()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------- auth endpoints

async def login(request: Request) -> Response:
    if request.headers.get("x-requested-with") != "serverdash":
        return JSONResponse({"error": "Missing request header"}, status_code=403)
    ip = client_ip(request)
    wait = limiter.retry_after(ip)
    if wait:
        return JSONResponse({"error": f"Too many attempts. Try again in {wait // 60 + 1} minute(s)."}, status_code=429)
    try:
        data = await request.json()
    except Exception:
        data = {}
    password = str((data or {}).get("password", ""))
    ok = await asyncio.to_thread(auth.verify_password, password, auth.stored_hash())
    if not ok:
        limiter.failed(ip)
        await asyncio.sleep(0.5)
        return JSONResponse({"error": "Wrong password"}, status_code=401)
    limiter.succeeded(ip)
    token = sessions.create()
    resp = JSONResponse({"ok": True})
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=settings.session_hours * 3600, httponly=True,
                    samesite="strict", secure=request.url.scheme == "https", path="/")
    return resp


async def logout(request: Request) -> Response:
    sessions.revoke(request.cookies.get(auth.COOKIE_NAME))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


def tz_name() -> str:
    return dt.datetime.now().astimezone().tzname() or "local time"


@api
async def me(request: Request) -> Response:
    return JSONResponse({"ok": True, "version": __version__, "default_user": settings.default_user,
                         "default_key": settings.default_key, "tz": tz_name()})


# ---------------------------------------------------------------- servers

@api
async def list_servers(request: Request) -> Response:
    return JSONResponse({"servers": [public_server(s) for s in servers.all()]})


@api
async def add_server(request: Request) -> Response:
    if len(servers.all()) >= 50:
        raise ApiError(400, "That's a lot of servers! The limit is 50.")
    s = servers.add(await body(request))
    return JSONResponse({"server": public_server(s)})


@api
async def update_server(request: Request) -> Response:
    sid = request.path_params["sid"]
    s = servers.update(sid, await body(request))
    if not s:
        raise ApiError(404, "Server not found")
    status_cache.pop(sid, None)
    return JSONResponse({"server": public_server(s)})


@api
async def delete_server(request: Request) -> Response:
    sid = request.path_params["sid"]
    if not servers.delete(sid):
        raise ApiError(404, "Server not found")
    specs.drop_server(sid)
    config.drop_server(sid)
    status_cache.pop(sid, None)
    return JSONResponse({"ok": True})


@api
async def status(request: Request) -> Response:
    force = request.query_params.get("refresh") == "1"
    only = request.query_params.get("server")
    targets = [server_or_404(only)] if only else servers.all()
    results = await asyncio.gather(*(get_status(s, force) for s in targets))
    busy = job_manager().busy_servers()
    return JSONResponse({"servers": [
        {**public_server(s), "status": st, "busy": s["id"] in busy} for s, st in zip(targets, results)
    ]})


@api
async def server_updates(request: Request) -> Response:
    s = server_or_404(request.path_params["sid"])
    return JSONResponse({"packages": remote.parse_upgradable(await quick(s, remote.UPGRADABLE))})


@api
async def server_apt(request: Request) -> Response:
    s = server_or_404(request.path_params["sid"])
    return JSONResponse({"packages": remote.parse_apt_installed(await quick(s, remote.APT_INSTALLED))})


@api
async def server_snaps(request: Request) -> Response:
    s = server_or_404(request.path_params["sid"])
    snaps = remote.parse_snap_list(await quick(s, remote.SNAP_LIST))
    return JSONResponse({"available": snaps is not None, "snaps": snaps or []})


@api
async def server_containers(request: Request) -> Response:
    s = server_or_404(request.path_params["sid"])
    containers = remote.parse_docker_ps(await quick(s, remote.DOCKER_PS))
    known = specs.names(s["id"])
    for c in containers or []:
        c["updatable"] = c["name"] in known
    return JSONResponse({"available": containers is not None, "containers": containers or []})


@api
async def container_logs(request: Request) -> Response:
    s = server_or_404(request.path_params["sid"])
    out = await quick(s, remote.docker_logs(request.query_params.get("name", "")), timeout=40)
    return JSONResponse({"logs": out[-200_000:]})


@api
async def search(request: Request) -> Response:
    kind = request.path_params["kind"]
    s = server_or_404(request.query_params.get("server", ""))
    term = request.query_params.get("q", "")
    if kind == "apt":
        res = remote.parse_apt_search(await quick(s, remote.apt_search(term)))
        return JSONResponse({"results": remote.rank_results(res, term)})
    if kind == "snap":
        res = remote.parse_snap_find(await quick(s, remote.snap_search(term)))
        return JSONResponse({"available": res is not None, "results": remote.rank_results(res or [], term)})
    raise ApiError(404, "Unknown search")


@api
async def get_catalog(request: Request) -> Response:
    return JSONResponse(catalog.as_dict())


# ---------------------------------------------------------------- jobs

def build_job(action: str, p: dict, server: dict) -> tuple[str, str, dict]:
    """Returns (title, script, params-to-remember) for an action."""
    if action == "check_updates":
        return "Check for updates", remote.check_updates(), {}
    if action == "upgrade":
        full, snaps, autoremove = bool(p.get("full")), p.get("snaps", True) is not False, p.get("autoremove", True) is not False
        sec = bool(p.get("security_only"))
        title = "Install security updates" if sec else "Install all updates" + (" (full upgrade)" if full else "")
        return title, remote.upgrade(full=full, snaps=snaps, autoremove=autoremove, security_only=sec), \
            {"full": full, "snaps": snaps, "autoremove": autoremove, "security_only": sec}
    if action == "command":
        cmd, root = remote.command_text(p.get("command")), bool(p.get("root"))
        first = cmd.splitlines()[0]
        title = ("# " if root else "$ ") + (first[:60] + ("…" if len(first) > 60 or "\n" in cmd else ""))
        return title, remote.run_command(cmd, root), {"command": cmd, "root": root}
    if action == "service":
        name, op = remote.service_name(p.get("name")), str(p.get("op", ""))
        return f"{op.capitalize()} {name}", remote.service_action(name, op), {"name": name, "op": op}
    if action == "reboot":
        return "Reboot", remote.reboot(), {}
    if action == "apt_install":
        pkgs = remote.apt_packages(p.get("packages"))
        return f"Install {' '.join(pkgs)} (apt)", remote.apt_install(pkgs), {"packages": pkgs}
    if action == "apt_remove":
        pkgs = remote.apt_packages(p.get("packages"))
        purge = bool(p.get("purge"))
        return f"{'Purge' if purge else 'Remove'} {' '.join(pkgs)} (apt)", remote.apt_remove(pkgs, purge), {"packages": pkgs, "purge": purge}
    if action == "snap_install":
        name, classic, channel = remote.snap_name(p.get("name")), bool(p.get("classic")), remote.snap_channel(p.get("channel"))
        return f"Install {name} (snap)", remote.snap_install(name, classic, channel), {"name": name, "classic": classic, "channel": channel}
    if action == "snap_remove":
        name = remote.snap_name(p.get("name"))
        return f"Remove {name} (snap)", remote.snap_remove(name), {"name": name}
    if action == "snap_refresh":
        name = remote.snap_name(p.get("name")) if p.get("name") else ""
        return f"Refresh {name or 'all snaps'}", remote.snap_refresh(name), {"name": name}
    if action == "docker_install":
        return "Install Docker", remote.docker_install(), {}
    if action == "docker_run":
        spec = remote.docker_spec(p.get("spec") or {})
        return f"Run {spec['name']} ({spec['image']})", remote.docker_run(spec), {"spec": spec}
    if action == "docker_update":
        name = remote.container_name(p.get("name"))
        spec = specs.get(server["id"], name)
        if not spec:
            raise ApiError(400, f"{name} wasn't created by this dashboard, so it can't be re-created automatically")
        return f"Update {name} to the latest image", remote.docker_update(spec), {"spec": spec, "name": name}
    if action == "docker_action":
        name, op = remote.container_name(p.get("name")), str(p.get("op", ""))
        script = remote.docker_action(name, op)
        return f"{op.capitalize()} container {name}", script, {"name": name, "op": op}
    raise ApiError(400, f"Unknown action '{action}'")


@api
async def create_jobs(request: Request) -> Response:
    data = await body(request)
    action = str(data.get("action", ""))
    ids = data.get("servers") or []
    if not isinstance(ids, list) or not ids:
        raise ApiError(400, "Choose at least one server")
    targets = [server_or_404(str(i)) for i in dict.fromkeys(ids)]
    params = data.get("params") or {}
    if not isinstance(params, dict):
        raise ApiError(400, "params must be an object")
    planned = [(s, *build_job(action, params, s)) for s in targets]  # validate everything before starting
    created = [job_manager().submit(s, action, title, script, remembered) for s, title, script, remembered in planned]
    return JSONResponse({"jobs": [j.meta() for j in created]})


@api
async def list_jobs(request: Request) -> Response:
    return JSONResponse({"jobs": [j.meta() for j in job_manager().recent()]})


@api
async def get_job(request: Request) -> Response:
    job = job_manager().get(request.path_params["jid"])
    if not job:
        raise ApiError(404, "Job not found")
    try:
        since = max(0, int(request.query_params.get("since", "0")))
    except ValueError:
        since = 0
    lines = job_manager().lines(job)
    return JSONResponse({**job.meta(), "lines": lines[since:], "since": since, "total": len(lines)})


def _sse(data: dict, event: str | None = None, eid: int | None = None) -> str:
    out = ""
    if eid is not None:
        out += f"id: {eid}\n"
    if event:
        out += f"event: {event}\n"
    return out + f"data: {json.dumps(data)}\n\n"


@api
async def stream_job(request: Request) -> Response:
    mgr = job_manager()
    job = mgr.get(request.path_params["jid"])
    if not job:
        raise ApiError(404, "Job not found")
    try:
        start = int(request.headers.get("last-event-id", "-1")) + 1
    except ValueError:
        start = 0

    async def events():
        queue: asyncio.Queue = asyncio.Queue()
        job.subscribers.add(queue)
        try:
            yield "retry: 2000\n\n"
            lines = mgr.lines(job)
            sent = len(lines)
            for i in range(start, sent):
                yield _sse({"text": lines[i]}, eid=i)
            if job.done:
                yield _sse(job.meta(), event="end")
                return
            yield _sse(job.meta(), event="status")
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if ev[0] == "line":
                    if ev[1] >= sent:
                        sent = ev[1] + 1
                        yield _sse({"text": ev[2]}, eid=ev[1])
                elif ev[0] == "status":
                    yield _sse(job.meta(), event="status")
                elif ev[0] == "end":
                    yield _sse(job.meta(), event="end")
                    return
        finally:
            job.subscribers.discard(queue)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})



# ---------------------------------------------------------------- services & security

def _online_cached(server: dict) -> bool:
    cached = status_cache.get(server["id"])
    return not (cached and not cached[1].get("online"))


@api
async def services_board(request: Request) -> Response:
    watch = config.watch_services

    async def one(s: dict) -> dict:
        if not _online_cached(s):
            return {"id": s["id"], "name": s["name"], "online": False, "error": status_cache[s["id"]][1].get("error", "")}
        res = await services_for(s, watch)
        if res is None:
            return {"id": s["id"], "name": s["name"], "online": False, "error": "Couldn't reach the server"}
        return {"id": s["id"], "name": s["name"], "online": True, **res}

    rows = await asyncio.gather(*(one(s) for s in servers.all()))
    return JSONResponse({"watch": watch, "servers": rows})


@api
async def set_watch(request: Request) -> Response:
    data = await body(request)
    config.set_watch_services(remote.service_names(data.get("services")))
    return JSONResponse({"watch": config.watch_services})


@api
async def service_logs(request: Request) -> Response:
    s = server_or_404(request.path_params["sid"])
    out = await quick(s, remote.service_logs(request.query_params.get("name", "")), timeout=40)
    return JSONResponse({"logs": out[-200_000:]})


@api
async def security(request: Request) -> Response:
    today = dt.date.today().isoformat()

    async def one(s: dict) -> dict:
        st = await get_status(s)
        if not st.get("online"):
            return {"id": s["id"], "name": s["name"], "online": False, "error": st.get("error", ""), "checks": []}
        code, out, err = await ssh.run(s, remote.SECURITY, timeout=30)
        if code != 0:
            return {"id": s["id"], "name": s["name"], "online": False, "error": ssh.explain_failure(code, err), "checks": []}
        return {"id": s["id"], "name": s["name"], "online": True, "checks": remote.security_report(out, st, today)}

    rows = await asyncio.gather(*(one(s) for s in servers.all()))
    return JSONResponse({"servers": rows})


# ---------------------------------------------------------------- command shortcuts

@api
async def list_snippets(request: Request) -> Response:
    return JSONResponse({"snippets": config.snippets})


@api
async def add_snippet(request: Request) -> Response:
    data = await body(request)
    snip = config.add_snippet(str(data.get("name", "")), remote.command_text(data.get("command")), bool(data.get("root")))
    return JSONResponse({"snippet": snip, "snippets": config.snippets})


@api
async def delete_snippet(request: Request) -> Response:
    config.delete_snippet(request.path_params["id"])
    return JSONResponse({"snippets": config.snippets})


# ---------------------------------------------------------------- alerts

@api
async def get_alerts(request: Request) -> Response:
    n = ctx.notifier
    return JSONResponse({"alerts": config.alerts_public(), "channel_status": n.channel_status if n else {},
                         "log": (n.history if n else [])[:20],
                         "last_check": ctx.monitor.last_check if ctx.monitor else 0})


@api
async def set_alerts(request: Request) -> Response:
    return JSONResponse({"alerts": config.set_alerts(await body(request))})


@api
async def test_alert(request: Request) -> Response:
    data = await body(request)
    raw = data.get("channel") or {}
    ch = clean_channel(raw)
    saved = next((c for c in config.alerts["channels"] if c["id"] == raw.get("id")), None)
    for f in ("password", "token", "bot_token"):
        if ch.get(f) == "••••••":
            ch[f] = (saved or {}).get(f, "")
    ch["id"] = ch.get("id") or "test"
    err = await ctx.notifier.send_one(ch, "Test alert from Server Dashboard",
                                      "If you can read this, alerts are working.", "info")
    if err:
        raise ApiError(502, f"{ch['name']}: {err}")
    return JSONResponse({"ok": True})


@api
async def check_now(request: Request) -> Response:
    events = await ctx.monitor.check_all()
    return JSONResponse({"events": events, "log": ctx.notifier.history[:20]})


# ---------------------------------------------------------------- scheduled updates

def schedule_payload() -> dict:
    sched = config.schedule
    nr = next_run(sched)
    return {"schedule": sched, "health": config.health, "tz": tz_name(),
            "next_run": nr.isoformat(timespec="minutes") if nr else None, "next_run_text": describe_next(sched),
            "current": ctx.rollout.current if ctx.rollout else None,
            "history": (ctx.rollout.history if ctx.rollout else [])[:10]}


@api
async def get_schedule(request: Request) -> Response:
    return JSONResponse(schedule_payload())


@api
async def set_schedule(request: Request) -> Response:
    config.set_schedule(await body(request), {s["id"] for s in servers.all()})
    return JSONResponse(schedule_payload())


@api
async def run_schedule(request: Request) -> Response:
    try:
        ctx.rollout.start("manual")
    except RuntimeError as e:
        raise ApiError(409, str(e))
    return JSONResponse(schedule_payload())


@api
async def stop_schedule(request: Request) -> Response:
    if ctx.rollout.running:
        ctx.rollout.stop_requested = True
    return JSONResponse(schedule_payload())


# ---------------------------------------------------------------- app

class SecurityHeaders:
    """Adds conservative security headers to every response."""

    HEADERS = [
        (b"content-security-policy", b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                     b"img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                                     b"base-uri 'none'; form-action 'self'"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"x-frame-options", b"DENY"),
    ]

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        is_api = scope.get("path", "").startswith("/api/")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", [])) + self.HEADERS
                if is_api:
                    headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


@contextlib.asynccontextmanager
async def lifespan(app):
    global jobs
    jobs = JobManager(settings.data_dir, on_finish=_job_finished)
    ctx.notifier = Notifier(settings.data_dir, lambda: config.alerts)
    ctx.monitor = Monitor(ctx, settings.data_dir)
    ctx.rollout = Rollout(ctx, settings.data_dir)
    loops = [asyncio.create_task(ctx.monitor.loop()), asyncio.create_task(Scheduler(ctx).loop())]
    yield
    for task in loops + list(jobs.tasks):
        task.cancel()


routes = [
    Route("/api/login", login, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/me", me),
    Route("/api/servers", list_servers),
    Route("/api/servers", add_server, methods=["POST"]),
    Route("/api/servers/{sid}", update_server, methods=["PUT"]),
    Route("/api/servers/{sid}", delete_server, methods=["DELETE"]),
    Route("/api/servers/{sid}/updates", server_updates),
    Route("/api/servers/{sid}/apt", server_apt),
    Route("/api/servers/{sid}/snaps", server_snaps),
    Route("/api/servers/{sid}/containers", server_containers),
    Route("/api/servers/{sid}/containers/logs", container_logs),
    Route("/api/status", status),
    Route("/api/search/{kind}", search),
    Route("/api/catalog", get_catalog),
    Route("/api/jobs", list_jobs),
    Route("/api/jobs", create_jobs, methods=["POST"]),
    Route("/api/jobs/{jid}", get_job),
    Route("/api/jobs/{jid}/stream", stream_job),
    Route("/api/services", services_board),
    Route("/api/services/watch", set_watch, methods=["PUT"]),
    Route("/api/servers/{sid}/services/logs", service_logs),
    Route("/api/security", security),
    Route("/api/snippets", list_snippets),
    Route("/api/snippets", add_snippet, methods=["POST"]),
    Route("/api/snippets/{id}", delete_snippet, methods=["DELETE"]),
    Route("/api/alerts", get_alerts),
    Route("/api/alerts", set_alerts, methods=["PUT"]),
    Route("/api/alerts/test", test_alert, methods=["POST"]),
    Route("/api/alerts/check", check_now, methods=["POST"]),
    Route("/api/schedule", get_schedule),
    Route("/api/schedule", set_schedule, methods=["PUT"]),
    Route("/api/schedule/run", run_schedule, methods=["POST"]),
    Route("/api/schedule/stop", stop_schedule, methods=["POST"]),
    Mount("/", app=StaticFiles(directory=STATIC_DIR, html=True), name="static"),
]

app = SecurityHeaders(Starlette(routes=routes, lifespan=lifespan))
