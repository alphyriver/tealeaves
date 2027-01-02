"""What is ready and what isn't (#394), in one set of words for the Overview's setup list and Status: not set up, turned
off, ready, working, waiting (and for what) or failed (and what to do).

Everything here is worked out from what is stored, so a step is ticked because it has happened, never because someone
pressed it. The setup list is for a new install: db.migrate() notes at the first start whether there was anything in the
archive, and an install that already had data never sees it.
"""
from __future__ import annotations

import os

from . import config as cfg, db, health, jobs, models, passage_vectors, search_index
from . import telegram_account as tg
from .privacy import gate, own_names

STATES = {"unset": "Not set up", "off": "Turned off", "ready": "Ready", "working": "Working", "waiting": "Waiting",
          "failed": "Failed"}
LIST = db.SETUP_LIST  # in app state: open or closed

READINGS = ("session_summary", "topics", "open_loops", "person_labels", "self_profile")
HELD = {"awaiting_approval": "your OK", "waiting_budget": "the outside model budget", "waiting_gate": "the privacy checks"}
ZONE = "If that isn't your time zone, set TEALEAVES__TIMEZONE in .env."
OWN_OUTSIDE = ("No job goes to the outside model. Your own model is at an address outside your network, so it gets stand-ins "
               "for the names the app finds, but a name can be missed.")
OWN_UNKNOWN = ("No job goes to the outside model. The app can't tell where your own model runs, so it gets stand-ins for the "
               "names the app finds, but a name can be missed. "
               "Settings, under Models, says what to check.")
REFUSED = "The search model doesn't count as being on your network, so nothing is sent to it. The notice on Status says why."
ADD_MODEL = ("/settings/models", "Add a model")
NEEDS_MODEL = "This needs a large language model, and none is set up."
NEEDS_SEARCH = "This needs the search model, and none is set up."
SHARING = "/settings/sharing"
ASKS_NOTHING = {  # by models.no_answers
    "model": (NEEDS_MODEL, *ADD_MODEL), "search": (NEEDS_SEARCH, *ADD_MODEL),
    "route": ("There is no large model of your own, and questions aren't set to the outside one.", f"{SHARING}#routes", "See where each job runs"),
    "checks": ("The privacy checks need a large model of your own, or your word in Settings that you have none.", f"{SHARING}#checks",
               "See the privacy settings")}
LEFT_OUT = "Left out of the demo on purpose: it shows invented data that was read beforehand."


def demo() -> bool:
    """Whether this is the demo (docker-compose.demo.yml), which runs the web app alone."""
    return os.environ.get("TEALEAVES_DEMO") == "1"


def figures(promise: str) -> str:
    """What a change that would have the figures counted again says: promise, or in the demo, that they stay (#502)."""
    return "The demo runs no worker, so the figures stay as they are." if demo() else promise


def _part(key: str, name: str, state: str, text: str, href: str = "", action: str = "") -> dict:
    return {"key": key, "name": name, "state": state, "word": STATES[state], "text": text, "href": href, "action": action}


def _count(n: int, one: str) -> str:
    return f"{n:,} {one}{'' if n == 1 else 's'}"


NO_WORKER = "For the worker, which doesn't seem to run. Check the worker service."
NEW_CHATS = ("post_import", "track_changed")  # what queues the first jobs of a chat, or of someone just tracked


def _no_model(conn, c, job_type: str) -> str:
    """Why the model that a type of job needs doesn't answer now, or ""."""
    if waits := models.downloading(conn, c, job_type):  # while the bundled Ollama doesn't have its model yet (#369)
        return ("For a model that couldn't be downloaded. The notice on Status says why, and the worker tries again every minute."
                if any(waits.values()) else "For a model that is being downloaded. The notice on Status says how far it is.")
    return "" if job_type == "embed_sessions" and _indexing(conn) else models.stopped(conn, c, job_type)


def _indexing(conn) -> bool:
    """Whether the indexing that runs now has stored something: the search model is back then, though it is marked up only
    once the job ends."""
    return conn.execute("""SELECT EXISTS (SELECT 1 FROM jobs j JOIN embeddings e ON e.created_at >= j.started_at
                                          WHERE j.type = 'embed_sessions' AND j.status = 'running')""").fetchone()[0]


