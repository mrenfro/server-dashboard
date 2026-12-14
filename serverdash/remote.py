"""Shell scripts the dashboard runs on the servers, input validation, and output parsers.

Every value that comes from the browser is validated and then passed through
shlex.quote before it is placed in a script.
"""
from __future__ import annotations

import re
import shlex

from .store import ValidationError

q = shlex.quote

PRELUDE = r"""
export LC_ALL=C.UTF-8 LANG=C.UTF-8
asroot() { if [ "$(id -u)" -eq 0 ]; then env "$@"; else sudo -n "$@"; fi; }
apt_get() {
  asroot DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get -q \
    -o DPkg::Lock::Timeout=600 \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "$@"
}
apt_update() {
  # apt-get update exits 0 even when mirrors are unreachable; treat that as a failure
  local log rc
  log=$(mktemp)
  apt_get update 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  if [ "$rc" -eq 0 ] && grep -qE '^(Err:|W: Failed to fetch|W: Some index files failed)' "$log"; then
    echo "ERROR: couldn't download the latest package lists. Check this server's internet connection and DNS." >&2
    rc=1
  fi
  rm -f "$log"
  return "$rc"
}
D() { asroot docker "$@"; }
step() { printf '\n==> %s\n' "$*"; }
need_sudo() {
  if [ "$(id -u)" -ne 0 ] && ! sudo -n -l "$@" >/dev/null 2>&1; then
    echo "ERROR: user '$(id -un)' can't run '$*' through sudo without a password." >&2
    echo "Run scripts/prepare-server.sh for this server again (see the README) to grant it." >&2
    exit 3
  fi
}
need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: Docker is not installed on this server. Use 'Install Docker' first." >&2
    exit 4
  fi
  need_sudo "$(command -v docker)"
}
"""


def _wrap(body: str) -> str:
    return PRELUDE + "\n" + body.strip() + "\n"


# ---------------------------------------------------------------- validation

APT_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]*(:[a-z0-9]+)?(=[A-Za-z0-9.+~:\-]+)?$")
SNAP_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{0,39}$")
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9./\-]{0,60}$")
IMAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/:@\-]{0,254}$")
CONTAINER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,62}$")
PORT_RE = re.compile(r"^(\d{1,3}(\.\d{1,3}){3}:)?\d{1,5}(-\d{1,5})?:\d{1,5}(-\d{1,5})?(/(tcp|udp))?$")
VOLUME_RE = re.compile(r"^[A-Za-z0-9_./\-]+:/[A-Za-z0-9_./\-]*(:(ro|rw))?$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=[^\n\r\0]*$")
SEARCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_\-]{0,49}$")
RESTART_POLICIES = {"no", "always", "unless-stopped", "on-failure"}


def apt_packages(value) -> list[str]:
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    pkgs = [str(p).strip() for p in (value or []) if str(p).strip()]
    if not pkgs:
        raise ValidationError("Choose at least one package")
    if len(pkgs) > 50:
        raise ValidationError("Too many packages at once (max 50)")
    for p in pkgs:
        if not APT_PKG_RE.match(p):
            raise ValidationError(f"'{p}' is not a valid apt package name")
    return pkgs


def snap_name(value) -> str:
    v = str(value or "").strip()
    if not SNAP_RE.match(v):
        raise ValidationError(f"'{v}' is not a valid snap name")
    return v


def snap_channel(value) -> str:
    v = str(value or "").strip()
    if v and not CHANNEL_RE.match(v):
        raise ValidationError(f"'{v}' is not a valid snap channel")
    return v


def container_name(value) -> str:
    v = str(value or "").strip()
    if not CONTAINER_RE.match(v):
        raise ValidationError("Container name may use letters, numbers, '_', '.', '-' (no spaces)")
    return v


def search_term(value) -> str:
    v = str(value or "").strip()
    if not SEARCH_RE.match(v):
        raise ValidationError("Search with letters, numbers, '.', '+', '-' or '_' (2+ characters)")
    return v


def _list(value) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    return [str(x).strip() for x in (value or []) if str(x).strip()][:30]


