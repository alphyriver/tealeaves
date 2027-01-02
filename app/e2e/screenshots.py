"""Screenshots of every page on the demo seed, at desktop width and at 390px, with Playwright (Chromium).

    DATABASE_URL=... python -m e2e.screenshots --out screenshots     # from the app folder; empties that database

Runs the web app in this process on the demo seed (tealeaves/demo.py), with Telegram stood in for, so the signed-in and
signed-out Telegram states can both be shown. Fails if a page answers with an error or logs a script error. Writes one
PNG per page and width (unless another page's shows the same), and index.md listing them with any page wider than the phone screen.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote_plus

from . import clock, opened
from .seed_again import SEED, seed_again

WIDTHS = {"desktop": (1280, 900), "phone": (390, 844)}
TELEGRAM = {"state": "logged_in", "keys": None}  # what the stood-in Telegram account says, changed between pages
OTHER_KEY: list[str] = []  # the stand-in of the find that _other_key saved

# Text at twice its size (#646), as someone sets it in a browser: the page keeps its width and rem grows. True once
# the page is drawn that way, or drawn as before when there is no size.
TEXT_SIZE = """(size) => { document.documentElement.style.fontSize = size;
  return new Promise((drawn) => requestAnimationFrame(() => requestAnimationFrame(() => drawn(true)))); }"""


def _secrets(folder: Path) -> None:
    from cryptography.fernet import Fernet
    for name in ("pseudonym.key", "session.key", "sealing.key"):
        (folder / name).write_text(Fernet.generate_key().decode())
    (folder / "mcp_token").write_text("demo-server-token")
    (folder / "admin_password").write_text("demo-admin-password")


def _stand_in_keys(folder: Path) -> None:
    """The recovery checklist (#405) names where an install keeps its keys, not this run's own folder."""
    from tealeaves import recovery
    real = recovery.items
    recovery.items = lambda conn, c: [replace(i, command=i.command.replace(str(folder), "/run/secrets/tealeaves"))
                                      for i in real(conn, c)]


def _s3_keys(on: bool) -> None:
    """Made-up keys for S3, or none: pictures are kept there only once it has both (#405)."""
    for name in ("s3_access_key", "s3_secret_key"):
        p = Path(os.environ["SECRETS_DIR"]) / name
        p.write_text("demo") if on else p.unlink(missing_ok=True)


def _stand_in_telegram() -> None:
    from tealeaves import telegram_account as tg
    real_keys = tg.api_keys
    tg.api_keys = lambda: TELEGRAM["keys"] or real_keys()
    tg.api_credentials = lambda: None if TELEGRAM["keys"] else (1, "demo")
    tg.state = lambda store: TELEGRAM["state"]
    real_load = tg.DbStore.load

    def load(self):
        if TELEGRAM["state"] != "logged_in":
            return real_load(self)
        return {"session_enc": "demo", "phone_hint": "+65 •••• 4821", "display_name": "Test Owner",
                "logged_in_at": clock.now() - timedelta(days=12)}
    tg.DbStore.load = load


def _free_port() -> int:
    """The same one each time, as the sign-in page shows it, or any other while that one is taken."""
    for port in (8799, 0):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as the server does: free right after a run before
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise SystemExit("no free port")


def _serve(port: int):
    import uvicorn
    from tealeaves.api.app import app
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.1)
    raise SystemExit("the web app did not start")


def _config_yaml(url: str | None, port: int, text: str) -> None:
    """The run's config.yaml, with mcp.internal_url (#17) or a text of its own, or none at all."""
    p = Path(os.environ["TEALEAVES_CONFIG"])
    if p.parent != Path(os.environ["SECRETS_DIR"]):
        return  # a config.yaml given from outside: never written here
    if url or text:
        p.write_text(text or f"mcp:\n  internal_url: {f'http://127.0.0.1:{port}' if url == 'self' else url}\n")
    elif p.exists():
        p.unlink()


def _heartbeat(minutes_ago: float) -> None:
    from tealeaves import config as cfg
    from tealeaves import db
    with db.tx() as conn:
        cfg.set_state(conn, "mcp_heartbeat", (clock.now() - timedelta(minutes=minutes_ago)).isoformat())


_REAL_READER_PLACE = []


def _reader(place: str | None) -> None:
    """Where your own model runs, as the privacy gate reads it (#3): the place given, or as found (None), which isn't
    known, as no worker runs here."""
    from tealeaves.privacy import gate
    if not _REAL_READER_PLACE:
        _REAL_READER_PLACE.append(gate.reader_place)
    gate.reader_place = _REAL_READER_PLACE[0] if place is None else (lambda c: place)
    gate._forget_place()  # an answer is remembered for a minute, and the page before may have had another


def _maybe_outside(on: bool, search: bool) -> None:
    """Your own model may have read names at an outside address before the update to #464 (#552), or the search model
    before #408 (#572)."""
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.privacy import gate
    with db.tx() as conn:
        for key, alias, wanted in ((gate.MAYBE_OUTSIDE_KEY, "local-reader", on), (gate.SEARCH_MAYBE_KEY, "local-embed", search)):
            conn.execute("DELETE FROM settings WHERE key = %s AND source = 'state'", (f"state.{key}",))
            if wanted:
                cfg.set_state(conn, key, {alias: clock.time()})


def _own_reads(what: str | None) -> None:
    """What your own model reads, as saved in Settings; None: as config.yaml has it."""
    from tealeaves import config as cfg
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM settings WHERE key = 'analysis.own_model_reads' AND source = 'ui'")
        if what:
            cfg.set_ui_setting(conn, "analysis.own_model_reads", what)
        else:
            cfg.sync_yaml_to_settings(conn)


def _your_names(names: list[str] | None) -> None:
    """Your names, as saved in Settings; None: as the seed has them."""
    from tealeaves import config as cfg
    from tealeaves import db, synth
    with db.tx() as conn:
        cfg.set_ui_setting(conn, "me.names", names or [synth.ME_NAME])


def _embedding(place: str | None) -> None:
    """Where the embedding model runs (#408), as the worker records it every minute: at an address outside your
    network, or no record."""
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.privacy import gate
    with db.tx() as conn:
        conn.execute("DELETE FROM settings WHERE key = %s AND source = 'state'", (f"state.{gate.EMBED_KEY}",))
        if place:
            c = cfg.Config.load(conn)
            cfg.set_state(conn, gate.EMBED_KEY, {"place": place, "base_url": c.get("llm.base_url"),
                                                 "alias": c.get("analysis.models.embed"), "at": clock.time()})


def _unchecked(on: bool) -> None:
    """Text for your own model, at an outside address, that waits for the names service (#467)."""
    from tealeaves import db
    from tealeaves.privacy import gate
    with db.tx() as conn:
        conn.execute("DELETE FROM settings WHERE key = %s AND source = 'state'", (f"state.{gate.UNCHECKED_KEY}",))
        if on:
            gate.note_unchecked(conn)


_REAL_RECALL = []


def _measured_in_groups(on: bool) -> None:
    """A name model trained and measured in groups (#316): what the gate reads about it, or the seed's own state."""
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.privacy import gate
    gate.reader_model = lambda c: {"model": "openai/qwen2.5-14b-instruct", "route": "demo", "revision": "demo"}
    key = "anonymiser_archive_recall"
    with db.tx() as conn:
        if not _REAL_RECALL:
            _REAL_RECALL.append(cfg.get_state(conn, key))
        conn.execute("DELETE FROM settings WHERE key = ANY(%s) AND source = 'state'",
                     ([f"state.{gate.GROUPS_KEY}", f"state.{key}"],))
        if _REAL_RECALL[0] is not None:
            cfg.set_state(conn, key, _REAL_RECALL[0])
        if on:
            model = {"kind": "trained", "model": "names-v1", "threshold": 0.5, "groups": 5,
                     "trained_at": "2026-01-01T00:00:00+00:00", "archive_id": cfg.archive_id(conn)}
            both = {"sweep": True, "model": model, "at": clock.time()}
            cfg.set_state(conn, key, both)
            c = cfg.Config.load(conn)
            cfg.set_state(conn, gate.GROUPS_KEY, {**both, "held_out_mentions": 214, "held_out_missed": 5,
                                                  "passes": gate.passes(c), "made_with": gate.made_with(c)})


