"""Worker: one loop per queue (cpu and gpu), each running one job at a time.

Pipeline after an import:
post_import (cpu) -> sessions rebuilt for changed chats -> classify (gpu) -> rollups (cpu) -> metrics_push (cpu)
                                                        -> index_passages (cpu)
                                                        -> session_summary per tracked direct chat (gpu)
                                                           -> open_loops, topics, person_labels per person (gpu)
                                                           -> self_profile (gpu) -> rollups -> metrics_push
"""
from __future__ import annotations

import json
import logging
import threading
import time

from . import config as cfg
from . import app_index, app_messages, chat_accounts, chats, check_jobs, check_status, db, embedding, health, jobs, logs, model_download, model_errors, model_test, models, outside_key, passage_vectors, rebuild, runs, search_asks, search_index
from .analysis import classifier, llm_jobs, sessions, stats
from .llm import LLM, ModelMissing, ModelServerDown, ModelTooSlow, NotOnYourNetwork, NamesUnchecked, PlaceUnknown, PlaceUnsaid, embed_alias
from .metrics import push
from .privacy import gate, outbound

log = logging.getLogger(__name__)


def h_post_import(conn, c, job_id, scope):
    gap = float(c.get("analysis.session_gap_hours") or 3)
    out = []
    for chat_id in scope.get("chat_ids", []):
        out.append(sessions.build_sessions(conn, chat_id, gap))
        conn.commit()
        chats.hold_people(conn)  # as an import does, before it looks at the chat's row
        chat_accounts.drop_empty(conn, chat_id)
        conn.commit()
    jobs.enqueue(conn, "classify", {}, priority=20)
    jobs.enqueue(conn, "rollups", {}, priority=30)
    search_index.queue(conn)
    _queue_llm(conn, c, scope.get("chat_ids", []))
    _queue_check_start(conn, c)
    return {"chats": len(out), "sessions_created": sum(o["created"] for o in out),
            "sessions_changed": sum(o["changed"] for o in out)}


def _queue_llm(conn, c, chat_ids):
    """Session summaries for tracked direct chats, ordered by recent message volume (most first)."""
    tracked_only = c.get("analysis.tracked_only_llm", True)
    rows = conn.execute(
        """SELECT ch.id, (SELECT count(*) FROM messages m WHERE m.chat_id = ch.id
                           AND m.sent_at > now() - interval '90 days') AS recent
           FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE ch.id = ANY(%s) AND ch.kind = 'direct' AND ch.skipped_reason IS NULL AND NOT ch.excluded
             AND NOT p.excluded AND (p.tracked OR NOT %s)
           ORDER BY recent DESC""",
        (list(chat_ids), tracked_only),
    ).fetchall()
    for rank, (chat_id, _recent) in enumerate(rows):
        jobs.enqueue(conn, "session_summary", {"chat_id": chat_id}, priority=40 + min(rank, 50))
    if c.get("analysis.embeddings", True):
        jobs.enqueue(conn, "embed_sessions", {}, priority=95)


def h_classify(conn, c, job_id, scope):
    total = 0
    while True:
        n = classifier.classify_pending(conn, c)
        conn.commit()
        total += n
        if n == 0:
            break
    jobs.enqueue(conn, "rollups", {}, priority=30)
    return {"scored": total}


def h_rollups(conn, c, job_id, scope, run_id=None):
    me = db.ensure_me(conn, c)
    res = stats.rebuild_rollups(conn, c, me, run_id=run_id)
    push.settle_address(conn, c)
    if c.get("metrics.push_after_import", True) and push.address(conn, c):
        jobs.enqueue(conn, "metrics_push", {}, priority=35)
    push.ask_again(conn, c)
    return res


def h_metrics_push(conn, c, job_id, scope):
    """A push that fails (VictoriaMetrics down) fails this job only: it is tried again like any job and shows on
    Status, and no other job waits for it."""
    return push.push(conn, c)


def _queue_indexing(conn, c) -> None:
    """Index summaries that have no vector made from them: at start, as after the upgrade that records which summary a
    vector was made from (#278) nothing else would until the next import, and once the embedding model is on your
    network again (#408). The CPU queue's first pass looks whether another embedding model is in place (#390)."""
    if c.get("analysis.embeddings", True) and embedding.unindexed(conn, embed_alias(c)):
        jobs.enqueue(conn, "embed_sessions", {}, priority=95)
    app_index.queue(conn, c)


