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
  server token) is copied each time, so a changed value reaches D on the next start. One that is set but empty in the
  environment is removed, whatever S holds. One that isn't set at all stays: a command run by hand, without a deploy
  tool's variables, mustn't erase the keys. Nor does an older file in S come back then: what the environment said last
  stays until the file changes (FROM_ENV), also when S is away for a while. A file taken out of S leaves D as it is too.
  The MCP server token was a made one until 0.13.0, so a file that differs from the token in use was ignored then, and
  may hold a retired one: the first run after the update keeps the token in use, and the file counts once it changes.
  A key never given is an empty file in D: every service mounts its secret files one by one (#208), so each has to
  exist, and an empty one counts as not set (config.read_secret).

A value that can't be meant is refused before anything is written (problems): a comment in place of a value, or a
PSEUDONYM_KEY, SESSION_KEY or SEALING_KEY that isn't a Fernet key. A made secret is never replaced, so a wrong one would stay.

Files are written owner and group read only (0640) in a folder only they can open (0750), with the group set to
--group when given. Values are never printed or logged; the output names the files. --writable DIR also lets that
group write in DIR, for the backups folder the backup service writes in as its own user.

tools/make_secrets.sh does the same on the host for app/docker-compose.yml; a test keeps their lists the same, apart
from the keys of single models, which that file doesn't have.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet

from .auth import MIN_CHARACTERS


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
    "sealing.key": _fernet,       # the outside model's key from Settings alone, so that the worker needs no session.key (#8)
    "admin_password": _token,     # the built-in admin's password for the web pages (#6)
}

MODELS = ("llm_reader_api_key", "llm_reader_alt_api_key", "llm_embed_api_key")  # the key of one model's own server (#397)
OUTSIDE = (
    "outside_model_api_key",      # only if you choose an outside model
    "model_server_api_key",       # only if your own model server needs a key
    *MODELS,
    "backup_age_recipient",       # the backups' age public key (docs/guides/backups.md)
    "telegram_api_id",            # the Telegram pull, from https://my.telegram.org
    "telegram_api_hash",
    "oidc_client_secret",         # single sign-on, if your provider gives the client a secret
    "s3_access_key",              # profile pictures in S3 (storage.photos: s3)
    "s3_secret_key",
    "mcp_token",                  # the MCP server token, which every install had before 0.13.0 (#372); apps use tokens of
)                                 # their own from the Apps page


def env_name(name: str) -> str:
    """The environment variable that gives a secret: PSEUDONYM_KEY for pseudonym.key."""
    return re.sub(r"[^A-Z0-9]", "_", name.upper())


FROM_ENV = ".from-env"  # in D: the OUTSIDE keys whose file in S doesn't count until it changes, never their values
MADE_BEFORE = "mcp_token"  # GENERATED until 0.13.0


@dataclass
class Prepared:
    made: list[str] = field(default_factory=list)
    copied: list[str] = field(default_factory=list)
    given: list[str] = field(default_factory=list)   # from the environment
    empty: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)  # by an empty line
    unused: list[str] = field(default_factory=list)  # has a file in S that says something else than what is in use
    kept: list[str] = field(default_factory=list)    # given, but another one is in use and can't be changed here
    short: bool = False                              # ADMIN_PASSWORD is too short, and the one from before is kept


def _read(p: Path) -> str | None:
    return p.read_text().strip() if p.is_file() else None


def _write(p: Path, value: str, group: int | None, whole: bool = False) -> None:
    """Write value to p, owner and group read only. A new file is renamed into place, so a reader never sees half of
    it. One that exists is written over: a running service has that very file mounted, and would keep reading the old
    one after a rename (#374). whole: rename that one too, for a file no service mounts."""
    if p.is_file() and not whole:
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


def _supplied(source: Path | None, name: str) -> str | None:
    """The secret as a file in the folder the user made: under its own name or, for one with a dot such as pseudonym.key, the one
    config.read_secret also finds, pseudonym_key."""
    if source is None:
        return None
    return _read(source / name) or _read(source / name.replace(".", "_"))


def _fingerprint(value: str | None, salt: str) -> str:
    """Tells whether a file in S still says the same, without what it says. "" for no file."""
    return "" if value is None else hashlib.sha256(f"{salt}:{value}".encode()).hexdigest()


def _from_env(dest: Path, source: Path | None, set_here: Mapping[str, str], group: int | None) -> set[str]:
    """The OUTSIDE keys whose file in S doesn't count: the environment gives or removes them now, or did so last and the
    file hasn't changed since. A file that is away for a while hasn't changed, and one that turns up only later hasn't
    either: it may be as old as any. Kept in D before any key is written, so a run that is cut short is only carried on
    with. Every install gets a record on its first run, so an update from 0.12 is the only one that has keys and none:
    then a file that differs from the MCP server token doesn't count. Nor does any that differs from its key when the
    record can't be read."""
    kept, unsure = _read(dest / FROM_ENV), (MADE_BEFORE,)
    try:
        old = json.loads(kept or "{}")
    except ValueError:
        old, unsure = {}, OUTSIDE
    salt = old.get("salt") or secrets.token_hex(16)
    ignored = set()
    for name in () if old else unsure:
        file, have = _supplied(source, name), _read(dest / name)   # none in use yet: a new install
        if have is not None and file != have and (have or file):
            ignored.add(name)
    files = {n: _fingerprint(_supplied(source, n), salt) for n in OUTSIDE}
    had = old.get("files") or {}
    now = {n: files[n] or had.get(n, "") for n in OUTSIDE
           if n in ignored or (n in had and (not had[n] or files[n] in ("", had[n])))
           # an empty line on an install that never had the key says nothing about a file made later
           or (n in set_here and (set_here[n] or files[n] or _read(dest / n)))}
    if now != had or not old:
        _write(dest / FROM_ENV, json.dumps({"salt": salt, "files": now}), group, whole=True)
    return set(now)