def _backup(state: str) -> None:
    """The newest backup try: "ok" (last night's, from the seed) or "failed" (a try after it that failed, #4), or "weekly"
    (one whose weekly copy went wrong, #470); or "quiet", a backup service that hasn't said a word for five days (#396);
    or "none", as on a new install (#394)."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM backups WHERE status = 'failed'")
        conn.execute("UPDATE settings SET updated_at = now() - make_interval(days => %s) WHERE key = 'state.backup_schedule'",
                     (5 if state == "quiet" else 0,))
        if state == "none":
            conn.execute("DELETE FROM backups")
        elif not conn.execute("SELECT EXISTS (SELECT 1 FROM backups)").fetchone()[0]:
            conn.execute("""INSERT INTO backups (status, started_at, finished_at, bytes)
                            VALUES ('done', now() - interval '6 hours', now() - interval '6 hours', 48000000)""")
        if state == "failed":
            conn.execute("""INSERT INTO backups (status, started_at, finished_at, error)
                            VALUES ('failed', now() - interval '20 minutes', now() - interval '19 minutes',
                                    'pg_dump or age stopped with exit 1')""")
        elif state == "weekly":
            conn.execute("""INSERT INTO backups (status, started_at, finished_at, file, bytes, error)
                            SELECT 'failed', now() - interval '20 minutes', now() - interval '19 minutes', file, bytes,
                                   'the daily copy is good, but the weekly copy couldn''t be put in /backups/weekly'
                            FROM backups WHERE status = 'done' ORDER BY id DESC LIMIT 1""")


def _server_token(on: bool) -> None:
    """Whether the server token works, as its button on the Apps page sets it (#372)."""
    from tealeaves import config as cfg, db
    with db.tx() as conn:
        cfg.set_ui_setting(conn, "mcp.server_token", on)


def _other_key(on: bool) -> None:
    """A saved find that another pseudonym.key encrypted, as after a restore without the key (#251), or none."""
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg, db
    from tealeaves.privacy import anonymiser as an
    with db.tx() as conn:
        if OTHER_KEY:
            conn.execute("DELETE FROM pseudonyms WHERE token = %s", (OTHER_KEY.pop(),))
        if on:
            OTHER_KEY.append(an.Anonymiser(conn, cfg.Config.load(conn), keyring=an.Keyring(Fernet.generate_key().decode()),
                                           name_detector=None).token_for("person", "Zorbelina", "presidio"))


DOWNLOADS = {
    "running": {"model": "qwen2.5:14b", "next": ["bge-m3"], "done": 3_400_000_000, "total": 9_000_000_000, "failed": {}},
    "failed": {"model": None, "next": [], "done": 0, "total": 0,
               "failed": dict.fromkeys(("qwen2.5:14b", "bge-m3"), "no space left on device")},
}


WORKER = []  # the connection that says a worker runs, while there is one


def _download(kind: str | None, demo: bool = False) -> None:
    """An install with a worker, whose bundled Ollama may still be downloading its models (#369) or have failed to; or the
    demo (#502), which has no worker and downloads nothing."""
    from tealeaves import config as cfg, db, jobs, model_download
    os.environ["TEALEAVES_DEMO"] = "1" if demo else "0"
    if not demo and not WORKER:
        WORKER.append(jobs.take_worker_lock())
    elif demo and WORKER:
        WORKER.pop().close()
    with db.tx() as conn:
        cfg.set_state(conn, model_download.KEY, {**DOWNLOADS[kind], "at": clock.time(),
                                                 "for": {"qwen2.5:14b": ["reading"], "bge-m3": ["search"]}} if kind else None)


def _gpu_hold(on: bool) -> None:
    """A one-off job holding the GPU queue (#78), as name model training does, or none."""
    from tealeaves import db, jobs
    with db.tx() as conn:
        jobs.release_gpu(conn)
        if on:
            jobs.hold_gpu(conn, "screenshots", "name model training", 3)


_UNREAD: list[int] = []  # the summaries that _summaries_queued put aside


def _summaries_queued(on: bool) -> None:
    """The newest 60 summaries still to be written, with their jobs in the queue (#602), or all of them there."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM jobs WHERE dedupe_key LIKE 'screenshots-queued-%'")
        conn.execute("UPDATE findings SET superseded_by = NULL WHERE id = ANY(%s)", (_UNREAD,))
        _UNREAD.clear()
        if on:
            _UNREAD.extend(i for (i,) in conn.execute("""UPDATE findings SET superseded_by = id WHERE id IN (
                SELECT f.id FROM findings f JOIN sessions s ON s.id = f.session_id WHERE f.kind = 'summary' AND f.superseded_by IS NULL
                ORDER BY s.started_at DESC, f.id LIMIT 60) RETURNING id""").fetchall())
            for n in range(3):
                conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'session_summary', %s)", (f"screenshots-queued-{n}",))


def _photos_only(seeded: dict, on: bool) -> None:
    """Everything read that can be (#599): a summary of each conversation with text, others of photos alone, one every 25 days
    in the tracked people's chats, and someone tracked who wrote little. Or none of these."""
    from tealeaves import db
    people = list(seeded["people"].values())
    with db.tx() as conn:
        conn.execute("DELETE FROM findings WHERE job_key LIKE 'photos-only|%'")
        conn.execute("DELETE FROM sessions WHERE content_hash = 'photos-only'")
        conn.execute("DELETE FROM messages WHERE platform_message_id LIKE 'photos-only-%'")
        conn.execute("UPDATE persons SET tracked = %s WHERE display_name = 'Hannah Lee' AND tracked <> %s", (on, on))
        if on:
            conn.execute("""INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version, payload)
                SELECT 'summary', 'photos-only|' || s.id, p.id, s.chat_id, s.id, 'local', 'local-reader', 'v', '{}'
                FROM sessions s JOIN chats ch ON ch.id = s.chat_id AND ch.kind = 'direct'
                JOIN persons p ON p.id = ch.counterpart_person_id AND p.tracked
                WHERE NOT EXISTS (SELECT 1 FROM findings f WHERE f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL)""")
            conn.execute("""WITH photo AS (
                    INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, media_type)
                    SELECT ch.id, 'photos-only-' || n, ch.counterpart_person_id, false,
                           date_trunc('day', now()) - make_interval(days => 25 * n) + interval '4 hours', 'photo'
                    FROM chats ch, generate_series(1, 40) n WHERE ch.kind = 'direct' AND ch.counterpart_person_id = ANY(%s)
                    RETURNING id, chat_id, sent_at, sender_person_id)
                INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                      initiator_person_id, initiator_is_me, gap_hours, content_hash)
                SELECT chat_id, sent_at, sent_at, id, id, 1, sender_person_id, false, 3, 'photos-only' FROM photo""", (people,))


def _failed_jobs(on: bool) -> None:
    """Two jobs that failed for good, as Overview says at the top (#428) and Status with the reason, or none of these."""
    from tealeaves import db, model_errors
    with db.tx() as conn:
        conn.execute("DELETE FROM jobs WHERE dedupe_key LIKE 'screenshots-failed-%'")
        for n in range(2 if on else 0):
            conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, attempts, last_error, finished_at)
                            VALUES ('gpu', 'open_loops', %s, 'failed', 3, %s, now())""", (f"screenshots-failed-{n}", model_errors.words(*((500, "out of memory"), (429,))[n])))


def _skip_group(title: str | None) -> None:
    """The group with this title skipped for its size, as when it grew after messages of it were stored (#312)."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("""UPDATE chats SET skipped_reason = CASE WHEN title = %s THEN 'group_size>30' END
                        WHERE title = %s OR (kind = 'group' AND skipped_reason = 'group_size>30' AND EXISTS (
                            SELECT 1 FROM messages m WHERE m.chat_id = chats.id))""", (title, title))


def _new_chats(on: bool) -> None:
    """Two chats new on Telegram since a first pull, with new ones asked about and nightly pulls on (#223), or not."""
    from tealeaves import config as cfg
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM telegram_dialogs WHERE platform_chat_id = 'demo-new-2'")
        conn.execute("DELETE FROM imports WHERE source = 'api' AND file_name = 'demo-first-pull'")
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "ask" if on else "only")
        cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", on)
        if on:
            conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at,
                                                          first_seen_at)
                            VALUES ('demo-new-2', 'group', 'Sunday hikers', 12, now() - interval '3 hours',
                                    now() - interval '1 hour')""")
            conn.execute("""INSERT INTO imports (platform, source, file_name, status, started_by, chats_total, chats_done, messages_new,
                                                 started_at, finished_at)
                            VALUES ('telegram', 'api', 'demo-first-pull', 'done', 'schedule', 12, 12, 214,
                                    now() - interval '1 day', now() - interval '1 day')""")


def _requests(on: bool) -> None:
    """Three requests waiting for your OK, a kind approved for 30 days and what already left (#226), or none."""
    from psycopg.types.json import Jsonb

    from tealeaves import db
    from tealeaves.privacy import outbound
    from tealeaves import demo_conversations as demo
    from tealeaves.analysis.llm_jobs import fill, load_prompt
    from tealeaves.demo import EXPORT_END
    talks = [[{"at": f"Day 0 {at:%a %H:%M}", "from": "Self" if who == demo.ME else "Person_001", "text": demo.stand_ins(text)}
              for who, at, text in demo.timed(talk, EXPORT_END)] for talk in demo.CONVERSATIONS]
    # The bodies as the jobs make them: a prompt and what it is about, as text, for the outside model
    waiting = [("topics", "outside", {
                    "system": fill(load_prompt("topics")[1], owner="Self", other="Person_001"),
                    "user": "\n".join(f"S{n} ({demo.starts(c, EXPORT_END):%Y-%m}): {demo.stand_ins(c['summary'])} "
                                      f"[topics: {', '.join(c['topics'])}]" for n, c in enumerate(demo.of("Mei Ling Tan"), start=1))},
                {"summaries": len(demo.of("Mei Ling Tan"))}),
               ("session_summary", "outside", {
                    "system": fill(load_prompt("session_summary")[1], owner="Self"),
                    "user": "\n".join(f"[{line['at']}] {line['from']}: {line['text']}" for line in talks[0])},
                {"messages": len(talks[0])}),
               ("check_labels", "mcp", {"conversations": [{"messages": lines[:6]} for lines in talks[:4]]}, None)]
    with db.tx() as conn:
        conn.execute("DELETE FROM outbound_pending")
        conn.execute("DELETE FROM jobs WHERE dedupe_key LIKE 'demo-request-%'")
        conn.execute("DELETE FROM outbound_log WHERE payload_hash = 'demo-sent'")
        outbound.revoke_type(conn, "person_labels")
        if not on:
            return
        for i, (kind, to, body, holds) in enumerate(waiting):
            job = conn.execute("""INSERT INTO jobs (queue, type, scope, dedupe_key, status) VALUES
                                  ('gpu', %s, '{}', %s, 'awaiting_approval') RETURNING id""",
                               (kind, f"demo-request-{i}")).fetchone()[0]
            conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements, created_at)
                            VALUES (%s, %s, %s, %s, %s, now() - interval '40 minutes')""",
                         (job, kind, to, Jsonb({"hash": f"demo-{i}", "body": body, **({"holds": holds} if holds else {})}),
                          Jsonb([{"token": "Person_001"}])))
        outbound.approve_type(conn, "person_labels")
        for i in range(60):
            conn.execute("""INSERT INTO outbound_log (at, destination, purpose, payload_hash, token_count, approved_by,
                                                      what, size_bytes, caught)
                            VALUES (now() - %s * interval '5 hours', 'outside', 'outside:person_labels', 'demo-sent', %s, %s,
                                    %s, %s, %s)""",
                         (i + 1, 1400 + 130 * (i % 7), "preview" if i % 3 == 0 else "job_type_approval",
                          outbound.describe("outside:person_labels", None, {"summaries": 40 + 9 * (i % 5), "messages": 150}), 5600, 2 if i % 4 == 1 else 0))


def _imported(seeded: dict, how: str | None) -> None:
    """The import a page is about (#404): the seed's own as one from before reasons were kept ("older"), or a first
    Telegram pull with every kind of thing to say ("pull"), an upload that is still being read ("running"), one that didn't
    say who you are ("own", #528) or that took a sender as you ("guess"), or neither."""
    from psycopg.types.json import Jsonb

    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM imports WHERE file_name IN ('demo-report', 'demo-export.json')")
        for pid, own in _REPORT.pop("renamed", {}).items():
            conn.execute("UPDATE persons SET display_name = %s WHERE id = %s", (own, pid))
        first = conn.execute("SELECT min(id) FROM imports").fetchone()[0]
        kept = _REPORT.setdefault("seed", conn.execute("SELECT report FROM imports WHERE id = %s", (first,)).fetchone()[0])
        conn.execute("UPDATE imports SET report = %s WHERE id = %s", (None if how == "older" else Jsonb(kept | _SAID.get(how, {})), first))
        _REPORT["shown"] = first
        if how == "running":
            _REPORT["shown"] = conn.execute(
                """INSERT INTO imports (platform, source, file_name, status, started_at) VALUES
                   ('telegram', 'desktop_json', 'demo-export.json', 'running', now() - interval '4 minutes')
                   RETURNING id""").fetchone()[0]
        if how != "pull":
            return
        # Four people from the groups, as if they were two names that came in twice
        four = conn.execute("""SELECT p.id, p.display_name FROM persons p JOIN messages m ON m.sender_person_id = p.id
                               WHERE NOT m.is_me AND NOT p.tracked GROUP BY p.id ORDER BY count(*), p.id
                               LIMIT 4""").fetchall()
        _REPORT["renamed"] = dict(four)
        twice = [[four[0][0], four[1][0]], [four[2][0], four[3][0]]]
        for keeps, takes in twice:
            conn.execute("""UPDATE persons SET display_name = (SELECT display_name FROM persons WHERE id = %s)
                            WHERE id = %s""", (keeps, takes))
        _REPORT["shown"] = conn.execute(
            """INSERT INTO imports (platform, source, file_name, status, started_by, chats_total, chats_done, messages_new,
                                    messages_updated, messages_seen, chats_skipped, started_at, finished_at, report)
               VALUES ('telegram', 'api', 'demo-report', 'done', 'pull_now', 55, 55, 18412, 6, 18950, 14,
                       now() - interval '26 hours', now() - interval '25 hours 18 minutes', %s) RETURNING id""",
            (Jsonb({"read": {"direct": 32, "group": 9}, "first": "2019-03-02T09:00:00+00:00",
                    "last": "2026-12-01T13:00:00+00:00", "group_limit": 50,
                    "skipped": {"channel": 8, "group_size": 3, "bot": 1, "saved_messages": 1, "excluded": 1},
                    "not_pulled": {"off": 23, "deleted": 1}, "history_from": "2019-01-01",
                    "left_out": {"before": 240, "forgotten": 12},
                    "unread": {"photo": 1204, "sticker": 610, "voice_message": 87, "video_file": 45, "file": 12, "poll": 2},
                    "same_name": twice}),)).fetchone()[0]


def _whose(seeded: dict, answer: str | None) -> None:
    """A sender in the import a page is about who may be you (#550): not answered yet ("ask"), or someone else ("no")."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("UPDATE handles SET yours = NULL WHERE yours IN ('ask', 'no')")
        if answer:
            _REPORT["handle"] = conn.execute("UPDATE handles SET yours = %s WHERE person_id = %s RETURNING id",
                                             (answer, seeded["people"]["Mei Ling Tan"])).fetchone()[0]
            conn.execute("UPDATE imports SET report = report || jsonb_build_object('asked', %s::bigint, 'someone_elses', 1, 'beside', 2) WHERE id = %s",
                         (_REPORT["handle"], _REPORT["shown"]))


_REPORT = {}
# What an upload's page adds where the export didn't say who you are (#528)
_SAID = {"own": {"owner": "unknown"},
         "guess": {"owner_guess": {"id": "user900001", "name": "Priya Nair", "chat": "demo-taken", "kind": "direct"}}}


LONG_NAMES = ("Maximiliana-Konstantina Featherstonehaugh-Cholmondeley van der Westhuizen",
              "averyveryverylongaddresswithoutasinglespace@mail.example.org")
_SHORT_NAMES = {}


def _long_names(seeded: dict, on: bool) -> None:
    """Two people, and their chats with you, under names longer than a phone is wide (#163), or their own again."""
    from tealeaves import db
    with db.tx() as conn:
        for who, name in zip(("Mei Ling Tan", "Darren Koh"), LONG_NAMES):
            pid = seeded["people"][who]
            for table, column, key in (("persons", "display_name", "id"), ("chats", "title", "counterpart_person_id")):
                was = conn.execute(f"SELECT {column} FROM {table} WHERE {key} = %s", (pid,)).fetchone()[0]
                own = _SHORT_NAMES.setdefault((table, pid), was)
                conn.execute(f"UPDATE {table} SET {column} = %s WHERE {key} = %s", (name if on else own, pid))


def _waiting(n: int) -> int:
    from tealeaves import db
    with db.tx() as conn:
        row = conn.execute("SELECT id FROM outbound_pending ORDER BY id OFFSET %s LIMIT 1", (n,)).fetchone()
        return row[0] if row else 0


def _kept_out(on: bool) -> None:
    """A chat and a person kept out, and a deleted chat's stub (#223), or none."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM chats WHERE platform_chat_id = 'demo-deleted'")
        conn.execute("""UPDATE chats SET excluded = %s, skipped_reason = %s WHERE title = 'Kenneth Goh'""",
                     (on, "excluded" if on else None))
        conn.execute("UPDATE persons SET excluded = %s WHERE display_name = 'Benjamin Sim'", (on,))
        if on:
            conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, excluded, skipped_reason, deleted_at)
                            VALUES ('telegram', 'demo-deleted', 'direct', true, 'deleted', now() - interval '9 days')""")


def _not_yours(seeded: dict, on: bool) -> None:
    """Someone else's chat with one of your contacts, from an export of theirs (#668), or none."""
    from tealeaves import db
    mei, darren = seeded["people"]["Mei Ling Tan"], seeded["people"]["Darren Koh"]
    with db.tx() as conn:
        conn.execute("DELETE FROM chats WHERE platform_chat_id LIKE 'demo-theirs%'")
        if on:
            _REPORT["not_yours"] = conn.execute(
                """INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id, account, skipped_reason)
                   SELECT 'telegram', 'demo-theirs@2', 'direct', p.display_name, p.id, (SELECT min(id) FROM handles WHERE person_id = %s), 'other_account'
                   FROM persons p WHERE p.id = %s RETURNING id""", (darren, mei)).fetchone()[0]
            conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, sent_at, body)
                            SELECT %s, n, CASE WHEN n %% 2 = 0 THEN %s ELSE %s END, now() - make_interval(days => 40 - n), 'Example text'
                            FROM generate_series(1, 9) n""", (_REPORT["not_yours"], darren, mei))
            _REPORT["before"] = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id, mixed)
                                                SELECT 'telegram', 'demo-theirs', 'direct', display_name, id, true FROM persons WHERE id = %s RETURNING id""", (mei,)).fetchone()[0]
            conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, sent_at, body)
                            SELECT %s, n, %s, now() - make_interval(days => 400 - n), 'Example text' FROM generate_series(1, 3) n""", (_REPORT["before"], mei))


def _taken(seeded: dict, on: bool | str) -> None:
    """Someone who was taken as you from the first export, before you signed in to your own account (#547), or nobody. "older":
    before 0.14.0, so nothing says yet who sent their messages (#550)."""
    from tealeaves import db
    with db.tx() as conn:
        me, mei = db.me_person_id(conn), seeded["people"]["Mei Ling Tan"]
        conn.execute("DELETE FROM chats WHERE platform_chat_id = 'demo-taken'")
        conn.execute("DELETE FROM own_names WHERE user_id IN (900001, 900002)")
        conn.execute("DELETE FROM handles WHERE platform_user_id IN ('user900001', 'user900002')")
        if on:
            _REPORT["taken"] = conn.execute("""INSERT INTO handles (person_id, platform, platform_user_id, yours) VALUES
                (%(me)s, 'telegram', 'user900001', 'guess'), (%(me)s, 'telegram', 'user900002', 'sure') RETURNING id""", {"me": me}).fetchone()[0]
            conn.execute("INSERT INTO own_names (user_id, kind, value) VALUES (900001, 'name', 'Priya Nair'), (900002, 'name', 'Test Owner')")
            chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id, account)
                                   SELECT 'telegram', 'demo-taken', 'direct', display_name, id, %s FROM persons WHERE id = %s RETURNING id""",
                                (_REPORT["taken"], mei)).fetchone()[0]
            conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_as, sent_at, body)
                            SELECT %(c)s, n, CASE WHEN n %% 2 = 0 THEN %(mei)s ELSE %(me)s END, n %% 2 = 1, CASE WHEN n %% 2 = 1 AND NOT %(older)s THEN %(h)s::bigint END,
                                   now() - make_interval(days => 40 - n), 'Example text' FROM generate_series(1, 9) n""",
                         {"c": chat, "mei": mei, "me": me, "h": _REPORT["taken"], "older": on == "older"})


