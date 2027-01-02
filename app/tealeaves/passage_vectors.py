"""The index by meaning (#295): a vector for each passage of messages (search_index.py), for a search that finds a
conversation by what it was about. Only the owner's own search is to read it: it is made from the messages with the real
names in them, so nothing for connected apps may (mcp_server/).

The job embed_passages goes on after the index of words, newest conversations first, in parts that queue the next one, and
stops for any other model job. Its text goes only to a search model on your network, asked again for each request (#408).
What a request holds is read just before it, so that a chat or a person kept out meanwhile isn't in it, and only a passage
that is still there afterwards gets its vector. Another model behind the name starts the index again (#390, embedding.py).

It runs by itself only where the search model is on a graphics card, which an Ollama says. Elsewhere it would take the
processor for hours, so it waits until you press Start (Settings, Models).
"""
from __future__ import annotations

import json
import math
import time

import httpx

from . import config as cfg, eligible, embedding, jobs, model_errors, models, rebuild, runs, search_index
from .llm import LLMError, ModelServerDown, ModelTooSlow, NotOnYourNetwork, OddAnswer, PlaceUnknown, embed_alias
from .privacy import gate

JOB = "embed_passages"
PRIORITY = 200     # after every other job for a model
PART = 500         # passages that one job takes; the next one goes on
BATCH = 32         # passages in a request at most
SENT = 4_000       # characters of a passage that are sent, as a long message can have more than a search model takes in
REQUEST = 32_000   # characters in a request, about
ESTIMATE = 50      # passages read before the pages say how long the rest takes
KEPT = 60          # seconds that the pages keep a count that took longer than SLOW seconds, as with 100,000 passages and more
SLOW = 0.2
WORD = "hello"     # sent in place of any message, to see whether the model is on a card, or works at all

CARD = "passage_vectors_card"    # in app state: whether the search model is on a graphics card, or None where nobody can tell
START = "passage_vectors_start"  # the model for which Start was pressed. Another one would take the hours again
PACE = "passage_vectors_pace"    # {"model", "passages", "seconds"}: how fast that one reads

# The passages that may be searched, of conversations that are in the index of words as they are now
_FROM = f"""FROM passages t JOIN sessions s ON s.id = t.session_id JOIN chats ch ON ch.id = s.chat_id
            LEFT JOIN persons p ON p.id = ch.counterpart_person_id
            JOIN passage_sessions d ON d.session_id = s.id AND d.content_hash = s.content_hash AND d.version = {search_index.VERSION}
            WHERE {eligible.CONVERSATION}"""
_HAS = "EXISTS (SELECT 1 FROM passage_vectors v WHERE v.passage_id = t.id AND v.embedding_model_id = %(model)s)"


# ---------------------------------------------------------------- whether it may run

def on(conn, c) -> bool:
    """Whether this install has a search model that may read messages now, by the worker's records."""
    return bool(c.get("analysis.embeddings", True)) and models.has_search(conn, c) and not gate.embedding_refused(conn, c)


def started(conn, model: int | None) -> bool:
    return model is not None and cfg.get_state(conn, START) == model


def start(conn, c) -> None:
    cfg.set_state(conn, START, embedding.current(conn))
    queue(conn, c)


def stop(conn) -> None:
    """A job that runs sees it before its next request."""
    cfg.clear_state(conn, START)


def _loaded(c) -> bool | None:
    """Whether the Ollama that serves the search model has it on a graphics card, for the most part. None when it isn't loaded,
    isn't an Ollama's, or nobody says."""
    try:
        for route in runs.read_routes(c) or []:
            provider, _, name = str(route.get("model") or "").partition("/")
            if route.get("alias") != embed_alias(c) or provider not in runs.OLLAMA_PROVIDERS:
                continue
            url = str(route.get("api_base") or runs.BUNDLED_OLLAMA).rstrip("/")
            r = httpx.get(f"{url}/api/ps", timeout=3, **gate.way_to(url))
            r.raise_for_status()
            for m in r.json().get("models") or []:
                if m.get("name") in (name, f"{name}:latest"):
                    return 2 * int(m.get("size_vram") or 0) > int(m.get("size") or 0)
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        pass
    return None


def _card(ctx) -> bool | None:
    """The same, with the model loaded for it if need be, and kept for the pages."""
    if (card := _loaded(ctx.c)) is None:
        ctx.llm.embed([WORD])
        card = _loaded(ctx.c)
    cfg.set_state(ctx.conn, CARD, card)
    ctx.conn.commit()
    return card


# ---------------------------------------------------------------- what there is to do

def _missing(conn, model: int | None, limit: int) -> list[int]:
    return [i for (i,) in conn.execute(f"SELECT t.id {_FROM} AND NOT {_HAS} ORDER BY t.started_at DESC, t.id DESC LIMIT %(n)s",
                                       {"model": model, "n": limit}).fetchall()]