def docker_spec(data: dict) -> dict:
    image = str(data.get("image", "")).strip()
    if not IMAGE_RE.match(image):
        raise ValidationError("Image must look like 'nginx:latest' or 'ghcr.io/owner/app:tag'")
    name = container_name(data.get("name"))
    restart = str(data.get("restart") or "unless-stopped")
    if restart not in RESTART_POLICIES:
        raise ValidationError("Unknown restart policy")
    ports, volumes, env = _list(data.get("ports")), _list(data.get("volumes")), _list(data.get("env"))
    for p in ports:
        if not PORT_RE.match(p):
            raise ValidationError(f"Port mapping '{p}' should look like 8080:80 or 127.0.0.1:5432:5432")
    for v in volumes:
        if not VOLUME_RE.match(v):
            raise ValidationError(f"Volume '{v}' should look like mydata:/data or /srv/app:/data[:ro]")
    for e in env:
        if not ENV_RE.match(e):
            raise ValidationError(f"Environment variable '{e.split('=')[0]}' should look like KEY=value")
    return {"image": image, "name": name, "restart": restart, "ports": ports, "volumes": volumes, "env": env}


# ---------------------------------------------------------------- read-only scripts

STATUS = _wrap(r"""
echo "ok=1"
echo "hostname=$(hostname)"
if [ -r /etc/os-release ]; then . /etc/os-release; echo "os=${PRETTY_NAME:-Linux}"; echo "os_id=${ID:-}"; fi
echo "kernel=$(uname -r)"
echo "arch=$(uname -m)"
echo "uptime_s=$(cut -d. -f1 /proc/uptime)"
read -r l1 l5 l15 _ < /proc/loadavg; echo "load1=$l1"; echo "load5=$l5"; echo "load15=$l15"
echo "cpus=$(nproc 2>/dev/null || echo 1)"
awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{print "mem_total_kb="t; print "mem_avail_kb="a}' /proc/meminfo
df -Pk / | awk 'NR==2{print "disk_total_kb="$2; print "disk_used_kb="$3}'
UPG=$(apt list --upgradable 2>/dev/null | grep -F '[upgradable' || true)
if [ -n "$UPG" ]; then
  echo "updates=$(printf '%s\n' "$UPG" | wc -l)"
  echo "security_updates=$(printf '%s\n' "$UPG" | grep -c -- '-security' || true)"
else
  echo "updates=0"; echo "security_updates=0"
fi
echo "apt_updated_at=$( { stat -c %Y /var/lib/apt/periodic/update-success-stamp /var/cache/apt/pkgcache.bin 2>/dev/null || true; } | sort -n | tail -1)"
if [ -f /var/run/reboot-required ]; then
  echo "reboot_required=1"
  echo "reboot_pkgs=$(tr '\n' ' ' < /var/run/reboot-required.pkgs 2>/dev/null)"
else
  echo "reboot_required=0"
fi
if [ "$(id -u)" -eq 0 ] || sudo -n -l /usr/bin/apt-get >/dev/null 2>&1; then echo "sudo=1"; else echo "sudo=0"; fi
echo "auto_updates=$(systemctl is-enabled unattended-upgrades 2>/dev/null || echo unknown)"
echo "boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
if [ "$(id -u)" -eq 0 ] || sudo -n true >/dev/null 2>&1; then echo "full_sudo=1"; else echo "full_sudo=0"; fi
if command -v snap >/dev/null 2>&1; then
  echo "snap=1"; echo "snap_count=$(snap list 2>/dev/null | tail -n +2 | wc -l)"
else
  echo "snap=0"
fi
if command -v docker >/dev/null 2>&1; then
  echo "docker=1"
  echo "docker_running=$(D ps -q 2>/dev/null | wc -l)"
  echo "docker_total=$(D ps -aq 2>/dev/null | wc -l)"
else
  echo "docker=0"
fi
""")

UPGRADABLE = _wrap("apt list --upgradable 2>/dev/null | grep -F '[upgradable' || true")

APT_INSTALLED = _wrap(r"""
M=$(apt-mark showmanual 2>/dev/null)
[ -n "$M" ] && dpkg-query -W -f='${Package}\t${Version}\n' $M 2>/dev/null | sort
true
""")

SNAP_LIST = _wrap("""
if ! command -v snap >/dev/null 2>&1; then echo "__NO_SNAP__"; exit 0; fi
snap list --color=never --unicode=never 2>/dev/null | tail -n +2
""")

DOCKER_PS = _wrap(r"""
if ! command -v docker >/dev/null 2>&1; then echo "__NO_DOCKER__"; exit 0; fi
D ps -a --format '{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.State}}\t{{.Status}}\t{{.Ports}}\t{{.Label "serverdash.managed"}}'
""")


