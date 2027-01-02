"""Who may open the web pages (#6): accounts, sessions and the rate limit on password tries.

tealeaves starts with one account, the built-in admin. Its password is the admin_password secret file, so no
password is ever typed into a setup page or stored in the database. Accounts from the sign-in provider (OIDC, see
api/oidc.py) are created on their first sign-in and wait until an admin lets them in. The built-in admin can be
turned off once an OIDC account is an admin, and turned back on from the server with
`tealeaves auth admin on`.

The single sign-on setup can also come from the deploy config (#190): TEALEAVES_OIDC_* environment variables, or
auth.oidc in config.yaml, with the environment winning. Then Settings shows it read-only, and when admin or user
groups are given, each sign-in's groups claim decides the account's access (admin, user or turned away) in place
of an admin letting accounts in one by one. A user reads every page and changes nothing but how many rows its lists show and
its own recent searches.

A session is a random token in an HttpOnly cookie. Only its SHA-256 is stored, so reading the database doesn't
let anyone sign in. Sessions last auth.session_days (7) without use and are renewed at most once an hour while
in use, so an open page doesn't write on every request. However much it is used, a session ends
auth.session_max_days (30) after sign-in (#250), so the sign-in provider's checks and groups are applied again.
A session from single sign-on ends when single sign-on is turned off.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken

from . import config as cfg, search_history

COOKIE = "tl_session"
BUILTIN = "admin"                 # the built-in admin's username
MIN_CHARACTERS = 12  # of a password. NIST SP 800-63B: at least 8, and 15 for a password used on its own; 12 here
RENEW_AFTER = timedelta(hours=1)  # a session is renewed at most this often
CONFIRMED_FOR = timedelta(minutes=10)  # how long a new sign-in counts for what asks to sign in again (#595)
WINDOW = timedelta(minutes=15)    # failed tries are counted over this window
USER_TRIES = 5                    # per username in WINDOW, then that username waits
ADDRESS_TRIES = 20                # per address in WINDOW, so one device can't try many usernames


ACCESS = ("waiting", "admin", "user", "turned_away")

# The deploy config's single sign-on setup: environment variable, config.yaml key under auth.oidc
DEPLOY_KEYS = {"issuer": "TEALEAVES_OIDC_ISSUER", "client_id": "TEALEAVES_OIDC_CLIENT_ID",
               "client_secret_file": "TEALEAVES_OIDC_CLIENT_SECRET_FILE",
               "admin_groups": "TEALEAVES_OIDC_ADMIN_GROUPS", "user_groups": "TEALEAVES_OIDC_USER_GROUPS",
               "groups_claim": "TEALEAVES_OIDC_GROUPS_CLAIM", "provider_name": "TEALEAVES_OIDC_PROVIDER_NAME"}


class AuthError(ValueError):
    """A change that isn't allowed, in words for the page."""