def _queue_scoring(conn) -> None:
    """Score what was left without a mood, so that its step on Status reaches its total without an import (#599)."""
    if classifier.queue_unscored(conn):
        jobs.enqueue(conn, "classify", {}, priority=20)


def _queue_count(conn) -> None:
    """Count the figures again after an update that counts them differently, without waiting for an import (#614). The newest
    count says which version it was, also one that failed or was cut short: that job had its tries, or is still waiting for
    one, and another at each start would be more of the same. With no count yet there are no figures to replace."""
    newest = conn.execute("""SELECT versions->>'stats' FROM analysis_runs WHERE kind = 'rollups'
                             ORDER BY id DESC LIMIT 1""").fetchone()
    if newest and newest[0] != stats.STATS_VERSION:
        jobs.enqueue(conn, "rollups", {}, priority=30)


def _settle_figures(conn, c) -> None:
    """Where the figures go now (#430), and a push for an address set since, so it doesn't wait for the next import."""
    push.settle_address(conn, c)
    if c.get("metrics.push_after_import", True) and push.due(conn, c):
        jobs.enqueue(conn, "metrics_push", {}, priority=35)


def _drop_pushes(conn, c) -> None:
    """With nowhere to send the figures, the pushes that failed or still wait for an address go, so Status and the
    Overview don't ask you to look at them (#430)."""
    if push.settled(conn, c) and not push.address(conn, c):
        conn.execute("DELETE FROM jobs WHERE type = 'metrics_push' AND status IN ('failed', 'pending')")


def _settle_statuses(conn) -> None:
    """Work the check statuses out again where there are any (#560): one stored by an earlier version can rest on what that
    version compared, such as an outside model's summaries, and nothing in it says so. A row is stored only for one that
    comes out differently."""
    if conn.execute("SELECT EXISTS (SELECT 1 FROM metric_status)").fetchone()[0]:
        check_status.refresh_quietly(conn)


def _queue_check_start(conn, c) -> None:
    """The reviewing model's labels for the Checks batches (#176), where the reviewing model labels at least one kind through the MCP server."""
    if any(cfg.check_route(c, j) == "mcp" for j in cfg.CHECK_JOB_TYPES):
        jobs.enqueue(conn, "check_start", {}, priority=60)


def h_check_start(conn, c, job_id, scope):
    """The reviewing model's labels for the Checks batches (#176): a batch for each kind that has none, ready for the reviewing model to label
    through the MCP server."""
    return check_jobs.start(conn, c)


def h_index_passages(conn, c, job_id, scope):
    """The index of the words in your messages (#295): what isn't in it yet."""
    out = search_index.build(conn, lambda: jobs.others_first(conn, job_id))
    passage_vectors.queue(conn, c)
    app_messages.queue_due(conn, c)
    return out


def h_app_messages(conn, c, job_id, scope):
    """The texts that connected apps search messages in (#295): what your own model needn't read."""
    if app_messages.work(conn, c, None, lambda: jobs.others_first(conn, job_id) and "another job"):
        app_messages.queue(conn)
    elif app_messages.reads_with_own_model(now := cfg.Config.load(conn)):
        app_messages.queue_reading(conn, now)
    return {}


def h_track_changed(conn, c, job_id, scope):
    """You marked someone tracked in the web UI: queue their summaries."""
    rows = conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (scope["person_id"],)).fetchall()
    _queue_llm(conn, c, [r[0] for r in rows])
    return {"chats": len(rows)}


CPU_HANDLERS = {"post_import": h_post_import, "rollups": h_rollups, "metrics_push": h_metrics_push,
                "track_changed": h_track_changed, "check_start": h_check_start,
                search_index.JOB: h_index_passages, app_messages.JOB: h_app_messages}
GPU_HANDLERS = {"classify": h_classify, "model_test": model_test.handle}


# Jobs whose output is analysis results get a run record (tealeaves.runs).
RECORDED_JOBS = {"rollups"} | set(llm_jobs.HANDLERS)
ASKS_MODEL = jobs.MODEL_TYPES | {"model_test"}
OWN_WORDS = ASKS_MODEL | {search_index.JOB, app_messages.JOB}  # an error of theirs can quote what they read or were storing, so only its kind is kept


