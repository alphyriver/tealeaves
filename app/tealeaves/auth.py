"""Who may open the web pages (#6): accounts, sessions and the rate limit on password tries.

tealeaves starts with one account, the built-in admin. Its password is the admin_password secret file, so no
password is ever typed into a setup page or stored in the database. Accounts from Authentik (OIDC, see
api/oidc.py) are created on their first sign-in and wait until an admin lets them in. The built-in admin can be
turned off once an Authentik account is an admin, and turned back on from the server with
`tealeaves auth admin on`.

A session is a random token in an HttpOnly cookie. Only its SHA-256 is stored, so reading the database doesn't
let anyone sign in. Sessions last auth.session_days (7) without use and are renewed at most once an hour while
in use, so an open page doesn't write on every request.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken

from . import config as cfg

COOKIE = "tl_session"
BUILTIN = "admin"                 # the built-in admin's username
MIN_PASSWORD = 12                 # NIST SP 800-63B: at least 8, and 15 for a password used on its own; 12 here
RENEW_AFTER = timedelta(hours=1)  # a session is renewed at most this often
WINDOW = timedelta(minutes=15)    # failed tries are counted over this window
USER_TRIES = 5                    # per username in WINDOW, then that username waits
ADDRESS_TRIES = 20                # per address in WINDOW, so one device can't try many usernames


class AuthError(ValueError):
    """A change that isn't allowed, in words for the page."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def session_days(c: cfg.Config) -> int:
    try:
        return max(1, int(c.get("auth.session_days") or 7))
    except (TypeError, ValueError):
        return 7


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
    """Every account: the built-in admin first, then admins, those waiting, and those turned away."""
    rows = conn.execute(
        """SELECT id, provider, username, access, created_at, decided_at, last_sign_in_at FROM accounts
           ORDER BY provider <> 'builtin', array_position(ARRAY['admin', 'waiting', 'turned_away'], access),
                    lower(username), id""").fetchall()
    return [{"id": r[0], "provider": r[1], "username": r[2], "access": r[3], "created_at": r[4],
             "decided_at": r[5], "last_sign_in_at": r[6]} for r in rows]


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


def decide(conn, account_id: int, access: str) -> dict:
    """Let an Authentik account in (admin) or turn it away. Turning away ends its sessions."""
    if access not in ("admin", "turned_away"):
        raise AuthError("Choose Make admin or Turn away.")
    acc = _account(conn.execute("SELECT id, provider, username, access FROM accounts WHERE id = %s",
                                (account_id,)).fetchone())
    if acc is None:
        raise AuthError("That account no longer exists.")
    if acc["provider"] == "builtin":
        raise AuthError("The built-in admin is turned on or off under Built-in admin.")
    if access == "turned_away" and acc["access"] == "admin" and oidc_admins(conn) == 1 and not builtin_on(conn):
        raise AuthError(f"{acc['username']} is the only admin. Turn the built-in admin on before turning it away.")
    conn.execute("UPDATE accounts SET access = %s, decided_at = now() WHERE id = %s", (access, account_id))
    if access == "turned_away":
        conn.execute("DELETE FROM auth_sessions WHERE account_id = %s", (account_id,))
    return {**acc, "access": access}


def oidc_account(conn, subject: str, username: str) -> dict:
    """The account for an Authentik user, created as waiting on its first sign-in."""
    row = conn.execute(
        """INSERT INTO accounts (provider, subject, username) VALUES ('oidc', %s, %s)
           ON CONFLICT (provider, subject) DO UPDATE SET username = EXCLUDED.username
           RETURNING id, provider, username, access""", (subject, username)).fetchone()
    return _account(row)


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
    return pw if pw and len(pw) >= MIN_PASSWORD else None


def set_builtin(conn, on: bool) -> None:
    """Turn the built-in admin on or off. Off needs an Authentik account that is an admin, so nobody is locked out;
    it also ends the built-in admin's sessions."""
    if not on and oidc_admins(conn) == 0:
        raise AuthError("First make an account from Authentik an admin, so someone can still sign in.")
    _config_row(conn)
    conn.execute("UPDATE auth_config SET builtin_enabled = %s, updated_at = now() WHERE id = 1", (on,))
    if not on:
        conn.execute("DELETE FROM auth_sessions WHERE account_id IN "
                     "(SELECT id FROM accounts WHERE provider = 'builtin')")


def _tries(conn, key: str) -> tuple[int, datetime | None]:
    row = conn.execute("SELECT count(*), min(at) FROM auth_failures WHERE key = %s AND at > %s",
                       (key, _now() - WINDOW)).fetchone()
    return row[0], row[1]


