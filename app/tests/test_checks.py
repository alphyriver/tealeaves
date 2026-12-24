"""Checks (#50): Claude's blind pairs and labels on the Checks page. Making batches (shuffled pairs, conversations of
six or more messages), Claude's answers, results (the rule's verdict and its chance line, conversation averages),
the pages (only Claude's checks, #39: your own labels from before stay unlisted), Forget, and the Grafana role's
lack of access.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
T0 = datetime(2026, 11, 1, 10, tzinfo=timezone.utc)


# ---------------------------------------------------------------- no database

def test_language_tells_english_singlish_and_chinese_apart():
    from tealeaves.analysis.text import language
    assert language("see you at dinner tonight") == "english"
    assert language("can lah, see you later") == "singlish"
    assert language("ok ah") == "english"  # "ah" alone is too common to count
    assert language("我们明天去吃饭 ok") == "chinese"
    assert language("") == "english" and language(None) == "english"


def test_chance_needed_and_their_words():
    from tealeaves import checks
    assert checks.chance_at_least(0, 5) == 1.0 and checks.chance_at_least(3, 0) == 1.0
    assert checks.chance_at_least(5, 5) == 1 / 32
    assert checks.chance_at_least(17, 23) == pytest.approx(0.01734, abs=1e-4)
    assert checks.needed(0.74, 23) == 17 and checks.needed(0.74, 20) == 15 and checks.needed(0.5, 0) == 1
    assert checks.chance_words(0.6) == "more often than not"
    assert checks.chance_words(1 / 57.7) == "about 1 in 58"
    assert checks.chance_words(1 / 1234.4) == "about 1 in 1,234"


def test_summary_text_and_unit_words():
    from tealeaves import checks
    assert checks.summary_text({"summary": " planned dinner ", "mood": "warm", "topics": ["food", 3]}) == \
        "planned dinner Mood: warm. Topics: food, 3."
    assert checks.summary_text({"summary": "just this"}) == "just this"
    assert checks.summary_text({}) == ""
    assert checks.unit_words({"done": 3, "total": 1200, "unit": "conversations", "kind": "session_labels"}) == \
        "3 of 1,200 conversations labelled"
    assert checks.unit_words({"done": 0, "total": 6, "unit": "pairs", "kind": "pairs"}) == "0 of 6 pairs judged"


# ---------------------------------------------------------------- helpers

def _people(conn):
    from tealeaves import config as cfg
    me = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Test Owner', true) RETURNING id").fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    ana = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana Example', true) RETURNING id").fetchone()[0]
    ben = conn.execute("INSERT INTO persons (display_name) VALUES ('Ben Sample') RETURNING id").fetchone()[0]
    return me, ana, ben


def _chat(conn, pid, key, **flags):
    cols = ", ".join(["platform", "platform_chat_id", "kind", "counterpart_person_id", *flags])
    vals = ["telegram", key, "direct", pid, *flags.values()]
    return conn.execute(f"INSERT INTO chats ({cols}) VALUES ({', '.join(['%s'] * len(vals))}) RETURNING id",
                        vals).fetchone()[0]


def _msg(conn, chat, me, other, i, body, is_me=True, at=None, media=None):
    from tealeaves.importers.common import word_count
    return conn.execute(
        """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body, word_count,
                                 media_type) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (chat, f"{chat}-{i}", me if is_me else other, is_me, at or T0 + timedelta(minutes=i), body,
         word_count(body), media)).fetchone()[0]