def start_run(conn, c, job_id, job_type) -> int | None:
    if job_type not in RECORDED_JOBS:
        return None
    if job_type == "rollups":
        model = classifier.active_model(conn, c)
        return runs.start(conn, "rollups", c, job_id,
                          models={"sentiment": f"{model[0]}@{model[1]}" if model else None},
                          versions={"stats": stats.STATS_VERSION})
    return runs.start(conn, job_type, c, job_id,
                      models={"model_server": runs.model_server_models(c), "litellm": runs.litellm_routes(c)})


def finish_run(conn, run_id, status, result=None) -> None:
    """Mark the run done, failed or held; for LLM runs, record the models and prompts its findings used.
    On the failure paths a problem here is logged, never raised, so the job itself is still marked."""
    if run_id is None:
        return
    try:
        kind = conn.execute("SELECT kind FROM analysis_runs WHERE id = %s", (run_id,)).fetchone()[0]
        models, versions = runs.finding_provenance(conn, run_id) if kind != "rollups" else ({}, {})
        runs.finish(conn, run_id, status, result=model_errors.marked(result), models=models, versions=versions)
        if status == "done" and kind in check_status.REFRESH_KINDS:  # how far each metric is checked (#36)
            check_status.refresh_quietly(conn, run_id)
    except Exception as e:
        if status == "done":
            raise
        conn.rollback()
        log.warning("could not record run %s as %s: %s", run_id, status, logs.what(e))


def run_job(conn, c, llm, job_id, job_type, scope, run_id=None, goes_first=None):
    if job_type == "rollups":
        return h_rollups(conn, c, job_id, scope, run_id=run_id)
    if job_type in CPU_HANDLERS:
        return CPU_HANDLERS[job_type](conn, c, job_id, scope)
    if job_type in GPU_HANDLERS:
        return GPU_HANDLERS[job_type](conn, c, job_id, scope)
    if job_type in llm_jobs.HANDLERS:
        ctx = llm_jobs.Ctx(conn, c, llm, job_id, run_id=run_id, goes_first=goes_first)
        return llm_jobs.HANDLERS[job_type](ctx, scope)
    raise ValueError(f"unknown job type {job_type}")


def model_slots(c) -> int:
    """Model jobs to run at once (#90): analysis.model_slots, 1 to 4."""
    try:
        return min(4, max(1, int(c.get("analysis.model_slots") or 1)))
    except (TypeError, ValueError):
        return 1


RECONNECT_SECONDS = (3, 10, 30, 60)  # waits before each try to reach the database again, then every minute


def _reconnect(conn, tries: int):
    """A fresh connection after a database error, once the backoff for this try has passed (#236)."""
    try:
        conn.close()
    except Exception:  # already broken: nothing to close cleanly
        pass
    time.sleep(RECONNECT_SECONDS[min(tries, len(RECONNECT_SECONDS) - 1)])
    return db.connect()


def _put_back(conn, job_id: int, attempts: int, e: Exception) -> None:
    """The job a lost connection interrupted goes back to pending (or fails after its tries), so it doesn't stay
    marked running until the worker restarts. Best effort: if the database is still away, _keep_lock takes it back later. Not one
    that another worker took up meanwhile, or it would run twice (#511)."""
    try:
        if not jobs.still_runs(conn, job_id, attempts):
            conn.commit()
            return
        jobs.fail(conn, job_id, attempts, f"the connection to the database was lost during this job: {logs.what(e)}")
        conn.commit()
    except Exception as again:
        log.warning("could not put job %s back after the database came back: %s", job_id, logs.what(again))


READER_LOOK_SECONDS = 60
SETTLE_FOR = 600  # seconds after its start that the worker looks for the stack's own VictoriaMetrics, which may start later


def loop(queue: str, stop: threading.Event, once: bool = False, models_only: bool = False) -> int:
    """Run jobs from one queue. With once=True, return when the queue is empty (for tests and backfills).
    models_only: an extra model slot (#90), which leaves the GPU's other jobs (mood scoring, embeddings) to the
    first, so the GPU never loads two of those at once. A database error outside a job's own handling (the database
    restarting, say) doesn't end the loop: it reconnects, puts the job it was on back, and carries on (#236)."""
    ran = 0
    conn = db.connect()
    state = {"budget_checked": 0.0, "embedding_checked": 0.0, "started": time.time()}
    tries = 0
    while not stop.is_set():
        try:
            outcome = _pass(queue, conn, once, models_only, state)
        except Exception as e:
            log.error("[%s] lost the database: %s; connecting again", queue, logs.what(e))
            conn = _reconnect(conn, tries)
            tries += 1
            if (job := getattr(e, "tealeaves_job", None)) is not None:
                _put_back(conn, *job, e)
                RUNNING.discard(job[0])
            continue
        tries = 0
        if outcome == "empty":
            break
        ran += outcome == "ran"
    conn.close()
    return ran