def _uploaded(on: bool) -> None:
    """One chat that only came from an upload: Telegram's list doesn't have it, so it has no switch (#343)."""
    from tealeaves import db
    with db.tx() as conn:
        if on:
            conn.execute("DELETE FROM telegram_dialogs WHERE title = 'Siew Hua Ong'")
        else:
            conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, last_message_at, include, first_seen_at)
                            SELECT platform_chat_id, 'direct', title, (SELECT max(sent_at) FROM messages WHERE chat_id = chats.id),
                                   true, now() - interval '30 days'
                            FROM chats WHERE title = 'Siew Hua Ong' ON CONFLICT DO NOTHING""")


def _indexing_again(on: bool) -> None:
    """Another embedding model in place (#390), with a third of the conversations indexed by it so far and a question
    answered meanwhile. Or everything indexed by the model in place, as the seed left it."""
    from tealeaves import db
    with db.tx() as conn:
        seeded = conn.execute("SELECT min(id) FROM embedding_models").fetchone()[0]
        conn.execute("UPDATE embeddings SET embedding_model_id = %s", (seeded,))
        conn.execute("DELETE FROM embedding_models WHERE id <> %s", (seeded,))
        conn.execute("""UPDATE findings SET input_ref = input_ref #- '{fit,not_indexed}'
                        WHERE id = (SELECT finding_id FROM questions WHERE id = 1)""")
        if on:
            new = conn.execute("""INSERT INTO embedding_models (name, current_since, alias)
                                  VALUES ('openai/another-embedder', now(), 'local-embed') RETURNING id""").fetchone()[0]
            conn.execute("UPDATE embeddings SET embedding_model_id = %s WHERE id %% 3 = 0", (new,))
            conn.execute("""UPDATE findings SET input_ref = jsonb_set(input_ref, '{fit,not_indexed}', '3')
                            WHERE id = (SELECT finding_id FROM questions WHERE id = 1)""")


def _index_words() -> None:
    """The words of every conversation, as the worker indexes them (#295): letting a chat in again took its words out."""
    from tealeaves import db, search_index
    with db.connect() as conn:
        search_index.build(conn)


def _half_searchable(on: bool) -> None:
    """The words of the older half of the conversations not in the index yet (#295), as after a first import, or all there."""
    from tealeaves import db
    with db.tx() as conn:
        if on:
            conn.execute("""WITH old AS (DELETE FROM passage_sessions WHERE session_id IN (
                                SELECT id FROM sessions WHERE started_at < (SELECT percentile_disc(0.5) WITHIN GROUP (ORDER BY started_at) FROM sessions))
                            RETURNING session_id)
                            DELETE FROM passages WHERE session_id IN (SELECT session_id FROM old)""")


def _app_search(where: str | None) -> None:
    """An app that may search your messages (#295), for a model that runs there, with the newest third prepared and an answer waiting for your
    OK; or none."""
    from psycopg.types.json import Jsonb

    from tealeaves import app_messages, db
    from tealeaves.privacy import outbound
    with db.tx() as conn:
        app_messages.clear(conn)
        conn.execute("DELETE FROM outbound_pending WHERE job_type LIKE 'messages_%'")
        conn.execute("DELETE FROM outbound_log WHERE payload_hash = 'demo-messages'")
        conn.execute("UPDATE mcp_tokens SET message_search = CASE WHEN name = 'phone' THEN %s ELSE 'off' END", (where or "off",))
        if not where:
            return
        conn.execute("""INSERT INTO app_texts (session_id, chat_id, whole) SELECT s.id, s.chat_id, true FROM sessions s JOIN passage_sessions d ON d.session_id = s.id
                        ORDER BY s.started_at DESC LIMIT (SELECT count(*) / 3 FROM passage_sessions)""")
        body = {"conversations": [{"session": 41, "days_ago": 12, "person": "Person_001", "group": False, "messages": [
            {"from": "Person_001", "text": "my dentist is on Place_004, shall I ask for a slot for you too?"}, {"from": "Self", "text": "yes please, any morning"}]}],
            "total": 1, "next_cursor": None, "searched": {"conversations": 412, "of": 1236, "since": {"days_ago": 190}},
            "notes": "Messages have stand-ins for the names that tealeaves finds."}
        conn.execute("""INSERT INTO outbound_pending (job_type, destination, payload, replacements, created_at) VALUES (%s, 'mcp', %s, '[]', now() - interval '5 minutes')""",
                     (f"messages_{where}", Jsonb({"hash": "demo-messages", "body": body})))
        conn.execute("""INSERT INTO outbound_log (at, destination, purpose, payload_hash, token_count, approved_by, what, size_bytes, token_id)
                        SELECT now() - interval '1 hour', 'mcp', %(p)s, 'demo-messages', 180, 'mcp_token', %(w)s, 720, id FROM mcp_tokens WHERE name = 'phone'""",
                     {"p": f"mcp:search_messages_{where}", "w": outbound.describe(f"mcp:search_messages_{where}", body)})


def _by_meaning(how: str | None) -> None:
    """The index by meaning of the messages (#295) on a machine without a graphics card: "asks", before Start is pressed, or
    "running", with the newest third of the passages in it."""
    from tealeaves import config as cfg
    from tealeaves import db, embedding, passage_vectors
    with db.tx() as conn:
        conn.execute("DELETE FROM passage_vectors")
        conn.execute("DELETE FROM settings WHERE key LIKE 'state.passage_vectors%'")
        if how is None:
            return
        cfg.set_state(conn, passage_vectors.CARD, False)
        if how == "running":
            model = embedding.current(conn)
            cfg.set_state(conn, passage_vectors.START, model)
            cfg.set_state(conn, passage_vectors.PACE, {"model": model, "passages": 100, "seconds": 400})
            conn.execute("""INSERT INTO passage_vectors (passage_id, embedding_model_id, bits, vector, closeness)
                            SELECT id, %s, repeat('1', 1024)::bit(1024), array_fill(1, ARRAY[1024])::halfvec(1024), 0 FROM passages
                            ORDER BY started_at DESC LIMIT (SELECT count(*) / 3 FROM passages)""", (model,))


_ANSWERS = {"lock": None, "after": 0.0, "stop": None}


def _close_in_meaning(after: float | None) -> None:
    """The index by meaning of the messages (#295), whole and with what bge-m3 made of the demo (tests/search_vectors.py), and a worker that
    answers a search after so many seconds. None: neither."""
    from tealeaves import db, embedding, jobs, llm, search_asks
    from tests import search_vectors
    if _ANSWERS["lock"]:
        _ANSWERS["lock"].close()
        _ANSWERS["lock"] = None
    if after is None:
        return
    _ANSWERS.update(after=after, lock=jobs.take_worker_lock())
    with db.tx() as conn:
        search_vectors.index(conn, embedding.current(conn))

    def says(made):
        time.sleep(_ANSWERS["after"])
        with db.tx() as conn:
            typed = conn.execute("SELECT typed FROM search_asks WHERE id = %s", (made,)).fetchone()
            vector = search_vectors.vector(typed[0]) if typed else None
            if vector is None:
                raise llm.LLMError("search_vectors.json has no vector of that")
            return embedding.current(conn), vector
    if not _ANSWERS["stop"]:
        search_asks._ask_model = says  # the rest is the worker's own
        _ANSWERS["stop"] = threading.Event()
        threading.Thread(target=search_asks.watch, args=(_ANSWERS["stop"],), daemon=True).start()


def _held_run(on: bool) -> None:
    """The newest summary run stopped for a question (#429), or as the seed left it."""
    from tealeaves import db
    with db.tx() as conn:
        newest = "id = (SELECT max(id) FROM analysis_runs WHERE kind = 'session_summary')"
        if on:
            conn.execute(f"""UPDATE analysis_runs SET status = 'held', result = result || '{{"reason":
                             "gave way to a question, and carries on after it"}}' WHERE {newest}""")
        else:
            conn.execute(f"UPDATE analysis_runs SET status = 'done', result = result - 'reason' WHERE {newest} AND status = 'held'")


_ANSWER = []


def _nothing_read(on: bool) -> None:
    """The first question answered with nothing to read (#429), or as the seed left it."""
    from psycopg.types.json import Jsonb

    from tealeaves import db
    with db.tx() as conn:
        if not _ANSWER:
            _ANSWER.extend(conn.execute("""SELECT f.payload, q.read_session_ids, f.input_ref FROM questions q JOIN findings f ON f.id = q.finding_id
                                           WHERE q.id = 1""").fetchone())
        payload, read, ref = ({"answer": None, "cited": []}, [], {"fit": {"closest": 0, "read": 0, "summarised": 0, "without": 2390}}) if on else _ANSWER
        conn.execute("UPDATE findings SET payload = %s, input_ref = %s WHERE id = (SELECT finding_id FROM questions WHERE id = 1)",
                     (Jsonb(payload), Jsonb(ref)))
        conn.execute("UPDATE questions SET read_session_ids = %s WHERE id = 1", (read,))


def _not_answered(on: bool) -> None:
    """The question that waits as one that couldn't be answered, or as the seed left it."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("""UPDATE jobs SET status = %s, attempts = %s, last_error = %s WHERE id = (SELECT job_id FROM questions WHERE id = 2)""",
                     ("failed", 3, "The model server took too long to answer.") if on else ("pending", 0, None))


def _reader_switched(state: str | None) -> None:
    """Another reading model in place (#411), with a third of the summaries by it: "offered", "running" once they are being
    made again, or None, as the seed left it."""
    from tealeaves import config as cfg
    from tealeaves import db, model_switch, models
    from tealeaves.analysis.llm_jobs import load_prompt
    from tealeaves.privacy import gate
    with db.tx() as conn:
        conn.execute("DELETE FROM settings WHERE key = ANY(%s)", ([f"state.{gate.READER_KEY}", f"state.{model_switch.KEPT}"],))
        conn.execute("DELETE FROM jobs WHERE scope ? 'again'")
        conn.execute("UPDATE analysis_runs SET reader_model = 'openai/qwen2.5-14b-instruct' WHERE reader_model IS NOT NULL")
        # An older prompt's summaries are made again by themselves, and the seed's have made-up versions (v1, and one v2)
        conn.execute("""UPDATE findings SET prompt_version = coalesce(%s, CASE WHEN job_key LIKE '%%|v2' THEN 'v2' ELSE 'v1' END)
                        WHERE kind = 'summary'""", (load_prompt("session_summary")[0] if state else None,))
        if state is None:
            return
        base, alias = gate._whose(cfg.Config.load(conn))
        cfg.set_state(conn, gate.READER_KEY, {"base_url": base, "alias": alias, "model": "openai/qwen3-14b", "revision": None,
                                              "at": clock.time()})
        conn.execute("""UPDATE analysis_runs SET reader_model = 'openai/qwen3-14b'
                        WHERE kind = 'session_summary' AND id % 3 = 0""")
        if known := cfg.get_state(conn, models.KEY):
            os.environ["LLM_READER"] = known["routes"][0]["model"] = "openai/qwen3-14b"
            embedder = next(r for r in known["routes"] if r["alias"] == "local-embed")
            embedder["model"] = conn.execute("SELECT name FROM embedding_models ORDER BY id DESC LIMIT 1").fetchone()[0]
            cfg.set_state(conn, models.KEY, known)
        if state == "running":
            model_switch.make_again(conn, cfg.Config.load(conn))


def _read_in_part(seeded: dict, on: bool) -> None:
    """Mei's conversation with something left open, and the one an answer cites, as long ones the model read the ends
    of (#282): 260 messages, 200 read for the summary and 120 for what is left open. Or as the seed made them."""
    from psycopg.types.json import Jsonb

    from tealeaves import db
    from tealeaves.analysis.sessions import SESSION_MESSAGES
    mei, cited = seeded["people"]["Mei Ling Tan"], seeded["conversation"]
    with db.tx() as conn:
        ids = {cited} | {r[0] for r in conn.execute(
            """SELECT session_id FROM findings WHERE kind = 'open_loop' AND person_id = %s
                 AND payload->>'owner' = 'me'""", (mei,)).fetchall()}
        for sid in ids:
            if on:
                conn.execute("UPDATE sessions SET message_count = 260 WHERE id = %s", (sid,))
            else:
                conn.execute(f"UPDATE sessions SET message_count = (SELECT count(*) {SESSION_MESSAGES}) WHERE id = %s",
                             (sid, sid))
            for kind, sent in (("summary", 200), ("open_loop", 120)):
                conn.execute(
                    """UPDATE findings SET input_ref = CASE WHEN %s THEN coalesce(input_ref, '{}') || %s
                                                       ELSE nullif(input_ref - 'read', '{}') END
                       WHERE kind = %s AND session_id = %s""",
                    (on, Jsonb({"read": {"original": 260, "selected": sent, "sent": sent}}), kind, sid))
        conn.execute("UPDATE analysis_runs r SET result = CASE WHEN %s THEN r.result || %s "
                     "ELSE r.result - 'read' - 'person_id' END FROM jobs j WHERE j.id = r.job_id "
                     "AND r.kind = 'open_loops' AND j.scope->>'person_id' = %s",
                     (on, Jsonb({"person_id": mei, "read": {"conversations": 8, "in_part": 1}}), str(mei)))


def _outside_summary(seeded: dict, on: bool) -> None:
    """The summary of the conversation shown, as written by an outside model (#545), or by your own."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("UPDATE findings SET route = %s WHERE kind = 'summary' AND session_id = %s",
                     ("outside" if on else "local", seeded["conversation"]))


def _outside_made(on: bool) -> None:
    """Every topic and reading of a person as an outside model made them, and one summary (#560), or all by your own."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("UPDATE findings SET route = %s WHERE kind IN ('topic', 'label')", ("outside" if on else "local",))
        if on:
            conn.execute("UPDATE findings SET route = 'outside' WHERE id = (SELECT max(id) FROM findings WHERE kind = 'summary')")
        else:
            conn.execute("UPDATE findings SET route = 'local' WHERE kind = 'summary' AND route = 'outside'")


def _merged(seeded: dict, on: bool) -> None:
    """The record of a merge of two entries into Mei (#406), or none."""
    from tealeaves import db
    entries = [{"name": "Mei Ling Tan", "kept": True, "by_id": True, "messages": 1240, "chats": 3},
               {"name": "Mei Ling", "kept": False, "by_id": False, "messages": 318, "chats": 1}]
    with db.tx() as conn:
        conn.execute("DELETE FROM person_merges")
        if on:
            conn.execute("INSERT INTO person_merges (person_id, merged_at, entries) VALUES (%s, now() - interval '9 days', %s)",
                         (seeded["people"]["Mei Ling Tan"], json.dumps(entries)))


def _source_gone(seeded: dict, on: bool) -> None:
    """What Mei's chat left open for you, with the conversation it is from gone (#285), or there."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("""UPDATE findings SET session_id = CASE WHEN %s THEN NULL ELSE (
                            SELECT max(id) FROM sessions WHERE chat_id = findings.chat_id) END
                        WHERE kind = 'open_loop' AND person_id = %s AND payload->>'owner' = 'me' AND (%s OR session_id IS NULL)""",
                     (on, seeded["people"]["Mei Ling Tan"], on))


def _nothing_open(seeded: dict, on: bool) -> None:
    """Every follow-up settled, as when nothing is left to do (#287), or open again."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("""UPDATE findings SET payload = payload || jsonb_build_object('status', %s::text)
                        WHERE kind = 'open_loop' AND payload->>'status' <> %s""", (("done", "done") if on else ("open", "open")))
        conn.execute("UPDATE follow_ups SET state = %s WHERE id = ANY(%s)", ("done" if on else "kept", seeded["follow_ups"]["kept"]))


def _three_next(seeded: dict, on: bool, done: bool = False) -> None:
    """Three follow-ups to deal with now (#593), one of each group with a date, or as the demo has them. done: all three are
    closed today, and another is there to go on with."""
    from tealeaves import db
    first, own = seeded["follow_ups"]["kept"]
    snoozed, theirs = first + 1, first + 2  # the demo saves them right after the first
    with db.tx() as conn:
        today = conn.execute("SELECT now()::date").fetchone()[0]
        for fid, days, state, as_it_was in ((first, -5, "kept", (None, "kept")), (own, 2, "kept", (9, "kept")), (theirs, -12, "kept", (None, "done")),
                                            (snoozed, 14, "snoozed", (None, "snoozed"))):
            if not on:
                days, state = as_it_was
            elif done:
                state = "kept" if fid == snoozed else "done"
                days = 1 if fid == snoozed else days
            due = None if days is None or state == "snoozed" else today + timedelta(days=days)
            conn.execute("""UPDATE follow_ups SET due = %s, due_by = %s, state = %s, snoozed_until = %s, changed_at = now(),
                              created_at = now() - interval '1 day' * %s WHERE id = %s""",  # with 0 it isn't one you dealt with today
                         (due, due and "you", state, today + timedelta(days=14) if state == "snoozed" else None, int(state != "snoozed"), fid))


def _reminder_set(on: bool) -> None:
    """A message that goes to a service at a made-up address (#593): the last one was turned down and a test arrived. Nothing is sent,
    as no importer runs here."""
    from tealeaves import db, reminder
    with db.tx() as conn:
        conn.execute("DELETE FROM reminder_messages")
        conn.execute("DELETE FROM reminder")
        if on:
            reminder.save(conn, True, ["SU", "WE"], *reminder.USUAL[1:], reminder.MORNING, "https://tealeaves.example.com", "ntfys://ntfy.example.com/tea")
            conn.execute("""INSERT INTO reminder_messages (day, tries, tried_at, result) VALUES
                              (now()::date, 3, now(), 'no_answer'), (NULL, 1, now(), 'sent')""")


def _setup_list(on: bool) -> None:
    """The setup list of a new install (#394), or an install that was set up before there was one."""
    from tealeaves import config as cfg
    from tealeaves import db, readiness
    with db.tx() as conn:
        cfg.set_state(conn, readiness.LIST, "open" if on else "closed")


def _keep_out(chat_id: int, out: bool) -> None:
    """One chat kept out, as choosing Keep out does it, or let in again."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("UPDATE chats SET excluded = %s, skipped_reason = %s WHERE id = %s",
                     (out, "excluded" if out else None, chat_id))


def _held(held: tuple = ()) -> None:
    """Jobs for the outside model set aside in a waiting status: (type, status, what it needs of the budget) each, or
    none (#235, #283)."""
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("DELETE FROM jobs WHERE dedupe_key LIKE 'held|%%'")
        for n, (job_type, status, tokens) in enumerate(held):
            conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, budget_tokens)
                            VALUES ('gpu', %s, %s, %s, %s)""", (job_type, f"held|{n}", status, tokens))


def _sign_in_setup() -> dict:
    """Sessions for the pages (#6): the built-in admin for every page, and a single sign-on account still waiting
    for an admin, for the waiting page. Single sign-on is set up with a demo issuer; no page here contacts it."""
    from tealeaves import auth, db
    with db.tx() as conn:
        auth.ensure_builtin(conn)
        auth.save_oidc(conn, enabled=False, issuer="https://sign-in.example.net/",
                       client_id="tealeaves", allow_kind="group", allow_value="tealeaves",
                       secret="demo-client-secret-k7Qz")
        admin = conn.execute("SELECT id FROM accounts WHERE provider = 'builtin'").fetchone()[0]
        waiting = auth.oidc_account(conn, "demo-sub", "sam")
        reader = auth.oidc_account(conn, "demo-sub-2", "kim", "user")
        return {"admin": auth.start_session(conn, admin, "Firefox on Linux"),
                "waiting": auth.start_session(conn, waiting["id"], "Safari on iPhone"),
                "user": auth.start_session(conn, reader["id"], "Chrome on Android")}


DEPLOY = {"TEALEAVES_OIDC_ISSUER": "https://sign-in.example.net/",
          "TEALEAVES_OIDC_CLIENT_ID": "tealeaves", "TEALEAVES_OIDC_ADMIN_GROUPS": "tealeaves admins",
          "TEALEAVES_OIDC_USER_GROUPS": "tealeaves readers"}


def _deploy(on: bool) -> None:
    """Single sign-on from the deploy config with groups (#190), as environment variables, or not."""
    for k, v in DEPLOY.items():
        if on:
            os.environ[k] = v
        else:
            os.environ.pop(k, None)


# Settings from the server's environment (#271), as a compose file's .env sets them
ENV_SET = {"TEALEAVES__ANALYSIS__SESSION_GAP_HOURS": "4", "TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM": "false",
           "TEALEAVES__FILTERS__INCLUDE_CHANNELS": "true",
           "TEALEAVES__LLM__MODEL_SERVER__KIND": "openai", "TEALEAVES__LLM__MODEL_SERVER__URL": "http://192.168.1.20:8080"}
READER_AT = {"READER_API_BASE": "http://192.168.1.21:8080/v1", "READER_MODEL": "openai/qwen2.5-14b-instruct"}  # (#397)
ENV_ZONE = {"TEALEAVES__TIMEZONE": "Europe/Berlin", "TEALEAVES__ANALYSIS__LLM_HOURS": "22:00-06:00"}
ENV_WRONG = {"TEALEAVES__STORAGE__PHOTO": "s3", "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS": "four"}
OWN_DECISION = {"TEALEAVES__MCP__PRIVACY_LEVEL": "own_decision"}  # (#595)
AS_WRITTEN = {"TEALEAVES__ANALYSIS__OUTSIDE__PRIVACY_LEVEL": "as_written"}
NO_SUCH_ZONE = {"TEALEAVES__TIMEZONE": "Europe/Berln"}  # (#625)
CANT_BE_READ = {"TEALEAVES__FILTERS__EXCLUDE": "chats:[1234]", "TEALEAVES__FILTERS__HISTORY_FROM": "01.01.2020"}  # (#639, #640)

S3_ON = {"TEALEAVES__STORAGE__PHOTOS": "s3", "TEALEAVES__STORAGE__S3__ENDPOINT": "https://s3.example.com",
         "TEALEAVES__STORAGE__S3__BUCKET": "tealeaves-pictures", "TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED": "true"}


def _tried(days_ago: int | None) -> None:
    """The day a restore was last tried (#405), this many days ago, or none recorded."""
    from tealeaves import db, recovery
    today = clock.now().date()
    with db.tx() as conn:
        recovery.record(conn, (today - timedelta(days=days_ago)).isoformat() if days_ago else "", today)


def _env(values: dict | None) -> None:
    """Set these variables, and no other TEALEAVES__ or READER_ one, for the next page."""
    for k in [k for k in os.environ if k.startswith(("TEALEAVES__", "READER_"))]:
        os.environ.pop(k)
    os.environ.update(values or {})


def _mcp_port(port: str | None) -> None:
    """MCP_PUBLISH_PORT, as docker-compose.yml passes it on (#586), or the port as shipped."""
    os.environ.pop("MCP_PUBLISH_PORT", None)
    if port:
        os.environ["MCP_PUBLISH_PORT"] = port


def _no_model(on: bool | str) -> None:
    """An install that never had a language model (#586), with an export that said who you are: everything a model made is
    deleted, and the worker's records are those of one that finds no model server. "search": one with the search model alone (#296)."""
    if not on:
        return
    from tealeaves import config as cfg, db, health
    from tealeaves.privacy import own_names
    with db.tx() as conn:
        conn.execute("DELETE FROM questions")
        conn.execute("DELETE FROM findings")
        conn.execute("DELETE FROM embeddings")
        conn.execute("DELETE FROM llm_usage")
        cfg.set_ui_setting(conn, "me.names", [])
        own_names.keep(conn, 900001, "Test Owner")
        if on == "search":
            os.environ["LLM_READER"] = "none"
            health.mark_ok(conn, "local-embed")
        else:
            health.mark_down(conn, "refused")


def _asks_outside(how: str | None) -> None:
    """An install with the search model alone whose questions go to the outside model (#8): "ok", or "waits", where the second
    question's request waits for your OK. "route": questions aren't set to it yet. "checks": the privacy level stops them. "alone": on that level too,
    as the checks go without a model of your own, and were measured that way."""
    if not how:
        return
    from psycopg.types.json import Jsonb

    from tealeaves import db
    from tealeaves.analysis.llm_jobs import fill, load_prompt
    os.environ |= {"LLM_READER": "none", "LLM_OUTSIDE": "anthropic/claude-sonnet-5-6",
                   "TEALEAVES__ANALYSIS__OUTSIDE__ENABLED": "true", "TEALEAVES__ANONYMISER__LLM_SWEEP": "false",
                   "TEALEAVES__ANALYSIS__ROUTES__SESSION_SUMMARY": "outside",
                   "TEALEAVES__ANALYSIS__ROUTES__ASK": "local" if how == "route" else "outside",
                   "TEALEAVES__ANALYSIS__OUTSIDE__PRIVACY_LEVEL": "careful" if how in ("checks", "alone") else "own_decision"}
    if how == "alone":
        _measured_alone()
    if how == "waits":
        with db.tx() as conn:
            job, question = conn.execute("SELECT job_id, question FROM questions WHERE id = 2").fetchone()
            conn.execute("UPDATE jobs SET status = 'awaiting_approval' WHERE id = %s", (job,))
            user = (f"Question: {question}\n\nConversations:\nS1 (2026-08-03, with Person_001): Person_001 and Self compared two flats near "
                    "[PLACE_1] and agreed to see the second one.\nS2 (2026-09-14, with Person_001): Person_001 asked for help with the boxes, and "
                    "Self offered the van of Person_002.")
            conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                            VALUES (%s, 'ask', 'outside', %s, %s)""",
                         (job, Jsonb({"hash": "demo-ask", "holds": {"summaries": 2},
                                      "body": {"system": fill(load_prompt("ask")[1], owner="Self"), "user": user}}),
                          Jsonb([{"token": "Person_001"}, {"token": "Person_002"}, {"token": "[PLACE_1]"}])))


def _measured_alone() -> None:
    """Said on Settings, as a reader does, and measured without a model of your own."""
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.privacy import gate
    with db.tx() as conn:
        cfg.set_ui_setting(conn, cfg.WITHOUT_OWN_MODEL, True)
        at = {"base_url": "http://litellm:4000/v1", "names": ["local-reader", "local-reader-alt"], "at": clock.time()}
        cfg.set_state(conn, gate.LISTED_KEY, {**at, "listed": "ok"})
        was, c = cfg.get_state(conn, "anonymiser_archive_recall") or {}, cfg.Config.load(conn)
        cfg.set_state(conn, "anonymiser_archive_recall", {
            **was, "sweep": False, "model": {"kind": "gliner", "model": "urchade/gliner_multi-v2.1", "threshold": 0.5}, "at": clock.time(),
            "mentions": 412, "capitalised": 300, "missed_with_model_caps": 14, "missed_with_model_caps_lower": 9, "passes": gate.passes(c),
            "made_with": gate.made_with(c)})


def _models(state: str | None) -> None:
    """What the worker read from the model gateway, for the Models page (#391), on an install with one .env: "ready",
    "outside", where two of them have moved out of your network, or "wrong", where the reader isn't on the model server,
    another embedding model waits for a restart, and the app waits longer than the gateway, "downloading", where the
    bundled Ollama has neither model yet, "missing", where the reader's own Ollama doesn't have it (#428), or "one-down",
    where the search model has a server of its own that isn't answering (#533), or "key" and "key-env", with a key for an
    outside model that was added in Settings (#8): used, and not used as .env has one. None: no record, as the seed left it."""
    from tealeaves import config as cfg
    from tealeaves import db, health, models, outside_key
    for name in ("LLM_READER", "LLM_EMBED", "LLM_OUTSIDE"):
        os.environ.pop(name, None)
    with db.tx() as conn:
        health.found(conn, "local-reader")
        health.forget_others(conn, ())
        conn.execute("DELETE FROM settings WHERE key IN (%s, 'llm.timeout_seconds') AND source <> 'yaml'",
                     (f"state.{models.KEY}",))
        conn.execute("DELETE FROM settings WHERE key = 'state.model_tests'")
        conn.execute("DELETE FROM jobs WHERE type = 'model_test'")
        conn.execute("DELETE FROM llm_usage WHERE job_type = 'embed'")
        conn.execute("UPDATE outside_key SET provider = NULL, model = NULL, key_enc = NULL, added_at = NULL")
        conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{outside_key.TARGET}",))
        if state is None:
            return
        os.environ["LLM_READER"] = "ollama_chat/qwen2.5:14b"
        routes = [{"alias": a, "model": model, "place": "outside" if a == "outside-reader" else "lan",
                   "has": None if a == "outside-reader" else True} for a, (_line, model) in models.LINES.items()]
        routes[3]["key_given"] = "no"
        routes += [{"alias": f"outside-{p}/*", "model": f"{p}/*", "place": "outside", "at": "", "has": None, "quiet_log": "yes"}
                   for p in outside_key.PROVIDERS]
        for alias, kind in (("local-reader", "session_summary"), ("local-embed", "embed")):
            conn.execute("""INSERT INTO llm_usage (route, model, job_type, valid)
                            VALUES ('local', %s, %s, true)""", (alias, kind))
        if state == "outside":
            for r in routes:
                if r["alias"] in ("local-reader", "local-embed"):
                    r |= {"place": "outside", "has": None}
        if state == "wrong":
            routes[0]["has"] = False
            os.environ["LLM_EMBED"] = "ollama/another-embedder"
            cfg.set_ui_setting(conn, "llm.timeout_seconds", 900)
        if state == "downloading":
            for r in routes[:3]:
                r |= {"has": False, "bundled": True}
            conn.execute("DELETE FROM llm_usage WHERE job_type = 'embed'")
        if state in ("missing", "one-down"):
            for r, mark in zip(routes, ("one", "one", "two")):
                r["at"] = mark
            routes[0]["has"] = state != "missing"
        cfg.set_state(conn, models.KEY, {"routes": routes, "server": "ollama", "at": clock.time()})
        if state == "missing":
            health.mark_missing(conn, "local-reader", "qwen2.5:14b")
        if state == "one-down":
            health.mark_down(conn, "refused", False, "local-embed")
        if state in ("key", "key-env"):
            outside_key.save(conn, cfg.Config.load(conn), "anthropic", "claude-sonnet-5-6", "sk-ant-invented-for-the-picture-1a2B")
            conn.execute("UPDATE outside_key SET added_at = '2026-01-15 10:00+00'")
        if state == "key-env":
            routes[3]["key_given"] = "yes"
            cfg.set_state(conn, models.KEY, {"routes": routes, "server": "ollama", "at": clock.time()})
        if state in ("tested", "test-failed"):
            _model_tests(conn, routes, failed=state == "test-failed")


def _model_tests(conn, routes: list[dict], failed: bool) -> None:
    """The last test of the reading and the search model (#392): both passed, or the reading model's context is too
    small. The search model is being tested again in the second."""
    from tealeaves import config as cfg
    from tealeaves import model_test, models
    start = [("address", True, "The model server at ollama:11434 answers."), ("key", True, "It asks for no key."),
             ("model", True, "It has qwen2.5:14b."), ("place", True, "It runs on your own network."),
             ("answers", True, "It answered in 6 seconds."), ("job", True, "It wrote a summary of an invented conversation.")]
    full = (("context", False, "It read only 4,096 tokens of a request of 13,926, so long conversations would be cut without "
             "a word. Give the model a context of 16,384 tokens on its server, or set TEALEAVES__ANALYSIS__CONTEXT_TOKENS in "
             ".env to what it has, so that the app sends less.") if failed else
            ("context", True, "It read a request of 13,931 tokens in 21 seconds."))
    c, out = cfg.Config.load(conn), {}
    for role, steps in (("reader", [*start, full]), ("embeddings", [
            *start[:2], ("model", True, "It has bge-m3."), start[3], ("answers", True, "It answered in under a second."),
            ("job", True, "Its answer has the 1,024 dimensions the search index needs.")])):
        t = model_test.Test()
        t.steps = [model_test.Step(*s) for s in steps]
        out[role] = t.result(model_test.about(c, role, models.by_name(routes)))
    cfg.set_state(conn, model_test.KEY, out)
    if failed:
        model_test.ask(conn, "embeddings")


def _oidc(on: bool) -> None:
    from tealeaves import db
    with db.tx() as conn:
        conn.execute("UPDATE auth_config SET oidc_enabled = %s", (on,))


def _person_id(name: str) -> int:
    from tealeaves import db
    with db.connect() as conn:
        return conn.execute("SELECT id FROM persons WHERE display_name = %s", (name,)).fetchone()[0]


def _searched(typed: str, person: int | None = None) -> dict:
    """The words typed on the Search page and sent (#295), with the person to start with."""
    return {"fill": {"#search-q": typed}, "press": ".searchbox button", **({"pick": {"#search-person": str(person)}} if person else {})}


def _recent(searches: tuple | None) -> None:
    """The last searches of each account (#295), the newest first; none, or None: switched off."""
    from tealeaves import db, search_history
    with db.tx() as conn:
        for (account,) in conn.execute("SELECT id FROM accounts WHERE access IN ('admin', 'user')").fetchall():
            search_history.clear(conn, account)
            search_history.switch(conn, account, searches is not None)
            for typed in reversed(searches or ()):
                search_history.keep(conn, account, typed)


MAY_SEARCH = '.scope:has(form[action$="/messages"] input[value=own]:checked) > summary'
RECENT = ("dentist near the station", "dentsit station", "noodles on the floor", '"the lemon cake recipe"', "bicycle shop")


def pages(seeded: dict) -> list[tuple[str, str, dict]]:
    """(name, path, setup): every page, plus the states 0.6.1 changed. "pictures" in a setup: the widths at which the page has a
    picture, where another page's shows the same at the other one."""
    from tealeaves.metrics import push
    mei, chat = seeded["people"]["Mei Ling Tan"], seeded["chat"]
    little = _person_id("Hannah Lee")  # someone with little on their page (#225)
    tracked = list(seeded["people"].values())
    edit_event = f"/events?edit={seeded['event']}"
    return [
        ("overview", "/", {}),
        ("overview-dark", "/", {"dark": True}),
        ("overview-nothing-open", "/", {"nothing_open": True}),
        ("overview-setting-up", "/", {"setup_list": True, "backup": "none"}),
        ("overview-setting-up-dark", "/", {"setup_list": True, "backup": "none", "dark": True}),
        ("overview-jobs-waiting", "/", {"held": (("person_labels", "waiting_budget", 9000), ("topics", "waiting_budget", 9000),
                                                 ("open_loops", "waiting_gate", None))}),
        ("status", "/status", {}),
        ("menu-open", "/people", {"menu_open": True, "pictures": ("phone",)}),
        ("status-backup-failed", "/status", {"backup": "failed"}),
        ("status-backup-no-weekly", "/status", {"backup": "weekly"}),
        ("recovery", "/status/recovery", {}),
        ("recovery-s3-old-try", "/status/recovery", {"env": S3_ON, "s3_keys": True, "tried_days_ago": 230}),
        ("status-models-downloading", "/status", {"download": "running"}),
        ("status-model-not-downloaded", "/status", {"download": "failed"}),
        ("status-model-missing", "/status", {"models": "missing"}),
        ("status-model-missing-dark", "/status", {"models": "missing", "dark": True}),
        ("overview-model-missing", "/", {"models": "missing", "failed_jobs": True}),
        ("overview-model-missing-dark", "/", {"models": "missing", "failed_jobs": True, "dark": True}),
        ("status-model-server-down", "/status", {"models": "one-down"}),
        ("status-summaries-waiting", "/status", {"models": "missing", "summaries_queued": True}),
        ("status-photos-only", "/status", {"photos_only": True}),
        ("status-jobs-failed", "/status", {"failed_jobs": True}),
        ("settings-models-missing", "/settings/models", {"models": "missing"}),
        ("status-gpu-held", "/status", {"gpu_hold": True}),
        ("status-embedding-outside", "/status", {"embedding": "outside"}),
        ("status-names-unchecked", "/status", {"unchecked": True, "reader": "unknown"}),
        ("people", "/people", {}),
        ("people-tracked-all", "/people?tracked=all#tracked", {}),
        ("people-dark", "/people", {"dark": True}),
        ("people-skipped-group", "/people?q=Member+3-1&sort=name", {"skip_group": "Condo residents"}),
        ("people-search-tracked", "/people?q=priya#everyone", {}),  # someone who isn't among everyone else (#587)
        ("people-selected", "/people", {"select": 2}),  # the bar for several people at once (#227)
        ("people-selected-dark", "/people", {"select": 2, "dark": True}),
        ("people-tracked-selected", "/people?tracked=all#tracked", {"select": 1}),
        ("people-done", f"/people?done=track&ids={tracked[0]}.{tracked[1]}#done", {}),
        ("people-figures-left", "/people?msg=" + quote_plus(  # after forgetting someone (#430)
            "Forgotten. 212 messages and everything made from them are deleted, and later imports leave this person out."
            + push._still_there("their figures", [17], "http://192.168.1.10:8428 didn't answer or refused", "that VictoriaMetrics")), {}),
        ("people-merge", f"/people/merge?id={tracked[0]}&id={tracked[1]}&id={tracked[2]}", {}),
        ("person", f"/people/{mei}", {}),
        ("person-dark", f"/people/{mei}", {"dark": True}),
        ("person-little", f"/people/{little}", {}),  # someone with little on their page (#225)
        ("person-little-dark", f"/people/{little}", {"dark": True}),
        ("person-how-made", f"/people/{mei}", {"open": ".closeness .howmade summary"}),  # the model's own number (#402)
        ("you-how-made", "/you", {"open": ".howmade summary"}),
        ("person-long-names", f"/people/{mei}", {"long_names": True}),
        ("people-long-names", "/people", {"long_names": True}),
        ("you", "/you", {}),
        ("you-dark", "/you", {"dark": True}),
        ("you-follow-ups", "/you/follow-ups", {}),
        ("you-follow-ups-dark", "/you/follow-ups?show=waiting", {"dark": True}),
        ("you-follow-ups-kept", "/you/follow-ups?show=kept", {}),  # with one a later message may have settled (#289)
        ("you-follow-ups-kept-dark", "/you/follow-ups?show=kept", {"dark": True}),
        ("you-follow-ups-snoozed", "/you/follow-ups?show=snoozed", {}),
        ("you-follow-ups-closed", "/you/follow-ups?show=closed", {}),
        ("follow-ups-next", "/follow-ups/next", {"three_next": True}),
        ("follow-ups-next-dark", "/follow-ups/next", {"three_next": True, "dark": True}),
        ("follow-ups-next-not-now", "/follow-ups/next", {"three_next": True, "open": ".fu-acts summary"}),
        ("follow-ups-next-done", "/follow-ups/next", {"three_done": True}),
        ("follow-ups-calendar", "/follow-ups/calendar", {}),
        ("follow-ups-calendar-dark", "/follow-ups/calendar", {"dark": True}),
        ("follow-ups-reminder", "/follow-ups/reminder", {}),
        ("follow-ups-reminder-set", "/follow-ups/reminder", {"reminder_set": True}),
        ("follow-ups-reminder-set-dark", "/follow-ups/reminder", {"reminder_set": True, "dark": True}),
        ("follow-up-new", f"/follow-ups/new?message={seeded['follow_ups']['message']}", {}),
        ("follow-up-new-dark", f"/follow-ups/new?message={seeded['follow_ups']['message']}", {"dark": True}),
        ("you-style", "/you/style", {}),
        ("person-read-in-part", f"/people/{mei}", {"read_in_part": True}),
        ("person-source-gone", f"/people/{mei}", {"source_gone": True}),
        ("you-follow-ups-source-gone", "/you/follow-ups", {"source_gone": True}),
        ("conversation-gone", "/conversations/999999", {"answers": 404}),
        ("you-follow-ups-read-in-part", "/you/follow-ups", {"read_in_part": True}),
        ("conversation-read-in-part", f"/conversations/{seeded['conversation']}", {"read_in_part": True}),
        ("ask-read-in-part", "/ask/1", {"read_in_part": True}),
        ("person-merge", f"/people/{mei}/merge", {}),
        ("events", "/events", {}),
        ("events-edit", edit_event, {}),
        ("events-edit-dark", edit_event, {"dark": True}),
        ("search", "/search", {}),
        ("search-found", "/search", _searched("noodles on the floor")),
        ("search-found-dark", "/search", {**_searched("noodles on the floor"), "dark": True}),
        ("search-years", "/search", _searched("moving")),
        ("search-years-dark", "/search", {**_searched("moving"), "dark": True}),
        ("search-year", "/search", {**_searched("moving"), "then": "#years [value='2024']"}),  # one is chosen (#295)
        ("search-year-dark", "/search", {**_searched("moving"), "then": "#years [value='2024']", "dark": True}),
        ("search-person", "/search", _searched("book the court", seeded["people"]["Darren Koh"])),
        ("search-person-dark", "/search", {**_searched("book the court", seeded["people"]["Darren Koh"]), "dark": True}),
        ("search-nothing", "/search", _searched("recipe for a submarine picnic")),
        ("search-nothing-dark", "/search", {**_searched("recipe for a submarine picnic"), "dark": True}),
        # what is close in meaning (#295): at once, with a person, where nothing has the words, and filled in after the page came
        ("search-close", "/search", {**_searched("bicycle shop"), "close": 0}),
        ("search-close-dark", "/search", {**_searched("bicycle shop"), "close": 0, "dark": True}),
        ("search-close-person", "/search", {**_searched("bicycle shop", seeded["people"]["Darren Koh"]), "close": 0}),
        ("search-close-nothing", "/search", {**_searched("computer trouble before a talk"), "close": 0}),
        ("search-close-nothing-dark", "/search", {**_searched("computer trouble before a talk"), "close": 0, "dark": True}),
        ("search-close-later", "/search", {**_searched("computer trouble before a talk"), "close": 2.5}),
        ("search-no-model", "/search", {**_searched("noodles on the floor"), "no_model": True}),
        ("search-half-ready", "/search", {**_searched("noodles on the floor"), "half_searchable": True}),
        ("search-half-ready-dark", "/search", {**_searched("noodles on the floor"), "half_searchable": True, "dark": True}),
        # the last searches under the box (#295), pressed and with some letters typed
        ("search-recent", "/search", {"recent": RECENT, "box": ""}),
        ("search-recent-dark", "/search", {"recent": RECENT, "box": "", "dark": True}),
        ("search-recent-narrowed", "/search", {"recent": RECENT, "box": "den"}),
        ("search-recent-narrowed-dark", "/search", {"recent": RECENT, "box": "den", "dark": True}),
        ("search-recent-off", "/search", {"recent": None, "session": "user", "deploy": True}),  # where Settings can't be opened
        ("search-recent-off-dark", "/search", {"recent": None, "session": "user", "deploy": True, "dark": True}),
        ("search-recent-list", "/search?recent=1", {"recent": RECENT}),  # where no script runs
        ("overview-recent", "/", {"recent": RECENT, "box": "", "part": (".searchbox", 560)}),
        ("search-read-only", "/search", {**_searched("noodles on the floor"), "session": "user", "deploy": True}),
        ("ask", "/ask", {}),
        ("ask-dark", "/ask", {"dark": True}),
        ("ask-outside", "/ask", {"reader": "outside"}),
        ("ask-answered", "/ask/1", {}),
        ("ask-answered-dark", "/ask/1", {"dark": True}),
        ("ask-answered-outdated", "/ask/3", {}),
        ("ask-kept-out", "/ask", {"keep_out": True}),
        ("ask-indexing-again", "/ask", {"indexing_again": True}),
        ("ask-answered-indexing-again", "/ask/1", {"indexing_again": True}),
        ("ask-embedding-outside", "/ask", {"embedding": "outside"}),
        ("ask-refused", "/ask", {"fill": {"[name=question]": "When did we last talk about moving?",
                                          "[name=date_from]": "2026-06-30", "[name=date_to]": "2026-06-01"},
                                 "press": ".askform button"}),
        ("ask-nothing-read", "/ask/1", {"nothing_read": True}),
        ("ask-not-answered", "/ask/2", {"not_answered": True}),
        ("ask-waiting", "/ask/2", {}),
        ("ask-gpu-held", "/ask", {"gpu_hold": True}),
        ("ask-waiting-gpu-held", "/ask/2", {"gpu_hold": True}),
        ("ask-waiting-names-unchecked", "/ask/2", {"unchecked": True, "reader": "unknown"}),
        ("ask-all", "/ask/all", {}),
        ("ask-outside-model", "/ask", {"asks_outside": "ok"}),  # (#8)
        ("ask-outside-ok", "/ask/2", {"asks_outside": "waits"}),
        ("ask-outside-ok-dark", "/ask/2", {"asks_outside": "waits", "dark": True}),
        ("ask-outside-not-set", "/ask", {"asks_outside": "route"}),
        ("ask-outside-checks", "/ask", {"asks_outside": "checks"}),
        ("settings-sharing-asks-outside", "/settings/sharing", {"asks_outside": "ok"}),
        ("settings-sharing-no-own-model", "/settings/sharing", {"asks_outside": "alone", "reader": "outside"}),
        ("settings-sharing-no-own-model-dark", "/settings/sharing", {"asks_outside": "alone", "reader": "outside", "dark": True}),
        ("requests-checks-no-own-model", "/requests/checks", {"asks_outside": "alone", "reader": "outside"}),
        ("requests-checks-no-own-model-dark", "/requests/checks", {"asks_outside": "alone", "reader": "outside", "dark": True}),
        ("requests-no-own-model", "/requests", {"asks_outside": "alone", "reader": "outside"}),
        ("conversation", f"/conversations/{seeded['conversation']}", {}),
        # the parts of pages in the README: docs/assets/<name>-light.png and <name>-dark.png (#291)
        *((f"readme-{name}{'-dark' if dark else ''}", path, {"part": part, "dark": dark, "pictures": ("desktop",)})
          for name, path, part in (("overview", "/", ("body", 860)),
                                   ("conversation", f"/conversations/{seeded['conversation']}", ("main", 990)),
                                   ("person", f"/people/{mei}", ("#patterns", 990)),
                                   ("status", "/status", ("h2:has-text('What is ready')", 990))) for dark in (False, True)),
        ("conversation-outside-summary", f"/conversations/{seeded['conversation']}", {"outside_summary": True}),
        ("chats", "/chats", {}),
        ("chats-dark", "/chats", {"dark": True}),
        ("chats-long-names", "/chats", {"long_names": True}),
        ("chats-new", "/chats", {"new_chats": True}),
        ("chats-not-connected", "/chats", {"telegram": "logged_out"}),
        ("chats-page-2", "/chats?show=no&page=2", {}),
        ("chats-search", "/chats?q=contact", {}),
        ("chats-selected", "/chats", {"select": 3, "uploaded": True, "kept_out": True}),
        ("chats-selected-dark", "/chats", {"select": 3, "uploaded": True, "kept_out": True, "dark": True}),
        ("chats-kept-out", "/chats?show=out", {"kept_out": True}),
        ("chats-kept-out-dark", "/chats?show=out", {"kept_out": True, "dark": True}),
        ("chats-left-out", "/chats?show=left", {"not_yours": True}),
        ("chats-changed", "/chats?done=no&at=c" + str(chat), {}),
        ("chats-read-only", "/chats", {"session": "user", "deploy": True}),
        ("chat", f"/chats/{chat}", {}),
        ("chat-dark", f"/chats/{chat}", {"dark": True}),
        ("chat-older", f"/chats/{chat}?page=2", {}),  # the second page of its conversations (#450)
        ("chat-kept-out", f"/chats/{chat}", {"keep_out": True}),
        ("chat-not-yours", "/chats/not-yours", {"not_yours": True}),  # someone else's chat with a contact of yours (#668)
        ("chat-from-before", "/chats/from-before", {"not_yours": True}),  # what is left of a chat that two accounts were in
        ("chat-delete", f"/chats/{chat}/delete", {}),
        ("chat-delete-maybe-outside", f"/chats/{chat}/delete", {"reader": "unknown", "maybe_outside": True}),
        ("chat-delete-maybe-search", f"/chats/{chat}/delete", {"maybe_search": True}),  # the search model alone (#572)
        ("person-merged", f"/people/{mei}", {"merged": True, "open": "[data-key=merges] > summary"}),
        ("person-forget", f"/people/{mei}", {"open": "#forget > summary"}),
        ("import-history", "/import/history", {}),
        ("import-one", "/import/history/shown", {}),
        ("import-one-own-messages", "/import/history/shown", {"imported": "own"}),
        ("import-one-taken-as-you", "/import/history/shown", {"imported": "guess", "taken": True}),
        ("import-one-whose", "/import/history/shown", {"whose": "ask"}),
        ("import-one-whose-dark", "/import/history/shown", {"whose": "ask", "dark": True}),
        ("import-one-whose-not", "/import/history/shown", {"whose": "no"}),
        ("import-whose", "/import/whose/shown", {"whose": "ask"}),
        ("import-asks", "/import", {"whose": "ask"}),
        ("import-asks-about-a-guess", "/import", {"taken": True}),
        ("overview-asks", "/", {"whose": "ask"}),
        ("import-one-pull", "/import/history/shown", {"imported": "pull"}),
        ("import-one-pull-dark", "/import/history/shown", {"imported": "pull", "dark": True}),
        ("import-one-running", "/import/history/shown", {"imported": "running"}),
        ("import-names", "/import/history/shown/names", {"imported": "pull"}),
        ("import-one-older", "/import/history/shown", {"imported": "older"}),
        ("import", "/import", {"telegram": "logged_in"}),
        ("import-dark", "/import", {"telegram": "logged_in", "dark": True}),
        ("import-other-kinds", "/import", {"telegram": "logged_in", "open": "text=Other kinds of export"}),
        ("import-nightly", "/import", {"telegram": "logged_in", "new_chats": True}),
        ("import-not-connected", "/import", {"telegram": "logged_out"}),
        ("import-no-keys", "/import", {"telegram": "logged_out", "telegram_keys": {
            "TELEGRAM_API_ID": "missing", "TELEGRAM_API_HASH": "missing"}}),
        ("import-one-key", "/import", {"telegram": "logged_out", "telegram_keys": {
            "TELEGRAM_API_ID": "found", "TELEGRAM_API_HASH": "missing"}}),
        ("import-wrong-file", "/import?upload_error=not_export", {"telegram": "logged_in"}),
        ("import-known-file", "/import?duplicate=17+Dec+2026&own_name=1", {"telegram": "logged_in"}),
        ("requests", "/requests", {}),
        ("requests-dark", "/requests", {"dark": True}),
        ("requests-waiting", "/requests", {"requests": True}),
        ("requests-waiting-dark", "/requests", {"requests": True, "dark": True}),
        ("requests-gate-wait", "/requests", {"held": (("person_labels", "waiting_gate", None),
                                                    ("topics", "waiting_gate", None)),
                                           "env": {"TEALEAVES__ANALYSIS__OUTSIDE__ENABLED": "true"}}),
        ("requests-checks-in-groups", "/requests/checks", {"in_groups": True}),
        ("requests-own-decision", "/requests", {"env": OWN_DECISION}),
        ("requests-over-budget", "/requests", {"held": (("self_profile", "waiting_budget", 48_000),),
                                             "env": {"TEALEAVES__ANALYSIS__OUTSIDE__ENABLED": "true",
                                                     "TEALEAVES__ANALYSIS__OUTSIDE__MONTHLY_TOKEN_BUDGET": "30000"}}),
        ("requests-without-asking", "/requests", {"env": {"TEALEAVES__ANALYSIS__OUTSIDE__ENABLED": "true",  # (#616)
                                                          "TEALEAVES__ANALYSIS__OUTSIDE__REQUIRE_PREVIEW": "never"}}),
        ("requests-preview", "/requests/waiting/first", {"requests": True}),
        ("requests-preview-conversation", "/requests/waiting/second", {"requests": True}),
        ("requests-preview-dark", "/requests/waiting/first", {"requests": True, "dark": True}),
        ("requests-sent", "/requests/sent", {"requests": True}),
        ("requests-sent-dark", "/requests/sent", {"requests": True, "dark": True}),
        ("requests-checks", "/requests/checks", {}),
        ("requests-checks-dark", "/requests/checks", {"dark": True}),
        ("requests-checks-stand-ins", "/requests/checks", {"own_reads": "stand_ins"}),
        ("requests-checks-outside", "/requests/checks", {"reader": "outside"}),
        ("requests-checks-unknown", "/requests/checks", {"reader": "unknown"}),
        ("requests-checks-text", "/requests/checks?text=Lunch+with+Mei+Ling+Tan+at+noon%3F", {}),
        ("requests-names", "/requests/names", {}),
        ("requests-names-dark", "/requests/names", {"dark": True}),
        ("requests-names-other-key", "/requests/names", {"other_key": True, "open": ".folded > summary"}),
        ("settings", "/settings", {"pictures": ("phone",)}),  # on a wide screen, Settings opens on Account
        ("settings-dark", "/settings", {"dark": True, "pictures": ("phone",)}),
        ("settings-account", "/settings/account", {}),
        ("settings-account-dark", "/settings/account", {"dark": True}),
        ("settings-account-yours", "/settings/account", {"taken": True}),
        ("settings-not-me", "/settings/account/not-me/shown", {"taken": True}),
        ("settings-not-me-older", "/settings/account/not-me/shown", {"taken": "older"}),
        ("settings-not-me-dark", "/settings/account/not-me/shown", {"taken": True, "dark": True}),
        ("settings-account-remove-names", "/settings/account",  # it asks first (#623)
         {"your_names": ["Test Owner", "Testy", "T. O."], "press": ".yaml-note p button"}),
        ("settings-importing", "/settings/importing", {}),
        ("settings-importing-dark", "/settings/importing", {"dark": True}),
        ("settings-schedules", "/settings/schedules", {}),
        ("settings-schedules-dark", "/settings/schedules", {"dark": True}),
        ("settings-schedules-hours", "/settings/schedules", {"choose": 'input[name="analysis.llm_hours"][value=between]'}),
        ("settings-schedules-zones", "/settings/schedules", {"env": ENV_ZONE}),  # the backup's clock is another one (#396)
        ("settings-schedules-waiting", "/settings/schedules", {"backup": "quiet", "telegram": "logged_out", "new_chats": True}),
        ("settings-schedules-zones-dark", "/settings/schedules", {"dark": True, "env": ENV_ZONE}),
        ("settings-schedules-zone-unknown", "/settings/schedules", {"env": NO_SUCH_ZONE}),
        ("settings-analysis", "/settings/analysis", {}),
        ("settings-analysis-dark", "/settings/analysis", {"dark": True}),
        ("settings-sharing", "/settings/sharing", {}),
        ("settings-sharing-outside", "/settings/sharing", {"reader": "outside"}),
        ("settings-sharing-dark", "/settings/sharing", {"dark": True}),
        ("settings-privacy-level", "/settings/privacy-level/outside", {}),  # (#595)
        ("settings-privacy-level-dark", "/settings/privacy-level/outside", {"dark": True}),
        ("settings-as-written", "/settings/privacy-level/outside/as-written", {}),
        ("settings-as-written-dark", "/settings/privacy-level/outside/as-written", {"dark": True}),
        ("settings-sharing-as-written", "/settings/sharing", {"env": AS_WRITTEN}),
        ("settings-privacy-level-env", "/settings/privacy-level/apps", {"env": OWN_DECISION}),
        ("settings-sharing-own-decision", "/settings/sharing", {"env": OWN_DECISION}),
        ("settings-sharing-yes", "/settings/sharing", {"choose": 'input[name="analysis.outside.enabled"][value=True]'}),
        ("settings-sharing-yes-dark", "/settings/sharing",
         {"dark": True, "choose": 'input[name="analysis.outside.enabled"][value=True]'}),
        ("settings-sharing-names-unknown", "/settings/sharing", {
            "own_reads": "stand_ins", "reader": "unknown", "pick": {'select[name="analysis.own_model_reads"]': "names"},
            "press": ".savebar button.primary"}),
        ("settings-models", "/settings/models", {"models": "ready"}),
        ("settings-models-dark", "/settings/models", {"models": "ready", "dark": True}),
        ("settings-models-wrong", "/settings/models", {"models": "wrong"}),
        ("settings-models-key", "/settings/models", {"models": "key"}),  # (#8)
        ("settings-models-key-dark", "/settings/models", {"models": "key", "dark": True}),
        ("settings-models-key-env", "/settings/models", {"models": "key-env"}),
        ("settings-outside-key", "/settings/models/outside-key", {"models": "ready"}),
        ("settings-outside-key-dark", "/settings/models/outside-key", {"models": "ready", "dark": True}),
        ("settings-outside-key-replace", "/settings/models/outside-key", {"models": "key"}),
        ("settings-outside-key-env", "/settings/models/outside-key", {"models": "key-env"}),
        ("settings-models-new", "/settings/models", {"reader": "unknown"}),
        ("settings-models-unknown", "/settings/models", {"models": "ready", "reader": "unknown"}),
        ("settings-models-downloading", "/settings/models", {"models": "downloading", "download": "running"}),
        ("settings-models-word-list", "/settings/models",
         {"models": "ready", "open": "#sentiment summary", "env": {"TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND": "lexicon",
          "TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED": "true", "TEALEAVES__ANONYMISER__NAME_MODEL__KIND": "gliner"}}),
        ("settings-models-tested", "/settings/models", {"models": "tested", "open": "#reader .tested summary"}),
        ("settings-models-test-failed", "/settings/models", {"models": "test-failed", "open": "#reader .tested summary"}),
        ("status-model-test-failed", "/status", {"models": "test-failed"}),
        ("settings-models-by-meaning", "/settings/models", {"models": "ready", "by_meaning": "asks"}),
        ("settings-models-by-meaning-running", "/settings/models", {"models": "ready", "by_meaning": "running"}),
        ("status-by-meaning", "/status", {"models": "ready", "by_meaning": "asks"}),
        ("settings-models-switched", "/settings/models", {"models": "ready", "reader_switched": "offered", "indexing_again": True}),
        ("settings-models-switched-dark", "/settings/models",
         {"models": "ready", "reader_switched": "offered", "indexing_again": True, "dark": True}),
        ("settings-models-switched-running", "/settings/models", {"models": "ready", "reader_switched": "running"}),
        ("settings-models-make-again", "/settings/models",
         {"models": "ready", "reader_switched": "offered", "press": 'form[action="/settings/models/again"] button'}),
        ("settings-models-make-again-outside", "/settings/models",  # what follows the summaries is routed to an outside model
         {"models": "ready", "reader_switched": "offered", "press": 'form[action="/settings/models/again"] button',
          "env": {"TEALEAVES__ANALYSIS__OUTSIDE__ENABLED": "true", "TEALEAVES__ANALYSIS__ROUTES__TOPICS": "outside",
                  "TEALEAVES__ANALYSIS__ROUTES__SELF_PROFILE": "outside"}}),
        ("status-models-switched-outside", "/status", {"reader_switched": "offered", "reader": "outside"}),
        ("settings-models-switched-unknown", "/settings/models", {"models": "ready", "reader_switched": "offered", "reader": "unknown"}),
        ("status-models-switched", "/status", {"models": "ready", "reader_switched": "offered", "indexing_again": True}),
        ("status-models-switched-dark", "/status",
         {"models": "ready", "reader_switched": "offered", "indexing_again": True, "dark": True}),
        ("settings-server", "/settings/server", {}),
        ("settings-server-dark", "/settings/server", {"dark": True}),
        ("settings-models-outside", "/settings/models", {"models": "outside", "reader": "outside", "embedding": "outside"}),
        ("settings-analysis-env", "/settings/analysis", {"env": ENV_SET}),
        ("settings-importing-env", "/settings/importing", {"env": ENV_SET}),
        ("settings-importing-details", "/settings/importing", {"open": "#group_limit .facts > summary"}),
        ("settings-checks-details", "/settings/sharing", {"open": "#checks .facts > summary"}),
        ("settings-server-files", "/settings/server", {"open": ".server-yaml:last-of-type > summary"}),
        ("settings-server-files-dark", "/settings/server", {"open": ".server-yaml:last-of-type > summary", "dark": True}),
        ("settings-server-env", "/settings/server", {"env": ENV_SET, "pictures": ("desktop",)}),
        ("settings-server-reader", "/settings/server", {"env": READER_AT, "open": ".server-yaml > summary:has-text('Models:')"}),
        ("status-env-wrong", "/status", {"env": ENV_WRONG}),
        ("status-zone-unknown", "/status", {"env": NO_SUCH_ZONE}),
        ("status-nothing-imported", "/status", {"env": CANT_BE_READ}),
        ("import-nothing-imported", "/import", {"env": CANT_BE_READ}),
        ("settings-importing-date-unread", "/settings/importing", {"env": CANT_BE_READ}),
        ("settings-importing-switch-unread", "/settings/importing", {"yaml": "filters: {include_channels: 'false', include_bots: true}\n",
                                                                     "env": {"TEALEAVES__FILTERS__INCLUDE_BOT": "false"}}),  # (#655)
        ("apps", "/apps", {"heartbeat": 0.2}),
        ("apps-dark", "/apps", {"dark": True}),
        ("apps-revoke", "/apps", {"open": ".revoke > summary"}),
        ("apps-server-token-off", "/apps", {"server_token": False}),
        ("apps-not-answering", "/apps", {"heartbeat": 12}),
        # the live check (#17): pointed at this web app's own /healthz, which answers like the MCP server's; and at a
        # port nothing listens on
        ("apps-live", "/apps", {"mcp_url": "self"}),
        ("apps-live-down", "/apps", {"mcp_url": "http://127.0.0.1:9"}),
        ("apps-search-messages", "/apps", {"app_search": "own", "open": MAY_SEARCH}),
        ("apps-search-messages-dark", "/apps", {"app_search": "own", "open": MAY_SEARCH, "dark": True}),
        ("apps-search-outside", "/apps", {"fill": {".newtoken input[name=name]": "tablet"}, "choose": ".newtoken input[value=outside]", "press": ".newtoken > button"}),
        ("apps-search-outside-dark", "/apps", {"fill": {".newtoken input[name=name]": "tablet"}, "choose": ".newtoken input[value=outside]", "press": ".newtoken > button",
                                               "dark": True}),
        ("requests-messages", "/requests", {"app_search": "outside"}),
        ("requests-messages-preview", "/requests/waiting/first", {"app_search": "own"}),
        ("apps-off", "/apps", {"env": {"TEALEAVES__MCP__ENABLED": "false"}}),  # (#616)
        ("apps-calls", "/apps/calls", {}),
        ("apps-calls-dark", "/apps/calls", {"dark": True}),
        ("runs", "/runs", {}),
        ("runs-held", "/runs", {"held_run": True}),
        ("run", f"/runs/{seeded['pinned_run']}", {}),
        ("run-checked", "/runs/2", {}),
        ("regression", "/regression/1", {}),
        ("findings", "/findings", {}),
        ("findings-dark", "/findings", {"dark": True}),
        ("checks", "/checks", {}),
        ("checks-dark", "/checks", {"dark": True}),
        ("checks-outside", "/checks", {"outside_made": True}),
        ("checks-result", f"/checks/{seeded['checks']['events']}", {}),
        ("checks-short", f"/checks/{seeded['checks']['short']}", {}),
        ("checks-reviewer", f"/checks/{seeded['checks']['reviewer']}", {"pictures": ()}),  # Checks opens on the same one
        ("checks-traits", f"/checks/{seeded['checks']['traits']}", {}),
        ("checks-politeness", f"/checks/{seeded['checks']['polite']}", {}),
        ("sign-in", "/sign-in", {"session": None}),
        ("sign-in-sso", "/sign-in", {"session": None, "oidc": True}),
        ("sign-in-wrong", "/sign-in?error=wrong", {"session": None}),
        ("signed-out", "/sign-in?out=1", {"session": None, "oidc": True}),
        ("signed-out-banner", "/people", {"banner": True}),
        ("people-large-text", "/people", {"text": "200%"}),  # as someone sets it in a browser (#660)
        ("sign-in-large-text", "/sign-in", {"session": None, "text": "200%"}),
        ("settings-models-large-text", "/settings/models", {"models": "test-failed", "text": "200%"}),
        ("waiting", "/waiting", {"session": "waiting", "oidc": True}),
        ("settings-signin", "/settings/signin", {"oidc": True}),
        ("settings-signin-dark", "/settings/signin", {"oidc": True, "dark": True}),
        ("settings-signin-deploy", "/settings/signin", {"deploy": True}),
        ("people-read-only", "/people", {"session": "user", "deploy": True}),
        ("not-found", "/no-such-page", {"answers": 404}),
        # the demo (#502): its notice, its examples marked, what can't work switched off, and where to start
        *[(f"demo-{name}", path, {**setup, "demo": True}) for name, path, setup in (
            ("overview", "/", {}),
            ("overview-dark", "/", {"dark": True}),
            ("status", "/status", {}),
            ("import", "/import", {"telegram": "logged_out"}),
            ("search", "/search", _searched("noodles on the floor")),
            ("search-recent", "/search", {"box": ""}),
            ("settings-account", "/settings/account", {}),
            ("ask", "/ask", {}),
            ("ask-dark", "/ask", {"dark": True}),
            ("ask-waiting", "/ask/2", {}),
            ("chats", "/chats", {}),
            ("requests-checks", "/requests/checks", {}),
            ("apps", "/apps", {}),
            ("settings-models", "/settings/models", {}),
            ("settings-analysis", "/settings/analysis", {}),
            ("settings-schedules", "/settings/schedules", {}),
            ("person", f"/people/{seeded['people']['Mei Ling Tan']}", {}),
            ("run", f"/runs/{seeded['pinned_run']}", {}),
            ("checks-reviewer", f"/checks/{seeded['checks']['reviewer']}", {}),
            ("sign-in", "/sign-in", {"session": None}))],
        ("apps-another-port", "/apps", {"mcp_port": "18082"}),
        # an install without a language model (#586)
        *[(f"no-model-{name}", path, {"no_model": True, "reader": "unknown", "embedding": "unknown", **setup})
          for name, path, setup in (
            ("overview", "/", {}),
            ("overview-setting-up", "/", {"setup_list": True, "backup": "none", "telegram": "none"}),
            ("status", "/status", {}),
            ("status-dark", "/status", {"dark": True}),
            ("status-search-only", "/status", {"no_model": "search", "embedding": "lan", "models": "ready"}),  # (#296)
            ("models-search-only", "/settings/models", {"no_model": "search", "embedding": "lan", "models": "ready"}),
            ("ask", "/ask", {}),
            ("settings-models", "/settings/models", {}),
            ("settings-sharing", "/settings/sharing", {"pictures": ("desktop",)}),  # its own menu says the difference
            ("checks", "/requests/checks", {}))],
    ]


def start() -> tuple:
    """The web app on a fresh demo seed: (what the seed made, port, server, a session token per kind of account)."""
    secrets = Path(tempfile.mkdtemp(prefix="tealeaves-shots-"))
    _secrets(secrets)
    os.environ["SECRETS_DIR"] = str(secrets)
    os.environ.setdefault("TEALEAVES_CONFIG", str(secrets / "config.yaml"))  # absent: defaults
    os.environ.setdefault("TEALEAVES_DEMO", "0")
    from tealeaves import config as cfg
    cfg.older_install = lambda: False  # its pages say what an install with one .env is told, though this names a config.yaml

    os.environ.setdefault("TEALEAVES_COMMIT", "7ea1ea5" + "0" * 33)  # a run's page names its commit, another for each push
    clock.stop()
    clock.same_tokens()
    from tealeaves.demo import seed
    seeded = seed()
    _stand_in_telegram()
    _stand_in_keys(secrets)
    port = _free_port()
    server = _serve(port)
    return seeded, port, server, _sign_in_setup()


def prepare(seeded: dict, port: int, path: str, setup: dict) -> str:
    """The database and settings as this page's setup asks, and the page's path. The database is the seed's before that."""
    if not SEED:  # what a page has that asks for nothing is part of the seed that every page starts from
        _set_up(seeded, port, {}, all_of_it=True)
        _index_words()
    seed_again()
    _set_up(seeded, port, setup)
    for n, which in enumerate(("first", "second")):
        if f"/waiting/{which}" in path:
            path = path.replace(f"/waiting/{which}", f"/waiting/{_waiting(n)}")
    path = path.replace("/chats/not-yours", f"/chats/{_REPORT.get('not_yours')}").replace("/chats/from-before", f"/chats/{_REPORT.get('before')}")
    path = path.replace("/not-me/shown", f"/not-me/{_REPORT.get('taken')}")
    return path.replace("/history/shown", f"/history/{_REPORT['shown']}").replace("/whose/shown", f"/whose/{_REPORT.get('handle')}")


def _set_up(seeded: dict, port: int, setup: dict, all_of_it: bool = False) -> None:
    def when(key: str, do, default=False) -> None:
        """For what is only in the database: another page finds it as the seed has it."""
        if all_of_it or key in setup:
            do(setup.get(key, default))

    # What is also in this process or a file isn't put back with the seed, so it is set for every page
    TELEGRAM["state"] = setup.get("telegram", "logged_in")
    TELEGRAM["keys"] = setup.get("telegram_keys")
    when("heartbeat", _heartbeat, 0.2)
    _config_yaml(setup.get("mcp_url"), port, setup.get("yaml", ""))
    when("backup", _backup, "ok")
    when("server_token", _server_token, True)
    _other_key(setup.get("other_key", False))
    when("tried_days_ago", _tried, None)
    _download(setup.get("download"), setup.get("demo", False))
    when("gpu_hold", _gpu_hold)
    when("failed_jobs", _failed_jobs)
    when("summaries_queued", _summaries_queued)
    when("photos_only", lambda on: _photos_only(seeded, on))
    _reader(setup.get("reader", None if setup.get("demo") else "lan"))
    when("own_reads", _own_reads, None)
    when("your_names", _your_names, None)
    if all_of_it or {"maybe_outside", "maybe_search"} & setup.keys():
        _maybe_outside(setup.get("maybe_outside", False), setup.get("maybe_search", False))
    when("embedding", _embedding, None)
    when("unchecked", _unchecked)
    when("read_in_part", lambda on: _read_in_part(seeded, on))
    when("indexing_again", _indexing_again)
    when("half_searchable", _half_searchable)
    when("by_meaning", _by_meaning, None)
    when("app_search", _app_search, None)
    _close_in_meaning(setup.get("close"))
    when("recent", _recent, ())
    when("nothing_read", _nothing_read)
    when("not_answered", _not_answered)
    when("held_run", _held_run)
    when("outside_made", _outside_made)
    when("outside_summary", lambda on: _outside_summary(seeded, on))
    when("source_gone", lambda on: _source_gone(seeded, on))
    when("setup_list", _setup_list)
    when("merged", lambda on: _merged(seeded, on))
    when("nothing_open", lambda on: _nothing_open(seeded, on))
    when("three_next", lambda on: _three_next(seeded, on))
    when("reminder_set", _reminder_set)
    when("three_done", lambda on: _three_next(seeded, on, done=True))
    when("keep_out", lambda on: _keep_out(seeded["chat"], on))
    when("skip_group", _skip_group, None)
    when("held", _held, ())
    when("in_groups", _measured_in_groups)
    when("oidc", _oidc)
    _deploy(setup.get("deploy", False))
    _env(setup.get("env"))
    _s3_keys(setup.get("s3_keys", False))
    _models(setup.get("models"))
    _mcp_port(setup.get("mcp_port"))
    _no_model(setup.get("no_model", False))
    _asks_outside(setup.get("asks_outside"))
    _reader_switched(setup.get("reader_switched"))
    when("new_chats", _new_chats)
    when("kept_out", _kept_out)
    when("not_yours", lambda on: _not_yours(seeded, on))
    when("taken", lambda on: _taken(seeded, on))
    when("uploaded", _uploaded)
    when("requests", _requests)
    when("long_names", lambda on: _long_names(seeded, on))
    _imported(seeded, setup.get("imported"))
    _whose(seeded, setup.get("whose"))


def arrange(page, setup: dict) -> None:
    """What a reader did on the page before it is shown: rows selected, a fold opened, a form sent, the text enlarged."""
    if setup.get("text"):
        page.evaluate(TEXT_SIZE, setup["text"])
    if setup.get("banner"):  # the session ended while the page was open (session.js)
        page.evaluate("document.dispatchEvent(new CustomEvent('tl:signed-out'))")
    for box in page.locator('input[form="pickbar"]').all()[:setup.get("select", 0)]:  # rows selected (#227)
        box.check()
    if setup.get("menu_open"):  # the menu, opened as on a phone (#221)
        page.evaluate("document.getElementById('menu').open = true")
    if setup.get("choose"):  # a choice made on the page and not saved yet (#224)
        page.locator(setup["choose"]).check()
    for field, value in setup.get("pick", {}).items():
        page.select_option(field, value)
    if setup.get("open"):  # a fold on the page, opened (#226), and any fold it lies in (#225)
        fold = page.locator(setup["open"]).first
        fold.evaluate("""(el) => { for (let d = el.parentElement.parentElement.closest('details'); d;
            d = d.parentElement.closest('details')) d.open = true; }""")
        fold.click()
    for field, value in setup.get("fill", {}).items():
        page.fill(field, value)
    if "box" in setup:  # the search box pressed, and typed in (#295)
        page.click("#search-q")
        page.keyboard.type(setup["box"])
        page.locator(".recent").wait_for()
        opened.settle(page)
    if setup.get("press"):  # a form sent, for the page that comes back
        page.click(setup["press"])
        opened.settle(page)
    if setup.get("then"):  # and a button on that page
        page.click(setup["then"])
        opened.settle(page)
    if "close" in setup:  # what is close in meaning can come after the page
        page.locator("#close-in-meaning").wait_for()
        opened.settle(page)


def shoot(page, path: Path, part: tuple[str, int] | None = None) -> None:
    """The whole page in one picture, the same wherever opening a fold or following a link had scrolled it to (#558):
    what stays in view while scrolling (the menu, the "On this page" list and its mark) is drawn at the top, and a bar
    that stays at the foot of the screen goes where it rests. part: only so many pixels down from an element, and without
    the menu unless the element is the whole page."""
    page.evaluate("""() => {
        document.querySelectorAll('.savebar, #chats-said').forEach(b => b.style.position = 'static');
        scrollTo({top: 0, left: 0, behavior: 'instant'});
        return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));  // the mark follows
    }""")
    clip = None
    if part:
        selector, height = part
        left, top, width = page.locator(selector).first.evaluate("""e => {
            const b = document.querySelector(e === document.body ? 'body' : 'main').getBoundingClientRect();
            return [b.left, Math.max(0, e.getBoundingClientRect().top + scrollY - 32), b.width];
        }""")
        clip = {"x": left, "y": top, "width": width, "height": height}
    page.screenshot(path=str(path), full_page=True, clip=clip)


def dealt(listed: list, share: str) -> list:
    """The pages of one share, "2/3" being the second of three: every third page from the second on."""
    which, of = map(int, share.split("/"))
    assert 1 <= which <= of, share
    return listed[which - 1::of]


def list_name(what: str, share: str) -> str:
    """The name of a share's list, which says how many there are, so that whoever puts them together knows if one is missing."""
    return f"{what}.md" if share == "1/1" else f"{what}-{share.replace('/', '-of-')}.md"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder for the PNGs and index.md (with --share 1/2: index-1-of-2.md)")
    p.add_argument("--only", nargs="*", help="page names to take (default: all)")
    p.add_argument("--share", default="1/1", help="take one share of the pages, such as 2/3 for the second of three")
    a = p.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    problems, rows = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for name, path, setup in dealt(pages(seeded), a.share):
            if a.only and name not in a.only:
                continue
            widths = setup.get("pictures", tuple(WIDTHS))  # not at a width where another page's picture shows the same
            path = prepare(seeded, port, path, setup) if widths else path
            for width_name, (w, h) in ((n, WIDTHS[n]) for n in widths):
                context = browser.new_context(viewport={"width": w, "height": h},
                                              reduced_motion="reduce",  # a still of the page, not of it moving (#229)
                                              color_scheme="dark" if setup.get("dark") else "light")
                who = setup.get("session", "admin")
                if who:
                    context.add_cookies([{"name": "tl_session", "value": sessions[who],
                                          "url": f"http://127.0.0.1:{port}"}])
                page = opened.follow(context.new_page())
                errors = []
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                if not {"answers", "press"} & setup.keys():  # the browser logs a refusal, here asked for, as an error of its own
                    page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
                res = opened.go(page, f"http://127.0.0.1:{port}{path}")
                status = res.status if res else 0
                arrange(page, setup)
                if status != setup.get("answers", 200):
                    problems.append(f"{name} ({width_name}): HTTP {status}")
                wide = page.evaluate("document.scrollingElement.scrollWidth") > w + 1
                file = f"{name}-{width_name}.png"
                shoot(page, out / file, setup.get("part"))
                problems += [f"{name} ({width_name}): {e}" for e in errors]
                rows.append((name, path, width_name, file, wide))
                context.close()
        browser.close()
    server.should_exit = True

    lines = ["# Screenshots on the demo seed", "", "| Page | Path | Width | Picture | Wider than the screen |",
             "|---|---|---|---|---|"]
    lines += [f"| {n} | `{p_}` | {wn} | {f.removesuffix('.png')} | {'yes' if wide else ''} |" for n, p_, wn, f, wide in rows]
    if problems:
        lines += ["", "## Problems", ""] + [f"- {x}" for x in problems]
    (out / list_name("index", a.share)).write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
