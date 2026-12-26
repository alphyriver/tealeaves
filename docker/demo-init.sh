#!/bin/sh
# The demo's one-off step (docker-compose.demo.yml): make the keys the app needs, set up the database, and load the demo
# data the first time. The demo seed empties the database before it loads, so it only runs while the database holds
# no people; a database that already has some is left exactly as it is.
set -eu

mkdir -p "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"
umask 077
for name in pseudonym.key session.key; do
  if [ ! -s "$SECRETS_DIR/$name" ]; then
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" > "$SECRETS_DIR/$name"
    echo "made $name"
  fi
done
if [ ! -s "$SECRETS_DIR/admin_password" ]; then   # the built-in admin's password (#6)
  python -c "import secrets; print(secrets.token_urlsafe(18))" > "$SECRETS_DIR/admin_password"
  echo "made admin_password"
fi

python -m tealeaves migrate

people=$(python -c "from tealeaves import db; c = db.connect(); print(c.execute('SELECT count(*) FROM persons').fetchone()[0])")
if [ "$people" -eq 0 ]; then
  echo "loading the demo data (invented people only)"
  python -m e2e.seed > /dev/null
  echo "demo data loaded"
else
  echo "the database already holds $people people, so the demo data was left as it is"
fi