def queue(conn, c) -> None:
    """Go on with the index, where it may and something is missing. Where it isn't known yet whether there is a graphics card,
    the job finds out."""
    model = embedding.current(conn)
    if on(conn, c) and (started(conn, model) or cfg.get_state(conn, CARD, True)) and _missing(conn, model, 1):
        jobs.enqueue(conn, JOB, {}, priority=PRIORITY)


def check(conn, c) -> None:
    """The worker's look, every few minutes: after an update, a restore, another model, or a card that was put in. Not after
    a job that failed with this model, which Status has."""
    if not on(conn, c):
        return
    conn.commit()
    if (card := _loaded(c)) is not None:
        cfg.set_state(conn, CARD, card)
    failed = conn.execute(
        """SELECT status = 'failed' AND finished_at > coalesce((SELECT max(current_since) FROM embedding_models), '-infinity')
           FROM jobs WHERE type = %s ORDER BY id DESC LIMIT 1""", (JOB,)).fetchone()
    if not (failed and failed[0]):
        queue(conn, c)


# ---------------------------------------------------------------- the job

def job(ctx, scope: dict) -> dict:
    """Index the next PART passages (llm_jobs.HANDLERS). Returns counts only."""
    conn, done = ctx.conn, 0
    try:
        model = embedding.resolve(conn, ctx.llm, queue=False)
        conn.commit()
        if not ctx.c.get("analysis.embeddings", True) or not (started(conn, model) or _card(ctx)):
            return {"embedded": 0, "skipped": "it starts when you press Start"}
        ids, timed = _missing(conn, model, PART), [0, 0.0]
        more, at = len(ids) == PART, 0
        try:
            while at < len(ids):
                if at and (first := ctx.goes_first()):
                    raise jobs.GaveWay(first, {})
                if not (started(conn, model) or cfg.get_state(conn, CARD)):
                    return {"embedded": done, "skipped": "it was stopped"}
                looked, stored, seconds = _request(ctx, model, ids[at:at + BATCH])
                if stored is None:  # another model is there now, and everything is to be read by that one
                    more = True
                    break
                if at:  # the first one can have waited until the model was loaded
                    timed = [timed[0] + looked, timed[1] + seconds]
                at, done = at + looked, done + stored
        finally:
            _keep_pace(conn, model, *timed)
    except (NotOnYourNetwork, PlaceUnknown) as e:
        conn.rollback()
        gate.note_skipped(conn)
        return {"embedded": done, "skipped": str(e)}
    if more:
        # Not at once after a part that stored nothing, or one that never can would send the same messages without end
        jobs.enqueue(conn, JOB, {}, priority=PRIORITY, delay_seconds=0 if done else embedding.CHECK_SECONDS)
    return {"embedded": done}


def _request(ctx, model: int, ids: list[int]) -> tuple[int, int | None, float]:
    """One request: (how many of these passages are seen to, how many vectors were stored, the seconds it took). None
    stored when another model answered: its vectors are for none of these."""
    conn = ctx.conn
    ctx.llm.embed_on_your_network()  # before the text is read, as the answer can take a while; embed() asks again
    texts = _texts(conn, ids)
    conn.commit()
    took, size = [], 0
    for i in ids:
        size += len(texts.get(i, ""))
        if took and size > REQUEST:
            break
        took.append(i)
    there = {i: texts[i] for i in took if i in texts}
    began = time.monotonic()
    made = _vectors(ctx, there) if there else {}
    seconds = time.monotonic() - began
    if embedding.resolve(conn, ctx.llm, queue=False) != model:
        conn.commit()
        return len(took), None, seconds
    embedding.fits(conn, model, [v for v in made.values() if v is not None])
    return len(took), _store(conn, model, made), seconds


def _texts(conn, ids: list[int]) -> dict[int, str]:
    """What each of these passages says now, as it may be searched now. The messages only: no name, date or chat goes with them."""
    return dict(conn.execute(
        f"""SELECT t.id, (SELECT left(string_agg(left(m.body, %(sent)s), E'\n' ORDER BY m.sent_at, m.id), %(sent)s) FROM messages m
                           WHERE m.chat_id = t.chat_id AND m.sent_at BETWEEN t.started_at AND t.ended_at
                             AND (m.sent_at, m.id) BETWEEN (t.started_at, t.first_message_id) AND (t.ended_at, t.last_message_id)
                             AND m.body <> '' AND coalesce(m.media_type, '') <> 'service'
                             AND NOT EXISTS (SELECT 1 FROM persons w WHERE w.id = m.sender_person_id
                                               AND (w.excluded OR w.forgotten_at IS NOT NULL))) AS said
            {_FROM} AND t.id = ANY(%(ids)s)""", {"sent": SENT, "ids": ids}).fetchall())


