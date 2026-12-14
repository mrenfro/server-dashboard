# Server Dashboard

![Server Dashboard](docs/dashboard-desktop.png)

One web page for keeping your Ubuntu servers up to date, installing apps, checking their security and running commands on all of them at once. It runs on a separate machine (your PC, a Raspberry Pi or a small VM) and reaches the servers over SSH. The only things added to each server are one user account and a sudo rule.

It works well alongside Webmin: use Webmin for in-depth work on one server, and this dashboard for anything you want to do to all of them.

## What you get

- **Servers**: each server's status at a glance. Shows whether it's online, its CPU, memory and disk use, uptime and Ubuntu version, how many updates are waiting (security fixes counted separately), and whether it needs a reboot. A **Webmin** button opens each server's Webmin.
- **Updates**: check for or install updates on one server or all of them, including security fixes only. You can see exactly which packages will change.
- **Automatic updates**: on the days and time you choose, the dashboard updates your servers **one at a time**. After each one it reboots if needed, waits for the server to come back, and checks that its services are still running (and optionally that a web address answers). It stops at the first problem so one bad update can't take down every server.
- **Apps**
  - *apt*: search Ubuntu's repositories, tap common picks, install on several servers at once, remove packages.
  - *Snap*: install from the Snap Store, with classic confinement and channel options.
  - *Docker*: install Docker, start containers from templates (Portainer, Uptime Kuma, Nginx Proxy Manager, Grafana and more) or from your own image, then start, stop, restart, view logs, update to the latest image or remove.
- **Health**
  - *Security checklist*, side by side for every server: waiting security updates, reboot needed, automatic security updates, SSH password and root login, firewall, fail2ban, how long the Ubuntu release is supported, failed services, and which ports are open to the network. Some items have a one-tap fix, such as installing fail2ban.
  - *Services*: see whether ssh, cron, webmin, nginx, docker and others are running on every server. Restart, start or stop them, and read their recent logs. You choose which services to watch.
- **Commands**: run a command on every server you pick at the same time and see each server's output side by side. Save shortcuts for the ones you use often.
- **Alerts** to your phone or inbox (ntfy, Telegram, Discord, Slack, email or any webhook) when:
  - a server stops responding
  - new security updates arrive
  - a disk is filling up
  - a watched service stops
  - a server needs a reboot
  - an update fails
  - automatic updates finish
- **Activity**: a live log for every job, kept after it finishes.
- **Safety**: password sign-in, only one job at a time per server, and a sudo rule limited to the tools the dashboard needs.

## What you need

| | |
|---|---|
| Dashboard machine | Linux or macOS (on Windows, use WSL or an Ubuntu VM), Python 3.10 or newer, the OpenSSH client |
| Each server | Ubuntu 20.04 or newer, an account you can already SSH into that has sudo |
| Network | The dashboard machine must reach each server's SSH port |

Automatic updates and alerts only happen while the dashboard is running, so run it on a machine that stays on, or set it to start at boot.

## Setup (about 10 minutes)

**1. Install the dashboard** on the machine that will run it:

```bash
unzip server-dashboard.zip && cd server-dashboard
scripts/install.sh
```

This installs the two Python packages it needs into `.venv/`, creates the dashboard's SSH key (`~/.ssh/serverdash_ed25519`) and asks you to choose a sign-in password. It also asks whether your phone and other devices should be able to reach the dashboard, and, on Linux, whether it should start automatically at boot.

**2. Prepare each server.** Run this once per server, from the same folder:

```bash
scripts/prepare-server.sh you@192.168.1.10              # add a port number at the end if SSH isn't on 22
scripts/prepare-server.sh --full-sudo you@192.168.1.10  # the same, plus "Run as root" on the Commands page
```