def use_try(conn, key: str, limit: int) -> datetime | None:
    """Count one try at key (such as the Telegram login steps), in the same table as failed sign-ins. If limit
    tries were already used in WINDOW, count nothing and return when the next one opens."""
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
    token = secrets.token_urlsafe(32)
    conn.execute("""INSERT INTO auth_sessions (token_hash, account_id, expires_at, device)
                    VALUES (%s, %s, %s, %s)""", (_hash(token), account_id, _now() + timedelta(days=days),
                                                 (device or "")[:200] or None))
    conn.execute("UPDATE accounts SET last_sign_in_at = now() WHERE id = %s", (account_id,))
    return token


def session(conn, token: str | None, days: int = 7) -> tuple[dict | None, bool]:
    """(the session's account, whether the session was renewed just now). An expired session, or one whose
    account is turned away or is the built-in admin while it is off, is no session."""
    if not token:
        return None, False
    row = conn.execute(
        """SELECT s.id, s.last_seen_at, a.id, a.provider, a.username, a.access, c.builtin_enabled
           FROM auth_sessions s JOIN accounts a ON a.id = s.account_id LEFT JOIN auth_config c ON c.id = 1
           WHERE s.token_hash = %s AND s.expires_at > now()""", (_hash(token),)).fetchone()
    if not row or row[5] == "turned_away" or (row[3] == "builtin" and row[6] is False):
        return None, False
    renewed = row[1] < _now() - RENEW_AFTER
    if renewed:
        conn.execute("UPDATE auth_sessions SET last_seen_at = now(), expires_at = %s WHERE id = %s",
                     (_now() + timedelta(days=days), row[0]))
    return {"id": row[2], "provider": row[3], "username": row[4], "access": row[5], "session_id": row[0]}, renewed


def end_session(conn, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM auth_sessions WHERE token_hash = %s", (_hash(token),))


def end_other_sessions(conn, account_id: int, keep_token: str | None) -> int:
    """Sign an account out everywhere but this device."""
    return conn.execute("DELETE FROM auth_sessions WHERE account_id = %s AND token_hash <> %s",
                        (account_id, _hash(keep_token or ""))).rowcount


def sessions_of(conn, account_id: int) -> list[dict]:
    rows = conn.execute("""SELECT id, created_at, last_seen_at, device FROM auth_sessions
                           WHERE account_id = %s AND expires_at > now() ORDER BY last_seen_at DESC""",
                        (account_id,)).fetchall()
    return [{"id": r[0], "created_at": r[1], "last_seen_at": r[2], "device": r[3]} for r in rows]


# ---------------------------------------------------------------- the Authentik setup

def _fernet() -> Fernet:
    return Fernet(cfg.read_secret("session.key").encode())


def oidc_config(conn) -> dict:
    row = conn.execute("""SELECT oidc_enabled, issuer, client_id, client_secret_enc, allow_kind, allow_value,
                                 builtin_enabled, last_test FROM auth_config WHERE id = 1""").fetchone() \
        or (False, "", "", None, "group", "", True, None)
    from_file = bool(cfg.read_secret("oidc_client_secret", required=False))
    return {"enabled": row[0], "issuer": row[1], "client_id": row[2], "has_secret": from_file or bool(row[3]),
            "secret_from_file": from_file, "secret_hint": _hint(conn) if (from_file or row[3]) else "",
            "allow_kind": row[4], "allow_value": row[5], "builtin_enabled": row[6], "last_test": row[7]}


def client_secret(conn) -> str | None:
    """secrets/oidc_client_secret if it exists, else the one entered in Settings."""
    s = cfg.read_secret("oidc_client_secret", required=False)
    if s:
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
    issuer = issuer.strip().rstrip("/")
    if issuer and not issuer.startswith("https://") and not issuer.startswith("http://localhost"):
        raise AuthError("The issuer URL has to start with https://.")
    if allow_kind not in ("group", "user"):
        raise AuthError("Choose a group or one user.")
    if enabled and not (issuer and client_id.strip() and allow_value.strip()):
        raise AuthError("Fill in the issuer URL, the client ID and who may sign in before turning Authentik on.")
    if enabled and not (secret or client_secret(conn)):
        raise AuthError("Add the client secret before turning Authentik on.")
    _config_row(conn)
    conn.execute("""UPDATE auth_config SET oidc_enabled = %s, issuer = %s, client_id = %s, allow_kind = %s,
                    allow_value = %s, updated_at = now() WHERE id = 1""",
                 (enabled, issuer, client_id.strip(), allow_kind, allow_value.strip()))
    if secret:
        conn.execute("UPDATE auth_config SET client_secret_enc = %s WHERE id = 1",
                     (_fernet().encrypt(secret.strip().encode()).decode(),))


def record_test(conn, ok: bool, username: str | None, reason: str) -> None:
    import json
    _config_row(conn)
    conn.execute("UPDATE auth_config SET last_test = %s WHERE id = 1",
                 (json.dumps({"ok": ok, "at": _now().isoformat(), "username": username, "reason": reason}),))
