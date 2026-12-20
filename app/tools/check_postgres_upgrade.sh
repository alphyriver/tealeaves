#!/usr/bin/env bash
# End-to-end check of tools/upgrade_postgres.sh on synthetic data, for CI and for trying it before a real upgrade:
# fills a Postgres 16 volume (migrations, a synthetic export, embeddings for the hnsw index), runs the upgrade,
# then starts Postgres 19 on the copy and checks that the app connects with its password, finds nothing left to
# migrate, and sees the same data. Needs docker and the app installed (pip install ".[test]"). Run from the app folder.
set -euo pipefail
cd "$(dirname "$0")/.."

RUN=tlcheck$$
WORK=$(mktemp -d)
OLD_VOL=${RUN}_pgdata
NEW_VOL=${RUN}_pgdata19
PORT=${PORT:-55432}
cleanup() {
  docker rm -f "$RUN-old" "$RUN-new" >/dev/null 2>&1 || true
  docker volume rm -f "$OLD_VOL" "$NEW_VOL" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

mkdir -p "$WORK/secrets" "$WORK/backups"
python3 -c "import secrets; print(secrets.token_urlsafe(24), end='')" > "$WORK/secrets/postgres_password"
chmod 644 "$WORK/secrets/postgres_password"
PW=$(cat "$WORK/secrets/postgres_password")
export DATABASE_URL="postgresql://tealeaves:$PW@127.0.0.1:$PORT/tealeaves"

wait_ready() { for _ in $(seq 1 90); do docker exec "$1" pg_isready -h 127.0.0.1 -U tealeaves -d tealeaves -q 2>/dev/null && return; sleep 1; done; exit 1; }  # TCP: see upgrade_postgres.sh
counts() { python3 - <<'EOF'
from tealeaves import db
with db.connect() as c:
    print({t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
           for t in ("persons", "chats", "messages", "embeddings", "schema_migrations")})
EOF
}

echo "== Postgres 16 with synthetic data"
docker volume create "$OLD_VOL" >/dev/null
docker run -d --name "$RUN-old" -p "127.0.0.1:$PORT:5432" -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves \
  -e POSTGRES_PASSWORD="$PW" -v "$OLD_VOL:/var/lib/postgresql/data" pgvector/pgvector:0.8.7-pg16 >/dev/null
wait_ready "$RUN-old"
python3 -m tealeaves migrate
python3 -m tealeaves synth --out "$WORK/synthetic.json" >/dev/null
python3 -m tealeaves import-file "$WORK/synthetic.json" >/dev/null
python3 - <<'EOF'
import random
from tealeaves import db
with db.connect() as c:
    ids = [r[0] for r in c.execute("SELECT id FROM messages ORDER BY id LIMIT 200")]
    for i in ids:
        vec = "[" + ",".join(f"{random.random():.4f}" for _ in range(1024)) + "]"
        c.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', %s, 'check', %s)", (i, vec))
    c.commit()
EOF
BEFORE=$(counts); echo "$BEFORE"
docker stop "$RUN-old" >/dev/null && docker rm "$RUN-old" >/dev/null

echo "== Upgrade"
OLD_DATA="$OLD_VOL" NEW_DATA="$NEW_VOL" SECRETS="$WORK/secrets" BACKUPS="$WORK/backups" bash tools/upgrade_postgres.sh

echo "== Postgres 19 on the copy"
docker run -d --name "$RUN-new" -p "127.0.0.1:$PORT:5432" -e POSTGRES_DB=tealeaves -e POSTGRES_USER=tealeaves \
  -e POSTGRES_PASSWORD_FILE=/run/secrets/tealeaves/postgres_password -v "$NEW_VOL:/var/lib/postgresql" \
  -v "$WORK/secrets:/run/secrets/tealeaves:ro" pgvector/pgvector:0.8.7-pg19 >/dev/null
wait_ready "$RUN-new"
python3 -m tealeaves migrate
AFTER=$(counts); echo "$AFTER"
[ "$BEFORE" = "$AFTER" ] || { echo "data differs after the upgrade"; exit 1; }
[ "$(docker exec "$RUN-new" psql -U tealeaves -d tealeaves -XAtc "SELECT count(*) FROM pg_roles WHERE rolname = 'grafana_ro'")" = 1 ] \
  || { echo "the grafana_ro role is missing"; exit 1; }
[ "$(docker exec "$RUN-new" psql -U tealeaves -d tealeaves -XAtc "SHOW server_version_num" | cut -c1-2)" = 19 ]
echo "Upgrade check passed: same data on Postgres 19, the app connects and migrations are up to date."