def _look_at_reader(conn, c) -> None:
    """Record where your own model runs, for the web app and the MCP server (#102), and which model it is (#457)."""
    gate.record_place(conn, c)
    conn.commit()  # the servers can take a while to answer the next question
    gate.record_reader(conn, c)
    conn.commit()
    gate.record_listed(conn, c)  # (#8)
    conn.commit()


def watch_reader(stop: threading.Event) -> None:
    """The worker's thread for that, once a minute: the MCP server goes by it, and would refuse free text once it is old,
    as during a long import if only the queue looked between two jobs (#511). Each time is a new look."""
    while not stop.is_set():
        try:
            with db.tx() as conn:
                _look_at_reader(conn, cfg.Config.load(conn))
        except Exception as e:  # the database restarting, say: the next look starts over
            log.warning("could not look where your own model runs: %s", logs.what(e))
        stop.wait(READER_LOOK_SECONDS)


def _look_at_gateway(conn, c) -> None:
    models.record(conn, c)  # which model each name goes to, for the Models page (#391)
    conn.commit()  # it may have written what is known of a server, which jobs write in an order of their own
    outside_key.look(conn, c)  # whether the outside model is another one since, and its key can be read (#8)
    conn.commit()


def watch_gateway(stop: threading.Event) -> None:
    """The worker's thread for that, once a minute, also while a long job runs: the pages say by it what the model gateway has."""
    while not stop.is_set():
        try:
            with db.tx() as conn:
                _look_at_gateway(conn, cfg.Config.load(conn))
        except Exception as e:  # the database restarting, say: the next look starts over
            log.warning("could not look at the model gateway: %s", logs.what(e))
        stop.wait(READER_LOOK_SECONDS)


def _queue_ungrouped(conn, c) -> None:
    """Group the topics that stayed ungrouped because a model or the gate wasn't there for it (#408, #472). The job starts
    from the stored topics, so no model reads the summaries a second time. Topics of another route than the one set now wait
    for the run that makes them again."""
    for (pid,) in conn.execute(
            """SELECT DISTINCT person_id FROM findings WHERE kind = 'topic' AND superseded_by IS NULL
                 AND route = %s AND input_ref->'fit' ? 'grouping_failed' ORDER BY person_id""",
            (cfg.route(c, "topics"),)).fetchall():
        jobs.enqueue(conn, "topics", {"person_id": pid, "group": True}, priority=90)


def _leave(conn, c, models_only: bool) -> tuple[str, ...]:
    """The types of job that this thread doesn't take now. Model jobs wait outside analysis.llm_hours, for a minute at
    a time while the model they need isn't there, and until there is one on an install without a model (#587)."""
    leave = set().union(*models.left(conn, c).values())
    if models_only:
        leave = leave | (jobs.GPU_TYPES - jobs.CHAT_TYPES)
    return tuple(leave)


def _between(conn, llm, job_id: int, models_only: bool) -> str | None:
    """Between two conversations of a long job: a reading model that answered is up from now on, not only once the job ends,
    so that Status doesn't say meanwhile that summaries wait for it (#602). Then whether the job is to stop for another."""
    reader = llm.local_alias
    if reader in llm.answered and (health.state(conn, reader)["down_since"] or health.missing(conn, reader)):
        health.mark_ok(conn, reader)
        conn.commit()
    return _goes_first(conn, job_id, models_only)


def _goes_first(conn, job_id: int, models_only: bool) -> str | None:
    """Whether the job this thread runs is to stop for another (jobs.goes_first): only for one that this thread would
    then take, by the settings as they are now."""
    if jobs.gpu_hold(conn) is not None:
        return None
    jobs.index_soon(conn)
    c = cfg.Config.load(conn)
    if (first := jobs.goes_first(conn, job_id, _leave(conn, c, models_only))) is None:
        return None
    try:  # a question and the indexing begin with the search model, which gets nothing while its address can't be looked up (#408)
        return first if gate.network_place(c, embed_alias(c)) not in ("unknown", "gateway_unknown") else None
    except ModelServerDown:
        return None