def _session(conn, chat, ids, start):
    return conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, %s, 1, 'h') RETURNING id""",
        (chat, start, start + timedelta(minutes=len(ids)), ids[0], ids[-1], len(ids))).fetchone()[0]


def _archive(conn):
    """Ana (tracked) and Ben each have a direct chat; a group chat and an excluded chat must never be sampled."""
    me, ana, ben = _people(conn)
    a, b = _chat(conn, ana, "a"), _chat(conn, ben, "b")
    excluded = _chat(conn, ben, "x", excluded=True)
    # mine at even positions (one in each language, then a photo), theirs at odd ones
    bodies = ["see you at dinner later tonight", "ok", "can lah see you there", "thanks so much for the help today",
              "我们明天一起去吃饭吧", "ok", None]
    i = 0
    sessions = []
    for chat, other in ((a, ana), (b, ben)):
        for s in range(2):
            start = T0 + timedelta(days=s, hours=chat)
            ids = []
            for k in range(7):
                i += 1
                ids.append(_msg(conn, chat, me, other, i, bodies[k % len(bodies)], is_me=k % 2 == 0,
                                at=start + timedelta(minutes=k)))
            sessions.append(_session(conn, chat, ids, start))
    i += 1
    _msg(conn, chat, me, other, i, "joined the group", at=T0 + timedelta(days=9), media="service")
    short = [_msg(conn, b, me, ben, 900 + k, "a quick short line here") for k in range(2)]
    _session(conn, b, short, T0 + timedelta(days=20))
    x = [_msg(conn, excluded, me, ben, 950 + k, "never sample this line please") for k in range(7)]
    _session(conn, excluded, x, T0 + timedelta(days=21))
    conn.commit()
    return {"me": me, "ana": ana, "ben": ben, "chats": (a, b, excluded), "sessions": sessions, "excluded": x}


def _first_open(conn, bid):
    row = conn.execute("SELECT id FROM check_items WHERE batch_id = %s AND answered_at IS NULL ORDER BY position LIMIT 1",
                       (bid,)).fetchone()
    return row[0] if row else None


def _review(conn, bid, value, model="reviewer-test"):
    """Claude's answer to the next open item of a batch, as check_jobs.submit stores it."""
    from tealeaves import checks
    iid = _first_open(conn, bid)
    checks.record_reviewer(conn, bid, iid, value, model, "test.v1", None)
    return iid


def _judge(conn, bid, pick):
    return _review(conn, bid, {"pick": pick, "orders": [pick, pick] if pick != "same" else ["a", "b"]})


def _pairs(n=4):
    return [{"subject": f"conversation {k}", "text_a": f"A{k}", "text_b": f"B{k}", "session_id": None}
            for k in range(n)]


# ---------------------------------------------------------------- making and answering pairs

@needs_db
def test_pairs_are_shuffled_and_judged_by_the_reviewer(conn):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "Model comparison: 4 conversations", "Which summary is truer?",
                              {"a": {"label": "model-a"}, "b": {"label": "model-b"}}, _pairs(), seed=3)
    batch = checks.get_batch(conn, bid)
    assert batch["reviewer"] and batch["title"] == "Model comparison: 4 conversations (the reviewing model's labels)"
    rows = conn.execute("SELECT position, subject, a_first FROM check_items WHERE batch_id = %s ORDER BY position",
                        (bid,)).fetchall()
    assert [r[0] for r in rows] == [1, 2, 3, 4]
    assert {r[1] for r in rows} == {f"conversation {k}" for k in range(4)}
    assert [r[1] for r in rows] != [f"conversation {k}" for k in range(4)] or len({r[2] for r in rows}) == 2
    for pick in ("a", "b", "same", "a"):
        _judge(conn, bid, pick)
    stored = [r[0]["pick"] for r in conn.execute(
        "SELECT answer FROM check_items WHERE batch_id = %s ORDER BY position", (bid,)).fetchall()]
    assert stored == ["a", "b", "same", "a"]
    assert conn.execute("SELECT DISTINCT labelled_by FROM check_items WHERE batch_id = %s", (bid,)).fetchall() == \
        [("reviewer",)]
    batch = checks.get_batch(conn, bid)
    assert batch["finished"] and batch["finished_at"] is not None and _first_open(conn, bid) is None
    res = checks.pair_result(conn, batch)
    assert res["a"] == 2 and res["b"] == 1 and res["same"] == 1 and "verdict" not in res  # no rule, no verdict


@needs_db
def test_nothing_to_judge_or_find_is_refused(conn):
    from tealeaves import checks
    with pytest.raises(checks.CheckError, match="no pairs"):
        checks.create_pairs(conn, "model", "t", "q", {}, [])
    assert checks.get_batch(conn, 999) is None
    with pytest.raises(checks.CheckError, match="six messages or more"):
        checks.create_session_batch(conn)
    assert not hasattr(checks, "answer") and not hasattr(checks, "create_sentiment_batch")  # gone with #39


