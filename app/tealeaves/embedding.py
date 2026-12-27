"""Which model made the search vectors (#390).

The app asks the gateway for an alias (analysis.models.embed, local-embed). Another model can be put behind the alias
without the app being told, and distances between two models' vectors mean nothing. So each vector records the model
that made it: the one the gateway routes the alias to and, where the model server gives one, the revision of its
weights. A search uses only the vectors of the model that made the question's own vector.

resolve() reads the model in place. When it isn't the one used last, it becomes the current one and the index is made
again in the background, one conversation at a time. Pages, which hold no key for the gateway, go by the last one read.
"""
from __future__ import annotations

import logging

from . import config as cfg, jobs
from .llm import LLM, LLMError, ModelServerDown

log = logging.getLogger(__name__)
DIMENSIONS = 1024  # of the vector column
PRIORITY = 55      # before the jobs that rank by the vectors
CHECK_SECONDS = 300  # how often the worker looks for another model behind the alias; a search looks each time

# The model used last, as a subquery. NULL before the first reading, like a vector no model is recorded for yet, so
# compare with IS NOT DISTINCT FROM.
CURRENT = ("(SELECT id FROM embedding_models WHERE current_since IS NOT NULL "
           "ORDER BY current_since DESC, id DESC LIMIT 1)")


def current(conn) -> int | None:
    return conn.execute(f"SELECT {CURRENT}").fetchone()[0]


def name(conn, model_id: int) -> str:
    return conn.execute("SELECT name FROM embedding_models WHERE id = %s", (model_id,)).fetchone()[0]


def find(conn, model: str, revision: str | None) -> int | None:
    """The recorded model that this is. A server that gives no revision now (busy, or it never does) is taken to have
    the one last used under that name, so a missed answer doesn't start the whole index again."""
    row = conn.execute(
        """SELECT id FROM embedding_models WHERE name = %(n)s AND (%(r)s::text IS NULL OR revision IS NULL
                                                                  OR revision = %(r)s)
           ORDER BY current_since DESC NULLS LAST, id DESC LIMIT 1""", {"n": model, "r": revision}).fetchone()
    return row[0] if row else None


def _record(conn, model: str, revision: str | None) -> int:
    """find(), or a new row. A revision learnt later is added to the row that had none."""
    found = find(conn, model, revision)
    if found is None:
        return conn.execute(
            """INSERT INTO embedding_models (name, revision) VALUES (%s, %s)
               ON CONFLICT (name, revision) DO UPDATE SET name = EXCLUDED.name RETURNING id""",
            (model, revision)).fetchone()[0]
    if revision is not None:
        conn.execute("UPDATE embedding_models SET revision = %s WHERE id = %s AND revision IS NULL", (revision, found))
    return found


def resolve(conn, llm, queue: bool = True) -> int:
    """The id of the model behind the alias now, recorded as the current one; a change queues the indexing (not with
    queue=False, for the indexing itself). Raises ModelServerDown when the gateway
    doesn't answer: which vectors may be used isn't known then. A change is committed at once, so that no other session
    waits on it while this one's model call runs."""
    model, revision = llm.embed_identity()
    before = current(conn)
    if (found := find(conn, model, revision)) is not None and found == before and (
            revision is None or conn.execute("SELECT revision FROM embedding_models WHERE id = %s",
                                             (found,)).fetchone()[0] is not None):
        return found
    first = conn.execute("SELECT NOT EXISTS (SELECT 1 FROM embedding_models)").fetchone()[0]
    found = _record(conn, model, revision)
    if first:
        _adopt(conn, llm.embed_alias, found)
    if found != before:
        conn.execute("UPDATE embedding_models SET current_since = clock_timestamp() WHERE id = %s", (found,))
        if before is not None:
            log.warning("the embedding model is now %s; the search index is made again with it", model)
        if queue and cfg.Config.load(conn).get("analysis.embeddings", True) and unindexed(conn, llm.embed_alias):
            jobs.enqueue(conn, "embed_sessions", {}, priority=PRIORITY)
    conn.commit()
    return found


def _adopt(conn, alias: str, now: int) -> None:
    """Once, after the upgrade: give the vectors made before this their model. Each indexing run recorded which model
    the alias went to, so a vector made by another one is told apart and made again. One with no such record is
    taken to be the current model's: nothing says otherwise, and an upgrade shouldn't make everyone index again."""
    from . import runs
    rows = conn.execute(
        """SELECT started_at, lead(started_at, 1, now()) OVER (ORDER BY started_at), models
           FROM analysis_runs WHERE kind = 'embed_sessions' ORDER BY started_at""").fetchall()
    for start, end, models in rows:
        routes, served = (models or {}).get("litellm"), (models or {}).get("model_server")
        if not routes:
            continue
        made_by = _record(conn, *runs.model_behind(routes, served, alias))
        if made_by != now:
            conn.execute("""UPDATE embeddings SET embedding_model_id = %s WHERE scope = 'session' AND model = %s
                              AND embedding_model_id IS NULL AND created_at >= %s AND created_at <= %s""",
                         (made_by, alias, start, end))
    conn.execute("""UPDATE embeddings SET embedding_model_id = %s
                    WHERE scope = 'session' AND model = %s AND embedding_model_id IS NULL""", (now, alias))


def vectors(conn, llm, texts: list[str], for_index: bool = True) -> tuple[int, list[list[float]]]:
    """(the model's id, a vector for each text). The model is read before and after, so vectors made while another
    was put in place are dropped and asked for again. for_index: refuse a model whose vectors don't fit the index."""
    before = resolve(conn, llm)
    for _try in range(3):
        made = llm.embed(texts)
        after = resolve(conn, llm)
        if after == before:
            break
        before = after
    else:
        raise LLMError("the embedding model kept changing while it was asked")
    if for_index and any(len(v) != DIMENSIONS for v in made):
        raise LLMError(f"The embedding model {name(conn, after)} gives {len(made[0]):,} numbers for each text, and the "
                       f"search index needs {DIMENSIONS:,}. Choose a model with {DIMENSIONS:,} dimensions, such as "
                       "bge-m3.")
    return after, made


def unindexed(conn, alias: str) -> bool:
    """Whether a current summary has no vector made from it by the current model."""
    return conn.execute(
        f"""SELECT 1 FROM findings f WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND NOT EXISTS (
              SELECT 1 FROM embeddings e WHERE e.scope = 'session' AND e.ref_id = f.session_id AND e.model = %s
                AND e.finding_id = f.id AND e.embedding_model_id IS NOT DISTINCT FROM {CURRENT}) LIMIT 1""",
        (alias,)).fetchone() is not None


def being_replaced(conn, alias: str) -> bool:
    """Whether vectors of an earlier model are still waiting to be made again."""
    return conn.execute(
        f"""SELECT 1 FROM embeddings e JOIN findings f ON f.id = e.finding_id AND f.superseded_by IS NULL
            WHERE e.scope = 'session' AND e.model = %s AND e.embedding_model_id IS DISTINCT FROM {CURRENT} LIMIT 1""",
        (alias,)).fetchone() is not None


def check(conn, c) -> None:
    """The worker's look at the model behind the alias, at its start and every few minutes: a change of model starts
    the new index before anyone searches. A gateway that doesn't answer is asked again next time."""
    if not c.get("analysis.embeddings", True):
        return
    llm = LLM(c, conn)
    try:
        resolve(conn, llm)
    except ModelServerDown:
        conn.rollback()
    finally:
        llm.http.close()
