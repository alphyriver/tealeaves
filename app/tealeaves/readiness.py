"""What is ready and what isn't (#394), in one set of words for the Overview's setup list and Status: not set up, turned
off, ready, working, waiting (and for what) or failed (and what to do).

Everything here is worked out from what is stored, so a step is ticked because it has happened, never because someone
pressed it. The setup list is for a new install: db.migrate() notes at the first start whether there was anything in the
archive, and an install that already had data never sees it.
"""
from __future__ import annotations

import os

from . import config as cfg, db, health, jobs
from . import telegram_account as tg

STATES = {"unset": "Not set up", "off": "Turned off", "ready": "Ready", "working": "Working", "waiting": "Waiting",
          "failed": "Failed"}
LIST = db.SETUP_LIST  # in app state: open or closed

READINGS = ("session_summary", "topics", "open_loops", "person_labels", "self_profile")
HELD = {"awaiting_approval": "your OK", "waiting_budget": "the outside model budget", "waiting_gate": "every privacy check to pass"}
LEFT_OUT = "Left out of the demo on purpose: it shows invented data that was read beforehand."


def demo() -> bool:
    """Whether this is the demo (docker-compose.demo.yml), which runs the web app alone."""
    return os.environ.get("TEALEAVES_DEMO") == "1"


def _part(key: str, name: str, state: str, text: str, href: str = "", action: str = "") -> dict:
    return {"key": key, "name": name, "state": state, "word": STATES[state], "text": text, "href": href, "action": action}


def _count(n: int, one: str) -> str:
    return f"{n:,} {one}{'' if n == 1 else 's'}"


def _work(conn, types: tuple[str, ...], ready: str | None, first: str, model_down: bool) -> tuple[str, str]:
    """(state, what it means) of a feature some jobs make. ready: what to say when it has made something, None when it
    hasn't; first: what it waits for before there is any job."""
    n = dict(conn.execute(
        """SELECT status, count(*) FROM jobs f WHERE type = ANY(%s) AND status <> 'done'
             AND NOT (status = 'failed' AND EXISTS (SELECT 1 FROM jobs d WHERE d.dedupe_key = f.dedupe_key AND d.id > f.id
                                                      AND d.status = 'done'))
           GROUP BY 1""", (list(types),)).fetchall())
    if n.get("running"):
        return "working", f"Running now{', with ' + format(n['pending'], ',') + ' more to go' if n.get('pending') else ''}."
    if model_down and (n.get("pending") or ready is None):
        return "waiting", "For the model server, which isn't answering. The worker tries it again every minute."
    if n.get("failed"):
        return "failed", f"{_count(n['failed'], 'job')} failed. Status says why, and lets you try again."
    if n.get("pending"):
        return "waiting", ("For the worker, which takes one job at a time." if jobs.worker_runs(conn) else
                           "For the worker, which isn't running. Start the worker service.")
    held = next((HELD[s] for s in HELD if n.get(s)), None)
    if held:
        return "waiting", f"For {held}."
    return ("ready", ready) if ready is not None else ("waiting", first)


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
    down = health.state(conn)["down_since"] is not None
    away = demo()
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
        add("chats", "Your chats", "unset", "Nothing has come in yet.", "/import", "Bring in a chat")

    if away:
        left_out("mood", "Mood of each message")
        left_out("readings", "Summaries, topics, follow-ups and profiles")
        left_out("search", "Search by meaning")
        left_out("ask", "Answers to your questions")
    else:
        add("mood", "Mood of each message", *_work(conn, ("classify",), "New messages are scored as they come in." if scored else None,
                                                   "For your first chats.", False))
        add("readings", "Summaries, topics, follow-ups and profiles", *_work(
            conn, READINGS, f"{_count(summaries, 'summary').replace('summarys', 'summaries')} written." if summaries else None,
            "For someone to track." if messages and not tracked else "For your first chats." if not messages
            else "For the worker to start on the people you track.", down),
            *(("/people", "Choose people to track") if messages and not tracked else ()))
        if not c.get("analysis.embeddings", True):
            add("search", "Search by meaning", "off", "analysis.embeddings is off in config.yaml. Search still finds words.")
        else:
            add("search", "Search by meaning", *_work(conn, ("embed_sessions",), "Summaries are indexed as they are written." if indexed else None,
                                                      "For the first summaries.", down))
        add("ask", "Answers to your questions", *_work(conn, ("ask",), "Ask reads the summaries that fit a question." if summaries or asked else None,
                                                       "For the first summaries.", down))
    add("outside", "Outside model", *(("ready", "On for the jobs you chose. Each one still passes the privacy checks first.")
                                      if cfg.outside_enabled(c) else ("off", "Nothing goes to an outside model.")),
        "/settings/sharing", "See what may leave")

    if away and backup["kind"] == "none":
        left_out("backups", "Backups")
    else:
        state, text = {
            "none": ("unset", "No backup has run yet. The backup service makes an encrypted copy every night once it has a public key; docs/guides/backups.md shows how."),
            "running": ("working", "The first backup is running now."),
            "ok": ("ready", f"The last one finished {backup.get('last_ok')}."),
            "stale": ("failed", f"The newest one is {backup.get('days')} days old. Check that the backup service is running."),
            "failed": ("failed", f"The last one failed: {backup.get('error')}. The backup service's log says more."),
        }[backup["kind"]]
        add("backups", "Backups", state, text)
    return out


