"""Which model made the search vectors (#390).

The app asks the gateway for an alias (analysis.models.embed, local-embed). Another model can be put behind the alias
without the app being told, and distances between two models' vectors mean nothing. So each vector records the model
that made it: the one the gateway routes the alias to and, where the model server gives one, the revision of its
weights. A search uses only the vectors of the model that made the question's own vector.

resolve() reads the model in place. When it isn't the one used last, it becomes the current one and the index is made
again in the background, one conversation at a time. Only a gateway that names another model changes it: an answer that
doesn't name one, or a list that takes too long, leaves the one read last. Pages, which hold no key for the gateway, go
by that one too.
"""
from __future__ import annotations

import logging

import psycopg

from . import config as cfg, jobs, logs
from .llm import LLM, LLMError, ModelChanged, ModelServerDown, NotOnYourNetwork, PlaceUnknown, embed_alias
from .privacy import gate

log = logging.getLogger(__name__)
DIMENSIONS = 1024  # of the vector column
PRIORITY = 55      # before the jobs that rank by the vectors
CHECK_SECONDS = 300  # how often the worker looks for another model behind the alias; a search looks each time
RETRY_AT_MOST = 24 * 3600  # an indexing that keeps failing is queued again at growing intervals, up to this one
RECORD_LOCK = 0x7EA1E3BD  # one process at a time records a model (pg_advisory_xact_lock)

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
    the one last used under that name, so a missed answer doesn't start the whole index again. The row with this very
    revision comes before one that has none."""
    row = conn.execute(
        """SELECT id FROM embedding_models WHERE name = %(n)s AND (%(r)s::text IS NULL OR revision IS NULL
                                                                  OR revision = %(r)s)
           ORDER BY revision = %(r)s DESC NULLS LAST, current_since DESC NULLS LAST, id DESC LIMIT 1""", {"n": model, "r": revision}).fetchone()
    return row[0] if row else None


def _record(conn, model: str, revision: str | None) -> int:
    """find(), or a new row. A revision learnt later is added to the row that had none. Call it with RECORD_LOCK held: two
    processes that read different things at once would otherwise each add a row."""
    found = find(conn, model, revision)
    if found is None:
        return conn.execute(
            "INSERT INTO embedding_models (name, revision) VALUES (%s, %s) RETURNING id", (model, revision)).fetchone()[0]
    if revision is not None:
        conn.execute("UPDATE embedding_models SET revision = %s WHERE id = %s AND revision IS NULL", (revision, found))
    return found


def resolve(conn, llm, queue: bool = True) -> int:
    """The id of the model behind the alias now, recorded as the current one; a change queues the indexing (not with
    queue=False, for the indexing itself). A gateway that answers without naming the model leaves the one recorded, if
    that was for the same alias: another alias (analysis.models.embed) may be another model.
    Raises ModelServerDown when the gateway doesn't answer: which vectors may be used isn't known then. A change is
    committed at once, so that no other session waits on it while this one's model call runs. A job that began before
    analysis.models.embed was changed carries on with its own alias, and that model isn't made the current one again.
    Another model is recorded only while it runs on your network, asked now: nothing is sent to it otherwise (#408), so the
    index that there is stays. NotOnYourNetwork or PlaceUnknown then, as LLM.embed raises them."""
    model, revision = llm.embed_identity()
    before = current(conn)
    if _for(conn, before, llm.embed_alias) and (model is None or _is(conn, before, model, revision)):
        return before
    llm.embed_on_your_network()
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (RECORD_LOCK,))
    before = current(conn)  # another process may have recorded it while this one waited
    c = cfg.Config.load(conn)
    first = conn.execute("SELECT NOT EXISTS (SELECT 1 FROM embedding_models)").fetchone()[0]
    same_alias = _for(conn, before, llm.embed_alias)
    if model is None and same_alias:
        found = before
    elif same_alias and _name_learnt(conn, before, llm.embed_alias, model, revision):
        found = before
    else:
        if model is None:  # nothing to go by but the last indexing run's record, or the alias itself
            model, revision = _last_run(conn, c, llm.embed_alias) or (llm.embed_alias, None)
        elif first and revision is None:  # the last one known under this name, not the first that _adopt meets
            model, revision = _last_run(conn, c, llm.embed_alias, model) or (model, None)
        found = _record(conn, model, revision)
    if first:
        _adopt(conn, c, llm.embed_alias, found)
    if (found != before or not same_alias) and (first or llm.embed_alias == embed_alias(c)):
        conn.execute("UPDATE embedding_models SET current_since = clock_timestamp(), alias = %s WHERE id = %s",
                     (llm.embed_alias, found))
        if before is not None:
            log.warning("the embedding model is now %s; the search index is made again with it", model)
        if queue and c.get("analysis.embeddings", True) and unindexed(conn, llm.embed_alias):
            jobs.enqueue(conn, "embed_sessions", {}, priority=PRIORITY)
    conn.commit()
    return found


def _for(conn, model_id: int | None, alias: str) -> bool:
    """Whether a recorded model is the one behind this alias."""
    return model_id is not None and conn.execute(
        "SELECT alias FROM embedding_models WHERE id = %s", (model_id,)).fetchone()[0] == alias


def _is(conn, model_id: int, model: str, revision: str | None) -> bool:
    """Whether a recorded model is this one, with nothing left to learn about it."""
    has = conn.execute("SELECT name, revision FROM embedding_models WHERE id = %s", (model_id,)).fetchone()
    return has[0] == model and (revision is None or has[1] == revision)


def _name_learnt(conn, model_id: int, alias: str, model: str | None, revision: str | None) -> bool:
    """A model recorded under the alias, because the gateway had never named it, gets its name once the gateway does.
    Nothing says that it is another one, so its vectors stay in use."""
    if model is None or model == alias or not _is(conn, model_id, alias, None) or find(conn, model, revision):
        return False
    conn.execute("UPDATE embedding_models SET name = %s, revision = %s WHERE id = %s", (model, revision, model_id))
    return True


def _runs(conn, c, alias: str) -> list[tuple]:
    """(start, the next one's start, model, revision) of each indexing run that recorded which model the alias went to."""
    from . import runs
    rows = conn.execute(
        """SELECT started_at, lead(started_at, 1, now()) OVER (ORDER BY started_at), models
           FROM analysis_runs WHERE kind = 'embed_sessions' ORDER BY started_at""").fetchall()
    known = [(start, end, *runs.model_behind(m.get("litellm"), m.get("model_server"), alias, runs.server_id(c, alias)))
             for start, end, m in ((start, end, models or {}) for start, end, models in rows)]
    return [r for r in known if r[2] is not None]


def _last_run(conn, c, alias: str, name: str | None = None) -> tuple[str, str | None] | None:
    """The model of the last indexing run, or the last revision of the one with this name."""
    known = [(model, revision) for _start, _end, model, revision in _runs(conn, c, alias)]
    if (name := name or (known[-1][0] if known else None)) is None:
        return None
    return name, next((r for m, r in reversed(known) if m == name and r is not None), None)


def _adopt(conn, c, alias: str, now: int) -> None:
    """Once, after the upgrade: give the vectors made before this their model. Each indexing run recorded which model
    the alias went to, so a vector made by another one is told apart and made again. One with no such record is
    taken to be the current model's: nothing says otherwise, and an upgrade shouldn't make everyone index again."""
    for start, end, model, revision in _runs(conn, c, alias):
        made_by = _record(conn, model, revision)
        if made_by != now:
            conn.execute("""UPDATE embeddings SET embedding_model_id = %s WHERE scope = 'session' AND model = %s
                              AND embedding_model_id IS NULL AND created_at >= %s AND created_at <= %s""",
                         (made_by, alias, start, end))
    conn.execute("""UPDATE embeddings SET embedding_model_id = %s
                    WHERE scope = 'session' AND model = %s AND embedding_model_id IS NULL""", (now, alias))


def vectors(conn, llm, texts: list[str], for_index: bool = True) -> tuple[int, list[list[float]]]:
    """(the model's id, a vector for each text). The model is read after each call, and vectors made while another one
    was on record are dropped and asked for again (not the very first ones, with nothing on record).
    for_index: refuse a model whose vectors don't fit the index."""
    before = current(conn)
    if before is not None and not _for(conn, before, llm.embed_alias):
        before = resolve(conn, llm)
    for _try in range(3):
        made = llm.embed(texts)
        after = resolve(conn, llm)
        if before is None or after == before:
            break
        before = after
    else:
        raise ModelChanged("the embedding model kept changing while it was asked")
    if for_index:
        fits(conn, after, made)
    return after, made


def fits(conn, model: int, made: list[list[float]]) -> None:
    """Refuse a model whose vectors don't fit the index."""
    if any(len(v) != DIMENSIONS for v in made):
        raise LLMError(f"The embedding model {name(conn, model)} gives {len(made[0]):,} numbers for each text, and the "
                       f"search index needs {DIMENSIONS:,}. Choose a model with {DIMENSIONS:,} dimensions, such as "
                       "bge-m3.")


def unindexed(conn, alias: str) -> bool:
    """Whether a current summary has no vector made from it by the current model."""
    return conn.execute(
        f"""SELECT 1 FROM findings f WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND NOT EXISTS (
              SELECT 1 FROM embeddings e WHERE e.scope = 'session' AND e.ref_id = f.session_id AND e.model = %s
                AND e.finding_id = f.id AND e.embedding_model_id IS NOT DISTINCT FROM {CURRENT}) LIMIT 1""",
        (alias,)).fetchone() is not None


# Vectors of an earlier model, or made under another alias, of summaries the current one has no vector of yet.
REPLACED = f"""FROM embeddings e JOIN findings f ON f.id = e.finding_id AND f.superseded_by IS NULL
               WHERE e.scope = 'session' AND NOT EXISTS (
                 SELECT 1 FROM embeddings n WHERE n.scope = 'session' AND n.model = %s AND n.finding_id = f.id
                   AND n.embedding_model_id IS NOT DISTINCT FROM {CURRENT})"""


def being_replaced(conn, alias: str) -> bool:
    """Whether vectors of an earlier model, or made under another alias, are still waiting to be made again."""
    return conn.execute(f"SELECT 1 {REPLACED} LIMIT 1", (alias,)).fetchone() is not None


def replaced(conn, alias: str) -> list[tuple[str, int]]:
    """Those conversations by the model that indexed them last: (its name, how many), most first."""
    return conn.execute(
        f"""SELECT coalesce(m.name, o.model), count(*)
            FROM (SELECT DISTINCT ON (f.id) e.model, e.embedding_model_id {REPLACED} ORDER BY f.id, e.created_at DESC) o
            LEFT JOIN embedding_models m ON m.id = o.embedding_model_id GROUP BY 1 ORDER BY 2 DESC, 1""",
        (alias,)).fetchall()


def queue_missing(conn, c, alias: str) -> None:
    """Queue the indexing when a conversation has no vector and no indexing waits or runs: a job that failed for good
    would leave search without them. The same for what connected apps search."""
    from . import app_index

    if unindexed(conn, alias) and _may_queue(conn, "embed_sessions"):
        jobs.enqueue(conn, "embed_sessions", {}, priority=PRIORITY)
    if _may_queue(conn, app_index.JOB):
        app_index.queue(conn, c)


def _may_queue(conn, job_type: str) -> bool:
    """One that fails again waits twice as long each time, so a model that can't be used (another number of dimensions, say)
    isn't loaded all day. Another model starts its own at once (resolve), and only what failed since it is in place counts."""
    waits, tries, since = conn.execute(
        """SELECT count(*) FILTER (WHERE status NOT IN ('done', 'failed')),
                  count(*) FILTER (WHERE failed), extract(epoch FROM now() - max(finished_at) FILTER (WHERE failed))
           FROM (SELECT status, finished_at, status = 'failed' AND finished_at > (SELECT max(current_since) FROM embedding_models)
                          AND id > coalesce((SELECT max(id) FROM jobs WHERE type = %(type)s AND status = 'done'), 0) AS failed
                 FROM jobs WHERE type = %(type)s) j""", {"type": job_type}).fetchone()
    return not (waits or (tries > 1 and since < min(CHECK_SECONDS * 2 ** min(tries - 1, 20), RETRY_AT_MOST)))


def check(conn, c) -> None:
    """The worker's look at the model behind the alias, at its start and every few minutes: a change of model starts
    the new index before anyone searches, and an index that isn't whole is carried on with. A gateway that doesn't
    answer is asked again next time, and nothing that it or the model server says stops the worker's other work. With
    indexing off it still looks: a question or an AI client's search compares with the vectors there are."""
    llm = LLM(c, conn)
    indexing = c.get("analysis.embeddings", True) and not gate.embedding_refused(conn, c)  # nothing is sent then (#408)
    try:
        resolve(conn, llm, queue=indexing)
        if indexing:
            queue_missing(conn, c, llm.embed_alias)
    except (ModelServerDown, NotOnYourNetwork, PlaceUnknown):
        conn.rollback()
    except psycopg.Error:
        raise
    except Exception as e:
        conn.rollback()
        log.warning("couldn't look which embedding model is in place: %s", logs.what(e))
    finally:
        llm.http.close()