def _vectors(ctx, texts: dict[int, str]) -> dict[int, list[float] | None]:
    """A vector for each passage, or None for one that the model can't take. bge-m3 on an Ollama gives an error for a few
    texts, and another server for one that is long: one such message must not hold up all the others. Those without a
    vector are asked for alone, and once more at the end, as an error can pass. Each is read again before that, and left for
    later if it may not be searched any more."""
    out: dict[int, list[float] | None] = {}
    try:
        out = dict(zip(texts, map(_whole, ctx.llm.embed(list(texts.values())))))
    except LLMError as e:
        if _not_the_text(e):
            raise
        _alone(ctx, list(texts), out)
    _alone(ctx, [i for i, v in out.items() if v is None], out)
    if out and not any(out.values()) and _whole(ctx.llm.embed([WORD])[0]) is None:  # raises too when the model doesn't work
        raise OddAnswer(model_errors.SEARCH_MODEL + model_errors.ODD_ANSWER)
    return out


def _alone(ctx, ids: list[int], out: dict[int, list[float] | None]) -> None:
    """Ask for each of these in a request of its own, into out."""
    for i in ids:
        now = _texts(ctx.conn, [i])
        ctx.conn.commit()
        out.pop(i, None)
        try:
            if i in now:
                out[i] = _whole(ctx.llm.embed([now[i]])[0])
        except LLMError as e:
            if _not_the_text(e):
                raise
            out[i] = None


def _not_the_text(e: LLMError) -> bool:
    return isinstance(e, (ModelServerDown, NotOnYourNetwork, ModelTooSlow, OddAnswer)) or e.status in (401, 403, 404, 429)


def _whole(vector) -> list[float] | None:
    return vector if isinstance(vector, list) and all(isinstance(x, (int, float)) and math.isfinite(x) for x in vector) else None


def _store(conn, model: int, made: dict[int, list[float] | None]) -> int:
    """Store these for the passages that are still there, and commit. What takes a passage out holds the lock until its
    transaction ends, so it is either gone by now or takes this vector with it."""
    conn.execute("SELECT search_index_hold()")
    n = conn.execute(
        """INSERT INTO passage_vectors (passage_id, embedding_model_id, bits, vector)
           SELECT t.id, %s, binary_quantize(u.made::halfvec(1024))::bit(1024), u.made::halfvec(1024)
           FROM unnest(%s::bigint[], %s::text[]) u(id, made) JOIN passages t ON t.id = u.id
           ON CONFLICT (passage_id) DO UPDATE SET embedding_model_id = EXCLUDED.embedding_model_id, bits = EXCLUDED.bits,
               vector = EXCLUDED.vector""",
        (model, list(made), [None if v is None else json.dumps(v) for v in made.values()])).rowcount
    conn.commit()
    return n


def _keep_pace(conn, model: int, passages: int, seconds: float) -> None:
    """How fast this model reads, with the last parts counting most."""
    if not passages or conn.broken:
        return
    conn.rollback()
    old = cfg.get_state(conn, PACE) or {}
    if old.get("model") == model:
        less = 0.5 if old["passages"] > 4 * PART else 1
        passages, seconds = round(passages + less * old["passages"]), seconds + less * old["seconds"]
    cfg.set_state(conn, PACE, {"model": model, "passages": passages, "seconds": round(seconds, 2)})
    conn.commit()


# ---------------------------------------------------------------- for the pages

_kept: dict[int | None, tuple[float, tuple[int, int, int]]] = {}  # by model: until when, and the count


def _counted(conn, model: int | None) -> tuple[int, int, int]:
    """(conversations, those that are indexed, passages that are left). Half a second with 225,000 passages, so such a
    count is kept for a minute."""
    began = time.monotonic()
    if model in _kept and began < _kept[model][0]:
        return _kept[model][1]
    found = conn.execute(
        f"""SELECT count(*), count(*) FILTER (WHERE n = 0), coalesce(sum(n), 0)::bigint
            FROM (SELECT count(*) FILTER (WHERE NOT {_HAS}) AS n {_FROM} GROUP BY t.session_id) each""", {"model": model}).fetchone()
    _kept.pop(model, None)
    if (now := time.monotonic()) - began > SLOW:
        _kept[model] = now + KEPT, found
    return found


def state(conn, c) -> dict | None:
    """Where it stands, for Status and Settings: {"done", "total" (conversations), "asks" (it waits for Start), "card" (False:
    none was found, None: nobody can tell), "stops" (it can be stopped), "takes" (how long the rest takes, or None)}. None where it
    can't run."""
    if not on(conn, c):
        return None
    model = embedding.current(conn)
    total, done, left = _counted(conn, model)
    card, mine, pace = cfg.get_state(conn, CARD, True), started(conn, model), cfg.get_state(conn, PACE) or {}
    timed = bool(pace) and pace["model"] == model and pace["passages"] >= ESTIMATE
    return {"done": done, "total": total, "asks": bool(left) and not card and not mine, "card": card, "stops": bool(left) and not card and mine,
            "takes": rebuild.how_long(left * pace["seconds"] / pace["passages"]) if timed and left else None}
