"""The secret files (#271): make the ones tealeaves can make itself, and set out the rest, so a first start needs no
manual step.

`python -m tealeaves keys --dir D [--from S] [--env]` (docker/docker-compose.yml runs it as the `keys` service on every
start) fills D with one file for each secret. A value comes from the environment with --env (#369: ADMIN_PASSWORD for
admin_password, PSEUDONYM_KEY for pseudonym.key), or else from a file in S. The environment wins.

- A secret tealeaves can make itself (GENERATED: passwords and the two Fernet keys) is made once, if D has none or only
  an empty file. One you give is used instead, for a restore. After that it is never changed, because the database was
  set up with it. The admin password is the exception: one given in the environment becomes the one in use, unless it
  is too short to sign in with and the one in use isn't, so a slip in .env locks nobody out.
- A secret that comes from outside (OUTSIDE: the Telegram app's id and hash, single sign-on, S3, model keys, the MCP
  server token) is copied each time, so a changed value reaches D on the next start, and one taken out of the
  environment is emptied. A file taken out of S leaves D as it is. Without a value D holds an empty file: every service
  mounts its secret files one by one (#208), so each has to exist, and an empty one counts as not set
  (config.read_secret).

Files are written owner and group read only (0640) in a folder only they can open (0750), with the group set to
--group when given. Values are never printed or logged; the output names the files. --writable DIR also lets that
group write in DIR, for the backups folder the backup service writes in as its own user.

tools/make_secrets.sh does the same on the host for app/docker-compose.yml; a test keeps their lists the same.
"""
from __future__ import annotations

import base64
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .auth import MIN_PASSWORD


def _token() -> str:
    return secrets.token_urlsafe(32)


def _fernet() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


GENERATED = {
    "postgres_password": _token,
    "grafana_db_password": _token,
    "grafana_admin_password": _token,
    "litellm_master_key": lambda: "sk-" + _token(),
    "pseudonym.key": _fernet,     # back it up apart from the backups: without it the pseudonym table can't be read
    "session.key": _fernet,
    "admin_password": _token,     # the built-in admin's password for the web pages (#6)
}

OUTSIDE = (
    "outside_model_api_key",      # only if you choose an outside model
    "model_server_api_key",       # only if your own model server needs a key
    "backup_age_recipient",       # the backups' age public key (docs/guides/backups.md)
    "telegram_api_id",            # the Telegram pull, from https://my.telegram.org
    "telegram_api_hash",
    "oidc_client_secret",         # single sign-on, if your provider gives the client a secret
    "s3_access_key",              # profile pictures in S3 (storage.photos: s3)
    "s3_secret_key",
    "mcp_token",                  # the MCP server token, which every install had before 0.13.0 (#372); apps use tokens of
)                                 # their own from the Apps page

FROM_ENV = ".from-env"  # in D: the names of the secrets the environment gave, so one taken out of it can be emptied


def env_name(name: str) -> str:
    """The environment variable that gives a secret: PSEUDONYM_KEY for pseudonym.key."""
    return re.sub(r"[^A-Z0-9]", "_", name.upper())


@dataclass
class Prepared:
    made: list[str] = field(default_factory=list)
    copied: list[str] = field(default_factory=list)
    given: list[str] = field(default_factory=list)   # from the environment
    empty: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)    # given, but another one is in use and can't be changed here
    short: bool = False                              # ADMIN_PASSWORD is too short, and the one from before is kept


def _read(p: Path) -> str | None:
    return p.read_text().strip() if p.is_file() else None


def _write(p: Path, value: str, group: int | None) -> None:
    """Write value to p, owner and group read only. A new file is renamed into place, so a reader never sees half of
    it. One that exists is written over: a running service has that very file mounted, and would keep reading the old
    one after a rename (#374)."""
    if p.is_file():
        with p.open("r+") as f:
            f.write(value)
            f.truncate()
        return
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(value)
        os.chmod(tmp, 0o640)
        if group is not None:
            os.chown(tmp, -1, group)
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def prepare(dest: Path, source: Path | None = None, group: int | None = None,
            env: Mapping[str, str] | None = None) -> Prepared:
    """Make, copy and set out the secret files in dest (see the module's docstring). Says which files it touched."""
    out = Prepared()
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o750)
    if group is not None:
        os.chown(dest, -1, group)
    set_here = {n: v for n in (*GENERATED, *OUTSIDE) if (v := (env or {}).get(env_name(n), "").strip())}
    before = set((_read(dest / FROM_ENV) or "").split())
    for name, make in GENERATED.items():
        have, value = _read(dest / name), set_here.get(name)
        if have and (not value or value == have):
            continue
        if have and name != "admin_password":
            out.kept.append(name)  # made once: never changed again
            continue
        if have and len(value) < MIN_PASSWORD <= len(have):
            out.short = True  # nobody could sign in with it
            continue
        given = value or (_read(source / name) if source else None)
        _write(dest / name, given or make(), group)
        (out.given if value else out.copied if given else out.made).append(name)
    for name in OUTSIDE:
        given, have = set_here.get(name) or (_read(source / name) if source else None), _read(dest / name)
        if given is None and (have is None or name in before):
            given = ""
        if given is not None and given != have:
            _write(dest / name, given, group)
            (out.given if name in set_here else out.copied if given else out.empty).append(name)
    if before != set(set_here):
        _write(dest / FROM_ENV, " ".join(sorted(set_here)), None)
    return out


def writable(folder: Path, group: int | None) -> str | None:
    """Let group write in folder (0770, new files keep the group), for a bind-mounted folder Docker made as root, such
    as the backups folder another service writes as its own user. Says why not when the folder isn't ours to change:
    one you made yourself keeps the owner and mode you gave it."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if group is not None:
            os.chown(folder, -1, group)
        os.chmod(folder, 0o2770)
    except PermissionError:
        return f"{folder} belongs to someone else, so it is left as it is; make sure its users can write in it"
    return None


def main(dest: str, source: str | None = None, group: int | None = None, folders: list[str] | None = None,
         env: Mapping[str, str] | None = None) -> int:
    done = prepare(Path(dest), Path(source) if source else None, group, env)
    for folder in folders or ():
        if note := writable(Path(folder), group):
            print(note)
    for what, names in (("made", done.made), ("copied from " + (source or ""), done.copied),
                        ("set from the environment", done.given),
                        ("left empty until you add it", done.empty)):
        if names:
            print(f"{what}: {', '.join(names)}")
    if not (done.made or done.copied or done.given or done.empty):
        print("every secret file is in place; nothing changed")
    if done.kept:
        print(f"{', '.join(env_name(n) for n in done.kept)}: another value is in use since the first start, and is kept. "
              "docs/reference/threat-model.md says how to replace one.")
    if "admin_password" in done.given and len(_read(Path(dest) / "admin_password") or "") < MIN_PASSWORD:
        print(f"ADMIN_PASSWORD is shorter than {MIN_PASSWORD} characters, so signing in with it is refused. Set a longer one.")
    if done.short:
        print(f"ADMIN_PASSWORD is shorter than {MIN_PASSWORD} characters, so it isn't used. The one from before still works.")
    if done.made and "pseudonym.key" in done.made:
        print("Back up pseudonym.key somewhere safe: without it the pseudonym table can't be read.")
    return 0
