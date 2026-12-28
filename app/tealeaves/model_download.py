"""Downloads the bundled Ollama's models by itself (#369), so a first start needs no command after it.

The worker looks once a minute (watch): it asks the model gateway which models the reader and the embedding model lead
to, and the bundled Ollama which ones it has, then has Ollama download what is missing. How far it is goes into app
state, for Status, at most every SAVE_SECONDS. The jobs that need a missing model wait until it is there (held); the others
go on. A download that stops, because the network went or the disk is full, holds up no other, and is tried again a minute
later, when Ollama carries on where it was.

Only the bundled Ollama is asked, and only for the models that run on it: each can have an address of its own (#397).
A model server of your own, an Ollama included, keeps the models you put there. The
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
from . import db, jobs, runs
from .llm import embed_alias
from .privacy import gate

log = logging.getLogger(__name__)

# In app state while models are missing: {"model": the one being downloaded, or None, "next": those after it, "done", "total",
# "failed": {model: why}, "for": {each missing model: what it is used for, as in NEEDED_BY}, "at"}
KEY = "model_download"
NEEDED_BY = {"reading": jobs.CHAT_TYPES, "search": {"embed_sessions", "ask", jobs.GROUPING}}  # a question is embedded first
CHECK_SECONDS = 60
SAVE_SECONDS = 5
STALE_SECONDS = 600     # a state this old was left by a worker that stopped: jobs and Status no longer go by it


class DownloadFailed(RuntimeError):
    pass


def _tag(name: str) -> str:
    """The name Ollama lists a model under: bge-m3 is bge-m3:latest, and so is library/bge-m3, from its own library."""
    name = name.removeprefix("registry.ollama.ai/").removeprefix("library/")
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def in_use(c) -> dict[str, str]:
    """The gateway's names for the models that download by themselves, and what each is used for. With analysis.embeddings
    off, there is no search model."""
    return {c.get("analysis.models.local") or "local-reader": "reading"} | (
        {embed_alias(c): "search"} if c.get("analysis.embeddings", True) else {})


def missing(c, aliases: list[str] | None = None) -> dict[str, list[str]]:
    """The models that aliases (in_use by default) lead to on the bundled Ollama and that it doesn't have yet, each with
    those aliases. A model that runs elsewhere is never among them. Empty while the gateway or Ollama doesn't answer."""
    wanted: dict[str, list[str]] = {}
    routes = runs.litellm_routes(c) or []
    for alias in aliases or in_use(c):
        for route in routes:
            provider, _, name = str(route.get("model") or "").partition("/")
            if route.get("alias") == alias and provider in runs.OLLAMA_PROVIDERS and name \
                    and str(route.get("api_base") or "").rstrip("/") == runs.BUNDLED_OLLAMA:
                wanted.setdefault(name, []).append(alias)
    have = _have() if wanted else None
    return {n: a for n, a in wanted.items() if _tag(n) not in have} if have is not None else {}


def _have() -> dict | None:
    """The models the bundled Ollama has, or None when it doesn't answer."""
    try:
        return runs.bundled_models()
    except (httpx.HTTPError, ValueError):
        return None


def pull(name: str, progress: Callable[[int, int], None], url: str | None = None) -> None:
    """Have Ollama download one model, calling progress(bytes done, bytes in all) as it goes. A model is several files,
    announced one after another, so the total can still grow."""
    parts: dict[str, tuple[int, int]] = {}
    url = url or runs.BUNDLED_OLLAMA
    try:
        with httpx.stream("POST", f"{url}/api/pull", json={"model": name}, timeout=httpx.Timeout(30, read=300),
                          **gate.way_to(url)) as r:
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
    """Download every missing model, one after another, keeping KEY up to date. One that fails doesn't stop the next.
    Returns the ones downloaded."""
    uses = in_use(c)
    left = {name: [uses[a] for a in aliases] for name, aliases in missing(c).items()}  # what jobs still wait for
    names, got, failed = list(left), [], {}
    for i, name in enumerate(names):
        now = {"model": name, "next": names[i + 1:], "done": 0, "total": 0, "failed": failed, "for": left}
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
            failed[name] = str(e)
            log.warning("could not download the model %s: %s; trying again in %s seconds", name, e, CHECK_SECONDS)
            continue
        log.info("downloaded the model %s", name)
        got.append(name)
        del left[name]
    _save({"model": None, "next": [], "done": 0, "total": 0, "failed": failed, "for": left} if failed else None)
    return got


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
    """What is missing, and how far its download is (KEY), or None when nothing is."""
    s = cfg.get_state(conn, KEY)
    return s if s and time.time() - float(s.get("at") or 0) < STALE_SECONDS else None


def held_by(conn, job_type: str) -> dict[str, str | None]:
    """The missing models that a type of job waits for, each with why its download failed, or None."""
    now = state(conn) or {"for": {}, "failed": {}}
    return {name: now["failed"].get(name) for name, uses in now["for"].items() if any(job_type in NEEDED_BY[u] for u in uses)}


def held(conn) -> set[str]:
    """The types of job that wait for a missing model."""
    return {t for uses in (state(conn) or {"for": {}})["for"].values() for u in uses for t in NEEDED_BY[u]}
