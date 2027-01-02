"""What another model changes (#393): the old and the new one, what is made again, and what stays.

Models are set in .env, so the app only sees a switch afterwards. A search model's index is made again by itself
(embedding.py). What the reading model wrote stays until the owner asks for it to be made again (#411), as with a long
history that takes days.

A summary records the gateway's name for the model, which stays the same when another one is put behind it. Its run
records which model that was (analysis_runs.reader_model), so the two are compared here. The names that llm_jobs takes as
current don't matter for it. A model is another one by its name or the revision of its weights, as in embedding.py, and
one that isn't known is never taken for another.
"""
from __future__ import annotations

import time

from . import config as cfg, embedding, jobs, outside_key, rebuild
from .analysis import tiny
from .llm import embed_alias
from .privacy import gate

KEPT = "reader_switch_kept"  # in app state: the model for which the owner chose to keep the earlier ones' summaries
HIDDEN = "reader_switch_hidden"  # the same, for which the owner put the notice on Status away
# After new conversations, which have up to 90, and their indexing at 95. What is read from the summaries made again comes
# before the next chat, and your own profile once, after the last.
PRIORITY = 96
READ_PRIORITY, PROFILE_PRIORITY = PRIORITY - 1, PRIORITY + 1
# What follows a person's summaries, by the job that makes it
FOLLOWING = {"topics": "topics", "open_loops": "follow-ups", "person_labels": "ratings"}

# Whether the run r had another model than %(name)s with %(revision)s. Never true where one of the two isn't known.
ANOTHER = "(r.reader_model <> %(name)s OR r.reader_revision <> %(revision)s::text)"
EARLIER = f"""FROM findings f JOIN analysis_runs r ON r.id = f.run_id JOIN sessions s ON s.id = f.session_id
              WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND f.route = 'local' AND {ANOTHER}"""


def reader(conn, c) -> tuple[str, str | None] | None:
    """(model, revision) of your own model now, as the worker last read it. None before the first reading, or when that
    was of another gateway or name, or is too old to go by (gate.reader_model has the same rules)."""
    rec = cfg.get_state(conn, gate.READER_KEY) or {}
    if not rec.get("model") or (rec.get("base_url"), rec.get("alias")) != gate._whose(c) \
            or not 0 <= time.time() - float(rec.get("at") or 0) <= gate.RECORD_MAX_SECONDS:
        return None
    return rec["model"], rec.get("revision")


def same(a, b) -> bool:
    """Whether two (model, revision) are one model: revisions only tell them apart where both are known."""
    return bool(a and b) and a[0] == b[0] and (a[1] is None or b[1] is None or a[1] == b[1])


def _args(c, now) -> dict:
    return {"name": now[0], "revision": now[1], "tracked_only": bool(c.get("analysis.tracked_only_llm", True))}


def _wanted(c) -> str:
    """Those that get a summary, as the summary job has it."""
    return f"AND NOT {tiny.skipped_sql(c)} AND s.chat_id IN ({rebuild.SUMMARY_CHATS})"


def names(old: list[str], new: str) -> tuple[list[str], str]:
    """The models' own names, without the provider in front, unless that is what tells them apart."""
    def short(model: str) -> str:
        return " and ".join(m.split("/", 1)[-1] for m in model.split(" and "))
    if new in old:
        return [short(m) if m != new else f"an earlier version of {short(m)}" for m in old], short(new)
    if len({short(m) for m in (*old, new)}) <= len(old):
        return old, new
    return [short(m) for m in old], short(new)


def _said(rows: list[tuple[str, int]], new: str) -> dict:
    old, new = names([m for m, _n in rows], new)
    return {"old": old, "new": new, "left": sum(n for _m, n in rows)}