@needs_db
def test_pair_result_follows_the_rule(conn):
    from tealeaves import checks
    rule = {"side": "a", "share": 0.74, "min_decided": 15, "max_ties": 8}
    bid = checks.create_pairs(conn, "events", "Life events", "q", {}, _pairs(23), rule=rule, seed=1)

    def answer_with(picks, batch=bid):
        conn.execute("UPDATE check_items SET answer = NULL, answered_at = NULL WHERE batch_id = %s", (batch,))
        ids = [r[0] for r in conn.execute("SELECT id FROM check_items WHERE batch_id = %s ORDER BY id", (batch,))]
        for iid, pick in zip(ids, picks):
            conn.execute("UPDATE check_items SET answer = jsonb_build_object('pick', %s::text), answered_at = now() "
                         "WHERE id = %s", (pick, iid))
        return checks.pair_result(conn, checks.get_batch(conn, batch))

    met = answer_with(["a"] * 17 + ["b"] * 6)
    assert (met["wins"], met["needed"], met["passed"], met["verdict"]) == (17, 17, True, "the rule is met")
    assert met["chance"] == "about 1 in 58" and met["share"] == pytest.approx(17 / 23)
    missed = answer_with(["a"] * 16 + ["b"] * 7)
    assert (missed["passed"], missed["verdict"]) == (False, "the rule is not met")
    ties = answer_with(["a"] * 14 + ["same"] * 9)
    assert ties["passed"] is False and ties["verdict"].startswith("no clear difference")
    few = answer_with(["a"] * 14 + ["same"] * 8)
    assert few["passed"] is False and few["verdict"] == "too few pairs told apart to decide"
    nothing = answer_with([])
    assert nothing["share"] is None and nothing["decided"] == 0
    b_side = checks.create_pairs(conn, "events", "t", "q", {}, _pairs(2), rule={"side": "b"})
    res = answer_with(["same", "same"], b_side)
    assert res["wins"] == 0 and res["passed"] is False and res["needed"] == 1


# ---------------------------------------------------------------- labels

@needs_db
def test_session_batch_picks_long_conversations_and_averages_reviewers_counts(conn):
    from tealeaves import checks
    arch = _archive(conn)
    bid = checks.create_session_batch(conn, n=3, seed=5)
    batch = checks.get_batch(conn, bid)
    assert batch["reviewer"] and batch["title"] == "The reviewing model's labels: 3 conversations"
    rows = conn.execute("SELECT session_id, subject, person_ids FROM check_items WHERE batch_id = %s",
                        (bid,)).fetchall()
    assert len(rows) == 3 and {r[0] for r in rows} <= set(arch["sessions"])
    assert arch["excluded"] and not ({r[0] for r in rows} - set(arch["sessions"]))  # never the excluded chat
    # Ana is tracked, so both her conversations come first
    assert sum(1 for r in rows if r[2] == [arch["ana"]]) == 2
    assert all(r[1].startswith("a conversation with ") and "Nov 2026" in r[1] for r in rows)
    zero = {"follow_up_questions_me": 0, "follow_up_questions_them": 0, "self_disclosure_me": 0,
            "self_disclosure_them": 0, "disagreement": False}
    _review(conn, bid, {**zero, "follow_up_questions_me": 2, "follow_up_questions_them": 1, "disagreement": True})
    _review(conn, bid, zero)
    res = checks.label_result(conn, checks.get_batch(conn, bid))
    assert res["means"]["follow_up_questions_me"] == 1 and res["disagreements"] == 1
    empty = checks.create_pairs(conn, "x", "t", "q", {}, _pairs(1))
    conn.execute("UPDATE check_batches SET kind = 'session_labels' WHERE id = %s", (empty,))
    assert checks.label_result(conn, checks.get_batch(conn, empty))["means"]["self_disclosure_me"] is None


# ---------------------------------------------------------------- privacy

@needs_db
def test_forget_removes_every_item_showing_the_person_and_grafana_cannot_read_checks(conn):
    from tealeaves import checks
    from tealeaves.privacy import forget
    arch = _archive(conn)
    checks.create_session_batch(conn, n=4, seed=1, labeller="you")  # your own labels from before #39 go too
    checks.create_session_batch(conn, n=4, seed=1)
    checks.create_pairs(conn, "model", "t", "q", {}, [{"subject": "s", "text_a": "a", "text_b": "b",
                                                      "person_ids": [arch["ben"]]}])
    before = conn.execute("SELECT count(*) FROM check_items WHERE %s = ANY(person_ids)", (arch["ben"],)).fetchone()[0]
    assert before >= 3
    forget.forget(conn, arch["ben"])
    assert conn.execute("SELECT count(*) FROM check_items WHERE %s = ANY(person_ids)",
                        (arch["ben"],)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM check_items WHERE %s = ANY(person_ids)",
                        (arch["ana"],)).fetchone()[0] > 0
    for table in ("check_batches", "check_items"):
        assert conn.execute("SELECT has_table_privilege('grafana_ro', %s, 'SELECT')", (table,)).fetchone()[0] is False


# ---------------------------------------------------------------- pages

