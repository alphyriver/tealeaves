"""The demo seed for screenshots: the synthetic export (invented people only), three tracked people with summaries,
topics, open loops and ratings, life events, mood check-ins, the Telegram chat list, a connected-app token and a
few sends. Nothing here is real.

    DATABASE_URL=... python -m e2e.seed        # from the app folder; empties the database first
"""
from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from tealeaves import config as cfg
from tealeaves import db, mood, synth
from tealeaves.analysis.sessions import build_sessions
from tealeaves.analysis.stats import rebuild_rollups
from tealeaves.importers import telegram_desktop
from tealeaves.mcp_server import tokens

TRACKED = ("Mei Ling Tan", "Darren Koh", "Priya Nair")


def _empty(conn) -> None:
    tables = [r[0] for r in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
    conn.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")


def seed(today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    db.migrate()
    with db.connect() as conn:
        _empty(conn)
        cfg.set_ui_setting(conn, "me.names", [synth.ME_NAME])
        c = cfg.Config.load(conn)
        db.ensure_me(conn, c)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.json"
            synth.write(path)
            telegram_desktop.import_file(conn, path, c)
        me = db.me_person_id(conn)

        people = {}
        for name in TRACKED:
            pid, chat_id = conn.execute(
                """SELECT p.id, ch.id FROM persons p JOIN chats ch ON ch.counterpart_person_id = p.id
                   WHERE p.display_name = %s AND ch.kind = 'direct'""", (name,)).fetchone()
            conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
            people[name] = (pid, chat_id)
        for (chat_id,) in conn.execute("SELECT id FROM chats WHERE deleted_at IS NULL AND NOT excluded").fetchall():
            build_sessions(conn, chat_id, 3)
        rebuild_rollups(conn, c, me)

        def finding(kind, pid, chat_id, payload, session_id=None):
            conn.execute(
                """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                         payload)
                   VALUES (%s, %s, %s, %s, %s, 'local', 'demo', 'v1', %s::jsonb)""",
                (kind, f"{kind}|{pid}|{session_id}", pid, chat_id, session_id, json.dumps(payload)))

        topics = {"Mei Ling Tan": ["weekend plans", "the new flat"], "Darren Koh": ["badminton"],
                  "Priya Nair": ["work trips", "recipes"]}
        for name, (pid, chat_id) in people.items():
            sids = [r[0] for r in conn.execute(
                "SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at DESC", (chat_id,))]
            for sid in sids[:5]:
                finding("summary", pid, chat_id, {"summary": f"Catching up on {topics[name][0]}.", "mood": "light",
                                                  "topics": topics[name]}, sid)
            for t in topics[name]:
                finding("topic", pid, chat_id, {"name": t, "session_ids": sids[:8], "count": min(8, len(sids)),
                                                "first_seen": "2026-01-10", "last_seen": "2026-12-01"})
            finding("open_loop", pid, chat_id, {"text": "Send the photos from Saturday", "owner": "me",
                                                "status": "open"}, sids[0] if sids else None)
            finding("open_loop", pid, chat_id, {"text": "Share the restaurant name", "owner": "them",
                                                "status": "open"}, sids[1] if len(sids) > 1 else None)
            rating = lambda s, q=None: {"score": s, "confidence": 0.8, **({"quote": q} if q else {})}  # noqa: E731
            finding("label", pid, chat_id, {
                "big_five": {"openness": rating(4), "agreeableness": rating(4, "happy to help anytime")},
                "communication_style": {"directness": rating(3), "warmth": rating(4, "see you soon!"),
                                        "verbosity": rating(2), "humour_frequency": rating(3)},
                "responsiveness": rating(4), "interests": ["food", "travel"],
                "values": [{"value": "family"}, {"value": "reliability"}], "words_in_window": 4200,
                "confidence": 0.72})
            conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', %s)",
                         (datetime.combine(today - timedelta(days=150), datetime.min.time(), timezone.utc), pid,
                          f"{name.split()[0]} starts a new job"))
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', 'Moved to Tampines')",
                     (datetime.combine(today - timedelta(days=300), datetime.min.time(), timezone.utc),))
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', 'Trip to Kyoto')",
                     (datetime.combine(today - timedelta(days=520), datetime.min.time(), timezone.utc),))

        mood.save(conn, today - timedelta(days=1), today, 64, {i: 2 for i in mood.ITEMS}, "A calm day")

        for chat_id, platform_chat_id, kind, title, members, last in conn.execute(
                """SELECT ch.id, ch.platform_chat_id, ch.kind, ch.title, ch.member_count, max(m.sent_at)
                   FROM chats ch LEFT JOIN messages m ON m.chat_id = ch.id GROUP BY ch.id""").fetchall():
            kind = {"supergroup": "group"}.get(kind, kind)
            conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at,
                                                          include, first_seen_at)
                            VALUES (%s, %s, %s, %s, %s, %s, now() - interval '30 days') ON CONFLICT DO NOTHING""",
                         (platform_chat_id, kind, title, members, last, kind == "direct"))
        conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, last_message_at, first_seen_at)
                        VALUES ('demo-new-1', 'direct', 'Hana Sato', now(), now() - interval '1 hour')""")
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "only")

        laptop, _ = tokens.create(conn, "laptop", list(tokens.TOOLS))
        tokens.create(conn, "phone", ["list_people", "person_profile"], days=90)
        conn.execute("UPDATE mcp_tokens SET last_used_at = now() - interval '2 hours' WHERE id = %s", (laptop,))
        for tool, status in (("list_people", "ok"), ("person_profile", "ok"), ("open_loops", "refused")):
            conn.execute("""INSERT INTO mcp_calls (at, token_id, tool, args, status, size_bytes)
                            VALUES (now() - interval '3 hours', %s, %s, '{"limit": 5}', %s, 812)""",
                         (laptop, tool, status))
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, replacements,
                                                  approved_by, preview_shown, what, size_bytes, token_id)
                        VALUES ('mcp', 'mcp:person_profile', 'demo', NULL, 4, 'token', false,
                                'MCP person profile: 6 traits', 812, %s)""", (laptop,))
        conn.commit()
        return {"people": {n: p for n, (p, _) in people.items()},
                "chat": people["Mei Ling Tan"][1]}


if __name__ == "__main__":
    print(json.dumps(seed(), default=str))