def reading(conn, c) -> dict | None:
    """The switch of the reading model while summaries by an earlier one are left: {"old", "new", "left", "people" with
    topics, follow-ups or ratings by it, "running" once you asked for them, "by_itself" (how many the next summary job of their chat
    makes again unasked), "kept" (never with those), "hidden" (only with those), "outside" (what then goes to the outside model) for "of" people and
    "profile" if yours does, "place" (gate.reader_place) and "surely_outside", "each" (seconds), "own_pace" when that is the new model's, "takes"}. None when there are none, or when your own model doesn't write the summaries."""
    now = reader(conn, c)
    if now is None or cfg.route(c, "session_summary") != "local":
        return None
    rows = conn.execute(f"SELECT r.reader_model, count(*) {EARLIER} {_wanted(c)} GROUP BY 1 ORDER BY 2 DESC, 1",
                        _args(c, now)).fetchall()
    if not rows:
        return None
    from .analysis import llm_jobs
    # A name that isn't current (stand-ins now, or no longer) or another prompt: llm_jobs.sessions_needing_summary takes those as missing
    by_itself, of = conn.execute(
        f"""SELECT count(*) FILTER (WHERE NOT f.model = ANY(%(current)s) OR f.prompt_version <> %(version)s),
                   count(DISTINCT f.person_id) {EARLIER} {_wanted(c)}""",
        {**_args(c, now), "current": llm_jobs.current_models(c, "session_summary"),
         "version": llm_jobs.load_prompt("session_summary")[0]}).fetchone()
    people = conn.execute(
        f"""SELECT count(DISTINCT f.person_id) FROM findings f JOIN analysis_runs r ON r.id = f.run_id
                 JOIN persons p ON p.id = f.person_id AND NOT p.excluded AND (p.tracked OR NOT %(tracked_only)s)
            WHERE f.kind IN ('topic', 'open_loop', 'label') AND f.superseded_by IS NULL AND f.route = 'local'
              AND {ANOTHER}""", _args(c, now)).fetchone()[0]
    asked = conn.execute("""SELECT DISTINCT scope->'again' FROM jobs WHERE type = 'session_summary' AND scope ? 'again'
                              AND status IN ('pending', 'running')""").fetchall()
    own = rebuild.seconds_per_summary(conn, now)  # the new model's own pace, once it has written enough of them
    each, out = own or rebuild.seconds_per_summary(conn), _said(rows, now[0])
    return out | {"people": people, "running": any(same(now, a) for (a,) in asked), "by_itself": by_itself,
                  "kept": not by_itself and same(now, cfg.get_state(conn, KEPT)), "of": of,
                  "hidden": bool(by_itself) and same(now, cfg.get_state(conn, HIDDEN)),
                  "outside": [words for job, words in FOLLOWING.items() if cfg.route(c, job) == "outside"],
                  "goes_to": outside_key.target(conn, c).name,
                  "profile": cfg.route(c, "self_profile") == "outside", "place": gate.reader_place(c),
                  "surely_outside": gate.reader_surely_outside(c),
                  "each": each, "own_pace": own is not None, "takes": rebuild.how_long(out["left"] * each)}


def search(conn, c) -> dict | None:
    """The switch of the search model while conversations are still indexed by an earlier one: {"old", "new", "left",
    "waits" while nothing is sent to it}."""
    now = embedding.current(conn)
    if now is None or not c.get("analysis.embeddings", True):
        return None
    rows = embedding.replaced(conn, embed_alias(c))
    return _said(rows, embedding.name(conn, now)) | {"waits": bool(gate.embedding_refused(conn, c))} if rows else None


def make_again(conn, c) -> int:
    """Queue the summaries by an earlier model to be made again, a job for each chat, those with the newest
    conversations first. Returns the number of chats."""
    now = reader(conn, c)
    if now is None:
        return 0
    chats = conn.execute(f"SELECT s.chat_id {EARLIER} {_wanted(c)} GROUP BY 1 ORDER BY max(s.started_at) DESC, 1",
                         _args(c, now)).fetchall()
    for (chat_id,) in chats:
        jobs.enqueue(conn, "session_summary", {"chat_id": chat_id, "again": list(now)}, priority=PRIORITY)
    return len(chats)


def keep(conn, c) -> None:
    """Leave them as they are: Status stops asking until there is another model."""
    if now := reader(conn, c):
        cfg.set_state(conn, KEPT, list(now))


def hide(conn, c) -> None:
    """Put the notice on Status away until there is another model. Nothing else changes: a chat that gets no more messages
    could keep it there for good (#511)."""
    if now := reader(conn, c):
        cfg.set_state(conn, HIDDEN, list(now))


def with_earlier(conn, c, run_id: int | None, scope: dict, todo: list[tuple]) -> list[tuple] | None:
    """The summary job's conversations (llm_jobs.sessions_needing_summary) with those an earlier model summarised, for a
    job that the owner asked for. None once another model is in place than the one it was asked for, as with the old one
    put back: nothing is to be added then."""
    asked, last = tuple(scope["again"]), reader(conn, c)
    row = conn.execute("SELECT reader_model, reader_revision FROM analysis_runs WHERE id = %s", (run_id,)).fetchone()
    # The gateway may not have said when the run began, nor the model server which weights it has
    now = row if row and row[0] else last or asked
    if not now[1]:
        now = now[0], next((r for m, r in (last or asked, asked) if m == now[0] and r), None)
    if not same(now, asked):
        return None
    more = conn.execute(
        f"""SELECT s.id, s.started_at, s.content_hash, s.summary_failed_at IS NOT NULL {EARLIER} {_wanted(c)}
              AND s.chat_id = %(chat)s AND NOT s.id = ANY(%(there)s) ORDER BY s.started_at""",
        {**_args(c, now), "chat": scope["chat_id"], "there": [t[0] for t in todo]}).fetchall()
    return sorted([*todo, *more], key=lambda t: t[3])  # those that failed last, as there
