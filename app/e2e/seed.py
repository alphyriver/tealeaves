"""The demo seed for screenshots: the synthetic export (invented people only), three tracked people with summaries,
topics, open loops and the app's ratings, your own ratings of six people (#54), the analysis runs that made them (one pinned, with a regression check against it), life events, mood check-ins, the Telegram chat list, a connected-app token and a
few sends. Nothing here is real.

    DATABASE_URL=... python -m e2e.seed        # from the app folder; empties the database first
"""
from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from tealeaves import config as cfg
from tealeaves import db, runs, synth
from tealeaves.analysis.sessions import build_sessions
from tealeaves.analysis.stats import STATS_VERSION, rebuild_rollups
from tealeaves.importers import telegram_desktop
from tealeaves.mcp_server import tokens

TRACKED = ("Mei Ling Tan", "Darren Koh", "Priya Nair")
# The app's Big Five per person (1-5) and your ratings (#54): TIPI answers in item order and closeness as
# (days ago, 1-7). Invented, varied enough that the ranks by you and by the app differ.
MODEL_BIG_FIVE = {
    "Mei Ling Tan": (4, 3, 4, 5, 3), "Darren Koh": (2, 4, 2, 3, 4), "Priya Nair": (4, 4, 3, 4, 3),
    "Wei Jie Lim": (3, 2, 5, 4, 3), "Siew Hua Ong": (3, 4, 2, 4, 4), "Marcus Teo": (3, 5, 3, 2, 4),
    "Aisyah Rahman": (5, 3, 4, 5, 2),
}
RATED = {
    "Darren Koh": ([3, 3, 6, 2, 4, 6, 5, 2, 6, 4], [(130, 3), (12, 5)]),
    "Priya Nair": ([5, 2, 6, 3, 6, 3, 6, 2, 5, 2], [(100, 6)]),
    "Wei Jie Lim": ([7, 3, 3, 3, 5, 1, 5, 5, 4, 3], [(12, 4)]),
    "Siew Hua Ong": ([3, 2, 5, 4, 4, 5, 6, 3, 4, 4], [(12, 5)]),
    "Marcus Teo": ([4, 4, 7, 3, 4, 4, 3, 1, 5, 5], [(12, 2)]),
    "Aisyah Rahman": ([6, 1, 4, 5, 6, 2, 7, 4, 3, 2], [(12, 6)]),
}
DEMO_SENTIMENT = "cardiffnlp/twitter-xlm-roberta-base-sentiment@demo"
DEMO_ROUTES = [{"alias": "local-reader", "model": "openai/qwen2.5-14b-instruct"}]  # what LiteLLM would report


def _big_five(name, rating) -> dict:
    o, c, e, a, s = MODEL_BIG_FIVE[name]
    return {"openness": rating(o), "conscientiousness": rating(c), "extraversion": rating(e),
            "agreeableness": rating(a, "happy to help anytime"), "emotional_stability": rating(s)}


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
    from tealeaves.analysis.classifier import LexiconClassifier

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