def _running(conn) -> set[str]:
    return {t for (t,) in conn.execute("SELECT DISTINCT type FROM jobs WHERE status = 'running'")}


def _whys(conn, c, asks: tuple[str, ...]) -> dict[str, str]:
    """What holds each of these types of job up now, or "" for one that runs or only waits for its turn. It goes by what the
    worker leaves alone (models.left). A model that doesn't answer counts also while a job of its own runs: that is the one
    which tries every minute whether it is back (#602). One for the outside model isn't, unless the gateway is down: it goes
    on, and waits for the privacy checks once it needs the extra check of your own model."""
    running, left = _running(conn), models.left(conn, c)
    held = NO_WORKER if not jobs.worker_runs(conn) else \
        "For another job that has the GPU to itself. Then it goes on by itself." if jobs.gpu_hold(conn) else ""

    def why(t: str) -> str:
        goes_on = t in running and cfg.route(c, t) == "outside" and not health.gateway_down(conn)
        if not goes_on and (gone := _no_model(conn, c, t)):
            return gone
        if t in running and held != NO_WORKER:
            return ""
        return held or (
            f"For the name check, which reads every text before it goes to your own model, as {gate.why_stand_ins(c)}." if t in left["names"]
            else f"For the hours set for analysis, {c.get('analysis.llm_hours')}." if t in left["hours"] else "")
    return {t: why(t) for t in asks}


def _all_held(whys: dict[str, str]) -> str:
    """What holds all of them up, by the first, or "" while one goes on."""
    return next(iter(whys.values())) if whys and all(whys.values()) else ""


def _at_hand(conn) -> tuple[str, ...]:
    """The readings that a job makes or waits to make now, or the summaries, which come first, when there is none."""
    found = {t for (t,) in conn.execute("SELECT DISTINCT type FROM jobs WHERE type = ANY(%s) AND status IN ('pending', 'running')",
                                        (list(READINGS),))}
    return tuple(t for t in READINGS if t in found) or ("session_summary",)


def readings_wait(conn, c, asks: tuple[str, ...]) -> str:
    """What holds these types of reading up (#602), to go after "wait": "for the model server, which isn't answering". ""
    while the worker makes one of them, or takes other jobs before them."""
    first = _all_held(_whys(conn, c, asks)).split(". ")[0].removesuffix(".")  # what follows says what to do, or where
    return first[:1].lower() + first[1:]


def _work(conn, c, types: tuple[str, ...], ready: str | None, first: str, asks: tuple[str, ...],
          newest: bool = False) -> tuple[str, str]:
    """(state, what it means) of a feature some jobs make. ready: what to say when it has made something, None when it
    hasn't; first: what it waits for before there is any job. asks: the types among them that ask a model, or none. newest: a
    job that went well settles every failed one before it, as a question does; otherwise only the same job does."""
    n = dict(conn.execute("SELECT status, count(*) FROM jobs WHERE type = ANY(%s) AND status <> 'done' GROUP BY 1",
                          (list(types),)).fetchall())
    if n.get("failed"):
        n["failed"] = conn.execute(
            f"""SELECT count(*) FROM ({jobs.NOT_REDONE}) f LEFT JOIN (SELECT type, max(id) AS id FROM jobs WHERE status = 'done' GROUP BY 1) last
                    USING (type) WHERE type = ANY(%s) AND NOT (%s AND f.id < coalesce(last.id, 0))""",
            (list(types), newest)).fetchone()[0]
    whys = _whys(conn, c, asks)
    if (stopped := _all_held(whys)) and all(_no_model(conn, c, t) for t in asks):  # said also before there is any job
        return "waiting", stopped
    if n.get("running") and not jobs.worker_runs(conn):  # it stopped in the middle, and the next one takes the job up again
        return "waiting", NO_WORKER
    if any(not whys.get(t) for t in _running(conn) & {*types}):
        return "working", f"Running now{', with ' + format(n['pending'], ',') + ' more to go' if n.get('pending') else ''}."
    if n.get("failed"):
        return "failed", f"{_count(n['failed'], 'job')} failed. Status says why, and lets you try again."
    if n.get("pending") or n.get("running"):
        return "waiting", (_all_held(whys) if asks else _whys(conn, c, types)[types[0]]) or "For the worker, which takes one job at a time."
    held = next((HELD[s] for s in HELD if n.get(s)), None)
    if held:
        return "waiting", f"For {held}."
    return ("ready", ready) if ready is not None else ("waiting", first)


