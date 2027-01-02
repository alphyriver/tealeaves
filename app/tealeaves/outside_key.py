"""The key for an outside model that an admin adds on the Settings page (#8), and which outside model a request goes to.

There are two ways to have one. The model and the key that the server's environment gives the model gateway come first, and then
nothing here is used. Without those, an admin can add a key for one of PROVIDERS, or for another service that speaks the OpenAI API, at
an address they type. It is kept encrypted with sealing.key, a file outside the database. For one of PROVIDERS it goes with each
request to the gateway's route for it, which has no key of its own. Another service is asked directly (outside_service.py).

What may leave, and when, is decided in privacy/outbound.py alone: it asks here where a request goes, and no other code may use
the routes (llm.LLM.chat). Each payload is made for one outside model (mark) and goes to no other. Adding a provider, or changing
to another one, makes a new mark, so that every OK starts anew; another key or model of the same provider keeps it.

A key for one of PROVIDERS goes only to a gateway that says its log can't hold one (litellm/quiet_errors.py).
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, quote_plus

from cryptography.fernet import Fernet, InvalidToken

from . import config as cfg
from . import outside_service

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Provider:
    """models: what the page offers, the first one chosen, as the provider's own list of models has them (January 2027)."""
    name: str
    models: tuple[str, ...]


PROVIDERS = {
    "anthropic": Provider("Anthropic", ("claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5", "claude-fable-5-2")),
    "openai": Provider("OpenAI", ("gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.1-terra", "gpt-6-luna")),
}
ANTHROPICS = "sk-ant-"  # how every key from Anthropic begins, and none from OpenAI
ROUTES = tuple(f"outside-{p}/" for p in PROVIDERS)  # the gateway's names for them, each followed by the model
SERVICE = "service"      # in place of a provider, for another service
DIRECT = f"outside-{SERVICE}/"  # what its models are called in the records. The gateway has no such name
ELSEWHERE = " elsewhere"  # in the record: such a name that goes somewhere else than to the provider itself
LOUD = "the model gateway doesn't say that it keeps a key out of its log"
TARGET = "outside_target"        # in app state: the mark that the OKs of now were given for
UNREAD = "outside_key_unread"    # in app state: whether the worker can't read the key that is kept
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
SERVICES_MODEL = re.compile(r"[A-Za-z0-9@][A-Za-z0-9._:/@+-]{0,99}")
KEY = re.compile(r"[!-~]{16,400}")
PART = 8  # so many characters of a key in a row count as a part of it


class Invalid(ValueError):
    """What was entered can't be kept. The message is for the page, and never has the key in it."""


@dataclass(frozen=True)
class Target:
    """The outside model as it is set now. kind: env (the model gateway's own), page (the key added here), none, or unknown while the
    gateway hasn't said whether it has a key. why: what stops every request, or "". provider: for another service its host, as it is named
    everywhere. service: whether it is one."""
    kind: str
    provider: str = ""
    model: str = ""
    mark: str = ""
    why: str = ""
    service: bool = False

    @property
    def name(self) -> str:
        """The provider, as the pages call it. "" when it can't be told."""
        return named(self.provider)

    @property
    def alias(self) -> str | None:
        return self.family + self.model if self.kind == "page" else None

    @property
    def family(self) -> str:
        """How alias begins for every model of this provider."""
        return DIRECT if self.service else f"outside-{self.provider}/"


def named(provider: str | None) -> str:
    if provider and "." in provider:  # the host of another service
        return provider
    return PROVIDERS[provider].name if provider in PROVIDERS else provider[:1].upper() + provider[1:] if provider else ""


def words(provider: str | None, start: bool = False) -> str:
    """The outside model on a page: its provider's name, where that is known."""
    return named(provider) or ("The" if start else "the") + " outside model"


def route_of(alias: str | None) -> bool:
    """Whether the gateway's name for a model is one of ROUTES, or DIRECT, however it is written."""
    return (alias or "").strip().lower().startswith((*ROUTES, DIRECT))