def docker_logs(name: str) -> str:
    return _wrap(f"need_docker\nD logs --tail 300 --timestamps {q(container_name(name))} 2>&1")


def apt_search(term: str) -> str:
    return _wrap(f"apt-cache search --names-only {q(search_term(term))} 2>/dev/null | head -n 2000")


def snap_search(term: str) -> str:
    return _wrap(f"""
if ! command -v snap >/dev/null 2>&1; then echo "__NO_SNAP__"; exit 0; fi
snap find --color=never --unicode=never {q(search_term(term))} 2>&1 | head -n 40
""")


# ---------------------------------------------------------------- job scripts

REBOOT_NOTICE = r"""
if [ -f /var/run/reboot-required ]; then
  echo
  echo "!! A reboot is required to finish applying updates:"
  sed 's/^/   - /' /var/run/reboot-required.pkgs 2>/dev/null || true
fi
"""


def check_updates() -> str:
    return _wrap(r"""
need_sudo /usr/bin/apt-get
step "Refreshing package lists (apt-get update)"
apt_update || exit $?
step "Packages with updates available"
LIST=$(apt list --upgradable 2>/dev/null | grep -F '[upgradable' || true)
if [ -z "$LIST" ]; then
  echo "Everything is up to date."
else
  printf '%s\n' "$LIST"
  echo
  echo "$(printf '%s\n' "$LIST" | wc -l) package(s) can be upgraded."
fi
""" + REBOOT_NOTICE)


def upgrade(full: bool = False, snaps: bool = True, autoremove: bool = True, security_only: bool = False) -> str:
    cmd = "dist-upgrade" if full else "upgrade"
    body = """
need_sudo /usr/bin/apt-get
rc=0
step "Refreshing package lists (apt-get update)"
apt_update || exit $?
"""
    if security_only:
        body += r"""
SEC=$(apt list --upgradable 2>/dev/null | grep -F '[upgradable' | grep -- '-security' | cut -d/ -f1 | tr '\n' ' ')
if [ -z "${SEC// /}" ]; then
  echo "No security updates waiting."
else
  step "Installing security updates: $SEC"
  apt_get -y install --only-upgrade $SEC || exit $?
fi
"""
    else:
        body += f"""
step "Installing updates (apt-get {cmd})"
apt_get -y {cmd} || exit $?
"""
    if autoremove:
        body += """
step "Removing packages that are no longer needed (apt-get autoremove)"
apt_get -y autoremove || rc=$?
"""
    if snaps:
        body += """
if command -v snap >/dev/null 2>&1; then
  need_sudo /usr/bin/snap
  step "Refreshing snaps (snap refresh)"
  asroot snap refresh || rc=$?
fi
"""
    body += REBOOT_NOTICE + """
step "Finished"
exit $rc
"""
    return _wrap(body)


def reboot() -> str:
    return _wrap(r"""
need_sudo /usr/sbin/reboot
echo "Rebooting $(hostname) in 3 seconds..."
setsid nohup bash -c 'sleep 3; if [ "$(id -u)" -eq 0 ]; then reboot; else sudo -n reboot; fi' >/dev/null 2>&1 </dev/null &
echo "Reboot scheduled. The server will be offline for a minute or two."
""")


def apt_install(pkgs: list[str]) -> str:
    pkgs = apt_packages(pkgs)
    names = " ".join(q(p) for p in pkgs)
    bare = " ".join(q(p.split("=")[0]) for p in pkgs)
    return _wrap(f"""
need_sudo /usr/bin/apt-get
step "Refreshing package lists"
apt_update || exit $?
step "Installing {names}"
apt_get -y install {names} || exit $?
step "Installed"
dpkg-query -W -f='${{Package}} ${{Version}}\\n' {bare} 2>/dev/null || true
""")


def apt_remove(pkgs: list[str], purge: bool = False) -> str:
    names = " ".join(q(p) for p in apt_packages(pkgs))
    verb = "purge" if purge else "remove"
    return _wrap(f"""
need_sudo /usr/bin/apt-get
step "Removing {names}"
apt_get -y {verb} {names} || exit $?
step "Removed"
""")