WORDS = "Index of the words in messages"
MEANING = "Index of messages by meaning"


def _words(conn, c, messages: bool) -> tuple[str, str]:
    """Where the index of words stands (#295), with how far it is while it is being made."""
    state, text = _work(conn, c, (*NEW_CHATS, search_index.JOB), "New messages are added as they come in.",
                        "For your first chats.", ())
    if state == "ready" and not messages:
        return "waiting", "For your first chats."
    if state == "working" and search_index.JOB in _running(conn):
        done, total = search_index.progress(conn)
        return state, f"{done:,} of {total:,} conversations so far."
    return state, text


def _meaning(conn, c) -> tuple[str, ...]:
    """Where the index by meaning of your messages stands (#295)."""
    now = passage_vectors.state(conn, c)
    if now["asks"]:
        return "unset", "It takes the processor a long time, so you start it." if now["card"] is False else \
            "Without a graphics card it takes long, so you start it.", "/settings/models#embeddings", "Start it"
    far = f"{now['done']:,} of {now['total']:,} conversations so far{', ' + now['takes'] + ' to go' if now['takes'] else ''}."
    whole = now["total"] and now["done"] == now["total"]
    state, text = _work(conn, c, (passage_vectors.JOB,), "New messages are added as they come in." if whole else None,
                        far if now["total"] else "For your first chats.", (passage_vectors.JOB,))
    return state, far if state == "working" else text


