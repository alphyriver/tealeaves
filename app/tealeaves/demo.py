"""The demo data (#369), for docker/docker-compose.demo.yml and the screenshots: the synthetic export (invented people
only) with ten written conversations in it (demo_conversations.py), three tracked people with their summaries, topics,
open loops and the app's ratings, four more people the local model described, the analysis runs that made them (one
pinned, with a regression check against it), life events, the Telegram chat list, a connected-app token and a few sends,
and drawn profile pictures. Nothing here is real.

`python -m tealeaves demo` loads it into an empty database. seed() itself empties the database first.
"""
from __future__ import annotations

import json
import struct
import tempfile
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from psycopg import sql

from . import config as cfg
from . import ask, db, demo_conversations, follow_ups, runs, schedules, search_index, synth
from .analysis.sessions import build_sessions
from .analysis.stats import STATS_VERSION, rebuild_rollups
from .importers import telegram_desktop
from .mcp_server import tokens
from .privacy import forgotten_names

EXPORT_END = datetime(2026, 12, 1, 22, 0, tzinfo=synth.SGT)
TRACKED = ("Mei Ling Tan", "Darren Koh", "Priya Nair")
# The app's Big Five per person (1-5). Invented, varied enough that the ranks differ.
MODEL_BIG_FIVE = {
    "Mei Ling Tan": (4, 3, 4, 5, 3), "Darren Koh": (2, 4, 2, 3, 4), "Priya Nair": (4, 4, 3, 4, 3),
    "Wei Jie Lim": (3, 2, 5, 4, 3), "Siew Hua Ong": (3, 4, 2, 4, 4), "Marcus Teo": (3, 5, 3, 2, 4),
    "Aisyah Rahman": (5, 3, 4, 5, 2),
}
DESCRIBED = ("Darren Koh", "Priya Nair", "Wei Jie Lim", "Siew Hua Ong", "Marcus Teo", "Aisyah Rahman")
DEMO_SENTIMENT = "cardiffnlp/twitter-xlm-roberta-base-sentiment@demo"
DEMO_ROUTES = [{"alias": "local-reader", "model": "openai/qwen2.5-14b-instruct"}]  # what LiteLLM would report


# Drawn profile pictures (#156), as (sky, hill, sun) colours; Priya Nair has none, so the initials show too.
DEMO_PICTURES = {"Mei Ling Tan": ((244, 214, 178), (120, 144, 110), (222, 122, 84)),
                 "Darren Koh": ((176, 204, 214), (74, 98, 122), (240, 226, 172))}
DEMO_OWN_PICTURE = ((214, 222, 186), (79, 107, 46), (184, 137, 90))


