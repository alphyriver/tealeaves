#!/usr/bin/env bash
# Nightly encrypted backups of the tealeaves database (#4), for the backup service in docker-compose.yml.
#
#   tealeaves-backup.sh run     every night at BACKUP_AT (24-hour, in TZ), back up once; runs until stopped
#   tealeaves-backup.sh once    back up now, once
#
# A backup is `pg_dump -Fc` (zstd inside) piped through age to the public key in BACKUP_RECIPIENT_FILE, written to
# BACKUP_DIR/daily. The private key never comes near the server: only the public key is here, so a backup can be made
# but not read back on this machine. One backup every seven days is also kept in BACKUP_DIR/weekly, as a hard link to
# the daily file, so it costs no extra writes. Two backups never run at once (a lock in BACKUP_DIR), and a run that
# was stopped halfway leaves a .part file that the next run deletes. The newest BACKUP_KEEP_DAILY daily and
# BACKUP_KEEP_WEEKLY weekly files are kept and older ones deleted. Each backup is a row in the backups table (start,
# end, size, or why it failed) for the Status page. docs/guides/backups.md says how to make the key and how to restore.
set -Eeuo pipefail

BACKUP_DIR=${BACKUP_DIR:-/backups}
AT=${BACKUP_AT:-02:30}
MODE=${1:-run}
KEEP_DAILY=${BACKUP_KEEP_DAILY:-7}
KEEP_WEEKLY=${BACKUP_KEEP_WEEKLY:-4}
RECIPIENT=${BACKUP_RECIPIENT_FILE:-/run/secrets/tealeaves/backup_age_recipient}
export PGHOST=${PGHOST:-postgres} PGPORT=${PGPORT:-5432} PGUSER=${PGUSER:-tealeaves} PGDATABASE=${PGDATABASE:-tealeaves}
if [ -n "${POSTGRES_PASSWORD_FILE:-}" ]; then PGPASSWORD=$(cat "$POSTGRES_PASSWORD_FILE"); export PGPASSWORD; fi

say() { echo "tealeaves backup: $*" >&2; }
sql() { psql -XAtq -v ON_ERROR_STOP=1 "$@"; }

# The row for this backup; none if the table isn't there yet (the app's first start creates it).
start_row() { sql -c "INSERT INTO backups (status) VALUES ('running') RETURNING id" 2>/dev/null || true; }
finish_row() {  # $1 row, $2 status, $3 file, $4 bytes, $5 error
  [ -n "$1" ] || return 0
  sql -v id="$1" -v status="$2" -v file="$3" -v bytes="${4:-0}" -v error="$5" <<'SQL' || say "could not record the backup"
UPDATE backups SET status = :'status', finished_at = now(), file = NULLIF(:'file', ''),
       bytes = NULLIF(:'bytes', '0')::bigint, error = NULLIF(:'error', '') WHERE id = :'id';
SQL
}

prune() {  # $1 folder, $2 how many to keep
  local old
  mapfile -t old < <(find "$1" -maxdepth 1 -name 'tealeaves-*.dump.age' -printf '%f\n' | sort -r | tail -n "+$(($2 + 1))")
  for f in "${old[@]}"; do rm -f -- "$1/$f"; done
}

once() (  # in a subshell, so the lock goes with it: the service that runs every night would keep it until the next one
  umask 077
  mkdir -p "$BACKUP_DIR/daily" "$BACKUP_DIR/weekly"
  exec 9>"$BACKUP_DIR/.lock"
  flock -n 9 || { say "another backup is running, so this one doesn't"; return 1; }
  find "$BACKUP_DIR/daily" -maxdepth 1 -name '.tealeaves-*.dump.age.part' -delete   # left by a run that was stopped
  local row name part status=0 bytes
  row=$(start_row)
  if [ ! -s "$RECIPIENT" ]; then
    say "no age public key, so nothing was backed up: set BACKUP_AGE_RECIPIENT in .env, or the file" \
      "secrets/backup_age_recipient (docs/guides/backups.md says how to make one)"
    finish_row "$row" failed "" 0 "no age public key; set BACKUP_AGE_RECIPIENT in .env, or the file secrets/backup_age_recipient"
    return 1
  fi
  name="tealeaves-$(date +%Y-%m-%d-%H%M%S).dump.age"
  part="$BACKUP_DIR/daily/.$name.part"
  pg_dump -Fc --compress=zstd:3 | age -R "$RECIPIENT" -o "$part" || status=$?
  if [ "$status" != 0 ] || [ ! -s "$part" ]; then
    rm -f -- "$part"
    if grep -q '^age1pq1' "$RECIPIENT"; then   # age 1.4 makes these by default; this image's age 1.1.1 can't use them
      say "the public key in $RECIPIENT is a post-quantum one, which this image's age can't encrypt to: make a key" \
        "with age-keygen -pq=false (docs/guides/backups.md)"
      finish_row "$row" failed "" 0 "the public key is a post-quantum one; make a new key with age-keygen -pq=false"
      return 1
    fi
    say "the backup failed (exit $status)"
    finish_row "$row" failed "" 0 "pg_dump or age stopped with exit $status"
    return 1
  fi
  mv -- "$part" "$BACKUP_DIR/daily/$name"
  # A weekly copy when the newest one is six days old or more: one every seven days, counted from the first.
  if [ -z "$(find "$BACKUP_DIR/weekly" -maxdepth 1 -name 'tealeaves-*.dump.age' -mtime -6 -print -quit)" ]; then
    ln -f -- "$BACKUP_DIR/daily/$name" "$BACKUP_DIR/weekly/$name"
  fi
  prune "$BACKUP_DIR/daily" "$KEEP_DAILY"
  prune "$BACKUP_DIR/weekly" "$KEEP_WEEKLY"
  bytes=$(stat -c %s "$BACKUP_DIR/daily/$name")
  finish_row "$row" done "$name" "$bytes" ""
  say "backed up to $name ($bytes bytes)"
)