def parts(conn, c, backup: dict) -> list[dict]:
    """Every part of the app that has to be set up or needs a model, with its state. backup: where the backups stand, from
    the Status page."""
    messages, scored, tracked, summaries, indexed, asked, importing = conn.execute(
        """SELECT (SELECT count(*) FROM messages), EXISTS (SELECT 1 FROM message_scores),
                  EXISTS (SELECT 1 FROM persons p WHERE p.tracked AND NOT p.excluded AND p.forgotten_at IS NULL
                            AND p.id IS DISTINCT FROM (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id')),
                  (SELECT count(*) FROM findings WHERE kind = 'summary' AND superseded_by IS NULL),
                  EXISTS (SELECT 1 FROM embeddings), EXISTS (SELECT 1 FROM jobs WHERE type = 'ask' AND status = 'done'),
                  EXISTS (SELECT 1 FROM imports WHERE status = 'running')""").fetchone()
    away, every = demo(), not c.get("analysis.tracked_only_llm", True)
    writes, reader, searches = models.writes(conn, c), models.has_reader(conn, c), models.has_search(conn, c)
    refused = c.get("analysis.embeddings", True) and gate.embedding_refused(conn, c)
    out = []

    def add(key, name, state, text, href="", action=""):
        out.append(_part(key, name, state, text, href, action))

    def left_out(key, name):
        out.append(_part(key, name, "off", LEFT_OUT))

    if importing:
        add("chats", "Your chats", "working", "An import is running.", "/import", "See the import")
    elif tg.signed_out_at(conn) and tg.state(tg.DbStore(conn)) != "logged_in":
        add("chats", "Your chats", "failed", "Telegram signed tealeaves out, so nothing new comes in.", "/import#telegram", "Log in again")
    elif messages:
        add("chats", "Your chats", "ready", f"{_count(messages, 'message')} read.", "/import", "Bring in more")
    else:
        failed = conn.execute("SELECT status = 'failed' FROM imports ORDER BY id DESC LIMIT 1").fetchone()
        if failed and failed[0]:
            add("chats", "Your chats", "failed", "The last import failed.", "/import", "See why, and try again")
        else:
            add("chats", "Your chats", "unset", "Nothing has come in yet.", "/import", "Bring in a chat")

    if away:
        left_out("words", WORDS)
        left_out("mood", "Mood of each message")
        left_out("readings", "Summaries, topics, follow-ups and profiles")
        left_out("search", "Search by meaning")
        left_out("meaning", MEANING)
        left_out("ask", "Answers to your questions")
    else:
        add("words", WORDS, *_words(conn, c, bool(messages)))
        add("mood", "Mood of each message", *_work(conn, c, (*NEW_CHATS, "classify"), "New messages are scored as they come in." if scored else None,
                                                   "For new messages." if messages else "For your first chats.", ()))
        add("readings", "Summaries, topics, follow-ups and profiles", *(
            "unset", f"{NEEDS_MODEL} What you import now is read once there is one.", *ADD_MODEL) if not writes else (*_work(
            conn, c, (*NEW_CHATS, *READINGS), f"{_count(summaries, 'summary').replace('summarys', 'summaries')} written." if summaries else None,
            "For someone to track." if messages and not tracked and not every else "For your first chats." if not messages
            else "For the worker to start." if every else "For the worker to start on the people you track.",
            _at_hand(conn)),
            *(("/people", "Choose people to track") if messages and not tracked and not every else ())))
        if not c.get("analysis.embeddings", True):
            add("search", "Search by meaning", "off", "The server's settings turn it off (analysis.embeddings).")
        elif not searches:
            add("search", "Search by meaning", "unset", NEEDS_SEARCH, *ADD_MODEL)
        elif refused:
            add("search", "Search by meaning", "failed", REFUSED)
        else:
            if writes:  # of the summaries, which there are none of otherwise
                add("search", "Search by meaning", *_work(conn, c, ("embed_sessions",), "Summaries are indexed as they are written." if indexed else None,
                                                          "For the first summaries.", ("embed_sessions",)))
            add("meaning", MEANING, *_meaning(conn, c))
        add("ask", "Answers to your questions", *(("unset", *ASKS_NOTHING[why]) if (why := models.no_answers(conn, c)) else ("failed", REFUSED) if refused else _work(
            conn, c, ("ask",), "Ask reads the summaries that fit a question." if summaries or asked else None,
            "For the first summaries.", ("ask",), newest=True)))
    add("outside", "Outside model", *(("ready", "On for the jobs you chose. Each one still passes the privacy checks first.")
                                      if cfg.outside_enabled(c) else ("off", "Nothing goes to an outside model." if away or not reader or gate.reader_on_network(c) else
                                            OWN_OUTSIDE if gate.reader_outside(c) else OWN_UNKNOWN)),
        "/settings/sharing", "See what may leave")

    if away:
        left_out("backups", "Backups")
    else:
        state, text = {
            "none": ("unset", "No backup has run yet. The backup service makes an encrypted copy every night once it has a public key to encrypt with."),
            "running": ("working", "The first backup is running now."),
            "ok": ("ready", f"The last one finished {backup.get('last_ok')}."),
            "weekly": ("ready", f"The last one finished {backup.get('last_ok')}. Its weekly copy went wrong and is tried again tonight."),
            "stale": ("failed", f"The newest one is {backup.get('days')} days old. Check that the backup service is running."),
            "failed": ("failed", f"The last one failed: {backup.get('error')}. The backup service's log says more."),
        }[backup["kind"]]
        add("backups", "Backups", state, text)
    return out


def _known(conn, c) -> bool:
    """Whether tealeaves was told who you are: in Settings, .env or config.yaml, by the connected account, or by an export
    with your account information. A sender that was only taken as you, because an export of a few chats didn't say
    (owner_guess), isn't enough, and neither is a name from an HTML export."""
    if c.get("me.names") or c.get("me.telegram_user_id") or not db.unnamed(c.get("me.display_name") or db.NO_NAME):
        return True
    return tg.state(tg.DbStore(conn)) == "logged_in" or own_names.told(conn) or conn.execute(
        """SELECT EXISTS (
               SELECT 1 FROM handles h WHERE h.platform = 'telegram' AND h.person_id = %s AND h.platform_user_id LIKE 'user%%'
                 AND NOT EXISTS (SELECT 1 FROM imports i WHERE i.report->'owner_guess'->>'id' = h.platform_user_id))""",
        (db.me_person_id(conn),)).fetchone()[0]