def demo_picture(sky, hill, sun, size: int = 160) -> bytes:
    """A PNG of a sun over a hill, at the size of Telegram's small profile pictures."""
    def pixel(x, y):
        if (x - size * 0.5) ** 2 + (y - size * 1.25) ** 2 < (size * 0.62) ** 2:
            return hill
        if (x - size * 0.6) ** 2 + (y - size * 0.42) ** 2 < (size * 0.17) ** 2:
            return sun
        return tuple(min(255, c + (size - y) // 8) for c in sky)
    rows = b"".join(b"\0" + bytes(v for x in range(size) for v in pixel(x, y)) for y in range(size))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def _big_five(name, rating, quote=None) -> dict:
    o, c, e, a, s = MODEL_BIG_FIVE[name]
    return {"openness": rating(o), "conscientiousness": rating(c), "extraversion": rating(e),
            "agreeableness": rating(a, quote), "emotional_stability": rating(s)}


# Emotions for the demo (#19): a few words of the synthetic lines stand in for the emotion model, which the demo
# doesn't run (a message without one of them counts as having no clear emotion).
DEMO_EMOTIONS = (("haha", "joy"), ("哈哈", "joy"), ("happy", "joy"), ("nice", "joy"), ("shiok", "joy"),
                 ("thank", "gratitude"), ("appreciate", "gratitude"), ("谢谢", "gratitude"), ("miss you", "love"),
                 ("tired", "sadness"), ("累", "sadness"), ("rough", "sadness"), ("wah lao", "frustration"),
                 ("failed", "frustration"), ("jialat", "frustration"), ("really?", "surprise"), ("bo jio", "anger"))


def _demo_formality(body: str) -> float:
    """Stands in for the formality model (#18), which the demo doesn't run: a written-out sentence, capitalised and
    ending in a full stop, reads as formal."""
    text = body.strip()
    return 0.9 if text[:1].isupper() and text.endswith(".") else 0.2 if text[:1].isupper() else 0.05


def _demo_scores(conn) -> None:
    """Mood, emotion and formality scores for every message with text: the word-list classifier's sentiment, an
    emotion from DEMO_EMOTIONS and, on English messages, _demo_formality, under the demo's model name, standing in
    for the GPU models."""
    from .analysis.classifier import LexiconClassifier

    rows = conn.execute("""SELECT id, body FROM messages WHERE body IS NOT NULL
                           AND coalesce(media_type, '') <> 'service' ORDER BY id""").fetchall()
    scores = LexiconClassifier().score([b for _, b in rows])
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, emotion,
                                          formality, language) VALUES (%s, %s, '1', %s, %s, %s, %s, %s)""",
            [(mid, DEMO_SENTIMENT, sc["sentiment"], sc["sentiment_label"],
              next((e for word, e in DEMO_EMOTIONS if word in body.lower()), "neutral"),
              _demo_formality(body) if sc["language"] == "en" else None, sc["language"])
             for (mid, body), sc in zip(rows, scores)])


def _saved_follow_ups(conn, people: dict, today: date) -> dict:
    """What the owner decided about some follow-ups (#289): one kept that a later message may have settled, one snoozed,
    one done, and one written from a message with a date. Returns that message and the later one."""
    def suggested(name, text):
        return conn.execute("""SELECT id FROM findings WHERE kind = 'open_loop' AND person_id = %s
                               AND payload->>'text' = %s""", (people[name][0], text)).fetchone()[0]

    def newest(name, words):
        return conn.execute("SELECT id FROM messages WHERE chat_id = %s AND body = %s ORDER BY sent_at DESC LIMIT 1",
                            (people[name][1], words)).fetchone()[0]

    kept = follow_ups.save(conn, suggested("Darren Koh", "Send Darren the name of the bicycle shop"), "kept", today)["id"]
    later = newest("Darren Koh", "Your bicycle shop was good by the way. Chain is fixed")
    if not follow_ups.possibly(conn, kept, later, "done", "local-reader", "v1", None):
        raise RuntimeError("the demo has no follow-up that a later message may have settled")
    follow_ups.save(conn, suggested("Priya Nair", "Tell Priya how the lentil curry turned out"), "snoozed", today, today + timedelta(days=14))
    follow_ups.save(conn, suggested("Priya Nair", "Send you the lemon cake recipe"), "done", today)
    message = newest("Mei Ling Tan", "A small one. He'll complain and then eat two slices")
    own = follow_ups.write(conn, message, "Order a small cake for the birthday dinner", "me", "promise", today + timedelta(days=9))
    return {"message": message, "later": later, "kept": [kept, own]}


def nothing_stored(conn) -> bool:
    """Whether the database holds only what db.migrate() puts into a new one, so that seed() can empty it. Anything else, in
    whichever table, is taken for an owner's: a person, a token, an account, or a setting or app state of any other kind."""
    sign_in = {"oidc_enabled": False, "issuer": "", "client_id": "", "client_secret_enc": None, "allow_kind": "group",
               "allow_value": "", "builtin_enabled": True, "last_test": None}  # as migration 031 makes it
    tables = [r[0] for r in conn.execute(
        """SELECT tablename FROM pg_tables WHERE schemaname = 'public'
             AND tablename NOT IN ('schema_migrations', 'settings', 'auth_config')""")]
    return not any(conn.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(t))).fetchone()[0] for t in tables) \
        and not conn.execute(
            """SELECT EXISTS (SELECT 1 FROM settings WHERE source <> 'yaml' AND key NOT IN ('state.archive_id', %s, %s, %s, %s))
                   OR EXISTS (SELECT 1 FROM auth_config a WHERE to_jsonb(a) - 'id' - 'updated_at' <> %s::jsonb)""",
            (f"state.{db.SETUP_LIST}", f"state.{db.DATABASE}", f"state.{db.TIMEZONE}", f"state.{forgotten_names.FINDS_REMOVED}", json.dumps(sign_in))).fetchone()[0]