def _pass(queue: str, conn, once: bool, models_only: bool, state: dict) -> str:
    """One pass of loop(): "ran" a job, "waited" (nothing to do), or "empty" when once=True and nothing is left.
    state carries when this thread last checked the outside model budget and the embedding model."""
    c = cfg.Config.load(conn)
    conn.commit()
    if queue == "cpu" and time.time() - state["budget_checked"] > 60:  # one thread is enough
        state["budget_checked"] = time.time()
        if (n := outbound.release_budget_waits(conn, c)):
            log.info("the outside model budget has room again: %s waiting requests queued", n)
        jobs.drop_answers(conn)
        gate.try_presidio(conn, c)
        if (n := outbound.release_questions(conn, c)):
            log.info("your own model answers questions now: %s waiting questions queued", n)
        if (n := outbound.release_gate_waits(conn, c)):
            log.info("the privacy checks let them go: %s waiting requests to the outside model queued", n)
        if time.time() - state.get("started", 0) < SETTLE_FOR and not push.settled(conn, c):
            _settle_figures(conn, c)
        if once:  # otherwise watch_reader does it, also while a long job runs here
            _look_at_reader(conn, c)
        if (n := rebuild.write_from_names(conn, c)):
            log.info("summaries in %s chats are written again from names", n)
        conn.commit()
        if once:  # otherwise watch_gateway does it
            _look_at_gateway(conn, c)
        model_test.after_change(conn, c)  # a new or changed model is tested once (#392)
        conn.commit()  # the gateway can take a while to answer the next question
        if (place := gate.record_embedding(conn, c)) not in (None, "gateway"):
            health.gateway_answered(conn)  # it was asked, and it answered
        conn.commit()  # a job that wrote the note below marks the server up after it, so don't hold the one for the other
        # What went without the embedding model while nothing was sent to it (#408). The note goes only if it is still
        # the one read here: a job that just wrote a newer one may have stored nothing yet, and is seen to next time.
        if place == "lan" and (note := cfg.get_state(conn, gate.SKIPPED_KEY)) and conn.execute(
                "DELETE FROM settings WHERE key = %s AND value = %s",
                (f"state.{gate.SKIPPED_KEY}", json.dumps(note))).rowcount:
            _queue_indexing(conn, c)
            _queue_ungrouped(conn, c)
        conn.commit()
    if queue == "cpu" and time.time() - state["embedding_checked"] > embedding.CHECK_SECONDS:
        state["embedding_checked"] = time.time()
        embedding.check(conn, c)  # another model behind the embedding alias: its index starts now (#390)
        passage_vectors.check(conn, c)
        conn.commit()
    if queue == "cpu" and time.time() - state.setdefault("words_checked", time.time()) > embedding.CHECK_SECONDS:
        state["words_checked"] = time.time()
        search_index.queue_due(conn)
        app_messages.queue_due(conn, c)
        conn.commit()
    if queue == "gpu" and gate.unchecked(conn) and time.time() - state.get("names_checked", 0) > health.RETRY_SECONDS:
        state["names_checked"] = time.time()  # not on the other queue, which an import can hold for hours
        gate.clear_unchecked(conn, c)
    leave = _leave(conn, c, models_only)
    if queue == "gpu":
        jobs.index_soon(conn)
    held = queue == "gpu" and jobs.gpu_hold(conn) is not None  # a one-off job has the GPU (#78)
    conn.commit()
    row = None if held else jobs.claim(conn, queue, leave)
    if not row:
        if once:
            return "empty"
        time.sleep(3)
        return "waited"
    job_id, job_type, scope, attempts = row
    RUNNING.add(job_id)
    try:
        _run(queue, conn, c, job_id, job_type, scope, attempts, models_only)
    except Exception as e:  # the job couldn't be recorded (the database went): loop() puts it back once reconnected
        e.tealeaves_job = (job_id, attempts)
        raise
    RUNNING.discard(job_id)
    jobs.let_go(conn, job_id)
    return "ran"