# ---------------------------------------------------------------- what is kept

def _fernet() -> Fernet | None:
    try:
        return Fernet((cfg.read_secret("sealing.key", required=False) or "").encode())
    except ValueError:  # none, or something else than a key
        return None


def kept(conn) -> dict | None:
    """The key that was added, without the key: provider, model, added, grant. None without one."""
    row = conn.execute("SELECT provider, model, added_at, grant_no FROM outside_key WHERE id = 1 AND key_enc IS NOT NULL").fetchone()
    return dict(zip(("provider", "model", "added", "grant"), row)) if row else None


def read(conn) -> str | None:
    """The key itself: None without one, and when the sealing.key here can't open it."""
    return (opened(conn) or (None, None))[0]


def opened(conn) -> tuple[str, str | None] | None:
    """The key and, for another service, its address. None as read has it. The provider is inside what is encrypted, and so is the address,
    so that a row which was changed in the database can't send the key elsewhere."""
    row = conn.execute("SELECT provider, key_enc, grant_no FROM outside_key WHERE id = 1 AND key_enc IS NOT NULL").fetchone()
    if not row or (box := _fernet()) is None:
        return None
    try:
        held = json.loads(box.decrypt(row[1].encode()))
        if held["provider"] != row[0]:
            return None
        if row[0] == SERVICE:
            return (held["service_key"], held["address"]) if held["grant"] == row[2] else None
        return held["key"], None
    except (InvalidToken, ValueError, KeyError, TypeError):
        return None


def _sealed(box: Fernet, provider: str, key: str, address: str | None, grant: int) -> str:
    """A service's key has a name of its own in there: a version from before, which knows PROVIDERS alone, can't read it, and sends nothing."""
    held = {"service_key": key, "address": address, "grant": grant} if provider == SERVICE else {"key": key}
    return box.encrypt(json.dumps({"provider": provider, **held}).encode()).decode()


def service(conn) -> outside_service.Address | None:
    """The address of another service that was added. None for one of PROVIDERS, and when it can't be read."""
    address = (opened(conn) or (None, None))[1]
    try:
        return outside_service.parse(address) if address else None
    except outside_service.BadAddress:  # by the rules of another version
        return None


def last_four(conn) -> str:
    return (read(conn) or "")[-4:]


def save(conn, c: cfg.Config, provider: str, model: str, key: str, address: str = "") -> None:
    """Keep a key. key: "" keeps the one of the same provider, for another model. address: of another service, whose name is looked up now.
    With any other address than before it is another provider. Who may do this is the page's to ask."""
    if provider not in (*PROVIDERS, SERVICE):
        raise Invalid("Choose a model first.")
    model, key = model.strip(), key.strip()
    if not (SERVICES_MODEL if provider == SERVICE else MODEL).fullmatch(model):
        raise Invalid("That isn't the name of a model. It has letters, digits, dots and dashes only."
                      if provider != SERVICE else "Enter the model's name, as the service writes it.")
    if env_has(conn, c):
        raise Invalid("The server's environment sets the outside model, so no key is used from here.")
    to = None
    if provider == SERVICE:
        try:
            to = outside_service.parse(address)
            outside_service.checked(to)  # before the lock, as it can take a while
        except outside_service.BadAddress as e:
            raise Invalid(str(e)) from None
        if env_has(conn, c) is None:
            raise Invalid("The model gateway hasn't said yet whether it has a key of its own. Try again in a minute.")
    elif not (routes_there(conn) and log_is_quiet(conn)):
        raise Invalid("The model gateway here can't take a key yet, so nothing was saved.")
    lock = "SELECT 1 FROM outside_key WHERE id = 1 FOR UPDATE"  # a request that is being held or sent now, or another change, ends first
    if not conn.execute(lock).fetchone():
        conn.execute("INSERT INTO outside_key DEFAULT VALUES ON CONFLICT DO NOTHING")
        conn.execute(lock)
    old = kept(conn)
    same = bool(old) and old["provider"] == provider and (to is None or service(conn) == to)
    if not key:
        if not same:
            raise Invalid(f"Enter the key from {to.name if to else named(provider)}.")
        conn.execute("UPDATE outside_key SET model = %s WHERE id = 1", (model,))
        return
    if not KEY.fullmatch(key):
        raise Invalid("That isn't a key. Copy the whole key, without spaces.")
    if to is None and (provider == "anthropic") != key.lower().startswith(ANTHROPICS):
        raise Invalid(f"A key from Anthropic begins with {ANTHROPICS}, and this one " + (
            "doesn't." if provider == "anthropic" else "does. Choose one of its models, or enter a key from OpenAI."))
    if (box := _fernet()) is None:
        raise Invalid("The key can't be kept, as there is no sealing.key that works here.")
    grant = conn.execute("SELECT grant_no FROM outside_key WHERE id = 1").fetchone()[0] + (0 if same else 1)
    conn.execute("""UPDATE outside_key SET provider = %s, model = %s, key_enc = %s, added_at = now(), grant_no = %s WHERE id = 1""",
                 (provider, model, _sealed(box, provider, key, to and str(to), grant), grant))
    cfg.set_state(conn, UNREAD, False)
    settle(conn, c, new=not same)


