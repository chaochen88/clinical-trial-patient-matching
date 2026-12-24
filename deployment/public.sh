#!/bin/bash
# Configure public HTTPS only after local validation.
set -euo pipefail
cd "$(dirname "$0")"
host=${1:?public IPv4 or DNS hostname}
[[ "$host" =~ ^[A-Za-z0-9.-]+$ ]]
file=Caddyfile
if [[ "$host" =~ ^[0-9.]+$ ]]; then file=Caddyfile.ip; fi
sed -i -E '/^(SITE|SITE_ORIGIN|BIND|HTTP_PORT|HTTPS_PORT|CADDY_CONFIG)=/d' .env
cat >>.env <<EOF
SITE=$host
SITE_ORIGIN=https://$host
BIND=0.0.0.0
HTTP_PORT=80
HTTPS_PORT=443
CADDY_CONFIG=$file
EOF
docker compose up -d --no-build