def _groups(value) -> list[str]:
    """A comma-separated string or a YAML list, as lowercased group names."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    return [str(g).strip().lower() for g in items if str(g).strip()]


def deploy_oidc() -> dict | None:
    """The single sign-on setup from the environment and config.yaml (environment first), or None when neither names an
    issuer. Read on each call: it is two dictionary lookups and a small file, and a changed file is picked up."""
    try:
        yaml_part = (cfg.load_yaml().get("auth") or {}).get("oidc") or {}
    except (OSError, ValueError):
        yaml_part = {}
    if not isinstance(yaml_part, dict):
        yaml_part = {}
    got = {k: (os.environ.get(env) or "").strip() or yaml_part.get(k) for k, env in DEPLOY_KEYS.items()}
    issuer = str(got["issuer"] or "").strip().rstrip("/")
    if not issuer:
        return None
    return {"issuer": issuer, "client_id": str(got["client_id"] or "").strip(),
            "client_secret_file": str(got["client_secret_file"] or "").strip(),
            "admin_groups": _groups(got["admin_groups"]), "user_groups": _groups(got["user_groups"]),
            "groups_claim": str(got["groups_claim"] or "groups").strip(),
            "provider_name": str(got["provider_name"] or "").strip()[:40]}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def session_days(c: cfg.Config) -> int:
    try:
        return max(1, int(c.get("auth.session_days") or 7))
    except (TypeError, ValueError):
        return 7


def session_max_days(c: cfg.Config) -> int:
    """How long a session lasts from sign-in however much it is used (#250): at least session_days."""
    try:
        return max(session_days(c), int(c.get("auth.session_max_days") or 30))
    except (TypeError, ValueError):
        return max(session_days(c), 30)


# ---------------------------------------------------------------- accounts

def ensure_builtin(conn) -> None:
    """The built-in admin, and the sign-in setup's one row, exist from the first start."""
    conn.execute("INSERT INTO auth_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    conn.execute("""INSERT INTO accounts (provider, subject, username, access, decided_at)
                    VALUES ('builtin', %s, %s, 'admin', now()) ON CONFLICT (provider, subject) DO NOTHING""",
                 (BUILTIN, BUILTIN))


def _account(row) -> dict | None:
    if not row:
        return None
    return {"id": row[0], "provider": row[1], "username": row[2], "access": row[3]}


def accounts(conn) -> list[dict]:
    """Every account: the built-in admin first, then admins, users, those waiting, and those turned away."""
    rows = conn.execute(
        """SELECT id, provider, username, access, created_at, decided_at, last_sign_in_at, from_groups FROM accounts
           ORDER BY provider <> 'builtin', array_position(ARRAY['admin', 'user', 'waiting', 'turned_away'], access),
                    lower(username), id""").fetchall()
    return [{"id": r[0], "provider": r[1], "username": r[2], "access": r[3], "created_at": r[4],
             "decided_at": r[5], "last_sign_in_at": r[6], "from_groups": r[7]} for r in rows]


def find(conn, who: str) -> dict | None:
    """An account by id or by username (OIDC accounts first, since the built-in one is always 'admin')."""
    if who.isdigit():
        row = conn.execute("SELECT id, provider, username, access FROM accounts WHERE id = %s", (int(who),)).fetchone()
    else:
        row = conn.execute("""SELECT id, provider, username, access FROM accounts WHERE lower(username) = lower(%s)
                              ORDER BY provider = 'builtin', id LIMIT 1""", (who,)).fetchone()
    return _account(row)


def oidc_admins(conn) -> int:
    return conn.execute("SELECT count(*) FROM accounts WHERE provider = 'oidc' AND access = 'admin'").fetchone()[0]


def _out(conn, account_ids: list[int]) -> None:
    """Accounts that can't sign in from now on: their sessions end, and their recent searches go (#295), as they couldn't clear
    those themselves any more. The accounts are locked first, so that a search under way is waited for and keeps nothing after."""
    conn.execute("SELECT 1 FROM accounts WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (account_ids,))
    conn.execute("DELETE FROM auth_sessions WHERE account_id = ANY(%s)", (account_ids,))
    search_history.clear(conn, *account_ids)
    search_history.signed_out(conn, *account_ids)


def decide(conn, account_id: int, access: str) -> dict:
    """Let an OIDC account in, as an admin or a user, or turn it away. Turning away ends its sessions."""
    if access not in ("admin", "user", "turned_away"):
        raise AuthError("Choose Make admin, Make user or Turn away.")
    acc = _account(conn.execute("SELECT id, provider, username, access FROM accounts WHERE id = %s",
                                (account_id,)).fetchone())
    if acc is None:
        raise AuthError("That account no longer exists.")
    if acc["provider"] == "builtin":
        raise AuthError("The built-in admin is turned on or off under Built-in admin.")
    if oidc_config(conn)["by_groups"]:
        raise AuthError("Groups in the sign-in provider decide each account's access, so change its groups there.")
    if access != "admin" and acc["access"] == "admin" and oidc_admins(conn) == 1 and not builtin_on(conn):
        raise AuthError(f"{acc['username']} is the only admin. Turn the built-in admin on before changing that.")
    conn.execute("UPDATE accounts SET access = %s, decided_at = now() WHERE id = %s", (access, account_id))
    if access == "turned_away":
        _out(conn, [account_id])
    return {**acc, "access": access}


def oidc_account(conn, subject: str, username: str, access: str | None = None) -> dict:
    """The account for a user of the sign-in provider. Without access it is created as waiting on its first sign-in and keeps
    what an admin chose. With access (from its groups, #190) that is set at every sign-in."""
    if access is None:
        row = conn.execute(
            """INSERT INTO accounts (provider, subject, username) VALUES ('oidc', %s, %s)
               ON CONFLICT (provider, subject) DO UPDATE SET username = EXCLUDED.username
               RETURNING id, provider, username, access""", (subject, username)).fetchone()
        return _account(row)
    if access not in ACCESS:
        raise AuthError("Unknown access.")
    row = conn.execute(
        """INSERT INTO accounts (provider, subject, username, access, from_groups, decided_at)
           VALUES ('oidc', %s, %s, %s, true, now())
           ON CONFLICT (provider, subject) DO UPDATE SET username = EXCLUDED.username, access = EXCLUDED.access,
               from_groups = true,
               decided_at = CASE WHEN accounts.access = EXCLUDED.access THEN accounts.decided_at ELSE now() END
           RETURNING id, provider, username, access""", (subject, username, access)).fetchone()
    if access == "turned_away":
        _out(conn, [row[0]])
    return _account(row)


def turn_away_subject(conn, subject: str) -> None:
    """An existing OIDC account whose groups no longer let it in (#190): turned away, its sessions ended.
    Nobody new is added for a sign-in that isn't allowed."""
    ids = [r[0] for r in conn.execute(
        """UPDATE accounts SET access = 'turned_away', from_groups = true, decided_at = now()
           WHERE provider = 'oidc' AND subject = %s AND access <> 'turned_away' RETURNING id""", (subject,))]
    if ids:
        _out(conn, ids)


# ---------------------------------------------------------------- the built-in admin

def builtin_on(conn) -> bool:
    row = conn.execute("SELECT builtin_enabled FROM auth_config WHERE id = 1").fetchone()
    return True if row is None else bool(row[0])


def _config_row(conn) -> None:
    """The setup's one row, before a change to it (a database emptied by hand has none: the defaults apply)."""
    conn.execute("INSERT INTO auth_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING")


def builtin_password() -> str | None:
    """The admin_password secret, if it is long enough to use."""
    pw = cfg.read_secret("admin_password", required=False)
    return pw if pw and len(pw) >= MIN_CHARACTERS else None


def set_builtin(conn, on: bool) -> None:
    """Turn the built-in admin on or off. Off needs an OIDC account that is an admin, so nobody is locked out;
    it also ends the built-in admin's sessions."""
    if not on and oidc_admins(conn) == 0:
        raise AuthError("First make an account from single sign-on an admin, so someone can still sign in.")
    _config_row(conn)
    conn.execute("UPDATE auth_config SET builtin_enabled = %s, updated_at = now() WHERE id = 1", (on,))
    if not on:
        _out(conn, [r[0] for r in conn.execute("SELECT id FROM accounts WHERE provider = 'builtin'")])


def _tries(conn, key: str) -> tuple[int, datetime | None]:
    row = conn.execute("SELECT count(*), min(at) FROM auth_failures WHERE key = %s AND at > %s",
                       (key, _now() - WINDOW)).fetchone()
    return row[0], row[1]


def _in_turn(conn, *keys: str) -> None:
    """Wait for the tries at these keys that are under way, until this transaction ends: tries sent at once are counted one by one.
    The locks are always taken in the order of the kinds, so that no two wait for each other."""
    for kind, key in enumerate(keys):
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, %s))", (f"auth_failures {key}", kind))


def use_try(conn, key: str, limit: int) -> datetime | None:
    """Count one try at key (such as the Telegram login steps), in the same table as failed sign-ins. If limit
    tries were already used in WINDOW, count nothing and return when the next one opens."""
    _in_turn(conn, key)
    n, first = _tries(conn, key)
    if n >= limit and first is not None:
        return first + WINDOW
    conn.execute("DELETE FROM auth_failures WHERE at < now() - interval '1 day'")
    conn.execute("INSERT INTO auth_failures (key) VALUES (%s)", (key,))
    return None


def locked_until(conn, username: str, address: str) -> datetime | None:
    """When password sign-in opens again for this username or address, if either has used up its tries."""
    until = None
    for key, limit in ((f"user:{username.strip().lower()}", USER_TRIES), (f"ip:{address}", ADDRESS_TRIES)):
        n, first = _tries(conn, key)
        if n >= limit and first is not None:
            until = max(until or first + WINDOW, first + WINDOW)
    return until


def check_password(conn, username: str, password: str, address: str) -> tuple[str, dict | datetime | None]:
    """Try a password sign-in. Returns ("ok", account), ("locked", until), ("off", None) or ("wrong", None).
    The answer never says whether the username or the password was wrong."""
    if not builtin_on(conn):
        return "off", None
    _in_turn(conn, f"user:{username.strip().lower()}", f"ip:{address}")
    until = locked_until(conn, username, address)
    if until:
        return "locked", until
    secret = builtin_password()
    given_user = hmac.compare_digest(username.strip().lower().encode(), BUILTIN.encode())
    given_pw = secret is not None and hmac.compare_digest(password.encode(), secret.encode())
    if given_user and given_pw:
        conn.execute("DELETE FROM auth_failures WHERE key IN (%s, %s)", (f"user:{BUILTIN}", f"ip:{address}"))
        row = conn.execute("""SELECT id, provider, username, access FROM accounts
                              WHERE provider = 'builtin' AND subject = %s""", (BUILTIN,)).fetchone()
        return "ok", _account(row)
    conn.execute("DELETE FROM auth_failures WHERE at < now() - interval '1 day'")
    conn.execute("INSERT INTO auth_failures (key) VALUES (%s), (%s)",
                 (f"user:{username.strip().lower()[:100]}", f"ip:{address}"))
    return "wrong", None


# ---------------------------------------------------------------- sessions

def start_session(conn, account_id: int, device: str | None = None, days: int = 7) -> str:
    conn.execute("DELETE FROM auth_sessions WHERE expires_at < now()")  # ended sessions go as new ones start (#252)
    token = secrets.token_urlsafe(32)
    conn.execute("""INSERT INTO auth_sessions (token_hash, account_id, expires_at, device)
                    VALUES (%s, %s, %s, %s)""", (_hash(token), account_id, _now() + timedelta(days=days),
                                                 (device or "")[:200] or None))
    conn.execute("UPDATE accounts SET last_sign_in_at = now() WHERE id = %s", (account_id,))
    return token


def session(conn, token: str | None, days: int = 7, max_days: int = 30) -> tuple[dict | None, bool]:
    """(the session's account, whether the session was renewed just now). An expired session, one older than
    max_days, or one whose account is turned away, is the built-in admin while it is off, or is from single sign-on
    while that is off (#250), is no session."""
    if not token:
        return None, False
    row = conn.execute(
        """SELECT s.id, s.last_seen_at, a.id, a.provider, a.username, a.access, c.builtin_enabled, c.oidc_enabled, a.list_rows
           FROM auth_sessions s JOIN accounts a ON a.id = s.account_id LEFT JOIN auth_config c ON c.id = 1
           WHERE s.token_hash = %s AND s.expires_at > now() AND s.created_at > now() - make_interval(days => %s)""",
        (_hash(token), max_days)).fetchone()
    if not row or row[5] == "turned_away" or (row[3] == "builtin" and row[6] is False):
        return None, False
    if row[3] == "oidc" and not row[7] and not deploy_oidc():  # the deploy config turns it on without the column
        return None, False
    renewed = row[1] < _now() - RENEW_AFTER
    if renewed:
        conn.execute("UPDATE auth_sessions SET last_seen_at = now(), expires_at = %s WHERE id = %s",
                     (_now() + timedelta(days=days), row[0]))
    return {"id": row[2], "provider": row[3], "username": row[4], "access": row[5], "session_id": row[0], "rows": row[8]}, renewed


def keep_rows(conn, account_id: int, rows: int) -> None:
    """How many rows this account's long lists show from now on (#600)."""
    conn.execute("UPDATE accounts SET list_rows = %s WHERE id = %s", (rows, account_id))


def confirm_session(conn, token: str | None, subject: str, at: float) -> bool:
    """Someone signed in with single sign-on again at this time, for what asks for that (#595). It counts only for the session in
    this browser, and only when that is the same user's."""
    return bool(token) and conn.execute(
        """UPDATE auth_sessions s SET confirmed_at = to_timestamp(%s) FROM accounts a
           WHERE s.token_hash = %s AND a.id = s.account_id AND a.provider = 'oidc' AND a.subject = %s
             AND s.expires_at > now()""", (at, _hash(token), subject)).rowcount == 1


def confirmed(conn, session_id: int | None) -> bool:
    """Whether this session's user signed in again within CONFIRMED_FOR."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM auth_sessions WHERE id = %s AND confirmed_at > now() - %s)",
                        (session_id, CONFIRMED_FOR)).fetchone()[0]


def end_session(conn, token: str | None) -> None:
    if token:
        ended = conn.execute("DELETE FROM auth_sessions WHERE token_hash = %s RETURNING account_id", (_hash(token),)).fetchone()
        if ended:
            search_history.signed_out(conn, ended[0])


def end_other_sessions(conn, account_id: int, keep_token: str | None) -> int:
    """Sign an account out everywhere but this device."""
    return conn.execute("DELETE FROM auth_sessions WHERE account_id = %s AND token_hash <> %s",
                        (account_id, _hash(keep_token or ""))).rowcount


def sessions_of(conn, account_id: int) -> list[dict]:
    rows = conn.execute("""SELECT id, created_at, last_seen_at, device FROM auth_sessions
                           WHERE account_id = %s AND expires_at > now() ORDER BY last_seen_at DESC""",
                        (account_id,)).fetchall()
    return [{"id": r[0], "created_at": r[1], "last_seen_at": r[2], "device": r[3]} for r in rows]


# ---------------------------------------------------------------- the single sign-on setup

def _fernet() -> Fernet:
    return Fernet(cfg.read_secret("session.key").encode())


def oidc_config(conn) -> dict:
    """The single sign-on setup in use: the deploy config's when it names an issuer (#190), else the one saved in
    Settings."""
    row = conn.execute("""SELECT oidc_enabled, issuer, client_id, client_secret_enc, allow_kind, allow_value,
                                 builtin_enabled, last_test FROM auth_config WHERE id = 1""").fetchone() \
        or (False, "", "", None, "group", "", True, None)
    d = deploy_oidc()
    from_file = bool(file_secret(d))
    out = {"enabled": row[0], "issuer": row[1], "client_id": row[2], "has_secret": from_file or bool(row[3]),
           "secret_from_file": from_file, "secret_hint": _hint(conn) if (from_file or row[3]) else "",
           "allow_kind": row[4], "allow_value": row[5], "builtin_enabled": row[6], "last_test": row[7],
           "from_deploy": False, "admin_groups": [], "user_groups": [], "groups_claim": "groups",
           "by_groups": False, "provider_name": ""}
    if d:
        out.update({"enabled": True, "issuer": d["issuer"], "client_id": d["client_id"], "from_deploy": True,
                    "admin_groups": d["admin_groups"], "user_groups": d["user_groups"],
                    "groups_claim": d["groups_claim"], "provider_name": d["provider_name"],
                    "by_groups": bool(d["admin_groups"] or d["user_groups"]),
                    "has_secret": from_file, "secret_hint": _hint(conn) if from_file else ""})
    return out


def file_secret(d: dict | None) -> str | None:
    """The client secret from a file: the deploy config's TEALEAVES_OIDC_CLIENT_SECRET_FILE, else
    secrets/oidc_client_secret."""
    if d and d["client_secret_file"]:
        try:
            return open(d["client_secret_file"]).read().strip() or None
        except OSError:
            return None
    return cfg.read_secret("oidc_client_secret", required=False)


def client_secret(conn) -> str | None:
    """The secret from a file (see file_secret), else the one entered in Settings. A deploy config with no
    file means a public client, so a secret saved in Settings earlier isn't used with it."""
    d = deploy_oidc()
    s = file_secret(d)
    if s or d:
        return s
    row = conn.execute("SELECT client_secret_enc FROM auth_config WHERE id = 1").fetchone()
    enc = row[0] if row else None
    if not enc:
        return None
    try:
        return _fernet().decrypt(enc.encode()).decode()
    except InvalidToken:
        return None  # session.key was replaced; the page asks for the secret again


def _hint(conn) -> str:
    s = client_secret(conn)
    return s[-4:] if s and len(s) >= 12 else ""


def save_oidc(conn, *, enabled: bool, issuer: str, client_id: str, allow_kind: str, allow_value: str,
              secret: str | None = None) -> None:
    if deploy_oidc():
        raise AuthError("The sign-in setup comes from the server's deploy config, so it is changed there.")
    issuer = issuer.strip().rstrip("/")
    if issuer and not issuer.startswith("https://") and not issuer.startswith("http://localhost"):
        raise AuthError("The issuer URL has to start with https://.")
    if allow_kind not in ("group", "user"):
        raise AuthError("Choose a group or one user.")
    if enabled and not (issuer and client_id.strip() and allow_value.strip()):
        raise AuthError("Fill in the issuer URL, the client ID and who may sign in before turning single sign-on on.")
    _config_row(conn)
    conn.execute("""UPDATE auth_config SET oidc_enabled = %s, issuer = %s, client_id = %s, allow_kind = %s,
                    allow_value = %s, updated_at = now() WHERE id = 1""",
                 (enabled, issuer, client_id.strip(), allow_kind, allow_value.strip()))
    if not enabled:  # turned off: its sessions end now, as the built-in admin's do when that is turned off (#250)
        _out(conn, [r[0] for r in conn.execute("SELECT id FROM accounts WHERE provider = 'oidc'")])
    if secret:
        conn.execute("UPDATE auth_config SET client_secret_enc = %s WHERE id = 1",
                     (_fernet().encrypt(secret.strip().encode()).decode(),))


def record_test(conn, ok: bool, username: str | None, reason: str) -> None:
    import json
    _config_row(conn)
    conn.execute("UPDATE auth_config SET last_test = %s WHERE id = 1",
                 (json.dumps({"ok": ok, "at": _now().isoformat(), "username": username, "reason": reason}),))