def remove(conn, c: cfg.Config) -> bool:
    """Forget the key. What hasn't gone yet stays here. Returns whether there was one."""
    conn.execute("SELECT 1 FROM outside_key WHERE id = 1 FOR UPDATE")
    gone = conn.execute("""UPDATE outside_key SET provider = NULL, model = NULL, key_enc = NULL, added_at = NULL
                           WHERE id = 1 AND key_enc IS NOT NULL""").rowcount
    settle(conn, c)
    return bool(gone)


# ---------------------------------------------------------------- which outside model is in use

def _gateway(conn) -> dict[str, dict]:
    from . import models
    return models.recorded(conn)


def env_has(conn, c: cfg.Config, there: dict[str, dict] | None = None) -> bool | None:
    """Whether the server's environment, or the gateway's own file, sets an outside model: then that one is used, and no key from
    here. None while that can't be told, as with a gateway file from before this, which doesn't say whether it has a key. there: what the gateway says now, in place of the worker's record."""
    from . import models
    alias = c.get("analysis.models.outside") or "outside-reader"
    if alias != "outside-reader" or (os.environ.get("LLM_OUTSIDE") or "").strip():
        return True
    route = (_gateway(conn) if there is None else there).get(alias)
    if not route:
        return None
    if route.get("model") != models.LINES["outside-reader"][1]:
        return True
    return {"yes": True, "no": False}.get(route.get("key_given"))


def routes_there(conn, there: dict[str, dict] | None = None) -> bool:
    """Whether the gateway has the routes that take a key with the request."""
    there = _gateway(conn) if there is None else there
    return all(r + "*" in there and r + ELSEWHERE not in there for r in ROUTES)


def log_is_quiet(conn, there: dict[str, dict] | None = None) -> bool:
    """Whether the gateway says that its log can't hold a key, on each route that gets one."""
    there = _gateway(conn) if there is None else there
    return all((there.get(r + "*") or {}).get("quiet_log") == "yes" for r in ROUTES)


def _env_target(conn, c: cfg.Config) -> Target:
    from . import models
    alias = c.get("analysis.models.outside") or "outside-reader"
    route = _gateway(conn).get(alias) or {}
    model = str((os.environ.get("LLM_OUTSIDE") or "").strip() or route.get("model") or "")
    provider = model.partition("/")[0] if "/" in model and " and " not in model and not route.get("at") else ""
    which = provider or (f"{route.get('at')} {model}".strip() if route else "")  # one at an address of its own has no provider to name
    return Target("env", provider, models.short(model) if model else "", f"env:{which}",
                  f"{alias.strip()} is a name for a key that is added in Settings" if route_of(alias) else "")