def snap_install(name: str, classic: bool = False, channel: str = "") -> str:
    args = [q(snap_name(name))]
    if classic:
        args.append("--classic")
    ch = snap_channel(channel)
    if ch:
        args.append(q(f"--channel={ch}"))
    return _wrap(f"""
if ! command -v snap >/dev/null 2>&1; then echo "ERROR: snapd is not installed on this server." >&2; exit 4; fi
need_sudo /usr/bin/snap
step "snap install {' '.join(args)}"
asroot snap install {' '.join(args)} || exit $?
snap list {args[0]}
""")


def snap_remove(name: str) -> str:
    n = q(snap_name(name))
    return _wrap(f"""
need_sudo /usr/bin/snap
step "snap remove {n}"
asroot snap remove {n} || exit $?
""")


def snap_refresh(name: str = "") -> str:
    target = q(snap_name(name)) if name else ""
    return _wrap(f"""
need_sudo /usr/bin/snap
step "snap refresh {target}"
asroot snap refresh {target} || exit $?
""")


def docker_install() -> str:
    return _wrap(r"""
if command -v docker >/dev/null 2>&1; then
  echo "Docker is already installed: $(docker --version)"
  exit 0
fi
need_sudo /usr/bin/apt-get
step "Refreshing package lists"
apt_update || exit $?
step "Installing Docker (docker.io package from Ubuntu)"
apt_get -y install docker.io || exit $?
step "Docker installed"
docker --version
""")


def _docker_run_cmd(spec: dict) -> str:
    parts = ["D run -d", "--name", q(spec["name"]), "--restart", q(spec["restart"]),
             "--label", "serverdash.managed=true"]
    for p in spec["ports"]:
        parts += ["-p", q(p)]
    for v in spec["volumes"]:
        parts += ["-v", q(v)]
    for e in spec["env"]:
        parts += ["-e", q(e)]
    parts.append(q(spec["image"]))
    return " ".join(parts)


def docker_run(spec: dict) -> str:
    spec = docker_spec(spec)
    name, image = q(spec["name"]), q(spec["image"])
    return _wrap(f"""
need_docker
if D container inspect {name} >/dev/null 2>&1; then
  echo "ERROR: a container named {name} already exists on this server. Remove it or pick another name." >&2
  exit 5
fi
step "Pulling {image}"
D pull {image} || exit $?
step "Starting container {name}"
{_docker_run_cmd(spec)} || exit $?
sleep 2
D ps -a --filter name=^/{spec["name"]}$ --format 'table {{{{.Names}}}}\\t{{{{.Status}}}}\\t{{{{.Ports}}}}'
""")


def docker_update(spec: dict) -> str:
    spec = docker_spec(spec)
    name, image = q(spec["name"]), q(spec["image"])
    return _wrap(f"""
need_docker
OLD=$(D inspect --format '{{{{.Image}}}}' {name} 2>/dev/null || true)
step "Pulling the latest {image}"
D pull {image} || exit $?
NEW=$(D image inspect --format '{{{{.Id}}}}' {image} 2>/dev/null || true)
if [ -n "$OLD" ] && [ "$OLD" = "$NEW" ]; then
  echo "{spec["name"]} is already running the latest image. Nothing to do."
  exit 0
fi
step "Re-creating {name} with the new image"
D rm -f {name} >/dev/null 2>&1 || true
{_docker_run_cmd(spec)} || exit $?
step "Removing the old image"
[ -n "$OLD" ] && D image rm "$OLD" >/dev/null 2>&1 || true
D ps -a --filter name=^/{spec["name"]}$ --format 'table {{{{.Names}}}}\\t{{{{.Status}}}}\\t{{{{.Ports}}}}'
""")


DOCKER_OPS = {"start", "stop", "restart", "remove"}


def docker_action(name: str, op: str) -> str:
    if op not in DOCKER_OPS:
        raise ValidationError("Unknown container action")
    n = q(container_name(name))
    cmd = f"D rm -f {n}" if op == "remove" else f"D {op} {n}"
    return _wrap(f"""
need_docker
step "docker {op} {n}"
{cmd} || exit $?
""")


# ---------------------------------------------------------------- parsers

def parse_kv(text: str) -> dict:
    out: dict = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and re.match(r"^[a-z0-9_]+$", k):
            out[k] = v.strip()
    return out


