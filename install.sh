#!/bin/bash
set -euo pipefail

src=${1:?Usage: install.sh /path/to/tracker.py}
conf=$(realpath /etc/nginx/sites-enabled/secular)
service=/etc/systemd/system/secular-tracking.service
install -d -m 755 /opt/secular-tracking
install -m 644 "$src" /opt/secular-tracking/tracker.py

cat > "$service" <<'UNIT'
[Unit]
Description=SECULAR order tracking
After=network.target

[Service]
Type=simple
DynamicUser=yes
StateDirectory=secular-tracking
StateDirectoryMode=0700
UMask=0077
ExecStart=/usr/bin/python3 /opt/secular-tracking/tracker.py serve
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now secular-tracking
curl --retry 5 --retry-connrefused -fsS http://127.0.0.1:8765/tracking/ -o /dev/null

if ! grep -q 'location = /tracking/' "$conf"; then
    backup=$(mktemp /root/secular-nginx.XXXXXX)
    cp "$conf" "$backup"
    python3 - "$conf" <<'PY'
from pathlib import Path
import re
import sys
conf = Path(sys.argv[1])
text = conf.read_text()
servers = list(re.finditer(r"(?m)^[ \t]*server[ \t]*\{", text))
for i, match in enumerate(servers):
    end = servers[i + 1].start() if i + 1 < len(servers) else len(text)
    block = text[match.end():end]
    if re.search(r"(?m)^\s*server_name\s+secular\.online\b", block) and re.search(r"listen\s+(?:\[::\]:)?443\s+ssl", block):
        routes = """
    location = /tracking { return 301 /tracking/; }
    location = /tracking/ {
        client_max_body_size 1k;
        proxy_pass http://127.0.0.1:8765;
        proxy_read_timeout 10s;
    }
"""
        conf.write_text(text[:match.end()] + routes + text[match.end():])
        break
else:
    raise SystemExit("Expected SECULAR HTTPS virtual host was not found")
PY
    if ! nginx -t || ! systemctl reload nginx; then
        cp "$backup" "$conf"
        nginx -t && systemctl reload nginx
        exit 1
    fi
fi

cat > /usr/local/bin/secular-tracking <<'SCRIPT'
#!/bin/sh
exec /usr/bin/python3 /opt/secular-tracking/tracker.py "$@"
SCRIPT
chmod 755 /usr/local/bin/secular-tracking
curl --resolve secular.online:443:127.0.0.1 -fsS https://secular.online/tracking/ -o /dev/null
echo 'SECULAR tracking is ready'
