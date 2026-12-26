"""The secret files (#271): make the ones tealeaves can make itself, and set out the rest, so a first start needs no
manual step.

`python -m tealeaves keys --dir D [--from S]` (docker/docker-compose.yml runs it as the `keys` service on every start):

- A secret tealeaves can make itself (GENERATED: passwords, tokens, the two Fernet keys) is made once, if D has none
  or only an empty file, and never changed after that. One you put in S yourself is copied instead, for a restore.
- A secret that comes from outside (OUTSIDE: the Telegram app's id and hash, single sign-on, S3, model keys) is
  copied from S each time, so a changed file there reaches D on the next start. Without one in S, D keeps an empty
  file: every service mounts its secret files one by one (#208), so each file has to exist, and an empty one counts
  as not set (config.read_secret).

Files are written owner and group read only (0640) in a folder only they can open (0750), with the group set to
--group when given. Values are never printed or logged; the output names the files. --writable DIR also lets that
group write in DIR, for the backups folder the backup service writes in as its own user.

tools/make_secrets.sh does the same on the host for app/docker-compose.yml; a test keeps their lists the same.
"""
from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _token() -> str:
    return secrets.token_urlsafe(32)


def _fernet() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


GENERATED = {
    "postgres_password": _token,
    "grafana_db_password": _token,
    "grafana_admin_password": _token,
    "litellm_master_key": lambda: "sk-" + _token(),
    "mcp_token": _token,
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
)


@dataclass
class Prepared:
    made: list[str] = field(default_factory=list)
    copied: list[str] = field(default_factory=list)
    empty: list[str] = field(default_factory=list)


def _read(p: Path) -> str | None:
    return p.read_text().strip() if p.is_file() else None


def _write(p: Path, value: str, group: int | None) -> None:
    """Write value to p, owner and group read only, through a new file renamed into place, so a reader never sees
    half of it."""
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


def prepare(dest: Path, source: Path | None = None, group: int | None = None) -> Prepared:
    """Make, copy and set out the secret files in dest (see the module's docstring). Says which files it touched."""
    out = Prepared()
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o750)
    if group is not None:
        os.chown(dest, -1, group)
    for name, make in GENERATED.items():
        if _read(dest / name):
            continue  # made once: never changed again
        given = _read(source / name) if source else None
        _write(dest / name, given or make(), group)
        (out.copied if given else out.made).append(name)
    for name in OUTSIDE:
        given = _read(source / name) if source else None
        have = _read(dest / name)
        if given is not None and given != have:
            _write(dest / name, given, group)
            (out.copied if given else out.empty).append(name)
        elif have is None:
            _write(dest / name, "", group)
            out.empty.append(name)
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


def main(dest: str, source: str | None = None, group: int | None = None, folders: list[str] | None = None) -> int:
    done = prepare(Path(dest), Path(source) if source else None, group)
    for folder in folders or ():
        if note := writable(Path(folder), group):
            print(note)
    for what, names in (("made", done.made), ("copied from " + (source or ""), done.copied),
                        ("left empty until you add it", done.empty)):
        if names:
            print(f"{what}: {', '.join(names)}")
    if not (done.made or done.copied or done.empty):
        print("every secret file is in place; nothing changed")
    if done.made and "pseudonym.key" in done.made:
        print("Back up pseudonym.key somewhere safe: without it the pseudonym table can't be read.")
    return 0
