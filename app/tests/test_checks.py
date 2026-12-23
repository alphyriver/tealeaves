"""Checks (#50): blind pairs and hand labels on the Checks page. Making batches (shuffled pairs, messages spread
across languages, conversations of six or more messages), answering (which shown side maps to which version,
bad answers refused), results (the rule's verdict and its chance line, labels by language, conversation
averages), the pages, Forget, and the Grafana role's lack of access.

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
    assert checks.unit_words({"done": 3, "total": 1200, "unit": "messages", "kind": "sentiment"}) == \
        "3 of 1,200 messages labelled"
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


def _pairs(n=4):
    return [{"subject": f"conversation {k}", "text_a": f"A{k}", "text_b": f"B{k}", "session_id": None}
            for k in range(n)]


# ---------------------------------------------------------------- making and answering pairs

@needs_db
def test_pairs_are_shuffled_and_each_answer_maps_back_to_its_version(conn):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "Model comparison: 4 conversations", "Which summary is truer?",
                              {"a": {"label": "model-a"}, "b": {"label": "model-b"}}, _pairs(), seed=3)
    rows = conn.execute("SELECT position, subject, a_first FROM check_items WHERE batch_id = %s ORDER BY position",
                        (bid,)).fetchall()
    assert [r[0] for r in rows] == [1, 2, 3, 4]
    assert {r[1] for r in rows} == {f"conversation {k}" for k in range(4)}
    assert [r[1] for r in rows] != [f"conversation {k}" for k in range(4)] or len({r[2] for r in rows}) == 2
    picks = []
    for shown in ("first", "second", "same", "first"):
        item = checks.next_item(conn, bid)
        a_first = conn.execute("SELECT a_first FROM check_items WHERE id = %s", (item["id"],)).fetchone()[0]
        k = item["subject"].split()[-1]
        assert item["shown"] == ([f"A{k}", f"B{k}"] if a_first else [f"B{k}", f"A{k}"])
        checks.answer(conn, bid, item["id"], {"pick": shown, "note": "  close call  " if shown == "same" else ""})
        picked = item["shown"][0] if shown == "first" else item["shown"][1]
        picks.append("same" if shown == "same" else picked[0].lower())
    stored = [r[0]["pick"] for r in conn.execute(
        "SELECT answer FROM check_items WHERE batch_id = %s ORDER BY answered_at, id", (bid,)).fetchall()]
    assert stored == picks
    assert conn.execute("SELECT note FROM check_items WHERE answer->>'pick' = 'same'").fetchone()[0] == "close call"
    batch = checks.get_batch(conn, bid)
    assert batch["finished"] and batch["finished_at"] is not None and checks.next_item(conn, bid) is None
    res = checks.pair_result(conn, batch)
    assert res["a"] + res["b"] == 3 and res["same"] == 1 and "verdict" not in res  # no rule, no verdict


@needs_db
def test_bad_answers_are_refused(conn):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "t", "q", {}, _pairs(1))
    other = checks.create_pairs(conn, "model", "t", "q", {}, _pairs(1))
    iid = checks.next_item(conn, bid)["id"]
    with pytest.raises(checks.CheckError, match="pick Version A"):
        checks.answer(conn, bid, iid, {"pick": "both"})
    with pytest.raises(checks.CheckError, match="no such item"):
        checks.answer(conn, other, iid, {"pick": "first"})
    with pytest.raises(checks.CheckError, match="no pairs"):
        checks.create_pairs(conn, "model", "t", "q", {}, [])
    assert checks.get_batch(conn, 999) is None
    assert checks.get_batch(conn, bid)["finished_at"] is None


@needs_db
def test_pair_result_follows_the_rule(conn):
    from tealeaves import checks
    rule = {"side": "a", "share": 0.74, "min_decided": 15, "max_ties": 8}
    bid = checks.create_pairs(conn, "events", "Life events", "q", {}, _pairs(23), rule=rule, seed=1)

    def answer_with(picks):
        conn.execute("UPDATE check_items SET answer = NULL, answered_at = NULL WHERE batch_id = %s", (bid,))
        ids = [r[0] for r in conn.execute("SELECT id FROM check_items WHERE batch_id = %s ORDER BY id", (bid,))]
        for iid, pick in zip(ids, picks):
            conn.execute("UPDATE check_items SET answer = jsonb_build_object('pick', %s::text), answered_at = now() "
                         "WHERE id = %s", (pick, iid))
        return checks.pair_result(conn, checks.get_batch(conn, bid))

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
    for item_id in [r[0] for r in conn.execute("SELECT id FROM check_items WHERE batch_id = %s", (b_side,))]:
        checks.answer(conn, b_side, item_id, {"pick": "same"})
    res = checks.pair_result(conn, checks.get_batch(conn, b_side))
    assert res["wins"] == 0 and res["passed"] is False and res["needed"] == 1


# ---------------------------------------------------------------- labels

@needs_db
def test_sentiment_batch_samples_my_messages_across_languages(conn):
    from tealeaves import checks
    arch = _archive(conn)
    bid = checks.create_sentiment_batch(conn, n=6, seed=2)
    rows = conn.execute(
        """SELECT i.language, i.subject, i.person_ids, m.body, m.is_me, m.chat_id FROM check_items i
           JOIN messages m ON m.id = i.message_id WHERE i.batch_id = %s ORDER BY i.position""", (bid,)).fetchall()
    assert len(rows) == 6 and all(r[4] for r in rows)
    assert {r[0] for r in rows} == {"english", "singlish", "chinese"}
    assert all(r[3] and r[3] != "ok" for r in rows)
    assert arch["chats"][2] not in {r[5] for r in rows}  # the excluded chat
    assert {r[1] for r in rows} <= {"to Ana Example", "to Ben Sample"}
    assert all(len(r[2]) == 1 for r in rows)
    assert checks.get_batch(conn, bid)["title"] == "Your labels: 6 messages"
    item = checks.next_item(conn, bid)
    assert item["message"]["text"] and "shown" not in item and "lines" not in item
    assert len(item["context"]) <= checks.CONTEXT_MESSAGES
    # earliest first, and media shown as a placeholder
    if len(item["context"]) > 1:
        assert all(c["text"] for c in item["context"])
    with pytest.raises(checks.CheckError, match="pick one of the labels"):
        checks.answer(conn, bid, item["id"], {"label": "angry"})
    checks.answer(conn, bid, item["id"], {"label": "positive"})
    res = checks.label_result(conn, checks.get_batch(conn, bid))
    assert sum(sum(v.values()) for v in res["by_language"].values()) == 1
    assert res["by_language"][item["language"]] == {"positive": 1}
    assert checks.started_label_batches(conn) == {"sentiment"}


@needs_db
def test_message_context_shows_media_and_skips_service_lines(conn):
    from tealeaves import checks
    me, ana, _ben = _people(conn)
    chat = _chat(conn, ana, "c")
    _msg(conn, chat, me, ana, 1, None, is_me=False, media="photo")
    _msg(conn, chat, me, ana, 2, "joined", media="service")
    _msg(conn, chat, me, ana, 3, "that looks lovely, where was it")
    conn.commit()
    bid = checks.create_sentiment_batch(conn, n=5)
    item = checks.next_item(conn, bid)
    assert item["message"]["text"] == "that looks lovely, where was it"
    assert item["context"] == [{"me": False, "who": "Ana Example", "text": "<photo>"}]


@needs_db
def test_nothing_to_label_says_so(conn):
    from tealeaves import checks
    with pytest.raises(checks.CheckError, match="import a one-to-one chat first"):
        checks.create_sentiment_batch(conn)
    with pytest.raises(checks.CheckError, match="six messages or more"):
        checks.create_session_batch(conn)


@needs_db
def test_session_batch_picks_long_conversations_and_records_counts(conn):
    from tealeaves import checks
    arch = _archive(conn)
    bid = checks.create_session_batch(conn, n=3, seed=5)
    rows = conn.execute("SELECT session_id, subject, person_ids FROM check_items WHERE batch_id = %s",
                        (bid,)).fetchall()
    assert len(rows) == 3 and {r[0] for r in rows} <= set(arch["sessions"])
    # Ana is tracked, so both her conversations come first
    assert sum(1 for r in rows if r[2] == [arch["ana"]]) == 2
    assert all(r[1].startswith("a conversation with ") and "Nov 2026" in r[1] for r in rows)
    item = checks.next_item(conn, bid)
    assert len(item["lines"]) == 7 and "shown" not in item and "message" not in item
    assert item["lines"][0]["text"] and isinstance(item["lines"][0]["me"], bool)
    assert any(line["text"] == "<media>" for line in item["lines"])
    for bad in ({"follow_up_questions_me": "x"}, {"self_disclosure_them": "100"}, {"self_disclosure_me": "-1"}):
        with pytest.raises(checks.CheckError, match="whole number from 0 to 99"):
            checks.answer(conn, bid, item["id"], bad)
    checks.answer(conn, bid, item["id"], {"follow_up_questions_me": "2", "follow_up_questions_them": " 1 ",
                                          "self_disclosure_me": "", "disagreement": "yes"})
    second = checks.next_item(conn, bid)
    checks.answer(conn, bid, second["id"], {"follow_up_questions_me": "0"})
    stored = conn.execute("SELECT answer FROM check_items WHERE id = %s", (item["id"],)).fetchone()[0]
    assert stored == {"follow_up_questions_me": 2, "follow_up_questions_them": 1, "self_disclosure_me": 0,
                      "self_disclosure_them": 0, "disagreement": True}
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
    checks.create_sentiment_batch(conn, n=6, seed=1)
    checks.create_session_batch(conn, n=4, seed=1)
    checks.create_pairs(conn, "model", "t", "q", {}, [{"subject": "s", "text_a": "a", "text_b": "b",
                                                      "person_ids": [arch["ben"]]}])
    before = conn.execute("SELECT count(*) FROM check_items WHERE %s = ANY(person_ids)", (arch["ben"],)).fetchone()[0]
    assert before >= 2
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
def test_empty_checks_page_offers_to_start_labels(client):
    page = client.get("/checks").text
    assert "<h1>Checks</h1>" in page and "Start" in page
    assert 'action="/checks/start/sentiment"' in page and 'action="/checks/start/session_labels"' in page
    assert "tealeaves model-bakeoff" in page
    r = client.post("/checks/start/sentiment", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/checks?error=")
    assert "import a one-to-one chat first" in client.get(r.headers["location"]).text
    r = client.post("/checks/start/nonsense", follow_redirects=False)
    assert r.headers["location"] == "/checks?error=No+such+kind+of+check."
    r = client.get("/checks/999", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/checks?error=No+such+check."


@needs_db
def test_labelling_on_the_page_keeps_its_place(conn, client):
    from tealeaves import db
    _archive(conn)
    r = client.post("/checks/start/session_labels", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/checks/")
    bid = int(r.headers["location"].rsplit("/", 1)[1])
    again = client.post("/checks/start/session_labels", follow_redirects=False)
    assert again.headers["location"] == "/checks?error=Those+labels+are+already+started."
    page = client.get("/checks").text  # the unfinished batch opens where it stopped
    assert "0 of 4 conversations labelled" in page and "Follow-up questions you asked" in page
    assert '<span>Checks</span><span class="count">4 to do</span>' in client.get("/").text
    with db.tx() as c2:
        from tealeaves import checks
        iid = checks.next_item(c2, bid)["id"]
    bad = client.post(f"/checks/{bid}/items/{iid}", data={"follow_up_questions_me": "lots"}, follow_redirects=False)
    assert bad.headers["location"].startswith(f"/checks/{bid}?error=each+count")
    assert "each count is a whole number" in client.get(bad.headers["location"]).text
    ok = client.post(f"/checks/{bid}/items/{iid}", data={"follow_up_questions_me": "1"}, follow_redirects=False)
    assert ok.headers["location"] == f"/checks/{bid}"
    page = client.get(f"/checks/{bid}").text
    assert "1 of 4 conversations labelled" in page
    client.post("/checks/start/sentiment")
    listing = client.get(f"/checks/{bid}").text
    assert "Your labels: 4 conversations" in listing and "messages" in listing


@needs_db
def test_finished_pairs_show_which_side_was_which(conn, client):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "Model comparison: 2 conversations", "Which summary is truer?",
                              {"a": {"label": "model-a"}, "b": {"label": "model-b"}}, _pairs(2),
                              rule={"note": "Model B is the candidate."}, seed=4)
    conn.commit()
    page = client.get(f"/checks/{bid}").text
    assert "Which summary is truer?" in page and "model-a" not in page and "model-b" not in page
    for _ in range(2):
        item = checks.next_item(conn, bid)
        client.post(f"/checks/{bid}/items/{item['id']}", data={"pick": "first"})
        conn.rollback()
    page = client.get(f"/checks/{bid}").text
    assert "model-a" in page and "model-b" in page and "2 of 2 pairs judged" in page
    assert "Model B is the candidate." in page


@needs_db
def test_finished_pairs_list_every_pair_with_each_version_named(conn, client):
    from tealeaves import checks
    bid = checks.create_pairs(conn, "model", "Model comparison: 3 conversations", "Which summary is truer?",
                              {"a": {"label": "model-a"}, "b": {"label": "model-b"}}, _pairs(3), seed=7)
    conn.commit()
    picks = ["first", "second", "same"]
    for k, shown in enumerate(picks):
        page = client.get(f"/checks/{bid}").text
        assert "Show every pair" not in page  # nothing is named while pairs are still to judge
        item = checks.next_item(conn, bid)
        client.post(f"/checks/{bid}/items/{item['id']}", data={"pick": shown, "note": "close call" if k == 2 else ""})
        conn.rollback()
    pairs = checks.judged_pairs(conn, bid)
    assert [p["position"] for p in pairs] == [1, 2, 3]
    assert sorted(p["a"] for p in pairs) == ["A0", "A1", "A2"] and sorted(p["b"] for p in pairs) == ["B0", "B1", "B2"]
    assert pairs[2]["pick"] == "same" and pairs[2]["note"] == "close call"
    assert {p["pick"] for p in pairs[:2]} <= {"a", "b"}
    page = client.get(f"/checks/{bid}").text
    assert "Show every pair, with each version named (3)" in page
    for p in pairs:
        assert f"Pair {p['position']}: {p['subject']}" in page and p["a"] in page and p["b"] in page
    assert page.count("(picked)") == 2 and "About the same. Note: close call" in page
    picked = [p for p in pairs if p["pick"] in ("a", "b")]
    assert all(f"Picked: model-{p['pick']}" in page for p in picked)
