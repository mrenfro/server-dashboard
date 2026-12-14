"""Quick picks shown on the Apps page. Edit freely: these only pre-fill the install forms."""

APT = [
    {"name": "nginx", "summary": "Fast web server and reverse proxy"},
    {"name": "git", "summary": "Version control"},
    {"name": "curl", "summary": "Transfer data from URLs"},
    {"name": "htop", "summary": "Interactive process viewer"},
    {"name": "btop", "summary": "Resource monitor"},
    {"name": "tmux", "summary": "Terminal multiplexer"},
    {"name": "ufw", "summary": "Simple firewall"},
    {"name": "fail2ban", "summary": "Bans IPs that brute-force SSH"},
    {"name": "unattended-upgrades", "summary": "Automatic security updates"},
    {"name": "rsync", "summary": "Fast file sync and backup"},
    {"name": "ncdu", "summary": "See what's using disk space"},
    {"name": "certbot", "summary": "Let's Encrypt certificates"},
    {"name": "python3-pip", "summary": "Python package installer"},
    {"name": "postgresql", "summary": "PostgreSQL database"},
    {"name": "mariadb-server", "summary": "MariaDB (MySQL) database"},
    {"name": "redis-server", "summary": "In-memory key-value store"},
    {"name": "wireguard", "summary": "Fast modern VPN"},
    {"name": "zip unzip", "summary": "Zip archives"},
]

SNAP = [
    {"name": "lxd", "classic": False, "summary": "System containers and VMs"},
    {"name": "microk8s", "classic": True, "summary": "Lightweight Kubernetes"},
    {"name": "certbot", "classic": True, "summary": "Let's Encrypt certificates"},
    {"name": "nextcloud", "classic": False, "summary": "Self-hosted file sync"},
    {"name": "kubectl", "classic": True, "summary": "Kubernetes command line"},
    {"name": "helm", "classic": True, "summary": "Kubernetes package manager"},
    {"name": "aws-cli", "classic": True, "summary": "Amazon Web Services CLI"},
    {"name": "node", "classic": True, "summary": "Node.js runtime"},
]

DOCKER = [
    {
        "title": "Portainer", "summary": "Web UI for Docker",
        "image": "portainer/portainer-ce:latest", "name": "portainer", "restart": "always",
        "ports": ["9443:9443"],
        "volumes": ["/var/run/docker.sock:/var/run/docker.sock", "portainer_data:/data"], "env": [],
        "url": "https://{host}:9443",
    },
    {
        "title": "Uptime Kuma", "summary": "Uptime monitoring with alerts",
        "image": "louislam/uptime-kuma:1", "name": "uptime-kuma", "restart": "unless-stopped",
        "ports": ["3001:3001"], "volumes": ["uptime-kuma:/app/data"], "env": [],
        "url": "http://{host}:3001",
    },
    {
        "title": "Nginx Proxy Manager", "summary": "Reverse proxy with free SSL",
        "image": "jc21/nginx-proxy-manager:latest", "name": "nginx-proxy-manager", "restart": "unless-stopped",
        "ports": ["80:80", "81:81", "443:443"],
        "volumes": ["npm_data:/data", "npm_letsencrypt:/etc/letsencrypt"], "env": [],
        "url": "http://{host}:81",
    },
    {
        "title": "Dozzle", "summary": "Live container logs in the browser",
        "image": "amir20/dozzle:latest", "name": "dozzle", "restart": "unless-stopped",
        "ports": ["8080:8080"], "volumes": ["/var/run/docker.sock:/var/run/docker.sock:ro"], "env": [],
        "url": "http://{host}:8080",
    },
    {
        "title": "Grafana", "summary": "Dashboards and graphs",
        "image": "grafana/grafana:latest", "name": "grafana", "restart": "unless-stopped",
        "ports": ["3000:3000"], "volumes": ["grafana_data:/var/lib/grafana"], "env": [],
        "url": "http://{host}:3000",
    },
    {
        "title": "Nginx", "summary": "Static web server",
        "image": "nginx:stable", "name": "web", "restart": "unless-stopped",
        "ports": ["8081:80"], "volumes": ["/srv/www:/usr/share/nginx/html:ro"], "env": [],
        "url": "http://{host}:8081",
    },
    {
        "title": "PostgreSQL 17", "summary": "Database (only reachable from the server itself)",
        "image": "postgres:17", "name": "postgres", "restart": "unless-stopped",
        "ports": ["127.0.0.1:5432:5432"], "volumes": ["pgdata:/var/lib/postgresql/data"],
        "env": ["POSTGRES_PASSWORD=change-me"],
    },
    {
        "title": "Redis", "summary": "Cache (only reachable from the server itself)",
        "image": "redis:7", "name": "redis", "restart": "unless-stopped",
        "ports": ["127.0.0.1:6379:6379"], "volumes": ["redis_data:/data"], "env": [],
    },
]


def as_dict() -> dict:
    return {"apt": APT, "snap": SNAP, "docker": DOCKER}