def parse_status(text: str) -> dict:
    kv = parse_kv(text)

    def num(key, cast=int, default=0):
        try:
            return cast(kv.get(key, default) or default)
        except ValueError:
            return default

    mem_total, mem_avail = num("mem_total_kb"), num("mem_avail_kb")
    disk_total, disk_used = num("disk_total_kb"), num("disk_used_kb")
    return {
        "hostname": kv.get("hostname", ""),
        "os": kv.get("os", ""),
        "kernel": kv.get("kernel", ""),
        "arch": kv.get("arch", ""),
        "uptime_s": num("uptime_s"),
        "load": [num("load1", float), num("load5", float), num("load15", float)],
        "cpus": num("cpus") or 1,
        "mem_total": mem_total * 1024,
        "mem_used": max(mem_total - mem_avail, 0) * 1024,
        "disk_total": disk_total * 1024,
        "disk_used": disk_used * 1024,
        "updates": num("updates"),
        "security_updates": num("security_updates"),
        "apt_updated_at": num("apt_updated_at"),
        "reboot_required": kv.get("reboot_required") == "1",
        "reboot_pkgs": kv.get("reboot_pkgs", "").split(),
        "sudo": kv.get("sudo") == "1",
        "auto_updates": kv.get("auto_updates", "unknown"),
        "snap": kv.get("snap") == "1",
        "snap_count": num("snap_count"),
        "docker": kv.get("docker") == "1",
        "docker_running": num("docker_running"),
        "docker_total": num("docker_total"),
        "boot_id": kv.get("boot_id", ""),
        "full_sudo": kv.get("full_sudo") == "1",
    }


UPG_RE = re.compile(r"^(\S+?)/(\S+)\s+(\S+)\s+(\S+)\s+\[upgradable from: ([^\]]+)\]")