@pytest.fixture()
def client(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


@needs_db
def test_empty_checks_page_says_what_outside_hasnt_started(client):
    page = client.get("/checks").text
    assert "<h1>Checks</h1>" in page and "The reviewing model checks the local model" in page
    for what in ("The reviewing model's labels: 50 conversations", "The reviewing model's labels: 100 short conversations",
                 "The reviewing model's labels: traits of the people described", "The reviewing model's labels: politeness in 40 conversations"):
        assert what in page
    assert page.count("It starts once labelling by the reviewing model is switched on.") == 4
    assert 'href="/settings/privacy#work">Switch it on in Settings</a>' in page
    assert "tealeaves model-bakeoff" in page
    assert "/checks/start" not in page and "<form" not in page.split("<main", 1)[-1].split("</main>")[0]
    assert "label your own" not in page.lower() and "your label is used" not in page
    assert client.post("/checks/start/sentiment", follow_redirects=False).status_code in (404, 405)
    r = client.get("/checks/999", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/checks?error=No+such+check."


@needs_db
def test_your_own_labels_from_before_are_kept_but_not_listed_or_answerable(conn, client):
    from tealeaves import checks
    _archive(conn)
    yours = checks.create_session_batch(conn, n=2, seed=1, labeller="you")
    iid = _first_open(conn, yours)
    conn.execute("UPDATE check_items SET answer = '{}', answered_at = now(), labelled_by = 'you' WHERE id = %s", (iid,))
    reviewer = checks.create_session_batch(conn, n=2, seed=2)
    conn.commit()
    assert [b["id"] for b in checks.batches(conn)] == [reviewer]
    page = client.get("/checks").text
    assert "The reviewing model&#39;s labels: 2 conversations" in page and "Your labels" not in page
    assert "The reviewing model's labels: 50 conversations" not in page  # Claude has a batch of that kind
    assert '<span class="count">' not in client.get("/").text.split("/checks", 1)[1].split("</li>", 1)[0]
    r = client.get(f"/checks/{yours}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/checks?error=")
    assert "which tealeaves no longer uses" in client.get(r.headers["location"]).text
    assert client.post(f"/checks/{yours}/items/{_first_open(conn, yours)}", data={},
                       follow_redirects=False).status_code in (404, 405)
    assert conn.execute("SELECT count(*) FROM check_items WHERE batch_id = %s AND answered_at IS NOT NULL",
                        (yours,)).fetchone()[0] == 1  # kept, until you delete it on the Privacy page


@needs_db
def test_finished_pairs_show_which_side_was_which(conn, client):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "Model comparison: 2 conversations", "Which summary is truer?",
                              {"a": {"label": "model-a"}, "b": {"label": "model-b"}}, _pairs(2),
                              rule={"note": "Model B is the candidate."}, seed=4)
    conn.commit()
    page = client.get(f"/checks/{bid}").text
    assert "0 of 2 pairs judged" in page and "model-a" not in page and "model-b" not in page
    for _ in range(2):
        _judge(conn, bid, "a")
    conn.commit()
    page = client.get(f"/checks/{bid}").text
    assert "model-a" in page and "model-b" in page and "2 of 2 pairs judged" in page
    assert "Model B is the candidate." in page and "reviewer-test" in page


@needs_db
def test_finished_pairs_list_every_pair_with_each_version_named(conn, client):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "Model comparison: 3 conversations", "Which summary is truer?",
                              {"a": {"label": "model-a"}, "b": {"label": "model-b"}}, _pairs(3), seed=7)
    conn.commit()
    for pick in ("a", "b", "same"):
        conn.commit()
        assert "Show every pair" not in client.get(f"/checks/{bid}").text  # nothing named while pairs are left
        _judge(conn, bid, pick)
    conn.commit()
    pairs = checks.judged_pairs(conn, bid)
    assert [p["position"] for p in pairs] == [1, 2, 3]
    assert sorted(p["a"] for p in pairs) == ["A0", "A1", "A2"] and sorted(p["b"] for p in pairs) == ["B0", "B1", "B2"]
    assert [p["pick"] for p in pairs] == ["a", "b", "same"]
    page = client.get(f"/checks/{bid}").text
    assert "Show every pair, with each version named (3)" in page
    for p in pairs:
        assert f"Pair {p['position']}: {p['subject']}" in page and p["a"] in page and p["b"] in page
    assert page.count("(picked)") == 2 and "About the same" in page
    assert "Picked: model-a" in page and "Picked: model-b" in page
