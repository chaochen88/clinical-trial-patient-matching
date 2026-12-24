#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
set -C
{
  echo "DATA_ROOT=${1:-/srv/matching}"
  echo SITE_ORIGIN=http://localhost:8080
  for var in DB_PASSWORD PG_PASSWORD AACT_PASSWORD READER_PASSWORD ADMIN_PASSWORD COORDINATOR_PASSWORD; do
    echo "$var=$(openssl rand -hex 24)"
  done
} > .env
echo "Generated deployment/.env. Keep this file private."