def _empty(conn) -> None:
    tables = [r[0] for r in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
    conn.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")


def seed(today: date | None = None) -> dict:
    from . import checks, photos

    today = today or datetime.now(timezone.utc).date()
    db.migrate()
    with db.connect() as conn:
        _empty(conn)
        cfg.set_ui_setting(conn, "me.names", [synth.ME_NAME])
        c = cfg.Config.load(conn)
        db.ensure_me(conn, c)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.json"
            path.write_text(json.dumps(demo_conversations.add_to(synth.build(end=EXPORT_END), EXPORT_END)), encoding="utf-8")
            telegram_desktop.import_file(conn, path, c)
        me = db.me_person_id(conn)

        people = {}
        for name in TRACKED:
            pid, chat_id = conn.execute(
                """SELECT p.id, ch.id FROM persons p JOIN chats ch ON ch.counterpart_person_id = p.id
                   WHERE p.display_name = %s AND ch.kind = 'direct'""", (name,)).fetchone()
            conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
            people[name] = (pid, chat_id)
        photos.save(conn, me, 1, demo_picture(*DEMO_OWN_PICTURE))
        for n, (name, colours) in enumerate(DEMO_PICTURES.items(), start=2):
            photos.save(conn, people[name][0], n, demo_picture(*colours))
        for (chat_id,) in conn.execute("SELECT id FROM chats WHERE deleted_at IS NULL AND NOT excluded").fetchall():
            build_sessions(conn, chat_id, 3)
        _demo_scores(conn)
        # Two counts of the messages, the first pinned as a baseline, as after a model switch. Values words (#94) are
        # counted with a made-up demo list standing in for the Personal Values Dictionary, which isn't in the repository.
        demo_values = str(Path(__file__).with_name("demo_values_synthetic.dic"))
        c = cfg.Config(cfg._deep_merge(c.data, {"analysis": {"values_dictionary": demo_values}}), zone=c.zone)
        for note in ("Before the model switch", None):
            run = runs.start(conn, "rollups", c, models={"sentiment": DEMO_SENTIMENT}, versions={"stats": STATS_VERSION})
            res = rebuild_rollups(conn, c, me, run_id=run)
            runs.finish(conn, run, "done", res)
            if note:
                runs.set_pin(conn, run, True, note)
                # A few messages change before the second count (edited, here), so it changes some figures and the
                # pinned run keeps the versions it replaced (#103).
                conn.execute("""UPDATE messages SET body = body || ' and a little more', word_count = word_count + 4
                                WHERE id IN (SELECT id FROM messages WHERE body IS NOT NULL ORDER BY id LIMIT 40)""")

        def llm_run(kind, scope):
            job = conn.execute(
                """INSERT INTO jobs (queue, type, scope, dedupe_key, status, finished_at)
                   VALUES ('gpu', %s, %s::jsonb, %s, 'done', now()) RETURNING id""",
                (kind, json.dumps(scope), f"demo|{kind}|{json.dumps(scope)}")).fetchone()[0]
            return runs.start(conn, kind, c, job, models={"litellm": DEMO_ROUTES})

        def end_run(run):
            models, versions = runs.finding_provenance(conn, run)
            runs.finish(conn, run, "done", {"written": conn.execute(
                "SELECT count(*) FROM findings WHERE run_id = %s", (run,)).fetchone()[0]}, models, versions)

        def finding(kind, pid, chat_id, payload, session_id=None, run=None, read=None):
            conn.execute(
                """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                         payload, run_id, input_ref, confidence)
                   VALUES (%s, %s, %s, %s, %s, 'local', 'local-reader', 'v1', %s::jsonb, %s, %s::jsonb, %s)""",
                (kind, f"{kind}|{pid}|{session_id}", pid, chat_id, session_id, json.dumps(payload), run,
                 json.dumps({"session_ids": read}) if read else None, payload.get("confidence")))

        talks = {}  # each written conversation with its id, newest first for each person
        for name, (pid, chat_id) in people.items():
            sessions = conn.execute("SELECT id, started_at FROM sessions WHERE chat_id = %s ORDER BY started_at DESC",
                                    (chat_id,)).fetchall()
            sids = [sid for sid, _ in sessions]
            talks[name] = [(sid, talk) for sid, talk in zip(sids, demo_conversations.of(name))]
            run = llm_run("session_summary", {"chat_id": chat_id})
            for sid, talk in talks[name]:
                finding("summary", pid, chat_id, {"summary": talk.get("first_summary", talk["summary"]),
                                                  "mood": talk["mood"], "topics": talk["topics"],
                                                  "disagreement": talk.get("disagreement", False)}, sid, run)
            end_run(run)
            run = llm_run("topics", {"person_id": pid})
            for topic, count in demo_conversations.TOPICS[name].items():
                own = [sid for sid, talk in talks[name] if topic in talk["topics"]]
                found = (own + [sid for sid in sids[len(talks[name]):] if sid not in own])[:count]
                when = [at for sid, at in sessions if sid in found]
                finding("topic", pid, chat_id, {"name": topic, "session_ids": found, "count": len(found),
                                                "first_seen": min(when).date().isoformat(),
                                                "last_seen": max(when).date().isoformat()}, run=run)
            end_run(run)
            run = llm_run("open_loops", {"person_id": pid})
            for sid, talk in talks[name]:
                for loop in talk["loops"]:
                    finding("open_loop", pid, chat_id, {"status": "open", **loop}, sid, run)
            end_run(run)
            reading = demo_conversations.READINGS[name]
            rating = lambda s, q=None: {"score": s, "confidence": 0.8, **({"quote": q} if q else {})}  # noqa: E731
            run = llm_run("person_labels", {"person_id": pid})
            finding("label", pid, chat_id, {
                "big_five": _big_five(name, rating, reading["agreeableness"]),
                "communication_style": {"directness": rating(3, reading["directness"]),
                                        "warmth": rating(4, reading["warmth"]),
                                        "verbosity": rating(2), "humour_frequency": rating(3)},
                "responsiveness": rating(4), "closeness": {**rating(2 + len(name) % 5), "evidence": sids[:3]},
                "interests": reading["interests"], "values": [{"value": v} for v in reading["values"]], "words_in_window": 4200,
                "conflict_handling": {"style": checks.CONFLICT_STYLES[len(name) % 5], "confidence": 0.5,
                                      "evidence": sids[:1], "support": "weak"},
                "confidence": 0.72}, run=run, read=sids[:12])
            end_run(run)
            conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', %s)",
                         (EXPORT_END.replace(hour=0) - timedelta(days=150), pid,
                          demo_conversations.LIFE_EVENTS[name]))
        # Four more people with the local model's reading
        for name in DESCRIBED:
            if name in people:
                continue
            pid, chat_id = conn.execute(
                """SELECT p.id, ch.id FROM persons p JOIN chats ch ON ch.counterpart_person_id = p.id
                   WHERE p.display_name = %s AND ch.kind = 'direct'""", (name,)).fetchone()
            people[name] = (pid, chat_id)
            run = llm_run("person_labels", {"person_id": pid})
            finding("label", pid, chat_id, {"big_five": _big_five(name, lambda s, q=None: {"score": s, "confidence": 0.7}),
                                            "closeness": {"score": 2 + len(name) % 5, "confidence": 0.6},
                                            "conflict_handling": {"style": checks.CONFLICT_STYLES[len(name) % 5],
                                                                  "confidence": 0.4, "support": "weak"},
                                            "words_in_window": 1800, "confidence": 0.6}, run=run)
            end_run(run)
        # Your own profile (#162), as the self_profile job writes it, for the You page
        run = llm_run("self_profile", {})
        rating = lambda sc, q=None: {"score": sc, "confidence": 0.7, **({"quote": q} if q else {})}  # noqa: E731
        conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload, confidence, run_id,
                                     input_ref)
               VALUES ('self_profile', 'self_profile|self|180d', %s, 'local', 'local-reader', 'v3', %s::jsonb, 0.68, %s, %s::jsonb)""",
            (me, json.dumps({
                "big_five": {"openness": rating(4), "conscientiousness": rating(3.5), "extraversion": rating(3),
                             "agreeableness": rating(4, demo_conversations.OWN_READING["agreeableness"]), "emotional_stability": rating(3.5)},
                "communication_style": {"directness": rating(3, demo_conversations.OWN_READING["directness"]),
                                        "warmth": rating(4, demo_conversations.OWN_READING["warmth"]), "verbosity": rating(2),
                                        "humour_frequency": rating(3, demo_conversations.OWN_READING["humour_frequency"])},
                "responsiveness": rating(4), "interests": ["food", "badminton", "travel"],
                "values": [{"value": "friendship"}, {"value": "reliability"}], "words_in_window": 9100,
                "style_by_contact": [{"person": "Mei Ling Tan", "note": "Longer messages and more questions."},
                                     {"person": "Darren Koh", "note": "Short replies, mostly about plans."}]}), run,
             json.dumps({"session_ids": [sid for own in talks.values() for sid, _ in own]})))
        end_run(run)
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', 'Moved to Tampines')",
                     (datetime.combine(today - timedelta(days=300), datetime.min.time(), timezone.utc),))
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', 'Trip to Kyoto')",
                     (datetime.combine(today - timedelta(days=520), datetime.min.time(), timezone.utc),))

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
        # More one-to-one chats on the Telegram account than were ever pulled, so the chat list pages (#269).
        for i in range(60):
            conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, last_message_at, first_seen_at)
                            VALUES (%s, 'direct', %s, now() - %s * interval '3 days', now() - interval '30 days')""",
                         (f"demo-contact-{i}", f"Contact {i + 1:02}", i + 20))
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "only")

        laptop, _ = tokens.create(conn, "laptop", list(tokens.READ_TOOLS))
        tokens.create(conn, "phone", ["list_people", "person_profile"], days=90)
        tokens.create(conn, "labelling", list(tokens.CHECK_TOOLS))  # the reviewing model's checks (#41)
        for job in ("check_labels", "check_short", "check_pairs", "check_traits", "check_politeness"):  # on, as for its batches below
            cfg.set_ui_setting(conn, f"analysis.routes.{job}", "mcp")
        conn.execute("UPDATE mcp_tokens SET last_used_at = now() - interval '2 hours' WHERE id = %s", (laptop,))
        for tool, status in (("list_people", "ok"), ("person_profile", "ok"), ("open_loops", "refused")):
            conn.execute("""INSERT INTO mcp_calls (at, token_id, tool, args, status, size_bytes)
                            VALUES (now() - interval '3 hours', %s, %s, '{"limit": 5}', %s, 812)""",
                         (laptop, tool, status))
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, token_count, replacements,
                                                  approved_by, preview_shown, what, size_bytes, token_id)
                        VALUES ('mcp', 'mcp:person_profile', 'demo', NULL, 4, 'token', false,
                                'MCP person profile: 6 traits', 812, %s)""", (laptop,))
        # Checks (#50): every batch is the reviewing model's (#39). A finished pairs check with a rule, a model comparison under
        # way and short conversations being checked.

        def first_open(bid):
            return conn.execute("""SELECT id FROM check_items WHERE batch_id = %s AND answered_at IS NULL
                                   ORDER BY position LIMIT 1""", (bid,)).fetchone()[0]

        def judge(bid, pick):  # as check_jobs.submit stores its pick: each pair judged twice, sides swapped
            orders = [pick, pick] if pick != "same" else ["a", "b"]
            checks.record_reviewer(conn, bid, first_open(bid), {"pick": pick, "orders": orders},
                                 "example-reviewer-1", "check_pairs.v1", None)

        def subject(talk, weeks=0):
            at = demo_conversations.starts(talk, EXPORT_END) - timedelta(weeks=weeks)
            return f"a conversation with {talk['person']}, {at.day} {at:%b %Y}"

        def life_event_pair(i):  # the ten conversations in turn, told in three lengths
            talk = demo_conversations.CONVERSATIONS[i % 10]
            text = demo_conversations.told(talk, i // 10)
            return {"subject": subject(talk, 4 * (i // 10)), "text_a": text,
                    "text_b": f"{text} {demo_conversations.WITH_EVENT[talk['person']]}"}

        events = checks.create_pairs(
            conn, "life_events", "Life events in summaries", "Which reads truer to what happened?",
            {"a": {"label": "Without life events"}, "b": {"label": "With life events"}},
            [life_event_pair(i) for i in range(23)],
            {"side": "b", "share": 0.74, "min_decided": 15, "max_ties": 8,
             "text": "Summaries start using life events only if the version with events is preferred in at least "
                     "74% of the pairs the reviewing model could tell apart (17 of 23 when there are no ties), with at least 15 "
                     "such pairs. Pairs judged About the same are counted on their own and left out of that share."},
            seed=1)
        for n in range(23):
            judge(events, "same" if n % 7 == 6 else ("b" if n % 5 else "a"))
        model = checks.create_pairs(
            conn, "model", "Model comparison: 6 conversations", "Which summary reads truer to the conversation?",
            {"a": {"label": "local-reader", "notes": "74 s in all, 0 failed"},
             "b": {"label": "local-reader-alt", "notes": "51 s in all, 1 failed"}},
            [{"subject": subject(talk), "person_ids": [people[talk["person"]][0]],
              "text_a": f"{talk['brief']} Mood: neutral. Topics: chat.",
              "text_b": f"{talk['summary']} Mood: {talk['mood']}. Topics: {', '.join(talk['topics'])}."}
             for talk in (demo_conversations.of(name)[n] for n in (0, 1) for name in TRACKED)],
            {"note": "The model is picked by how well it agrees with the reviewing model's labels; this only breaks "
                     "a tie."}, seed=2)
        for pick in ("b", "same"):
            judge(model, pick)

        short = checks.create_short_batch(conn, n=8, seed=1)  # #89: short conversations, two checked
        for value in ({"plan": False, "personal": False, "disagreement": False},
                      {"plan": False, "personal": True, "disagreement": False}):
            checks.record_reviewer(conn, short, first_open(short), value, "example-reviewer-1", "check_short.v1", None)

        # The reviewing model's politeness ratings (#38): English conversations, each side rated 1 to 5, close to the word list
        # for your messages and less so for theirs, so the page shows both an agreement and a weaker figure.
        polite = checks.create_politeness_batch(conn, n=8, seed=1)
        for n, (iid, sid) in enumerate(conn.execute(
                "SELECT id, session_id FROM check_items WHERE batch_id = %s ORDER BY position", (polite,)).fetchall()):
            words = checks.politeness_scores(conn, sid)
            me = max(1, min(5, round(3 + 1.5 * (words["politeness_me"]["score"] or 0))))
            them = max(1, min(5, round(3 + 1.5 * (words["politeness_them"]["score"] or 0)) + (1 if n % 3 == 0 else 0)))
            checks.record_reviewer(conn, polite, iid, {"politeness_me": me, "politeness_them": them},
                                 "example-reviewer-1", "check_politeness.v1", None)

        # The reviewing model's labels (#176): a conversations batch it is labelling through the MCP server, three of five done,
        # each answer marked with the model its client reported and the prompt
        reviewer = checks.create_session_batch(conn, n=5, seed=2)
        for mine, theirs, me_share, them_share, disagree in ((2, 1, 1, 2, False), (0, 2, 0, 1, False), (3, 1, 2, 1, True)):
            checks.record_reviewer(conn, reviewer, first_open(reviewer), {
                "follow_up_questions_me": mine, "follow_up_questions_them": theirs, "self_disclosure_me": me_share,
                "self_disclosure_them": them_share, "disagreement": disagree},
                "example-reviewer-1", "check_labels.v2", None)

        # The reviewing model's trait ratings (#37): every described person rated again from the same summaries, so the checks page
        # can set the two raters side by side. Close to the local model on most traits, the other way round on one.
        traits = checks.create_traits_batch(conn)
        conn.execute(  # the four more people described aren't tracked here: rated too, for a figure
            """INSERT INTO check_items (batch_id, position, person_ids, finding_id, subject)
               SELECT %s, 3 + row_number() OVER (ORDER BY p.id), ARRAY[p.id], f.id,
                      'how ' || p.display_name || ' writes to you'
               FROM findings f JOIN persons p ON p.id = f.person_id
               WHERE f.kind = 'label' AND NOT p.tracked""", (traits,))
        rated = conn.execute("SELECT count(*) FROM check_items WHERE batch_id = %s", (traits,)).fetchone()[0]
        conn.execute("UPDATE check_batches SET title = %s WHERE id = %s",
                     (checks._labels_title(f"traits of {rated} people"), traits))
        items = conn.execute("""SELECT i.id, f.payload FROM check_items i JOIN findings f ON f.id = i.finding_id
                                WHERE i.batch_id = %s ORDER BY i.position""", (traits,)).fetchall()
        for n, (iid, payload) in enumerate(items):
            answer = {}
            for key, _name, top in checks.TRAIT_FIELDS:
                local = checks.local_score(payload, key)
                flip = key == "emotional_stability" and local
                score = (top + 1 - local) if flip else (local or 3) + (n % 3 - 1) * 0.5
                answer[key] = {"score": max(1, min(top, round(score))), "confidence": 0.6}
            # the conflict style (#18): the local model's where it gave one, except one person the reviewing model reads
            # differently and every third it can't tell
            style = (payload.get("conflict_handling") or {}).get("style")
            answer["conflict_handling"] = (checks.CONFLICT_UNCLEAR if style is None or n % 3 == 2 else
                                           checks.CONFLICT_STYLES[(checks.CONFLICT_STYLES.index(style) + 1) % 5]
                                           if n == 1 else style)
            checks.record_reviewer(conn, traits, iid, answer, "example-reviewer-1", "check_traits.v2", None)

        # Questions about the chats (#68): one answered from Mei Ling Tan's summaries, citing two of the four it read,
        # one still waiting for the model, and one answered from Priya Nair's summaries before one of them was written
        # again (#278).
        def summaries_of(pid, n):
            return conn.execute(
                """SELECT f.session_id, f.id FROM findings f JOIN sessions s ON s.id = f.session_id
                   WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND f.person_id = %s
                   ORDER BY s.started_at DESC LIMIT %s""", (pid, n)).fetchall()

        def answered(qid, pid, read, text, asked):
            run = llm_run("ask", {"question_id": qid})
            sids = [sid for sid, _ in read]
            answer = conn.execute(
                """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, input_ref, payload,
                                         run_id)
                   VALUES ('answer', %s, %s, 'local', 'local-reader', 'ask.v1', %s::jsonb, %s::jsonb, %s) RETURNING id""",
                (f"ask|question:{qid}|once|local-reader|ask.v1", pid,
                 json.dumps({"question_id": qid, "session_ids": sids, "summary_ids": [fid for _, fid in read],
                             "fit": {"closest": len(read), "read": len(read),
                                     **ask.allowed(conn, pid, None, None, "UTC")}}),
                 json.dumps({"answer": text, "cited": sids[:2]}), run)).fetchone()[0]
            end_run(run)
            return answer, sids, asked

        mei = people["Mei Ling Tan"][0]
        mei_answer = answered(1, mei, summaries_of(mei, 4), "The shelves need to be up before the sofa comes on Saturday, and "
                         "you are bringing the drill on Friday evening. Mei Ling still has to measure the kitchen wall. "
                         "The birthday dinner isn't booked yet.", "3 minutes")
        priya, priya_chat = people["Priya Nair"]
        priya_read = summaries_of(priya, 2)
        priya_answer = answered(3, priya, priya_read, "Priya shared a lentil curry for weeknights in your most recent "
                         "conversation. In the one before, Priya promised you a lemon cake recipe.", "2 days")
        # The newest of those summaries is written again by the next prompt version, after the answer was written.
        newer = conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version, payload)
               VALUES ('summary', %s, %s, %s, %s, 'local', 'local-reader', 'v2', %s::jsonb) RETURNING id""",
            (f"summary|{priya}|{priya_read[0][0]}|v2", priya, priya_chat, priya_read[0][0],
             json.dumps({key: demo_conversations.of("Priya Nair")[0][key] for key in ("summary", "mood", "topics")}))).fetchone()[0]
        conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (newer, priya_read[0][1]))
        # Every current summary is indexed for search, as the worker's embedding job leaves them (made-up vectors).
        embedder = conn.execute("""INSERT INTO embedding_models (name, revision, current_since, alias)
                                   VALUES ('ollama/bge-m3', '790764642607', now(), 'local-embed') RETURNING id""").fetchone()[0]
        for i, (sid, fid) in enumerate(conn.execute(
                "SELECT session_id, id FROM findings WHERE kind = 'summary' AND superseded_by IS NULL ORDER BY id")):
            vector = [0.0] * 1024
            vector[i % 1024] = 1.0
            conn.execute("""INSERT INTO embeddings (scope, ref_id, model, vector, finding_id, embedding_model_id)
                            VALUES ('session', %s, 'local-embed', %s, %s, %s)""",
                         (sid, json.dumps(vector), fid, embedder))
        waiting = conn.execute(
            """INSERT INTO jobs (queue, type, scope, dedupe_key, priority) VALUES ('gpu', 'ask', '{"question_id": 2}',
               'ask|{"question_id": 2}', 25) RETURNING id""").fetchone()[0]
        for question, pid, (answer, sids, asked), job in (
                ("What is left to do for Mei Ling's flat and the dinner?", mei, mei_answer, None),
                ("Who did I say I would lend something to?", None, (None, [], "0 minutes"), waiting),
                ("Which recipes did Priya share with me?", priya, priya_answer, None)):
            conn.execute(
                """INSERT INTO questions (question, person_id, finding_id, read_session_ids, job_id, asked_at)
                   VALUES (%s, %s, %s, %s, %s, now() - %s::interval)""", (question, pid, answer, sids, job, asked))

        # Last night's backup (#4), as the backup service records it.
        conn.execute("""INSERT INTO backups (status, started_at, finished_at, file, bytes)
                        VALUES ('done', now() - interval '6 hours 4 minutes', now() - interval '6 hours',
                                'tealeaves-demo.dump.age', 1288490189)""")

        tonight = datetime.now(timezone.utc).replace(hour=2, minute=30, second=0, microsecond=0)
        tonight += timedelta(days=tonight <= datetime.now(timezone.utc))
        cfg.set_state(conn, schedules.BACKUP, {"at": "02:30", "tz": "UTC", "known": True, "next": int(tonight.timestamp()),
                                               "offsets": ["+0000", "+0000"]})

        # Saved finds (#132, #138): two ordinary words a check took for names, and a made-up name it got right.
        from .privacy.anonymiser import Anonymiser
        finder = Anonymiser(conn, cfg.Config.load(conn))
        for value, kind, source in (("kettle", "place", "presidio"), ("creative", "person", "name_model"),
                                    ("Quillon", "person", "presidio")):
            finder.token_for(kind, value, source)

        from . import regression  # the second count checked against the pinned first, as a speed-up would be
        regression.save(conn, regression.check(conn, "1", "2"))

        # Findings (#9): a question answered after the second count, and one still waiting for its finding.
        from . import analysis_log
        first = analysis_log.add(conn, "Does counting with the faster code give the same figures?",
                                 "The same figures to the last digit: only the order of the work changed.", 1)
        analysis_log.record_finding(conn, first, "Every figure matched run 1 within its tolerance (run 2's check).", 2)
        conn.execute("UPDATE analysis_log SET created_at = now() - interval '3 days', "
                     "found_at = now() - interval '2 days' WHERE id = %s", (first,))
        saved = _saved_follow_ups(conn, people, today)
        analysis_log.add(conn, "Do the people the reviewing model rates as warmer also get longer replies from you?",
                         "A weak link at most, a rank correlation under 0.3: reply length follows the topic more "
                         "than the person.")
        search_index.build(conn)  # no worker runs in the demo (#295). Last, as a message that is edited leaves the index
        conn.commit()
        return {"people": {n: p for n, (p, _) in people.items()},
                "chat": people["Mei Ling Tan"][1],
                "pinned_run": conn.execute("SELECT min(id) FROM analysis_runs WHERE pinned").fetchone()[0],
                "conversation": mei_answer[1][0],
                "event": conn.execute("SELECT id FROM annotations WHERE text = 'Trip to Kyoto'").fetchone()[0],
                "follow_ups": saved,
                "checks": {"polite": polite, "events": events, "model": model, "short": short, "traits": traits,
                           "reviewer": reviewer}}