def _empty(conn) -> None:
    tables = [r[0] for r in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
    conn.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")


def seed(today: date | None = None) -> dict:
    from tealeaves import checks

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
        _demo_scores(conn)
        # Two counts of the messages, the first pinned as a baseline, as after a model switch. Values words (#94) are
        # counted with a made-up demo list standing in for the Personal Values Dictionary, which isn't in the repository.
        demo_values = str(Path(__file__).with_name("demo_values_synthetic.dic"))
        c = cfg.Config(cfg._deep_merge(c.data, {"analysis": {"values_dictionary": demo_values}}))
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

        def finding(kind, pid, chat_id, payload, session_id=None, run=None):
            conn.execute(
                """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                         payload, run_id)
                   VALUES (%s, %s, %s, %s, %s, 'local', 'local-reader', 'v1', %s::jsonb, %s)""",
                (kind, f"{kind}|{pid}|{session_id}", pid, chat_id, session_id, json.dumps(payload), run))

        topics = {"Mei Ling Tan": ["weekend plans", "the new flat"], "Darren Koh": ["badminton"],
                  "Priya Nair": ["work trips", "recipes"]}
        for name, (pid, chat_id) in people.items():
            sids = [r[0] for r in conn.execute(
                "SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at DESC", (chat_id,))]
            run = llm_run("session_summary", {"chat_id": chat_id})
            for sid in sids[:5]:
                finding("summary", pid, chat_id, {"summary": f"Catching up on {topics[name][0]}.", "mood": "light",
                                                  "topics": topics[name]}, sid, run)
            end_run(run)
            run = llm_run("topics", {"person_id": pid})
            for t in topics[name]:
                finding("topic", pid, chat_id, {"name": t, "session_ids": sids[:8], "count": min(8, len(sids)),
                                                "first_seen": "2026-01-10", "last_seen": "2026-12-01"}, run=run)
            end_run(run)
            run = llm_run("open_loops", {"person_id": pid})
            finding("open_loop", pid, chat_id, {"text": "Send the photos from Saturday", "owner": "me",
                                                "status": "open"}, sids[0] if sids else None, run)
            finding("open_loop", pid, chat_id, {"text": "Share the restaurant name", "owner": "them",
                                                "status": "open"}, sids[1] if len(sids) > 1 else None, run)
            end_run(run)
            rating = lambda s, q=None: {"score": s, "confidence": 0.8, **({"quote": q} if q else {})}  # noqa: E731
            run = llm_run("person_labels", {"person_id": pid})
            finding("label", pid, chat_id, {
                "big_five": _big_five(name, rating),
                "communication_style": {"directness": rating(3), "warmth": rating(4, "see you soon!"),
                                        "verbosity": rating(2), "humour_frequency": rating(3)},
                "responsiveness": rating(4), "closeness": rating(2 + len(name) % 5), "interests": ["food", "travel"],
                "values": [{"value": "family"}, {"value": "reliability"}], "words_in_window": 4200,
                "conflict_handling": {"style": checks.CONFLICT_STYLES[len(name) % 5], "confidence": 0.5,
                                      "evidence": sids[:1], "support": "weak"},
                "confidence": 0.72}, run=run)
            end_run(run)
            conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', %s)",
                         (datetime.combine(today - timedelta(days=150), datetime.min.time(), timezone.utc), pid,
                          f"{name.split()[0]} starts a new job"))
        # Four more people with the local model's reading, and the ratings you gave six people before #39 stopped
        # asking (kept, unshown; the Privacy page counts them).
        for name in RATED:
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
            """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload, confidence, run_id)
               VALUES ('self_profile', 'self_profile|self|180d', %s, 'local', 'local-reader', 'v3', %s::jsonb, 0.68, %s)""",
            (me, json.dumps({
                "big_five": {"openness": rating(4), "conscientiousness": rating(3.5), "extraversion": rating(3),
                             "agreeableness": rating(4, "no worries, take your time"), "emotional_stability": rating(3.5)},
                "communication_style": {"directness": rating(3, "can we do saturday instead"),
                                        "warmth": rating(4, "miss you guys"), "verbosity": rating(2),
                                        "humour_frequency": rating(3, "haha that's so you")},
                "responsiveness": rating(4), "interests": ["food", "badminton", "travel"],
                "values": [{"value": "friendship"}, {"value": "reliability"}], "words_in_window": 9100,
                "style_by_contact": [{"person": "Mei Ling Tan", "note": "Longer messages and more questions."},
                                     {"person": "Darren Koh", "note": "Short replies, mostly about plans."}]}), run))
        end_run(run)
        for name, (tipi, closeness) in RATED.items():
            pid = people[name][0]
            at = datetime.combine(today - timedelta(days=12), datetime.min.time(), timezone.utc)
            conn.execute("INSERT INTO ratings (person_id, instrument, items, created_at) VALUES (%s, 'tipi', %s, %s)",
                         (pid, tipi, at))
            for days, value in closeness:
                conn.execute("""INSERT INTO ratings (person_id, instrument, items, created_at)
                                VALUES (%s, 'ios', %s, %s)""",
                             (pid, [value], datetime.combine(today - timedelta(days=days), datetime.min.time(),
                                                             timezone.utc)))
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', 'Moved to Tampines')",
                     (datetime.combine(today - timedelta(days=300), datetime.min.time(), timezone.utc),))
        conn.execute("INSERT INTO annotations (at, kind, text) VALUES (%s, 'life_event', 'Trip to Kyoto')",
                     (datetime.combine(today - timedelta(days=520), datetime.min.time(), timezone.utc),))

        # A mood check-in saved before #39 stopped asking: the Privacy page counts it and offers to delete it
        conn.execute("""INSERT INTO mood_entries (day, valence, upset, hostile, alert, ashamed, inspired, nervous,
                                                  determined, attentive, afraid, active, note)
                        VALUES (%s, 64, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 'A calm day')""", (today - timedelta(days=1),))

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

        laptop, _ = tokens.create(conn, "laptop", list(tokens.READ_TOOLS))
        tokens.create(conn, "phone", ["list_people", "person_profile"], days=90)
        tokens.create(conn, "labelling", list(tokens.WORK_TOOLS))  # Claude's ratings and picks (#41)
        for job in ("check_labels", "check_short", "check_pairs", "check_traits", "check_politeness"):  # on, as for Claude's batches below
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
        # Checks (#50): every batch is Claude's (#39). A finished pairs check with a rule, a model comparison under
        # way and short conversations being checked; your own labels from before #39 kept, unshown, for Privacy.
        from psycopg.types.json import Jsonb

        def first_open(bid):
            return conn.execute("""SELECT id FROM check_items WHERE batch_id = %s AND answered_at IS NULL
                                   ORDER BY position LIMIT 1""", (bid,)).fetchone()[0]

        def judge(bid, pick):  # as check_jobs.submit stores Claude's pick: each pair judged twice, sides swapped
            orders = [pick, pick] if pick != "same" else ["a", "b"]
            checks.record_reviewer(conn, bid, first_open(bid), {"pick": pick, "orders": orders},
                                 "example-reviewer-1", "check_pairs.v1", None)

        yours = checks.create_session_batch(conn, n=5, seed=1, labeller="you")  # labelled by you before #39
        conn.execute("""UPDATE check_items SET answer = %s, answered_at = now() - interval '9 days', labelled_by = 'you'
                        WHERE id = %s""",
                     (Jsonb({"follow_up_questions_me": 2, "self_disclosure_them": 1, "disagreement": False}),
                      first_open(yours)))
        events = checks.create_pairs(
            conn, "life_events", "Life events in summaries", "Which reads truer to what happened?",
            {"a": {"label": "Without life events"}, "b": {"label": "With life events"}},
            [{"subject": f"a conversation with Mei Ling Tan, {i + 1} Nov 2026", "text_a": "They planned the weekend.",
              "text_b": "After the new job started, they planned the weekend."} for i in range(23)],
            {"side": "b", "share": 0.74, "min_decided": 15, "max_ties": 8,
             "text": "Summaries start using life events only if the version with events is preferred in at least "
                     "74% of the pairs Claude could tell apart (17 of 23 when there are no ties), with at least 15 "
                     "such pairs. Pairs judged About the same are counted on their own and left out of that share."},
            seed=1)
        for n in range(23):
            judge(events, "same" if n % 7 == 6 else ("b" if n % 5 else "a"))
        model = checks.create_pairs(
            conn, "model", "Model comparison: 6 conversations", "Which summary reads truer to the conversation?",
            {"a": {"label": "local-reader", "notes": "74 s in all, 0 failed"},
             "b": {"label": "local-reader-alt", "notes": "51 s in all, 1 failed"}},
            [{"subject": f"a conversation with {name}, {d} Dec 2026", "person_ids": [people[name][0]],
              "text_a": f"Catching up with {name.split()[0]} about the weekend. Mood: light. Topics: plans.",
              "text_b": f"{name.split()[0]} and you settle on Saturday lunch and who books. Mood: warm. Topics: lunch."}
             for name, d in (("Mei Ling Tan", 3), ("Darren Koh", 5), ("Priya Nair", 8), ("Mei Ling Tan", 11),
                             ("Darren Koh", 14), ("Priya Nair", 16))],
            {"note": "The model is picked by how well it agrees with Claude's labels; this only breaks a tie."}, seed=2)
        for pick in ("b", "same"):
            judge(model, pick)

        short = checks.create_short_batch(conn, n=8, seed=1)  # #89: short conversations, two checked
        for value in ({"plan": False, "personal": False, "disagreement": False},
                      {"plan": False, "personal": True, "disagreement": False}):
            checks.record_reviewer(conn, short, first_open(short), value, "example-reviewer-1", "check_short.v1", None)

        # Claude's politeness ratings (#38): English conversations, each side rated 1 to 5, close to the word list
        # for your messages and less so for theirs, so the page shows both an agreement and a weaker figure.
        polite = checks.create_politeness_batch(conn, n=8, seed=1)
        for n, (iid, sid) in enumerate(conn.execute(
                "SELECT id, session_id FROM check_items WHERE batch_id = %s ORDER BY position", (polite,)).fetchall()):
            words = checks.politeness_scores(conn, sid)
            me = max(1, min(5, round(3 + 1.5 * (words["politeness_me"]["score"] or 0))))
            them = max(1, min(5, round(3 + 1.5 * (words["politeness_them"]["score"] or 0)) + (1 if n % 3 == 0 else 0)))
            checks.record_reviewer(conn, polite, iid, {"politeness_me": me, "politeness_them": them},
                                 "example-reviewer-1", "check_politeness.v1", None)

        # Claude's labels (#176): a conversations batch Claude is labelling through the MCP server, three of five done,
        # each answer marked with the model Claude reported and the prompt
        reviewer = checks.create_session_batch(conn, n=5, seed=2, labeller="reviewer")
        for mine, theirs, me_share, them_share, disagree in ((2, 1, 1, 2, False), (0, 2, 0, 1, False), (3, 1, 2, 1, True)):
            checks.record_reviewer(conn, reviewer, first_open(reviewer), {
                "follow_up_questions_me": mine, "follow_up_questions_them": theirs, "self_disclosure_me": me_share,
                "self_disclosure_them": them_share, "disagreement": disagree},
                "example-reviewer-1", "check_labels.v2", None)

        # Claude's trait ratings (#37): every described person rated again from the same summaries, so the checks page
        # can set the two raters side by side. Close to the local model on most traits, the other way round on one.
        traits = checks.create_traits_batch(conn, labeller="reviewer")
        conn.execute(  # the four people described for your ratings aren't tracked here: rated too, for a figure
            """INSERT INTO check_items (batch_id, position, person_ids, finding_id, subject)
               SELECT %s, 3 + row_number() OVER (ORDER BY p.id), ARRAY[p.id], f.id,
                      'how ' || p.display_name || ' writes to you'
               FROM findings f JOIN persons p ON p.id = f.person_id
               WHERE f.kind = 'label' AND NOT p.tracked""", (traits,))
        rated = conn.execute("SELECT count(*) FROM check_items WHERE batch_id = %s", (traits,)).fetchone()[0]
        conn.execute("UPDATE check_batches SET title = %s WHERE id = %s",
                     (checks._labels_title("reviewer", f"traits of {rated} people"), traits))
        items = conn.execute("""SELECT i.id, f.payload FROM check_items i JOIN findings f ON f.id = i.finding_id
                                WHERE i.batch_id = %s ORDER BY i.position""", (traits,)).fetchall()
        for n, (iid, payload) in enumerate(items):
            answer = {}
            for key, _name, top in checks.TRAIT_FIELDS:
                local = checks.local_score(payload, key)
                flip = key == "emotional_stability" and local
                score = (top + 1 - local) if flip else (local or 3) + (n % 3 - 1) * 0.5
                answer[key] = {"score": max(1, min(top, round(score))), "confidence": 0.6}
            # the conflict style (#18): the local model's where it gave one, except one person Claude reads
            # differently and every third it can't tell
            style = (payload.get("conflict_handling") or {}).get("style")
            answer["conflict_handling"] = (checks.CONFLICT_UNCLEAR if style is None or n % 3 == 2 else
                                           checks.CONFLICT_STYLES[(checks.CONFLICT_STYLES.index(style) + 1) % 5]
                                           if n == 1 else style)
            checks.record_reviewer(conn, traits, iid, answer, "example-reviewer-1", "check_traits.v2", None)

        # Questions about the chats (#68): one answered from Mei Ling Tan's summaries, citing two of the four it read,
        # and one still waiting for the model.
        # Every summary is indexed for search, as the worker's embedding job leaves them (made-up vectors).
        for i, (sid,) in enumerate(conn.execute("SELECT session_id FROM findings WHERE kind = 'summary'").fetchall()):
            vector = [0.0] * 1024
            vector[i % 1024] = 1.0
            conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'local-embed', %s)",
                         (sid, json.dumps(vector)))
        mei, mei_chat = people["Mei Ling Tan"]
        read = [r[0] for r in conn.execute(
            """SELECT f.session_id FROM findings f JOIN sessions s ON s.id = f.session_id
               WHERE f.kind = 'summary' AND f.person_id = %s ORDER BY s.started_at DESC LIMIT 4""", (mei,))]
        run = llm_run("ask", {"question_id": 1})
        answer = conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, input_ref, payload, run_id)
               VALUES ('answer', 'ask|question:1|once|local-reader|ask.v1', %s, 'local', 'local-reader', 'ask.v1',
                       %s::jsonb, %s::jsonb, %s) RETURNING id""",
            (mei, json.dumps({"question_id": 1, "session_ids": read, "fit": {"closest": 4, "read": 4}}),
             json.dumps({"answer": "You last talked about the weekend plans in your two most recent conversations: "
                                   "a walk on Saturday morning, then lunch nearby.", "cited": read[:2]}), run)).fetchone()[0]
        end_run(run)
        conn.execute(
            """INSERT INTO questions (question, person_id, finding_id, read_session_ids, asked_at)
               VALUES ('When did we last make weekend plans?', %s, %s, %s, now() - interval '3 minutes')""",
            (mei, answer, read))
        waiting = conn.execute(
            """INSERT INTO jobs (queue, type, scope, dedupe_key, priority) VALUES ('gpu', 'ask', '{"question_id": 2}',
               'ask|{"question_id": 2}', 25) RETURNING id""").fetchone()[0]
        conn.execute("INSERT INTO questions (question, job_id) VALUES ('Who recommended a recipe this year?', %s)",
                     (waiting,))

        # Last night's backup (#4), as the backup service records it.
        conn.execute("""INSERT INTO backups (status, started_at, finished_at, file, bytes)
                        VALUES ('done', now() - interval '6 hours 4 minutes', now() - interval '6 hours',
                                'tealeaves-demo.dump.age', 1288490189)""")

        # Saved finds (#132, #138): two ordinary words a check took for names, and a made-up name it got right.
        from tealeaves.privacy.anonymiser import Anonymiser
        finder = Anonymiser(conn, cfg.Config.load(conn))
        for value, kind, source in (("kettle", "place", "presidio"), ("creative", "person", "name_model"),
                                    ("Quillon", "person", "presidio")):
            finder.token_for(kind, value, source)

        from tealeaves import regression  # the second count checked against the pinned first, as a speed-up would be
        regression.save(conn, regression.check(conn, "1", "2"))

        # The analysis log (#9): a question answered after the second count, and one still waiting for its finding.
        from tealeaves import analysis_log
        first = analysis_log.add(conn, "Does counting with the faster code give the same figures?",
                                 "The same figures to the last digit: only the order of the work changed.", 1)
        analysis_log.record_finding(conn, first, "Every figure matched run 1 within its tolerance (run 2's check).", 2)
        conn.execute("UPDATE analysis_log SET created_at = now() - interval '3 days', "
                     "found_at = now() - interval '2 days' WHERE id = %s", (first,))
        analysis_log.add(conn, "Do the people Claude rates as warmer also get longer replies from you?",
                         "A weak link at most, a rank correlation under 0.3: reply length follows the topic more "
                         "than the person.")
        conn.commit()
        return {"people": {n: p for n, (p, _) in people.items()},
                "chat": people["Mei Ling Tan"][1],
                "pinned_run": conn.execute("SELECT min(id) FROM analysis_runs WHERE pinned").fetchone()[0],
                "conversation": read[0],
                "checks": {"yours": yours, "polite": polite, "events": events, "model": model, "short": short, "traits": traits,
                           "reviewer": reviewer}}


if __name__ == "__main__":
    print(json.dumps(seed(), default=str))