def _is_fernet(value: str) -> bool:
    try:
        Fernet(value.encode())
    except ValueError:
        return False
    return True


def problems(dest: Path, source: Path | None, env: Mapping[str, str]) -> list[str]:
    """What is wrong with the values given, by name and never by value."""
    out = []
    for name in (*GENERATED, *OUTSIDE):
        value, where = env.get(env_name(name), "").strip(), env_name(name)
        if re.match(r"#(\s|$)", value):   # `NAME=   # a note` in .env gives the note; a quoted '#a-password' is a value
            out.append(f"{where} is a comment, not a value: it starts with a # and a space")
            continue
        if GENERATED.get(name) is not _fernet:
            continue
        if not value and source and not _read(dest / name):  # a file is only used when there is no key yet
            value, where = _supplied(source, name) or "", f"The file {name}"
        if value and not _is_fernet(value):
            out.append(f"{where} isn't a key tealeaves can use: copy it whole from the server that made it")
    return out


def prepare(dest: Path, source: Path | None = None, group: int | None = None,
            env: Mapping[str, str] | None = None) -> Prepared:
    """Make, copy and set out the secret files in dest (see the module's docstring). Says which files it touched. Raises
    ValueError, with nothing written, for a value that can't be meant."""
    env = env or {}
    if wrong := problems(dest, source, env):
        raise ValueError(". ".join(wrong) + ".")
    out = Prepared()
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o750)
    if group is not None:
        os.chown(dest, -1, group)
    set_here = {n: env[env_name(n)].strip() for n in (*GENERATED, *OUTSIDE) if env_name(n) in env}  # "" is there and empty
    for name, make in GENERATED.items():
        have, value = _read(dest / name), set_here.get(name)
        if have and (not value or value == have):
            continue
        if have and name != "admin_password":
            out.kept.append(name)  # made once: never changed again
            continue
        if have and len(value) < MIN_CHARACTERS <= len(have):
            out.short = True  # nobody could sign in with it
            continue
        given = value or _supplied(source, name)
        _write(dest / name, given or make(), group)
        (out.given if value else out.copied if given else out.made).append(name)
    ours = _from_env(dest, source, set_here, group)
    for name in OUTSIDE:
        file, have = _supplied(source, name), _read(dest / name)
        given = set_here.get(name, None if name in ours else file)
        if given is None and have is None:
            given = ""
        if unused := name in ours and file is not None and file != (have if given is None else given):
            out.unused.append(name)
        if given is not None and given != have:
            _write(dest / name, given, group)
            if given or have or not unused:  # else it isn't missing, only unused
                (out.given if set_here.get(name) else out.copied if given else out.removed if have else out.empty).append(name)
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
    try:
        done = prepare(Path(dest), Path(source) if source else None, group, env)
    except ValueError as e:
        print(f"{e} No key was changed. Correct it in .env, or where your deploy tool keeps it, and run docker compose up -d "
              "again.")
        return 1
    except PermissionError as e:
        if not (source and e.filename and Path(e.filename).is_relative_to(source)):
            raise
        print(f"The keys service may not read the secrets folder: it stopped at {Path(e.filename).name}. In the folder with "
              "docker-compose.yml, run sudo chgrp -R 10001 secrets && sudo chmod -R g+rX secrets, then docker compose up -d again.")
        return 1
    for folder in folders or ():
        if note := writable(Path(folder), group):
            print(note)
    for what, names in (("made", done.made), ("copied from " + (source or ""), done.copied),
                        ("set from the environment", done.given),
                        ("removed", done.removed), ("empty until you add it", done.empty)):
        if names:
            print(f"{what}: {', '.join(names)}")
    if not (done.made or done.copied or done.given or done.removed or done.empty):
        print("every secret file is in place; nothing changed")
    if done.unused:
        print(f"in the secrets folder but not used: {', '.join(done.unused)}. Each of these keys has another value in use, or "
              "was removed, and that stays, because the file may be an old one. If it holds the one you want, put its value on "
              "the key's line in .env. Otherwise you can delete the file.")
    if done.kept:
        print(f"{', '.join(env_name(n) for n in done.kept)}: another value is in use since the first start, and is kept. "
              "docs/reference/threat-model.md says how to replace one.")
    if "admin_password" in done.given and len(_read(Path(dest) / "admin_password") or "") < MIN_CHARACTERS:
        print(f"ADMIN_PASSWORD is shorter than {MIN_CHARACTERS} characters, so signing in with it is refused. Set a longer one.")
    if done.short:
        print(f"ADMIN_PASSWORD is shorter than {MIN_CHARACTERS} characters, so it isn't used. The one from before still works.")
    if done.made and "pseudonym.key" in done.made:
        print("Back up pseudonym.key somewhere safe: without it the pseudonym table can't be read.")
    return 0
