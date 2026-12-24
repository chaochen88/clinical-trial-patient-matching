#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
root=$(sed -n 's/^DATA_ROOT=//p' .env)
[[ "$root" = /* && "$root" != / ]]
dc() { docker compose --env-file .env -f compose.yml "$@"; }
prepare() {
  sudo install -d -m 750 -o 10001 -g 10001 "$root/data" "$root/cache"
  dc up -d --wait db aact
}
grant_reader() {
  dc exec -T aact psql -U postgres -d aact -v ON_ERROR_STOP=1 -c 'GRANT USAGE ON SCHEMA ctgov TO reader; GRANT SELECT ON ctgov.studies,ctgov.eligibilities TO reader;'
}
case "${1:-}" in
  prepare) prepare ;;
  import)
    test -s "$2"
    dc exec -T aact pg_restore -U postgres --exit-on-error --no-owner --no-acl -d aact < "$2"
    grant_reader ;;
  backup)
    dir="${2:?absolute backup directory required}"
    [[ "$dir" = /* ]]
    mkdir -m 700 "$dir"
    dc stop api worker
    trap 'dc start worker api' EXIT
    dc exec -T db pg_dump -U postgres -Fc screening > "$dir/screening.dump"
    dc exec -T aact pg_dump -U postgres -Fc aact > "$dir/aact.dump"
    sudo tar -C "$root" -czf - data > "$dir/data.tar.gz"
    (cd "$dir" && sha256sum *.dump data.tar.gz > SHA256SUMS)
    dc start worker api
    trap - EXIT
    if [[ -n "${S3_BACKUP_URI:-}" ]]; then
      aws s3 cp --recursive "$dir" "$S3_BACKUP_URI/$(basename "$dir")/" --sse AES256
    fi ;;
  restore)
    dir="${2:?absolute backup directory required}"
    [[ "$dir" = /* ]]
    (cd "$dir" && sha256sum -c SHA256SUMS)
    sudo test ! -e "$root/db"
    sudo test ! -e "$root/aact"
    sudo test ! -e "$root/data"
    prepare
    dc exec -T db pg_restore -U postgres --role=screening --exit-on-error --no-owner --no-acl -d screening < "$dir/screening.dump"
    dc exec -T aact pg_restore -U postgres --exit-on-error --no-owner --no-acl -d aact < "$dir/aact.dump"
    grant_reader
    sudo tar -C "$root" -xzf "$dir/data.tar.gz"
    sudo chown -R 10001:10001 "$root/data" ;;
  check)
    dc ps
    df -h "$root"
    dc exec -T api python -c 'import os,base64,urllib.request as u
auth=base64.b64encode(("admin:"+os.environ["ADMIN_PASSWORD"]).encode()).decode()
print(u.urlopen(u.Request("http://localhost:8010/ready",headers={"Authorization":"Basic "+auth}),timeout=15).read())'
    dc exec -T db psql -U postgres -d screening -c 'SELECT status, count(*),max(heartbeat) FROM screening.coordinator_jobs GROUP BY status; SELECT * FROM screening.daily_usage WHERE day=current_date;' ;;
  *) echo "Use prepare, import, backup, restore or check" >&2; exit 2 ;;
esac
