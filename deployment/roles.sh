#!/bin/bash
set -eu
if [ "$POSTGRES_DB" = screening ]; then
  psql -v ON_ERROR_STOP=1 -U postgres -d screening -v pwd="$APP_PASSWORD" <<'SQL'
CREATE ROLE screening LOGIN PASSWORD :'pwd';
ALTER DATABASE screening OWNER TO screening;
SQL
else
  psql -v ON_ERROR_STOP=1 -U postgres -d aact -v pwd="$APP_PASSWORD" <<'SQL'
CREATE ROLE reader LOGIN PASSWORD :'pwd';
ALTER ROLE reader SET default_transaction_read_only = on;
SQL
fi
