"""Downloads the bundled Ollama's models by itself (#369), so a first start needs no command after it.

The worker looks once a minute (watch): it asks the model gateway which models the reader and the embedding model lead
to, and the bundled Ollama which ones it has, then has Ollama download what is missing. How far it is goes into app
state, for Status, at most every SAVE_SECONDS. Model jobs wait until the models are there (waiting). A download that
stops, because the network went or the disk is full, is tried again a minute later, and Ollama carries on where it was.

Only the bundled Ollama is asked. A model server of your own, an Ollama included, keeps the models you put there. The
second reader (local-reader-alt) is only for comparing two models, so `tealeaves model-bakeoff` downloads it when used.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable

import httpx

from . import config as cfg
from . import db, runs
from .llm import embed_alias

log = logging.getLogger(__name__)

KEY = "model_download"  # in app state while models are missing: {"model", "next", "done", "total", "error", "at"}
CHECK_SECONDS = 60
SAVE_SECONDS = 5
STALE_SECONDS = 600     # a state this old was left by a worker that stopped: jobs and Status no longer go by it
PROVIDERS = ("ollama", "ollama_chat")


class DownloadFailed(RuntimeError):
    pass


def _tag(name: str) -> str:
    """The name Ollama lists a model under: bge-m3 is bge-m3:latest."""
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def missing(c, aliases: list[str] | None = None) -> list[str]:
    """The models that aliases (the reader and the embedding model by default) lead to and the bundled Ollama doesn't
    have yet. Empty with another model server, or while the gateway or Ollama doesn't answer."""
    kind, url = runs.model_server(c)
    if kind != "ollama" or url != runs.BUNDLED_OLLAMA:
        return []
    have = runs.model_server_models(c)
    routes = runs.litellm_routes(c) if have is not None else None
    if not routes:
        return []
    out: list[str] = []
    for alias in aliases or [c.get("analysis.models.local") or "local-reader", embed_alias(c)]:
        for route in routes:
            provider, _, name = str(route.get("model") or "").partition("/")
            if route.get("alias") == alias and provider in PROVIDERS and name \
                    and str(route.get("api_base") or "").rstrip("/") == url \
                    and _tag(name) not in have["models"] and name not in out:
                out.append(name)
    return out


def pull(name: str, progress: Callable[[int, int], None], url: str | None = None) -> None:
    """Have Ollama download one model, calling progress(bytes done, bytes in all) as it goes. A model is several files,
    announced one after another, so the total can still grow."""
    parts: dict[str, tuple[int, int]] = {}
    try:
        with httpx.stream("POST", f"{url or runs.BUNDLED_OLLAMA}/api/pull", json={"model": name}, timeout=httpx.Timeout(30, read=300)) as r:
            if r.status_code != 200:
                raise DownloadFailed(f"Ollama answered {r.status_code}")
            for line in r.iter_lines():
                if not line.strip():
                    continue
                said = json.loads(line)
                if said.get("error"):
                    raise DownloadFailed(str(said["error"])[:300])
                if said.get("digest") and said.get("total"):
                    parts[said["digest"]] = (int(said.get("completed") or 0), int(said["total"]))
                    progress(sum(d for d, _ in parts.values()), sum(t for _, t in parts.values()))
                if said.get("status") == "success":
                    return
    except (httpx.HTTPError, ValueError) as e:
        raise DownloadFailed(f"the download stopped ({type(e).__name__})") from e
    raise DownloadFailed("the download stopped before it was done")


def _save(value: dict | None) -> None:
    with db.tx() as conn:
        cfg.set_state(conn, KEY, value and {**value, "at": time.time()})


def fetch_missing(c) -> list[str]:
    """Download every missing model, one after another, keeping KEY up to date. Returns the ones downloaded."""
    names = missing(c)
    for i, name in enumerate(names):
        now = {"model": name, "next": names[i + 1:], "done": 0, "total": 0, "error": None}
        saved = [0.0]

        def progress(done: int, total: int, now=now, saved=saved) -> None:
            now.update(done=done, total=total)
            if time.monotonic() - saved[0] >= SAVE_SECONDS:
                saved[0] = time.monotonic()
                _save(now)

        _save(now)
        log.info("downloading the model %s", name)
        try:
            pull(name, progress)
        except DownloadFailed as e:
            _save({**now, "error": str(e)})
            log.warning("could not download the model %s: %s; trying again in %s seconds", name, e, CHECK_SECONDS)
            return names[:i]
        log.info("downloaded the model %s", name)
    _save(None)
    return names


def watch(stop: threading.Event) -> None:
    """The worker's thread for this: look, download, and look again a minute later. Nothing ends it but stop."""
    while not stop.is_set():
        try:
            with db.tx() as conn:
                c = cfg.Config.load(conn)
            fetch_missing(c)
        except Exception as e:  # the database restarting, say: the next look starts over
            log.warning("could not look for missing models: %s", type(e).__name__)
        stop.wait(CHECK_SECONDS)


def state(conn) -> dict | None:
    """What is being downloaded now, or None when nothing is missing."""
    s = cfg.get_state(conn, KEY)
    return s if s and time.time() - float(s.get("at") or 0) < STALE_SECONDS else None


def waiting(conn) -> bool:
    """Whether model jobs should wait for a download."""
    return state(conn) is not None