It logs in with your normal account (you'll be asked for your password and then your sudo password) and:
- creates a `serverdash` user that can only log in with the dashboard's key,
- lets that user run `apt-get`, `snap`, `docker`, `reboot` and `systemctl start/stop/restart/reload` through sudo, and nothing else (with `--full-sudo`: any command),
- lets that user read service logs,
- finally checks that the key login and sudo both work.

Run it again any time to switch a server between limited and full sudo.

**3. Add the servers.** Open `http://<dashboard-machine-ip>:8800` and sign in. Go to **Setup → Add a server**, enter the address and keep the user as `serverdash`. The Webmin address fills itself in (`https://<address>:10000`); change or clear it as needed. Press **Test**: you should see the Ubuntu version and "sudo OK".

**4. Turn on alerts** (recommended). In **Setup → Alerts → Add a channel**, the easiest choice is **ntfy**:
1. Install the free ntfy app on your phone.
2. Subscribe to a topic name only you know, for example `servers-x7k2q`. The dashboard suggests one.
3. Enter the same topic in the dashboard and press **Send a test now**.

**5. Schedule updates** (optional). On **Updates → Automatic updates → Set up a schedule**, choose the days, a quiet hour and what to install. "Security updates only" is the safest choice to run unattended. Put your least important server first, and add a health-check address for servers that host a website.

To start the dashboard by hand instead of as a service:

```bash
.venv/bin/python -m serverdash --host 0.0.0.0 --port 8800     # 0.0.0.0 = reachable from your network
.venv/bin/python -m serverdash                                 # this machine only (127.0.0.1)
```

## How automatic updates work

1. At the scheduled time, it starts with the first server in your list.
2. It notes which watched services are running, then installs the updates.
3. If an update needs a reboot (and you allowed reboots), it reboots and waits up to 10 minutes for the server to come back.
4. It checks that every service that was running before is running again, and that the health-check address (if you set one) answers, retrying for up to 3 minutes.
5. Only then does it move to the next server. If any step fails, it stops, leaves the remaining servers untouched, and sends you an alert saying where and why.

A scheduled run starts only within an hour of the chosen time, so a dashboard that was switched off won't start updating hours late. **Run now** does the same thing straight away, and **Stop after this server** ends a run cleanly.

## Keep it safe

- This dashboard can install software on your servers and reboot them, so treat its password like a root password.
- **Don't expose port 8800 to the internet.** It serves plain HTTP. To use it away from home, connect through a VPN such as Tailscale or WireGuard, or put it behind a reverse proxy with HTTPS (for example Caddy or Nginx Proxy Manager).
- Guard the private key `~/.ssh/serverdash_ed25519` on the dashboard machine. The limited sudo rule stops accidents, but apt-get and docker can do anything as root, so anyone holding that key effectively controls the servers. `--full-sudo` makes that explicit. Only use it if you want root commands from the Commands page.
- Alert channel passwords and tokens are stored in `data/config.json`, readable only by the user running the dashboard. The web page never shows them again after you save them.
- Each server's SSH host key is trusted the first time the dashboard connects. If it changes later, the connection is refused until you confirm the change (see Troubleshooting).
- Ports that Docker publishes skip `ufw` firewall rules. Bind private services to `127.0.0.1`, as the PostgreSQL and Redis templates already do.
- If you turn on `ufw`, allow SSH first (`sudo ufw allow OpenSSH`), and Webmin too (`sudo ufw allow 10000/tcp`), or you'll lock yourself out.

## Everyday use

- **Change the password:** `.venv/bin/python -m serverdash --set-password`, then restart the dashboard (`sudo systemctl restart serverdash` if it runs as a service).
- **Your data** is in `data/`: the server list, settings, job history and logs. Back that folder up to keep it, or delete it to start over.
- **SSH config works.** The dashboard uses your normal `ssh` command, so host aliases, ProxyJump and custom ports from `~/.ssh/config` all apply. You can enter an alias as the address.
- **Commands** time out after 10 minutes, and commands that never finish (`top`, `tail -f`) can't run. Press **Ctrl+Enter** in the command box to run.
- **Using your own admin user** instead of `serverdash` also works, as long as it has passwordless sudo.
- **Quick picks and Docker templates** are listed in `serverdash/catalog.py`. Edit them to suit what you install.
- **Service logs:** `journalctl -u serverdash -f`

### Settings (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `SERVERDASH_DATA` | `./data` | Where servers, settings, history and logs are kept |
| `SERVERDASH_SSH_KEY` | `~/.ssh/serverdash_ed25519` | Key for servers that don't name their own |
| `SERVERDASH_SSH_USER` | `serverdash` | User suggested when adding a server |
| `SERVERDASH_SESSION_HOURS` | `72` | How long a sign-in lasts |
| `SERVERDASH_SSH` | `ssh` | Path to the ssh client |
| `SERVERDASH_REBOOT_WAIT` | `600` | Seconds automatic updates wait for a rebooted server |
| `SERVERDASH_HEALTH_WAIT` | `180` | Seconds automatic updates keep retrying health checks |

## Troubleshooting

| You see | What to do |
|---|---|
| Permission denied (publickey) | Run `scripts/prepare-server.sh` again for that server. If `/etc/ssh/sshd_config` has `AllowUsers` or `AllowGroups`, add `serverdash` there. |
| "can't run '…' through sudo without a password" | The server hasn't been prepared with this version, or you're logging in as a different user. Run `prepare-server.sh` again. |
| "Running commands as root needs full sudo" | Run `scripts/prepare-server.sh --full-sudo you@server`, or untick "Run as root". |
| Service logs say you're "not seeing messages from other users" | Run `prepare-server.sh` again so the dashboard user can read the system journal. |
| An alert channel shows "Last attempt failed" | Press **Send test**: the message says why (wrong token, wrong topic, network blocked). |
| Automatic updates stopped at a server | The alert and the Updates page say why. Open that server's **Log**, fix the problem, then press **Run now**. |
| The server's SSH host key changed | Only if you expected it (for example after reinstalling the server): `ssh-keygen -R <address>`, then press Test. |
| "couldn't download the latest package lists" | The server can't reach Ubuntu's mirrors. Check its internet connection and DNS. |
| Some updates are "kept back" | Turn on **Full upgrade** on the Updates page. |
| Forgot the password | `.venv/bin/python -m serverdash --set-password` on the dashboard machine. |

## Removing it from a server

```bash
sudo rm /etc/sudoers.d/serverdash
sudo userdel -r serverdash
```

## How it's built

A small Python web app (Starlette + Uvicorn) with a plain HTML/JavaScript front end and no build step. For every action it opens an SSH connection, runs a short bash script on the server, and streams the output to your browser. Each value you type is checked and shell-quoted before it goes into a script.

```
serverdash/app.py         web API and page server
serverdash/remote.py      the scripts run on servers, the security checks, and output parsers
serverdash/jobs.py        background jobs, one at a time per server, with saved logs
serverdash/automation.py  monitor (alerts), one-at-a-time update rollouts, and the scheduler
serverdash/notify.py      sends alerts: ntfy, Telegram, Discord, Slack, webhook, email
serverdash/config.py      settings: shortcuts, watched services, alerts, schedule
serverdash/ssh.py         calls the system ssh client
serverdash/catalog.py     quick picks and Docker templates
serverdash/static/        the web interface
scripts/                  install.sh, prepare-server.sh, setup-server.sh
```
