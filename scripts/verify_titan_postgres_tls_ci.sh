#!/usr/bin/env bash
# Install ephemeral certificate fixtures on the disposable hosted PostgreSQL only.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}:${RUNNER_ENVIRONMENT:-}" == 'true:github-hosted' ]]
test -x .titan-runtime/bin/python
db=opsblaze_titan_disposable
psql=(sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d "$db")
test "$("${psql[@]}" -qAt -c 'SELECT current_user || chr(58) || current_database()')" = "postgres:$db"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
for name in root other; do
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -sha256 -subj "/CN=OpsBlaze disposable $name" \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout "$work/$name.key" -out "$work/$name.pem"
done
openssl req -new -newkey rsa:2048 -nodes -subj '/CN=localhost' -keyout "$work/server.key" -out "$work/server.csr"
printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'subjectAltName=DNS:localhost' 'extendedKeyUsage=serverAuth' >"$work/server.ext"
openssl x509 -req -in "$work/server.csr" -CA "$work/root.pem" -CAkey "$work/root.key" -CAcreateserial \
  -days 2 -sha256 -extfile "$work/server.ext" -out "$work/server.pem"
data="$("${psql[@]}" -qAt -c 'SHOW data_directory')"
sudo install -o postgres -g postgres -m 0600 "$work/server.key" "$data/titan-fixture.key"
sudo install -o postgres -g postgres -m 0644 "$work/server.pem" "$data/titan-fixture.pem"
"${psql[@]}" -q -c "ALTER SYSTEM SET ssl_cert_file = 'titan-fixture.pem';"
"${psql[@]}" -q -c "ALTER SYSTEM SET ssl_key_file = 'titan-fixture.key';"
"${psql[@]}" -q -c 'ALTER SYSTEM SET ssl = on;'
sudo service postgresql restart

export TITAN_DISPOSABLE_NATIVE_E2E=1 OPSBLAZE_ENVIRONMENT=development OPSBLAZE_INFERENCE_MODE=local_only
export OPSBLAZE_DATABASE_URL="postgresql+asyncpg://titan_native_owner:ci-only-owner@localhost:5432/$db"
export OPSBLAZE_MONITORING_DATABASE_URL="postgresql+asyncpg://titan_native_ingest:ci-only-ingest@localhost:5432/$db"
export OPSBLAZE_TITAN_POSTGRES_TLS=verify-full OPSBLAZE_TITAN_POSTGRES_CA_FILE="$work/root.pem"
# A weaker libpq environment default must not override the explicit SSLContext.
export PGSSLMODE=disable
.titan-runtime/bin/python -I scripts/verify_titan_postgres_tls.py "$work/other.pem"
.titan-runtime/bin/python -m alembic check >&2
"${psql[@]}" -q -c 'ALTER SYSTEM SET ssl = off;'
sudo service postgresql restart
.titan-runtime/bin/python -I scripts/verify_titan_postgres_tls.py "$work/other.pem" --plain