def parse_upgradable(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        m = UPG_RE.match(line.strip())
        if m:
            name, suite, new, arch, old = m.groups()
            out.append({"name": name, "suite": suite, "version": new, "arch": arch,
                        "current": old, "security": "-security" in suite})
    out.sort(key=lambda p: (not p["security"], p["name"]))
    return out


def parse_apt_installed(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        name, _, version = line.partition("\t")
        if name.strip():
            out.append({"name": name.strip(), "version": version.strip()})
    return out


def parse_apt_search(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        name, sep, desc = line.partition(" - ")
        if sep:
            out.append({"name": name.strip(), "summary": desc.strip()})
    return out


def rank_results(items: list[dict], term: str, limit: int = 60) -> list[dict]:
    """Exact name first, then names starting with the term, then the rest alphabetically."""
    t = term.strip().lower()
    return sorted(items, key=lambda r: (r["name"] != t, not r["name"].startswith(t), len(r["name"]), r["name"]))[:limit]


def parse_snap_list(text: str) -> list[dict] | None:
    if "__NO_SNAP__" in text:
        return None
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 5:
            out.append({"name": parts[0], "version": parts[1], "rev": parts[2], "tracking": parts[3],
                        "publisher": parts[4].rstrip("*"), "notes": parts[5] if len(parts) > 5 else "-"})
    return out


def parse_snap_find(text: str) -> list[dict] | None:
    if "__NO_SNAP__" in text:
        return None
    out = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("Name ") or line.startswith("No matching"):
            continue
        parts = line.split(None, 4)
        if len(parts) == 5:
            out.append({"name": parts[0], "version": parts[1], "publisher": parts[2].rstrip("*"),
                        "notes": parts[3], "summary": parts[4],
                        "classic": "classic" in parts[3]})
    return out


def parse_docker_ps(text: str) -> list[dict] | None:
    if "__NO_DOCKER__" in text:
        return None
    out = []
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) >= 6:
            out.append({"id": f[0][:12], "name": f[1], "image": f[2], "state": f[3], "status": f[4],
                        "ports": f[5], "labeled": len(f) > 6 and f[6] == "true"})
    out.sort(key=lambda c: (c["state"] != "running", c["name"]))
    return out


# ---------------------------------------------------------------- commands on many servers

COMMAND_MAX = 4000
COMMAND_TIMEOUT = 600


def command_text(value) -> str:
    v = str(value or "").replace("\r\n", "\n").strip()
    if not v:
        raise ValidationError("Type a command to run")
    if len(v) > COMMAND_MAX or "\0" in v:
        raise ValidationError(f"Commands can be up to {COMMAND_MAX} characters")
    return v


def run_command(cmd: str, as_root: bool = False, timeout_s: int = COMMAND_TIMEOUT) -> str:
    c = q(command_text(cmd))
    if as_root:
        prep = f"""
if [ "$(id -u)" -eq 0 ]; then RUN=(bash -c {c}); else
  if ! sudo -n true 2>/dev/null; then
    echo "ERROR: running commands as root needs full sudo for this server's dashboard user." >&2
    echo "Re-run: scripts/prepare-server.sh --full-sudo you@this-server   (or untick 'Run as root')" >&2
    exit 3
  fi
  RUN=(sudo -n bash -c {c})
fi"""
    else:
        prep = f"RUN=(bash -c {c})"
    return _wrap(f"""
cd ~ 2>/dev/null || true
{prep}
timeout --kill-after=10 {int(timeout_s)} "${{RUN[@]}}" </dev/null
rc=$?
if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
  echo "ERROR: stopped after {int(timeout_s) // 60} minutes. Commands that never finish (like 'tail -f' or 'top') can't run here." >&2
fi
exit $rc
""")


# ---------------------------------------------------------------- services

SERVICE_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9@._:\-]{0,99}$")
SERVICE_OPS = {"start", "stop", "restart", "reload"}
PROTECTED_SERVICES = {"ssh", "ssh.service", "sshd", "sshd.service", "ssh.socket"}


def service_name(value) -> str:
    v = str(value or "").strip()
    if not SERVICE_RE.match(v):
        raise ValidationError(f"'{v}' is not a valid service name")
    return v


def service_names(value) -> list[str]:
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    names = list(dict.fromkeys(service_name(v) for v in (value or []) if str(v).strip()))
    if len(names) > 40:
        raise ValidationError("Watch up to 40 services")
    return names


def services_status(names: list[str]) -> str:
    args = " ".join(q(n) for n in service_names(names)) or "''"
    return _wrap(f"""
for s in {args}; do
  [ -z "$s" ] && continue
  echo "@@service $s"
  systemctl show "$s" --property=LoadState,ActiveState,SubState,UnitFileState,Description --no-pager 2>/dev/null
done
echo "@@failed"
systemctl list-units --state=failed --no-legend --plain --no-pager 2>/dev/null | awk '{{print $1}}'
""")


def service_action(name: str, op: str) -> str:
    n = service_name(name)
    if op not in SERVICE_OPS:
        raise ValidationError("Unknown service action")
    if op == "stop" and n in PROTECTED_SERVICES:
        raise ValidationError("Stopping SSH would cut the dashboard (and you) off from this server")
    return _wrap(f"""
need_sudo /usr/bin/systemctl {op} {q(n)}
step "systemctl {op} {q(n)}"
asroot systemctl {op} {q(n)} || {{ rc=$?; systemctl status {q(n)} --no-pager -n 20 2>&1 || true; exit $rc; }}
sleep 1
systemctl status {q(n)} --no-pager -n 10 2>&1 | head -n 25 || true
""")


def service_logs(name: str) -> str:
    return _wrap(f"journalctl -u {q(service_name(name))} -n 200 --no-pager -o short-iso 2>&1 || true")


def parse_services(text: str) -> dict:
    services: dict[str, dict] = {}
    failed: list[str] = []
    current = None
    in_failed = False
    for line in text.splitlines():
        if line.startswith("@@service "):
            current = line[len("@@service "):].strip()
            services[current] = {}
            in_failed = False
        elif line.startswith("@@failed"):
            current, in_failed = None, True
        elif in_failed:
            if line.strip():
                failed.append(line.strip())
        elif current is not None:
            k, sep, v = line.partition("=")
            if sep:
                services[current][k] = v
    out = {}
    for name, p in services.items():
        load = p.get("LoadState", "")
        state = "missing" if load in ("not-found", "") else p.get("ActiveState", "unknown")
        out[name] = {"state": state, "sub": p.get("SubState", ""), "enabled": p.get("UnitFileState", ""),
                     "description": p.get("Description", "")}
    return {"services": out, "failed": failed}


# ---------------------------------------------------------------- security checklist

SECURITY = _wrap(r"""
sshd_val() {
  # effective value of an sshd setting: drop-ins are read first on Ubuntu, and the first value wins
  local key=$1 f v
  for f in $(ls /etc/ssh/sshd_config.d/*.conf 2>/dev/null | sort) /etc/ssh/sshd_config; do
    [ -e "$f" ] || continue
    if [ ! -r "$f" ]; then echo "unknown"; return; fi
    v=$(awk -v k="$key" 'tolower($1)=="match"{exit} tolower($1)==tolower(k){print $2; exit}' "$f")
    if [ -n "$v" ]; then echo "$v"; return; fi
  done
  echo "default"
}
echo "ssh_password=$(sshd_val PasswordAuthentication)"
echo "ssh_root=$(sshd_val PermitRootLogin)"
if [ -f /etc/ufw/ufw.conf ]; then
  echo "ufw=$(grep -E '^ENABLED=' /etc/ufw/ufw.conf | tail -1 | cut -d= -f2 | tr -d '"')"
else
  echo "ufw=missing"
fi
if command -v fail2ban-client >/dev/null 2>&1; then
  echo "fail2ban=$(systemctl is-active fail2ban 2>/dev/null)"
else
  echo "fail2ban=missing"
fi
if dpkg-query -W -f='${Status}' unattended-upgrades 2>/dev/null | grep -q 'ok installed'; then
  echo "unattended_pkg=1"
else
  echo "unattended_pkg=0"
fi
echo "unattended_cfg=$(grep -hE '^[[:space:]]*APT::Periodic::Unattended-Upgrade' /etc/apt/apt.conf.d/* 2>/dev/null | tail -1 | grep -oE '"[0-9]+"' | tr -d '"')"
if [ -r /etc/os-release ]; then . /etc/os-release; echo "codename=${VERSION_CODENAME:-}"; echo "version=${VERSION_ID:-}"; fi
if [ -r /usr/share/distro-info/ubuntu.csv ] && [ -n "${VERSION_CODENAME:-}" ]; then
  awk -F, -v c="$VERSION_CODENAME" '$3==c{print "eol="$6; print "eol_esm="$8}' /usr/share/distro-info/ubuntu.csv
fi
echo "failed_units=$(systemctl list-units --state=failed --no-legend --plain --no-pager 2>/dev/null | awk '{print $1}' | tr '\n' ' ')"
if command -v ss >/dev/null 2>&1; then
  echo "ports=$(ss -Htuln 2>/dev/null | awk '{a=$5; if (a ~ /^127\./ || a ~ /^\[::1\]/ || a ~ /%lo:/) next; n=split(a,p,":"); print $1"/"p[n]}' | sort -u | tr '\n' ' ')"
else
  echo "ports=?"
fi
""")


def _month(d: str) -> str:
    import datetime as _dt
    try:
        return _dt.date.fromisoformat(d).strftime("%B %Y")
    except ValueError:
        return d


def security_report(text: str, status: dict | None, today: str) -> list[dict]:
    """Turns the raw checks into a list of {id, label, state, value, hint, fix} rows.
    state is ok | warn | bad | info | unknown. fix (optional) is a dashboard action that solves it."""
    kv = parse_kv(text)
    st = status or {}
    rows: list[dict] = []

    def add(id_, label, state, value, hint="", fix=None):
        rows.append({"id": id_, "label": label, "state": state, "value": value, "hint": hint, "fix": fix})

    sec = st.get("security_updates", 0)
    add("security_updates", "Security updates", "ok" if not sec else "warn",
        "None waiting" if not sec else f"{sec} waiting", "" if not sec else "Install them from the Updates page.",
        None if not sec else {"action": "upgrade", "params": {"security_only": True}, "label": "Install security updates"})
    add("reboot", "Reboot needed", "warn" if st.get("reboot_required") else "ok",
        "Yes" if st.get("reboot_required") else "No",
        "A kernel or core library was updated. Reboot when it suits you." if st.get("reboot_required") else "",
        {"action": "reboot", "params": {}, "label": "Reboot"} if st.get("reboot_required") else None)

    auto_on = kv.get("unattended_pkg") == "1" and kv.get("unattended_cfg") == "1"
    if auto_on:
        add("auto_updates", "Automatic security updates", "ok", "On")
    elif kv.get("unattended_pkg") != "1":
        add("auto_updates", "Automatic security updates", "warn", "Not installed",
            "Ubuntu can install security fixes every day on its own (unattended-upgrades).",
            {"action": "apt_install", "params": {"packages": ["unattended-upgrades"]}, "label": "Install unattended-upgrades"})
    else:
        add("auto_updates", "Automatic security updates", "warn", "Off",
            "Turn it on with: sudo dpkg-reconfigure -plow unattended-upgrades")

    pw = kv.get("ssh_password", "unknown").lower()
    if pw == "no":
        add("ssh_password", "SSH password login", "ok", "Off")
    elif pw in ("yes", "default"):
        add("ssh_password", "SSH password login", "warn", "On",
            "Passwords can be guessed; keys can't. Once your own SSH key works, add 'PasswordAuthentication no' "
            "to a file in /etc/ssh/sshd_config.d/ and run: sudo systemctl reload ssh")
    else:
        add("ssh_password", "SSH password login", "unknown", "Can't tell",
            "A file in /etc/ssh/sshd_config.d/ isn't readable by the dashboard user.")

    root = kv.get("ssh_root", "unknown").lower()
    if root in ("no", "prohibit-password", "without-password", "forced-commands-only", "default"):
        add("ssh_root", "Root login over SSH", "ok", "Off" if root == "no" else "Keys only")
    elif root == "yes":
        add("ssh_root", "Root login over SSH", "bad", "Allowed with password",
            "Set 'PermitRootLogin prohibit-password' (or 'no') in /etc/ssh/sshd_config.d/ and reload ssh.")
    else:
        add("ssh_root", "Root login over SSH", "unknown", "Can't tell")

    ufw = kv.get("ufw", "missing").lower()
    fw_hint = ("Allow SSH before turning it on, or you'll lock yourself out: sudo ufw allow OpenSSH, "
               "sudo ufw allow 10000/tcp (Webmin), then sudo ufw enable")
    if ufw == "yes":
        add("firewall", "Firewall (ufw)", "ok", "On")
    elif ufw == "missing":
        add("firewall", "Firewall (ufw)", "warn", "Not installed", fw_hint,
            {"action": "apt_install", "params": {"packages": ["ufw"]}, "label": "Install ufw"})
    else:
        add("firewall", "Firewall (ufw)", "warn", "Off", fw_hint)

    f2b = kv.get("fail2ban", "missing")
    if f2b == "active":
        add("fail2ban", "fail2ban (blocks login attacks)", "ok", "Running")
    elif f2b == "missing":
        add("fail2ban", "fail2ban (blocks login attacks)", "warn", "Not installed",
            "Bans addresses that keep failing SSH logins. Ubuntu's package protects SSH out of the box.",
            {"action": "apt_install", "params": {"packages": ["fail2ban"]}, "label": "Install fail2ban"})
    else:
        add("fail2ban", "fail2ban (blocks login attacks)", "warn", "Stopped", "",
            {"action": "service", "params": {"name": "fail2ban", "op": "start"}, "label": "Start fail2ban"})

    eol, esm = kv.get("eol", ""), kv.get("eol_esm", "")
    ver = kv.get("version", "")
    if not eol:
        add("release", "Ubuntu support", "unknown", f"Ubuntu {ver}".strip(), "Couldn't read the release calendar (distro-info-data).")
    elif today <= eol:
        add("release", "Ubuntu support", "ok", f"{ver} until {_month(eol)}")
    elif esm and today <= esm:
        add("release", "Ubuntu support", "warn", f"{ver}: standard support ended {_month(eol)}",
            f"Security fixes continue until {_month(esm)} only with Ubuntu Pro (free for personal use on a few machines). "
            "Plan an upgrade to a newer LTS.")
    else:
        add("release", "Ubuntu support", "bad", f"{ver}: no longer supported",
            "This release gets no security fixes. Upgrade to a newer Ubuntu LTS.")

    failed = kv.get("failed_units", "").split()
    if failed:
        add("failed_units", "Failed services", "bad", ", ".join(failed[:4]) + (" …" if len(failed) > 4 else ""),
            "Check them on the Services board below, or with: systemctl status NAME")
    else:
        add("failed_units", "Failed services", "ok", "None")

    ports = kv.get("ports", "?")
    if ports != "?":
        tcp = sorted({int(p.split("/")[1]) for p in ports.split() if p.startswith("tcp/") and p.split("/")[1].isdigit()})
        udp = sorted({int(p.split("/")[1]) for p in ports.split() if p.startswith("udp/") and p.split("/")[1].isdigit()})
        val = ", ".join(filter(None, [("TCP " + " ".join(map(str, tcp))) if tcp else "",
                                      ("UDP " + " ".join(map(str, udp))) if udp else ""])) or "None"
        add("ports", "Listening on the network", "info", val,
            "Every port here can be reached by anything that can reach the server, unless a firewall blocks it.")
    return rows