def setup(conn, c, found) -> dict | None:
    """The steps of a new install, for the Overview: {"steps", "done", "demo"}, or None once every step is done or the
    list is closed, and on an install that had data before there was a list. found: asked for parts() only while there is a list to show."""
    away = demo()
    stands = cfg.get_state(conn, LIST)
    if stands == "closed" or (stands is None and not away and conn.execute("SELECT EXISTS (SELECT 1 FROM messages)").fetchone()[0]):
        return None
    by = {p["key"]: p for p in found()}
    names = c.get("me.names") or []
    who = bool(names or c.get("me.telegram_user_id") or tg.state(tg.DbStore(conn)) == "logged_in")
    tracked, first = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM persons p WHERE p.tracked AND NOT p.excluded AND p.forgotten_at IS NULL
                            AND p.id IS DISTINCT FROM (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id')),
                  (SELECT ch.counterpart_person_id FROM findings f JOIN chats ch ON ch.id = f.chat_id
                   WHERE f.kind = 'summary' AND f.superseded_by IS NULL ORDER BY f.id LIMIT 1)""").fetchone()
    chats, readings, backups = by["chats"], by["readings"], by["backups"]
    came_in = chats["state"] == "ready" or conn.execute("SELECT EXISTS (SELECT 1 FROM messages)").fetchone()[0]
    answered = health.state(conn)["last_ok"] is not None or first is not None

    def step(key, name, done, part_state, text, href="", action=""):
        return {**_part(key, name, "ready" if done else part_state, text, "" if done else href, "" if done else action), "done": done}

    steps = [
        step("who", "Say who you are", who, "unset",
             f"Every date and hour is counted in {cfg.tz_name(c)}. If that isn't your time zone, set timezone in config.yaml."
             if who else "Your names tell tealeaves which messages are yours. Every date and hour is counted in "
             f"{cfg.tz_name(c)}; if that isn't your time zone, set timezone in config.yaml.", "/settings/account", "Enter your names"),
        step("chats", "Bring in a first chat", came_in, chats["state"],
             chats["text"] if came_in or chats["state"] != "unset" else
             "Start with the chat of one person you know well. It is quick to read, and you see what the pages show "
             "before you bring in a large archive.", "/import", "Bring in a chat"),
        step("track", "Choose whom to track", tracked, "unset",
             "Conversations with the people you track are summarised and described." if tracked else
             "Only people you track are read by a model. One person is enough to start with.", "/people", "Choose a person"),
        step("models", "See that the models answer", answered, "off" if away else readings["state"] if readings["state"] in ("failed", "working") else "waiting",
             "The local model has answered." if answered else LEFT_OUT if away else readings["text"] if readings["state"] == "failed" else
             "For the model server, which isn't answering. Check that it runs and has the model." if health.state(conn)["down_since"] else
             "For the first job. The worker calls the model once there is someone to describe.", "/status", "See Status"),
        step("summary", "Read a first summary", first is not None, readings["state"] if readings["state"] != "ready" else "waiting",
             "Conversations are summarised as they come in." if first is not None else readings["text"],
             "/status", "See Status"),
        step("backups", "Set up backups", backups["state"] == "ready", backups["state"], backups["text"]),
    ]
    if all(s["done"] for s in steps) and not away:
        cfg.set_state(conn, LIST, "closed")  # done for good: untracking someone later doesn't bring it back
        return None
    return {"steps": steps, "done": sum(s["done"] for s in steps), "demo": away, "first": first}


def close(conn) -> None:
    cfg.set_state(conn, LIST, "closed")