def target(conn, c: cfg.Config) -> Target:
    """The outside model that requests go to now. A gateway that wasn't given a key as OUTSIDE_MODEL_API_KEY may have one in another way,
    so that alone stops nothing. Only after a key was added here does having none mean that nothing goes: removing it stops what waits."""
    has, page = env_has(conn, c), kept(conn)
    if has is False and not page and conn.execute("SELECT 1 FROM outside_key WHERE grant_no > 0").fetchone():
        return Target("none", mark="none", why="the key for the outside model was removed")
    if has or not page:
        return _env_target(conn, c)
    mark, unread = f"{page['provider']}:{page['grant']}", "the key for the outside model can't be read any more"
    if page["provider"] == SERVICE:  # the gateway has no part in it, but for the outside model that it may have itself
        at = service(conn)
        return Target("unknown" if has is None else "page", at.name if at else "", page["model"], mark,
                      "the model gateway hasn't said whether it has a key of its own" if has is None else "" if at else unread, service=True)
    if has is None:
        return Target("unknown", page["provider"], page["model"], mark, "the model gateway hasn't said whether it has a key of its own")
    return Target("page", page["provider"], page["model"], mark,
                  "the model gateway has no route for the key that was added in Settings" if not routes_there(conn) else
                  LOUD if not log_is_quiet(conn) else
                  unread if not read(conn) else "")


def made_for(made: str | None, now: Target) -> bool:
    """Whether what was made for one outside model may go to the one of now. None was made before this was kept, for the gateway's own, whose
    provider isn't known ("env:") before the gateway has said it once."""
    return made == now.mark or now.kind == "env" and (made in (None, "env:") or now.mark == "env:" and made.startswith("env:"))


def name_of_the_oks(conn, now: Target) -> str:
    """The provider that the OKs of now were given for. "" where that isn't the one in use, until settle has started them anew."""
    return now.name if made_for(cfg.get_state(conn, TARGET), now) else ""


def sent_to(conn, job_id: int | None, now: bool = False) -> str:
    """The provider that a job's last request went to. "" where that isn't known. now: only one since the job was last started."""
    row = conn.execute("""SELECT provider FROM outbound_log o WHERE job_id = %s AND destination = 'outside'
                            AND (NOT %s OR at >= (SELECT started_at FROM jobs WHERE id = o.job_id)) ORDER BY id DESC LIMIT 1""",
                       (job_id, now)).fetchone()
    return named(row[0]) if row else ""


def in_use(conn, c: cfg.Config, start: bool = False) -> str:
    """words, for the outside model of now."""
    return words(target(conn, c).provider, start)


def after_remove(conn, c: cfg.Config) -> str:
    """Whom requests go to once the key here is removed, where the gateway has an outside model of its own. "" where nothing goes then."""
    if env_has(conn, c) is False or not (_gateway(conn).get(c.get("analysis.models.outside") or "outside-reader") or os.environ.get("LLM_OUTSIDE")):
        return ""
    own = _env_target(conn, c)
    return "" if own.why else words(own.provider)