def _run(queue, conn, c, job_id, job_type, scope, attempts, models_only=False) -> None:
    """Run one claimed job and record how it ended. A failure of the job itself is recorded here; only a failure to
    record it (the database gone) is raised."""
    t0 = time.time()
    llm = LLM(c, conn)
    run_id = None
    try:
        run_id = start_run(conn, c, job_id, job_type)
        llm.run_id = run_id
        res = run_job(conn, c, llm, job_id, job_type, scope, run_id=run_id,
                      goes_first=lambda: _between(conn, llm, job_id, models_only))
        finish_run(conn, run_id, "done", res)
        jobs.finish(conn, job_id, "done")
        # One that stopped early, or had nothing to read or index, may have asked no model, or none that answered
        if llm.answered and job_type in jobs.MODEL_TYPES and not {"skipped", "model_server"} & {*(res or {})}:
            health.mark_ok(conn, *llm.answered)
        conn.commit()
        log.info("[%s] %s %s done in %.1fs: %s", queue, job_type, scope, time.time() - t0, res)
    except jobs.GaveWay as e:
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.give_way(conn, job_id, e)
        if llm.answered:
            health.mark_ok(conn, *llm.answered)
        conn.commit()
        log.info("[%s] %s %s %s", queue, job_type, scope, e)
    except outbound.HeldForApproval as e:
        # Kept with the pending preview row, in one commit: a Forget that deletes the row then finds the job waiting
        # for it, and lets it run again (#275).
        jobs.wait_for_ok(conn, job_id, str(e))
        conn.commit()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        conn.commit()
        log.info("[%s] %s held: %s", queue, job_type, e)
    except outbound.GateShut as e:
        conn.rollback()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.hold(conn, job_id, "waiting_gate", str(e))
        conn.commit()
        log.info("[%s] %s %s", queue, job_type, e)
    except NamesUnchecked as e:  # your own model is outside, and the names service can't read text for it now (#467)
        conn.rollback()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.wait_for_model(conn, job_id, str(e), health.RETRY_SECONDS)
        gate.note_unchecked(conn)
        conn.commit()
        log.warning("[%s] %s job %s waits for what finds names", queue, job_type, job_id)
    except PlaceUnknown as e:  # the gateway answered, and other models may too: only this job waits, for a while (#408)
        conn.rollback()
        over = jobs.waited_for_address(conn, job_id)
        finish_run(conn, run_id, "failed" if over else "held", {"error" if over else "reason": str(e)})
        if over:
            jobs.finish(conn, job_id, "failed", str(e))
            gate.note_skipped(conn)  # what it was to do is seen to again once the model is back, such as grouping topics
        else:
            jobs.wait_for_model(conn, job_id, str(e), health.RETRY_SECONDS)
        conn.commit()
        log.warning("[%s] %s job %s %s: %s", queue, job_type, job_id, "failed" if over else "waits", e)
    except PlaceUnsaid as e:  # the gateway is there, only slow to say where the model runs: only this job waits (#480)
        conn.rollback()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.wait_for_gateway(conn, job_id, str(e), health.RETRY_SECONDS, answered=bool(llm.answered))
        health.only_slow(conn, llm.answered)
        conn.commit()
        log.warning("[%s] %s job %s waits: %s", queue, job_type, job_id, e)
    except ModelServerDown as e:
        conn.rollback()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.wait_for_model(conn, job_id, str(e), health.RETRY_SECONDS)
        if not isinstance(e, ModelMissing):
            health.mark_down(conn, str(e), e.gateway, e.alias, llm.answered)
        elif e.alias and not e.comes:  # its server is up, and may have the model that other jobs need (#428)
            health.mark_missing(conn, e.alias, e.model, llm.answered)
        conn.commit()
        log.warning("[%s] %s waits: %s", queue, job_type, e)
    except outbound.SourceGone as e:  # deleted while the model read it: nothing was stored or sent (#307)
        conn.rollback()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.again(conn, job_id, str(e))
        conn.commit()
        log.info("[%s] %s runs again: %s", queue, job_type, e)
    except outbound.OverBudget as e:
        conn.rollback()
        finish_run(conn, run_id, "held", {"reason": str(e)})
        jobs.hold(conn, job_id, "waiting_budget", str(e), budget_tokens=e.tokens)
        conn.commit()
    except NotOnYourNetwork as e:  # trying again would only be refused again (#408)
        conn.rollback()
        finish_run(conn, run_id, "failed", {"error": str(e)})
        jobs.finish(conn, job_id, "failed", str(e))
        conn.commit()
        log.warning("[%s] %s job %s failed: %s", queue, job_type, job_id, e)
    except Exception as e:
        if conn.broken:  # the database went away mid-job: loop() reconnects and puts the job back
            raise
        conn.rollback()
        finish_run(conn, run_id, "failed", {"error": model_errors.told(e, job_type in OWN_WORDS)[:500]})
        jobs.fail(conn, job_id, attempts, model_errors.whole(e, job_type in OWN_WORDS))
        if isinstance(e, ModelTooSlow) and e.server_up:  # slow, not down: Status mustn't say it isn't answering (#334)
            health.mark_ok(conn, *llm.answered)
        conn.commit()
        # the message is in jobs.last_error, as model_errors.told has it; the log gets its kind and where (#212)
        log.error("[%s] %s job %s failed (attempt %s): %s\n%s", queue, job_type, job_id, attempts,
                  logs.what(e), logs.where(e))
    finally:
        llm.http.close()