def setup(conn, c, found) -> dict | None:
    """The steps of a new install, for the Overview: {"steps", "done"}, or None once every step is done or the
    list is closed, and on an install that had data before there was a list. found: asked for parts() only while there is a list to show."""
    stands = cfg.get_state(conn, LIST)
    if stands == "closed" or (stands is None and conn.execute("SELECT EXISTS (SELECT 1 FROM messages)").fetchone()[0]):
        return None
    by = {p["key"]: p for p in found()}
    who, model = _known(conn, c), models.writes(conn, c, "session_summary")
    tracked, first = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM persons p WHERE p.tracked AND NOT p.excluded AND p.forgotten_at IS NULL
                            AND p.id IS DISTINCT FROM (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id')),
                  (SELECT ch.counterpart_person_id FROM findings f JOIN chats ch ON ch.id = f.chat_id
                   WHERE f.kind = 'summary' AND f.superseded_by IS NULL ORDER BY f.id LIMIT 1)""").fetchone()
    every = not c.get("analysis.tracked_only_llm", True)
    chats, readings, backups = by["chats"], by["readings"], by["backups"]
    came_in = chats["state"] == "ready" or conn.execute("SELECT EXISTS (SELECT 1 FROM messages)").fetchone()[0]
    # without a reading model of your own, the search model's answer isn't that of what writes the summaries
    own = models.has_reader(conn, c)
    answered = own and health.state(conn)["last_ok"] is not None or first is not None

    def step(key, name, done, part_state, text, href="", action=""):
        return {**_part(key, name, "ready" if done else part_state, text, "" if done else href, "" if done else action), "done": done,
                "later": key in ("models", "summary") and not model and not done}  # an install without a large model is set up without them (#296)

    steps = [
        step("who", "Say who you are", who, "unset",
             f"Every date and hour is counted in {cfg.tz_name(c)}. {ZONE}"
             if who else "Your names tell tealeaves which messages are yours. Every date and hour is counted in "
             f"{cfg.tz_name(c)}; {ZONE[0].lower() + ZONE[1:]}", "/settings/account", "Enter your names"),
        step("chats", "Bring in a first chat", came_in, chats["state"],
             chats["text"] if came_in or chats["state"] != "unset" else
             "Start with the chat of one person you know well. It is quick to read, and you see what the pages show "
             "before you bring in a large archive.", "/import", "Bring in a chat"),
        step("track", "Choose whom to track", tracked or every, "unset",
             "Everyone you talk to one to one is read, as the server's settings say (analysis.tracked_only_llm)." if every else
             "The people you track are the ones a language model reads, once there is one." if tracked and not model else
             "Conversations with the people you track are summarised and described." if tracked else
             "Only people you track are read by a model. One person is enough to start with.", "/people", "Choose a person"),
        step("models", "See that the models answer", answered, "unset", "Summaries, topics, suggested follow-ups, ratings and Ask "
             "need one.", *ADD_MODEL)
        if not model else
        step("models", "See that the models answer", answered, readings["state"] if readings["state"] in ("failed", "working") else "waiting",
             f"The {'local' if own else 'outside'} model has answered." if answered else readings["text"] if readings["state"] == "failed" else
             _no_model(conn, c, "session_summary") or
             "For the first job. The worker calls the model once there is someone to describe.", "/status", "See Status"),
        step("summary", "Read a first summary", first is not None, readings["state"] if readings["state"] != "ready" else "waiting",
             "Conversations are summarised as they come in." if first is not None else "" if not model else readings["text"],
             *(("/status", "See Status") if model else ())),
        step("backups", "Set up backups", backups["state"] == "ready", backups["state"], backups["text"]),
    ]
    if all(s["done"] or s["later"] for s in steps):
        cfg.set_state(conn, LIST, "closed")  # done for good: untracking someone later doesn't bring it back
        return None
    now = [s for s in steps if not s["later"]]
    return {"steps": now, "later": [s for s in steps if s["later"]], "done": sum(s["done"] for s in now), "first": first}


def close(conn) -> None:
    cfg.set_state(conn, LIST, "closed")