def settle(conn, c: cfg.Config, new: bool = False) -> Target:
    """Start every OK anew when the outside model goes to another provider than before: the kinds approved as a whole are
    forgotten, and what waits for your OK is made again. Returns the outside model of now. new: a provider was added or changed to,
    which counts also while the gateway hasn't said whether it has a key."""
    conn.execute("SELECT 1 FROM outside_key WHERE id = 1 FOR SHARE")  # before any request that waits, as everywhere
    now = target(conn, c)
    before = cfg.get_state(conn, TARGET)
    if now.kind == "unknown" and not new or before == now.mark or now.mark == "env:" and str(before).startswith("env:"):
        return now
    if before in (None, "env:") and now.kind == "env":  # an install from before: what was approved was approved for this one
        theirs = [r[0] for r in conn.execute("""SELECT id FROM outbound_pending WHERE coalesce(target, 'env:') = 'env:' AND destination = 'outside'
                                                ORDER BY id FOR UPDATE""")]
        conn.execute("UPDATE outbound_pending SET target = %s WHERE id = ANY(%s)", (now.mark, theirs))
        cfg.set_state(conn, TARGET, now.mark)
        return now
    from .privacy import outbound
    # The order that requests._decide has too, so that neither waits for the other: the requests by id, the approvals, the jobs
    stale = [r[0] for r in conn.execute("""SELECT id FROM outbound_pending WHERE status = 'pending' AND destination = 'outside'
                                             AND target IS DISTINCT FROM %s ORDER BY id FOR UPDATE""", (now.mark,))]
    held = [r[0] for r in conn.execute("DELETE FROM outbound_pending WHERE id = ANY(%s) RETURNING job_id", (stale,))]
    for kind in sorted({k for k, _on in outbound.approvals_by_level(conn)} - set(cfg.CHECK_JOB_TYPES)):  # those go to connected apps
        outbound.revoke_type(conn, kind)
    conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0
                    WHERE id = ANY(%s) AND status = 'awaiting_approval'""", ([j for j in held if j],))
    cfg.set_state(conn, TARGET, now.mark)
    log.info("the outside model is another one now: every kind of request asks again, and %s that waited are made again", len(held))
    return now


def look(conn, c: cfg.Config) -> Target:
    """The worker's part, once a minute: settle, and say whether it can read the key."""
    now = settle(conn, c)
    cfg.set_state(conn, UNREAD, bool(kept(conn)) and read(conn) is None)
    return now


# ---------------------------------------------------------------- the key in an answer

def without(text: str, key: str | None) -> str:
    """A text from the gateway without the key: as it is, url-encoded, or any part of it of PART characters or more."""
    if not key or not text:
        return text
    hit = bytearray(len(text))
    ways = {key, quote(key, safe=""), quote_plus(key), json.dumps(key)[1:-1]}
    for piece in {way[i:i + PART] for way in ways for i in range(len(way) - PART + 1)}:
        at = -1
        while (at := text.find(piece, at + 1)) >= 0:
            hit[at:at + PART] = b"\1" * PART
    return re.sub("\0+", "[key]", "".join("\0" if h else ch for ch, h in zip(text, hit))) if any(hit) else text


def missing(conn, c: cfg.Config) -> list[tuple[str, str, str]]:
    """What still has to be set before anything can go to the outside model, as (words, what the link says, its address)."""
    from .privacy import gate, level
    out = []
    if not cfg.outside_enabled(c):
        out.append(("Sending to an outside model is off.", "Allow it", "/settings/sharing#outside"))
    if not any(c.get(f"analysis.routes.{j}") == "outside" for j in cfg.outside_jobs()):
        out.append(("No job is set to use it.", "Choose jobs", "/settings/sharing#routes"))
    if not (st := level.status(conn, c, "outside"))["open"]:
        out.append((f"The privacy checks don't all pass: {'; '.join(gate.reasons(st))}.", "See the checks", "/requests/checks"))
    return out


def page(conn, c: cfg.Config) -> dict:
    """What the page shows of it. The last four characters are for an admin alone, and only Settings asks for this."""
    has, got = env_has(conn, c), kept(conn)
    added: datetime | None = got["added"].astimezone(cfg.tz(c)) if got else None
    last, at = last_four(conn), service(conn)
    return {"env": has, "routes": routes_there(conn), "quiet": log_is_quiet(conn), "heard": bool(_gateway(conn)), "kept": got, "added": added, "last": last,
            "name": "" if not got else named(got["provider"]) if got["provider"] in PROVIDERS else at.name if at else "Another service",
            "address": str(at) if at else "", "older": cfg.older_install(),
            "unread": bool(got) and (not last or bool(cfg.get_state(conn, UNREAD))), "target": target(conn, c),
            "after": after_remove(conn, c) if got else "", "missing": missing(conn, c) if got and has is False else []}