# When this service runs, for Settings. Its clock is TZ as this container reads it, which can differ from the app's and
# from what the app would make of the same name, so it says the moment of its next run, and how far its clock is from
# UTC then and half a year on. Tried again until it is kept, since on a first start the app may still be making the
# tables. Said again after every night, so that Settings can tell when this service is gone.
record_schedule() { until tell "" "$1"; do sleep 30; done; }
tell() {  # $1 what stops this service, or nothing; $2 its next run, in seconds since 1970
  local next=${2:-0}
  sql -v at="$AT" -v tz="${TZ:-UTC}" -v problem="$1" -v next="$next" -v known="$(zone_known && echo true || echo false)" \
    -v then="$(date -d "@$next" +%z)" -v later="$(date -d "@$((next + 182 * 86400))" +%z)" 2>/dev/null <<'SQL'
INSERT INTO settings (key, value, source)
VALUES ('state.backup_schedule',
        jsonb_strip_nulls(jsonb_build_object('at', :'at', 'tz', :'tz', 'problem', NULLIF(:'problem', ''), 'next', :'next'::bigint,
                                             'known', :'known'::boolean, 'offsets', jsonb_build_array(:'then', :'later'))), 'state')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();
SQL
}
# Whether this container knows the time zone in TZ: a zone it has a file for, or one that gives its own hours (SGT-8). For
# any other, date uses UTC without a word.
zone_known() {
  local tz=${TZ:-UTC}
  [ -f "/usr/share/zoneinfo/${tz#:}" ] || [[ "$tz" =~ ^(<[^>]+>|[A-Za-z]{3,})[+-]?[0-9] ]]
}
# A setting this service can't use: say so in the log and, for Settings, in place of the schedule kept before. A one-off
# backup only says it: the service that runs every night can be another container, with settings of its own.
refuse() { say "$1"; [ "$MODE" != run ] || tell "$1" || true; exit 1; }

# When $1 (today, tomorrow) is at $AT. On the night the clocks go forward that time can be missing, which date refuses:
# then it is as long before or after noon as on any other day, so an hour off, and never a night without a backup.
moment() {
  date -d "$1 $AT" +%s 2>/dev/null && return
  local h=${AT%:*} m=${AT#*:}
  echo $(($(date -d "$1 12:00" +%s) + (10#$h * 60 + 10#$m - 720) * 60))
}

run() {
  [[ "$AT" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || refuse "BACKUP_AT must be HH:MM, not $AT"
  say "backing up every night at $AT ($(date +%Z))"
  local now next recorder=
  while true; do
    now=$(date +%s)
    next=$(moment today)
    [ "$next" -gt "$now" ] || next=$(moment tomorrow)
    [ -z "$recorder" ] || kill "$recorder" 2>/dev/null || true   # last night's, if it never got through
    record_schedule "$next" 9>&- & recorder=$!   # without the lock that once took, which it would keep
    sleep $((next - now))
    once || true   # a failed night is recorded; the next night tries again
  done
}

# Checked before anything runs: prune deletes what is over these, so 0 daily or a word would delete every copy.
[[ "$KEEP_DAILY" =~ ^[1-9][0-9]{0,3}$ ]] || refuse "BACKUP_KEEP_DAILY must be a whole number from 1, not $KEEP_DAILY"
[[ "$KEEP_WEEKLY" =~ ^(0|[1-9][0-9]{0,3})$ ]] || refuse "BACKUP_KEEP_WEEKLY must be a whole number, not $KEEP_WEEKLY"

case "$MODE" in
  run) run ;;
  once) once ;;
  *) say "usage: tealeaves-backup.sh [run|once]"; exit 2 ;;
esac
