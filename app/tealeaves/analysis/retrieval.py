"""Retrieval for the jobs that read many conversations (#87).

With analysis.retrieval on, a job that has more summarised conversations in its window than
analysis.retrieval_sessions reads that many instead of the newest: half are the conversations whose summary is
closest to the job's question (by their bge-m3 embedding, pgvector cosine distance), and half are spread evenly
over the window, so a few salient moments don't crowd out ordinary weeks (which would skew trait ratings). A
conversation without an embedding yet can only be picked by the spread, and so can every one while the embedding model
isn't on your network, as nothing is sent to it then (#408). What was read, and how it was chosen, is
recorded on each finding (input_ref.chosen).

Off by default: the issue's accuracy check (the profiles and open loops with full context on the 64k model, against
retrieval) runs on the server first.
"""
from __future__ import annotations

import json

from ..llm import NotOnYourNetwork

# What each job looks for. Plain words: the embedding model reads them like a summary.
QUERIES = {
    "open_loops": "plans, promises and favours someone said they would do, questions left unanswered, things to "
                  "follow up on later",
    "person_labels": "how they feel and react, what they value, opinions, personal news, worries, jokes, "
                     "disagreements and how they were handled",
    "self_profile": "how I feel and react, what I value, opinions, personal news, worries, jokes, disagreements "
                    "and how they were handled",
}
DEFAULT_SESSIONS = 200
_query_cache: dict[tuple[str, str], list[float]] = {}


def on(c) -> bool:
    return bool(c.get("analysis.retrieval"))


def limit(c) -> int:
    try:
        return max(10, int(c.get("analysis.retrieval_sessions") or DEFAULT_SESSIONS))
    except (TypeError, ValueError):
        return DEFAULT_SESSIONS


def _query_vector(llm, job_type: str) -> list[float]:
    key = (llm.embed_alias, job_type)
    if key not in _query_cache:
        _query_cache[key] = llm.embed([QUERIES[job_type]])[0]
    return _query_cache[key]


def spread(items: list, n: int) -> list:
    """n items evenly spaced through items (kept in their order), first and last included."""
    if n <= 0:
        return []
    if n >= len(items):
        return list(items)
    if n == 1:
        return [items[len(items) // 2]]
    step = (len(items) - 1) / (n - 1)
    return [items[round(i * step)] for i in range(n)]


def choose(conn, llm, job_type: str, sessions: list[tuple], n: int,
           match: bool = True) -> tuple[list[tuple], dict]:
    """sessions: (session id, started_at, ...) in time order. Returns the chosen ones, still in time order, and a
    note of how they were chosen. Fewer than n sessions are all kept. Without match,
    and when the embedding model is refused, all of them are an even spread. PlaceUnknown is the caller's to wait on."""
    if len(sessions) <= n:
        return sessions, {"how": "all", "read": len(sessions), "of": len(sessions)}
    want_match = n // 2
    ids = [s[0] for s in sessions]
    try:
        query = _query_vector(llm, job_type) if match else None
    except NotOnYourNetwork:
        query = None
    rows = conn.execute(
        """SELECT e.ref_id FROM embeddings e
           JOIN findings f ON f.id = e.finding_id AND f.kind = 'summary' AND f.superseded_by IS NULL
           WHERE e.scope = 'session' AND e.model = %s AND e.ref_id = ANY(%s)
           ORDER BY e.vector <=> %s::vector LIMIT %s""",
        (llm.embed_alias, ids, json.dumps(query), want_match)).fetchall() if query else []
    matched = {r[0] for r in rows}
    rest = [s for s in sessions if s[0] not in matched]
    spread_part = spread(rest, n - len(matched))
    keep = matched | {s[0] for s in spread_part}
    chosen = [s for s in sessions if s[0] in keep]
    return chosen, {"how": "retrieval", "read": len(chosen), "of": len(sessions), "by_match": len(matched),
                    "spread": len(spread_part)}


def words(note: dict) -> str:
    if note.get("how") != "retrieval":
        return ""
    return (f"read {note['read']} of {note['of']} conversations: {note['by_match']} closest to what the job looks "
            f"for, {note['spread']} spread over the window")

