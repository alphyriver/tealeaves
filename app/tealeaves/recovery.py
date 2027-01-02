"""What it takes to bring this install back after losing the server (#405): the recovery checklist on Status.

The nightly backup holds the database and nothing else. items lists the rest that this install needs, and says of each
one whether the backup has it. What is kept away from the server can't be seen from here, so the list never says that
a copy exists, or that everything can be recovered.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date

from . import auth, config as cfg, keys, outside_key, photos, schedules, telegram_account as tg
from .privacy import names_train

KEY = "restore_tried"      # in app state: the day a restore was last tried, as the owner recorded it
OLD_MONTHS = 6             # a try longer ago than this is said with its age


@dataclass
class Item:
    """One line of the checklist. held: the backup has it. command: how to copy it, where that is one command."""
    key: str
    title: str
    text: str
    held: bool = False
    command: str = ""


def items(conn, c) -> list[Item]:
    """What this install needs, in the order the checklist shows it: what the backup has first."""
    older = cfg.older_install()
    own_yaml = older and cfg.config_path().exists()   # its settings can be there too
    out = [Item("database", "Your chats, and what was made from them",
                "Messages, people, conversations, summaries, follow-ups, accounts and the settings changed in the app, "
                "as they were when the backup was made.", held=True)]
    # Where the pictures are, not where they should be: those kept before a change of place move with a later pull.
    here, in_s3 = conn.execute("SELECT count(bytes) > 0, count(object_name) > 0 FROM person_photos").fetchone()
    if here:
        out.append(Item("pictures", "Profile pictures", "They are kept in the database.", held=True))
    out += [
        Item("files", "The backup files",
             "They are written to a folder on this server, so they can be lost with it. Copy the newest to another "
             "place, or set BACKUP_DIR in .env to a disk that is itself backed up elsewhere."),
        Item("backup_key", "The private key that opens the backups",
             "You made it when you set up backups. It isn't on this server, and no backup can be opened without it."
             if conn.execute(f"SELECT EXISTS (SELECT 1 FROM backups WHERE {schedules.BACKED_UP})").fetchone()[0] else
             "No backup is made until there is a key pair: docs/guides/backups.md has the steps under Setting it up. Keep "
             "the private key off this server, as no backup can be opened without it."),
        _key("pseudonym.key", "The key to the stand-ins", older,
             "It turns the stand-ins used so far, such as Person_001, back into names. Without it your chats still "
             "read as before, but those stand-ins can't be turned back, and nothing goes to an outside model or a "
             "connected app while the names found so far can't be read. If you forgot anyone, nothing is imported either, "
             "as nobody you forgot can be recognised.")]
    saved = [x for x, there in (("the Telegram login", tg.state(tg.DbStore(conn)) == "logged_in"),
                                ("the single sign-on secret", _saved_sign_on(conn))) if there]
    if saved:
        out.append(_key("session.key", "The key to saved logins", older,
                        f"The backup has {' and '.join(saved)}, encrypted with this key. Without it, set "
                        f"{'them' if len(saved) > 1 else 'it'} up again."))
    if outside_key.kept(conn):
        out.append(_key("sealing.key", "The key to the outside model's key", older,
                        "The backup has the outside model's key that was added in Settings, encrypted with this key. Without it, "
                        "enter that one again."))
    if c.get("mcp.server_token", True) and cfg.read_secret("mcp_token", required=False):
        # tealeaves made it on installs from before 0.13.0 (#372), so no service can give it again
        out.append(_key("mcp_token", "The server token", older,
                        "Apps that use it can't connect after a restore without it. You can also give each a token of its own on "
                        "the Apps page: the backup has what those need."))
    out.append(Item("env", "The .env file" + (" and config.yaml" if own_yaml else ""),
                    ("They are in the install folder, config.yaml in its config folder" if own_yaml else "It is in the install folder")
                    + f". What is set there is in no backup: {'' if older else 'your keys, '}which models are used, the address of the app and the time "
                    "zone, for example." + (" If you changed the model gateway's file, or set LITELLM_CONFIG in .env to "
                                            "one of your own, keep that too: it says where each model runs. It is in "
                                            "the litellm folder unless you moved it." if older else "")))
    if given := _keys_from_others(c, older):
        out.append(Item("secrets", "Keys from other services",
                        f"This install uses {', '.join(given)}. Keep a copy, or get each one again from the service "
                        "it is for."))
    if in_s3 or photos.place(c)[0] == "s3":
        out.append(Item("pictures_s3", "Profile pictures in S3",
                        "The backup has the key that opens each picture, not the picture. The pictures are in the "
                        f"bucket{' ' + c.get('storage.s3.bucket') if c.get('storage.s3.bucket') else ''}, so they are "
                        "as safe as that bucket."))
    if names_train.trained_here(conn, c):
        out.append(Item("name_model", "The name model",
                        "One trained on your chats is kept in the models volume on this server. Copy that volume, or "
                        "train a model again after a restore." + (" Until then, nothing with free text leaves the server."
                                                    if names_train.in_use(c) else "")))
    return out


def _key(name: str, title: str, older: bool, text: str) -> Item:
    """A key tealeaves made itself: a file on an older install, and one in the keys volume on the others. The file that
    is named is the one that is read, which a secret store can have put elsewhere or given another name."""
    file, variable = cfg.secret_file(name), cfg.secret_env_name(name)
    if (os.environ.get(variable) or "").strip():
        return Item(name, title, f"{text} It is kept where {variable} points: {file}.")
    if older:
        return Item(name, title, f"{text} It is the file secrets/{file.name}.")
    return Item(name, title, f"{text} This prints it, to keep in a password manager:",
                command=f"docker compose exec api cat {file}")


def _keys_from_others(c, older: bool) -> list[str]:
    """The keys that came from a service, by the name each has in .env, or as a file on an older install. The web app
    isn't given the ones for models, so those go by the settings, which can't tell whether there is a key."""
    # The kind of server only says who is asked about a model's weights: the gateway uses the key whatever it is.
    own_server = any((os.environ.get(x) or "").strip() for x in ("LLM_API_BASE", "LITELLM_CONFIG"))
    models = {"outside_model_api_key": cfg.outside_enabled(c),
              "model_server_api_key": own_server or c.get("llm.model_server.kind") in ("openai", "none")}
    models |= {n: bool((os.environ.get(n.upper().replace("_KEY", "_BASE")) or "").strip()) for n in keys.MODELS}

    def there(name):   # single sign-on's setup can name a file of its own for its secret
        return auth.file_secret(auth.deploy_oidc()) if name == "oidc_client_secret" else cfg.read_secret(name, required=False)
    return [(n if older else keys.env_name(n)) + ("" if there(n) else " (if you gave one)") for n in keys.OUTSIDE
            if n not in ("backup_age_recipient", "mcp_token") and (there(n) or models.get(n))]


def _saved_sign_on(conn) -> bool:
    """Whether a client secret typed in Settings is what single sign-on uses."""
    row = conn.execute("SELECT client_secret_enc IS NOT NULL FROM auth_config WHERE id = 1").fetchone()
    return bool(row and row[0]) and not auth.deploy_oidc() and not cfg.read_secret("oidc_client_secret", required=False)


# ---------------------------------------------------------------- the last time a restore was tried

def tried(conn, today: date) -> dict:
    """{on: the recorded day or None, months: whole months since, old: whether that is six or more}."""
    try:
        on = date.fromisoformat((cfg.get_state(conn, KEY) or {}).get("on") or "")
    except ValueError:
        return {"on": None, "months": 0, "old": False}
    months = (today.year - on.year) * 12 + today.month - on.month - (today.day < on.day)
    return {"on": on, "months": months, "old": months >= OLD_MONTHS}


def record(conn, day: str, today: date) -> str | None:
    """Keep the day a restore was tried, or forget it for an empty one. Returns what is wrong with it, if anything."""
    if day:
        try:
            on = date.fromisoformat(day)
        except ValueError:
            return "That isn't a date."
        if on > today:
            return "That day hasn't come yet."
        day = on.isoformat()
    cfg.set_state(conn, KEY, {"on": day})
    return None