RUNNING: set[int] = set()  # the jobs that the threads of this process run, or are about to put back


def _keep_lock(lock, state: dict):
    """The worker's lock, taken again when the database dropped the connection that held it (#511): without it Status says
    that no worker runs. When another worker has it by then, both share the queue, and this one goes on asking. Whoever has
    it takes back the jobs of a worker that is gone, at every look: Postgres can take a while to notice that one is."""
    if not jobs.has_worker_lock(lock):
        lock = None
    try:
        if lock is None:
            if (lock := jobs.take_worker_lock()) is None:
                if not state["without"]:
                    log.warning("another worker took the lock while this one was without the database; sharing the jobs with it")
                    state["without"] = True
                return None
            state["without"] = False
            log.info("this worker has the lock")
        with db.tx() as conn:
            if (n := jobs.recover_stale(conn, None, mine=RUNNING.copy())):
                log.info("took back %s job(s) left running by a worker that stopped", n)
    except Exception as e:  # the database is still away: the next look, in a few seconds, tries again
        log.debug("could not take the worker's lock, or what it is for: %s", logs.what(e))
    return lock


def main(once: bool = False) -> None:
    gate.PROCESS = "worker"
    db.wait_for_db()
    db.migrate()
    # The only worker takes back every job a stopped worker left running; with another worker about, only old ones.
    lock = jobs.take_worker_lock()
    with db.tx() as conn:
        n = jobs.recover_stale(conn, None if lock else 120)
    if n:
        log.info("took back %s job(s) left running when the worker last stopped", n)
    stop = threading.Event()
    if once:
        # Drain both queues in turn until nothing is left (used by tests and one-off backfills).
        while True:
            n = loop("cpu", stop, once=True) + loop("gpu", stop, once=True)
            if n == 0:
                break
        if lock:
            lock.close()
        return
    threads = [threading.Thread(target=loop, args=(q, stop), daemon=True, name=f"worker-{q}") for q in ("cpu", "gpu")]
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        slots = model_slots(c)
        _settle_figures(conn, c)
        _drop_pushes(conn, c)
        _queue_count(conn)
        _queue_scoring(conn)
        _queue_indexing(conn, c)
        search_index.queue_due(conn)
        app_messages.queue_due(conn, c)
        _settle_statuses(conn)
        _queue_check_start(conn, c)  # The reviewing model's labels start without a new import once its route is on
    threads += [threading.Thread(target=loop, args=("gpu", stop), kwargs={"models_only": True}, daemon=True,
                                 name=f"worker-gpu-{n}") for n in range(2, slots + 1)]
    threads.append(threading.Thread(target=model_download.watch, args=(stop,), daemon=True, name="worker-models"))
    threads.append(threading.Thread(target=watch_reader, args=(stop,), daemon=True, name="worker-reader"))
    threads.append(threading.Thread(target=watch_gateway, args=(stop,), daemon=True, name="worker-gateway"))
    # Not one of the threads that the worker ends without: a search by words doesn't need it
    threading.Thread(target=search_asks.watch, args=(stop,), daemon=True, name="worker-searches").start()
    if slots > 1:
        log.info("%s model jobs at once (analysis.model_slots)", slots)
    for t in threads:
        t.start()
    lock_state = {"without": lock is None}
    try:
        while all(t.is_alive() for t in threads):
            time.sleep(5)
            lock = _keep_lock(lock, lock_state)
    except KeyboardInterrupt:
        stop.set()
        return
    # A queue whose thread has ended would sit still while the process looks alive (#236): end the worker instead,
    # and the container's restart policy starts it again with every queue.
    dead = [t.name for t in threads if not t.is_alive()]
    log.error("%s stopped; ending the worker so that it starts again with every queue", ", ".join(dead))
    stop.set()
    raise SystemExit(1)
