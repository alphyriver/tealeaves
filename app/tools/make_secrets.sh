#!/usr/bin/env bash
# Creates ./secrets with random values. Run once from the app folder: sudo bash tools/make_secrets.sh
# Existing files are kept. The folder is readable by the app's group (10001) only.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p secrets
rand() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }
fernet() { python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"; }
mk() { [ -s "secrets/$1" ] || { printf '%s' "$2" > "secrets/$1"; echo "created secrets/$1"; }; }
mk postgres_password "$(rand)"
mk grafana_db_password "$(rand)"
mk grafana_admin_password "$(rand)"
mk litellm_master_key "sk-$(rand)"
mk mcp_token "$(rand)"
mk pseudonym.key "$(fernet)"
mk session.key "$(fernet)"
mk admin_password "$(rand)"   # the built-in admin's password for the web pages (#6)
[ -e secrets/outside_model_api_key ] || : > secrets/outside_model_api_key   # leave empty until you choose to use an outside model
[ -e secrets/model_server_api_key ] || : > secrets/model_server_api_key   # only if your own model server needs a key
[ -e secrets/backup_age_recipient ] || : > secrets/backup_age_recipient   # the backups' age public key (docs/backups.md)
mkdir -p backups && [ "$(id -u)" != 0 ] || chown 999:999 backups   # the backup service writes here as uid 999
echo
echo "Back up secrets/pseudonym.key somewhere safe: without it the pseudonym table cannot be read."
if [ "$(id -u)" = 0 ]; then
  chgrp -R 10001 secrets && chmod 750 secrets && chmod 640 secrets/*
else
  echo "Now run: sudo chgrp -R 10001 secrets && sudo chmod 750 secrets && sudo chmod 640 secrets/*"
fi
