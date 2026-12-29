"""Rollups (tealeaves.analysis.stats.rebuild_rollups) checked figure by figure on a small hand-made history.

Two conversations with Ana a day apart (one started by you, one by her), each message scored for sentiment,
plus a chat with an excluded person, a group chat where that person also writes, a chat holding only a
service message and an empty session. The test works out the expected counts, ratios, reply times and
style matching by hand and compares them with metric_rollups; it also checks the self-disclosure rates read
from session summaries, the history kept between runs (and pinned runs), and the small helpers.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
import statistics
from datetime import date, datetime, timedelta, timezone

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

SGT = timezone(timedelta(hours=8))
D1 = datetime(2026, 6, 10, 11, 0, tzinfo=SGT)   # a Wednesday
D2 = datetime(2026, 6, 11, 20, 0, tzinfo=SGT)
WEEK, MONTH, QUARTER = date(2026, 6, 8), date(2026, 6, 1), date(2026, 4, 1)

# (minutes after the start of the conversation, from me?, text, sentiment, label)
S1 = [(0, True, "I think we should go to the beach with you and the dog today", 0.5, "positive"),
      (1, True, "are you free?", 0.0, "neutral"),
      (5, False, "yes I am free and we can go to the beach after lunch with the dog 😀", 0.8, "positive"),
      (20, True, "great please bring the snacks for us and the dog lol", 0.6, "positive")]
S2 = [(0, False, "hello are you there? I have a question about the trip", 0.1, "neutral"),
      (10, True, "yes I am here and I can answer it for you now", 0.4, "positive"),
      (11, True, "what is it?", 0.0, "neutral"),
      (30, False, "never mind it is not important at all", -0.6, "negative")]


def _msgs(convs, other_id, other_name):
    from tealeaves.importers.common import ParsedMessage
    out = []
    for start, conv in convs:
        for minute, mine, text, *_ in conv:
            out.append(ParsedMessage(platform_message_id=str(len(out) + 1),
                                     sent_at=(start + timedelta(minutes=minute)).astimezone(timezone.utc),
                                     sender_platform_id="user1" if mine else other_id,
                                     sender_name="Me" if mine else other_name, body=text))
    return out


def _seed(conn):
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    ana = ParsedChat("ana", "direct", "Ana", 2, "api", "user10", "Ana", _msgs([(D1, S1), (D2, S2)], "user10", "Ana"))
    bo = ParsedChat("bo", "direct", "Bo", 2, "api", "user20", "Bo",
                    _msgs([(D1, [(0, False, "hi there from bo", 0, "neutral"), (2, True, "hi bo", 0, "neutral")])],
                          "user20", "Bo"))
    group = ParsedChat("grp", "group", "Hiking", 4, "api", messages=[
        ParsedMessage("1", D1.astimezone(timezone.utc), "user30", "Cy", "who is coming on sunday?"),
        ParsedMessage("2", (D1 + timedelta(minutes=1)).astimezone(timezone.utc), "user20", "Bo", "me me me"),
        ParsedMessage("3", (D1 + timedelta(minutes=2)).astimezone(timezone.utc), "user30", "Cy", "great"),
        ParsedMessage("4", (D1 + timedelta(minutes=3)).astimezone(timezone.utc), "user1", "Me", "count me in")])
    quiet = ParsedChat("quiet", "direct", "Dee", 2, "api", "user40", "Dee", [
        ParsedMessage("1", D1.astimezone(timezone.utc), "user40", "Dee", "Dee joined Telegram", media_type="service")])
    _import(conn, "api", [ana, bo, group, quiet])
    ids = {p: conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = %s", (p,)).fetchone()
           for p in ("ana", "bo", "grp", "quiet")}
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (ids["bo"][1],))
    for chat_id, _ in ids.values():
        build_sessions(conn, chat_id, 3)
    # sentiment for Ana's messages, in order
    scores = [s[3:] for s in S1 + S2]
    mids = [r[0] for r in conn.execute("SELECT id FROM messages WHERE chat_id = %s ORDER BY sent_at", (ids["ana"][0],))]
    for mid, (sent, label) in zip(mids, scores):
        conn.execute("""INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label)
                        VALUES (%s, 'lex', '1', %s, %s)""", (mid, sent, label))
    # an older, less used classifier's scores are ignored
    conn.execute("""INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label)
                    VALUES (%s, 'old', '0', -1, 'negative')""", (mids[0],))
    # a conversation window with no messages in it
    conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                          message_count, gap_hours, content_hash)
                    VALUES (%s, %s, %s, %s, %s, 0, 3, 'empty')""",
                 (ids["ana"][0], D1 - timedelta(days=3), D1 - timedelta(days=3) + timedelta(minutes=5), mids[-1], mids[-1]))
    conn.commit()
    return {k: v for k, v in ids.items()}, mids


def _rollups(conn, run_id=None):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis import stats
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"rollup_history_runs": 1}}))
    res = stats.rebuild_rollups(conn, c, db.me_person_id(conn), run_id=run_id)
    rows = conn.execute("SELECT scope, person_id, period, period_start, metric, value FROM metric_rollups").fetchall()
    return res, {r[:5]: r[5] for r in rows}


@needs_db
def test_counts_turns_and_reply_times_for_a_direct_chat(conn):
    ids, _ = _seed(conn)
    res, r = _rollups(conn)
    ana = ids["ana"][1]
    w = lambda m: r.get(("person", ana, "week", WEEK, m))  # noqa: E731
    assert res["chats"] == 4 and res["rows"] == len(r) and res["stats_version"] == "10"
    assert (w("messages.sent"), w("messages.received")) == (5, 3)
    assert (w("questions.sent"), w("questions.received")) == (2, 1)
    assert w("question_ratio.sent") == pytest.approx(0.4) and w("question_ratio.received") == pytest.approx(1 / 3)
    assert w("emoji.received") == 1 and w("emoji.sent") == 0
    assert w("sessions") == 2 and w("initiation_ratio") == 0.5
    # S1: you twice, then Ana after 4 min, then you after 15 min; S2: Ana, you after 10 min, Ana after 19 min
    assert w("reply_latency_median.sent") == statistics.median([900, 600])
    assert w("reply_latency_median.received") == statistics.median([240, 1140])
    assert (w("turns.sent"), w("turns.received")) == (3, 3)
    assert (w("unanswered.sent"), w("unanswered.received")) == (1, 1)
    assert w("left_unanswered_rate.sent") == pytest.approx(1 / 3)
    assert w("session_length_median") == 4
    assert r[("person", ana, "day", D1.date(), "messages.sent")] == 3
    assert r[("person", ana, "month", MONTH, "active_days")] == 2
    assert r[("person", ana, "quarter", QUARTER, "reply_latency_median.sent")] == 750
    total = w("words.sent") + w("words.received")
    assert w("word_share") == pytest.approx(w("words.sent") / total)
    assert w("formality.sent") == pytest.approx(w("formal.sent") / (w("formal.sent") + w("informal.sent")))


@needs_db
def test_sentiment_uses_the_classifier_with_the_most_scores(conn):
    ids, _ = _seed(conn)
    _, r = _rollups(conn)
    ana = ids["ana"][1]
    w = lambda m: r.get(("person", ana, "week", WEEK, m))  # noqa: E731
    sent = [0.5, 0.0, 0.6, 0.4, 0.0]
    assert w("sentiment_mean.sent") == pytest.approx(statistics.fmean(sent))
    q = statistics.quantiles(sent, n=4)
    assert w("sentiment_p25.sent") == pytest.approx(q[0]) and w("sentiment_p75.sent") == pytest.approx(q[2])
    assert w("sentiment_mean.received") == pytest.approx(statistics.fmean([0.8, 0.1, -0.6]))
    assert w("sentiment_p25.received") is None  # three scores are too few for quartiles
    assert w("sentiment_negative_share.received") == pytest.approx(1 / 3)
    assert w("sentiment_negative_share.sent") == 0
    assert r.get(("person", ana, "day", D1.date(), "sentiment_p25.sent")) is None  # never per day


@needs_db
def test_style_matching_needs_five_words_on_each_side(conn):
    from tealeaves.analysis import stats
    ids, _ = _seed(conn)
    _, r = _rollups(conn)
    ana = ids["ana"][1]
    per_session = []
    for conv in (S1, S2):
        me, them = [stats.features(t) for _m, mine, t, *_ in conv if mine], \
                   [stats.features(t) for _m, mine, t, *_ in conv if not mine]
        fw = lambda fs: {k: sum(f["fw"].get(k, 0) for f in fs) for k in stats.FUNCTION_WORDS}  # noqa: E731
        per_session.append(stats.lsm(fw(me), sum(f["words"] for f in me), fw(them), sum(f["words"] for f in them)))
    assert all(v is not None and 0 < v <= 1 for v in per_session)
    assert r[("person", ana, "week", WEEK, "style_matching")] == pytest.approx(statistics.fmean(per_session))
    assert r[("self_by_person", ana, "all", date(1970, 1, 1), "style_matching")] == pytest.approx(
        statistics.fmean(per_session))
    assert r[("self_by_person", ana, "all", date(1970, 1, 1), "style_matching_diff")] == pytest.approx(0)
    assert stats.lsm({"ppron": 1}, 4, {"ppron": 1}, 10) is None
    assert stats.lsm({"ppron": 2}, 10, {"ppron": 2}, 10) == pytest.approx(1, abs=1e-3)


@needs_db
def test_excluded_people_and_service_messages_stay_out(conn):
    ids, _ = _seed(conn)
    _, r = _rollups(conn)
    bo, quiet = ids["bo"][1], ids["quiet"][1]
    assert not [k for k in r if k[1] in (bo, quiet)]
    # all: Ana's chat plus the group without Bo's message (direct chat with Bo is left out entirely)
    day_all = lambda m: r.get(("all", None, "day", D1.date(), m))  # noqa: E731
    assert day_all("messages.received") == 1 + 2 and day_all("messages.sent") == 3 + 1
    assert r[("all", None, "week", WEEK, "messages.received")] == 3 + 2
    assert r[("all", None, "week", WEEK, "active_contacts")] == 1  # direct chats only
    # group conversations count as conversations but have no turns or reply times
    assert r[("all", None, "week", WEEK, "sessions")] == 3
    assert r[("all", None, "week", WEEK, "turns.sent")] == 3


@needs_db
def test_your_own_style_by_contact_and_over_time(conn):
    from tealeaves import db
    from tealeaves.analysis import stats
    ids, _ = _seed(conn)
    _, r = _rollups(conn)
    me, ana = db.me_person_id(conn), ids["ana"][1]
    mine = [t for _m, m, t, *_ in S1 + S2 if m]
    group_mine = ["count me in"]
    words = sum(stats.features(t)["words"] for t in mine)
    all_words = words + sum(stats.features(t)["words"] for t in group_mine)
    base = date(1970, 1, 1)
    assert r[("self_by_person", ana, "all", base, "messages_sent")] == 5
    assert r[("self_by_person", ana, "all", base, "msg_length")] == pytest.approx(words / 5)
    assert r[("self_by_person", ana, "all", base, "msg_length_diff")] == pytest.approx(words / 5 - all_words / 6)
    assert ("self_by_person", ana, "all", base, "emoji_rate_diff") in r
    assert r[("self_by_person", ana, "all", base, "reply_latency_median")] == 750
    assert r[("self", me, "week", WEEK, "messages.sent")] == 6
    assert r[("self", me, "week", WEEK, "reply_latency_median.sent")] == 750
    assert not [k for k in r if k[0] == "self" and k[2] == "day"]


@needs_db
def test_self_disclosure_and_follow_ups_come_from_session_summaries(conn):
    ids, _ = _seed(conn)
    chat_id, ana = ids["ana"]
    sid = conn.execute("SELECT id FROM sessions WHERE chat_id = %s AND started_at = %s", (chat_id, D1)).fetchone()[0]
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                          payload)
                    VALUES ('summary', 'k', %s, %s, %s, 'local', 'm', 'v1', %s)""",
                 (ana, chat_id, sid, '{"counts": {"self_disclosure_me": 2, "self_disclosure_them": 1, '
                                     '"follow_up_questions_me": 1}}'))
    _, r = _rollups(conn)
    m = lambda scope, metric: r.get((scope, ana, "month", MONTH, metric))  # noqa: E731
    assert m("person", "self_disclosure_rate.sent") == pytest.approx(2 / 3)
    assert m("self_by_person", "self_disclosure_rate") == pytest.approx(2 / 3)
    assert m("person", "self_disclosure_rate.received") == pytest.approx(1 / 1)
    assert m("person", "follow_up_rate.sent") == pytest.approx(1 / 3)
    assert m("person", "follow_up_rate.received") == 0
    assert r[("person", ana, "all", date(1970, 1, 1), "self_disclosure_rate.sent")] == pytest.approx(2 / 3)


LEAVE_OUT = {"chat kept out": "UPDATE chats SET excluded = {} WHERE id = %(chat)s",
             "group or chat skipped": "UPDATE chats SET skipped_reason = CASE WHEN {} THEN 'size' END WHERE id = %(chat)s",
             "person kept out": "UPDATE persons SET excluded = {} WHERE id = %(person)s"}


def _summary(conn, chat_id, pid, started, counts):
    sid = conn.execute("SELECT id FROM sessions WHERE chat_id = %s AND started_at = %s", (chat_id, started)).fetchone()[0]
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                          payload)
                    VALUES ('summary', %s, %s, %s, %s, 'local', 'm', 'v1', %s)""",
                 (f"k{sid}", pid, chat_id, sid, '{"counts": %s}' % counts))


@needs_db
@pytest.mark.parametrize("how", list(LEAVE_OUT))
def test_self_disclosure_leaves_out_what_is_kept_out_and_comes_back(conn, how):
    """#309: like every other figure, and nothing is deleted, so allowing it again gives the same figures."""
    ids, _ = _seed(conn)
    chat_id, ana = ids["ana"]
    _summary(conn, chat_id, ana, D1, '{"self_disclosure_me": 2, "self_disclosure_them": 1, "follow_up_questions_me": 1}')

    def figures():
        _, r = _rollups(conn)
        return {k: v for k, v in r.items() if k[1] == ana and any(w in k[4] for w in ("disclosure", "follow_up", "tie_"))}

    before = figures()
    assert {k[4] for k in before} >= {"self_disclosure_rate.sent", "follow_up_rate.sent"}
    for out in ("true", "false"):
        conn.execute(LEAVE_OUT[how].format(out), {"chat": chat_id, "person": ana})
        assert figures() == ({} if out == "true" else before), out


@needs_db
def test_closeness_reads_self_disclosure_only_from_the_chats_that_count(conn):
    """Two one-to-one chats with the same person (#309): the one kept out adds nothing to the share."""
    from tealeaves.analysis import stats
    ids, _ = _seed(conn)
    chat_id, ana = ids["ana"]
    other = ids["bo"][0]
    conn.execute("UPDATE chats SET counterpart_person_id = %s WHERE id = %s", (ana, other))
    _summary(conn, chat_id, ana, D1, '{"self_disclosure_me": 0}')
    _summary(conn, other, ana, D1, '{"self_disclosure_me": 3}')
    seen = []
    keep = stats.tie_features
    try:
        stats.tie_features = lambda sums, spans, disclosure, tz: seen.append(disclosure.get(ana)) or {}
        stats.tie_rollups(conn, {}, SGT)
        conn.execute("UPDATE chats SET excluded = true WHERE id = %s", (other,))
        stats.tie_rollups(conn, {}, SGT)
    finally:
        stats.tie_features = keep
    assert seen == [(2, 1), (1, 0)]


@needs_db
@pytest.mark.parametrize("how", list(LEAVE_OUT))
def test_your_totals_leave_out_what_is_kept_out_and_come_back(conn, how):
    """The first line of your own page (#309) counts the chats every other figure counts."""
    from tealeaves import db
    from tealeaves.api import figures
    ids, _ = _seed(conn)
    chat_id, ana = ids["ana"]
    me = db.me_person_id(conn)
    mine = conn.execute("SELECT count(*) FROM messages WHERE chat_id = %s AND is_me", (chat_id,)).fetchone()[0]
    before = figures.self_summary(conn, me, D2.date(), timezone.utc)
    conn.execute(LEAVE_OUT[how].format("true"), {"chat": chat_id, "person": ana})
    after = figures.self_summary(conn, me, D2.date(), timezone.utc)
    assert (after["sent"], after["people"]) == (before["sent"] - mine, before["people"] - 1)
    conn.execute(LEAVE_OUT[how].format("false"), {"chat": chat_id, "person": ana})
    assert figures.self_summary(conn, me, D2.date(), timezone.utc) == before


@needs_db
def test_each_rebuild_keeps_the_last_runs_rows_and_pinned_runs(conn):
    """#103: a rebuild writes only the figures that changed, and the history keeps only the old versions of those,
    yet every kept run's figures can still be put back together."""
    from tealeaves import config as cfg
    from tealeaves import regression, runs
    _seed(conn)
    c = cfg.Config(cfg.DEFAULTS)

    def run():
        rid = runs.start(conn, "rollups", c)
        res, r = _rollups(conn, rid)   # rollup_history_runs 1
        runs.finish(conn, rid, "done")
        conn.commit()
        return rid, res, r

    def full(rid):
        return {(k[0], k[1], k[3], k[4], k[5]): v for k, v in regression._rollup_rows(conn, rid).items()}

    r1, res1, rows1 = run()
    assert (res1["added"], res1["archived"]) == (len(rows1), 0)
    versions = dict(conn.execute("SELECT metric || period || period_start || coalesce(person_id, 0) || scope, "
                                 "xmin::text FROM metric_rollups").fetchall())
    r2, res2, rows2 = run()   # nothing changed: nothing written at all
    assert (res2["added"], res2["updated"], res2["removed"], res2["archived"]) == (0, 0, 0, 0) and rows2 == rows1
    assert dict(conn.execute("SELECT metric || period || period_start || coalesce(person_id, 0) || scope, "
                             "xmin::text FROM metric_rollups").fetchall()) == versions
    assert conn.execute("SELECT count(*) FROM metric_rollups_history").fetchone()[0] == 0
    assert full(r1) == full(r2) == rows1

    _nudge(conn)
    r3, res3, rows3 = run()
    changed = {k for k in rows3 if rows1.get(k) != rows3[k]}
    assert changed and res3["updated"] == len(changed) and res3["added"] == res3["removed"] == 0
    assert res3["archived"] == len(changed)   # only the old versions of what changed, not a copy of everything
    assert full(r2) == rows1 and full(r3) == rows3
    conn.execute("UPDATE analysis_runs SET pinned = true WHERE id = %s", (r1,))
    _nudge(conn, by=0.2)
    r4, res4, rows4 = run()
    assert full(r1) == rows1 and full(r3) == rows3 and full(r4) == rows4   # pinned r1 and the last run, r3
    assert full(r2) == rows1   # r2 isn't kept, but it changed nothing r1 had
    hist = conn.execute("SELECT count(*) FROM metric_rollups_history").fetchone()[0]
    assert hist < 3 * len(changed) < len(rows1)


def _nudge(conn, by=0.1):
    """A changed mood score, as after a model switch: some of Ana's figures change, most stay the same."""
    conn.execute("UPDATE message_scores SET sentiment = sentiment + %s WHERE message_id = (SELECT min(message_id) "
                 "FROM message_scores)", (by,))


@needs_db
def test_history_is_off_when_no_runs_are_kept(conn):
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis import stats
    _seed(conn)
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"rollup_history_runs": 0}}))
    from tealeaves import runs
    for _ in range(2):
        rid = runs.start(conn, "rollups", c)
        assert stats.rebuild_rollups(conn, c, db.me_person_id(conn), run_id=rid)["archived"] == 0
    assert conn.execute("SELECT count(*) FROM metric_rollups_history").fetchone()[0] == 0


def test_period_starts_and_features():
    from tealeaves.analysis import stats
    assert stats.week_start(date(2026, 6, 14)) == date(2026, 6, 8)  # Sunday -> Monday
    assert stats.month_start(date(2026, 6, 14)) == date(2026, 6, 1)
    assert [stats.quarter_start(date(2026, m, 5)) for m in (1, 3, 4, 9, 12)] == \
        [date(2026, 1, 1), date(2026, 1, 1), date(2026, 4, 1), date(2026, 7, 1), date(2026, 10, 1)]
    f = stats.features("Dear Ana, could you please send it lol!! 😀😀")
    assert f["emoji"] == 2 and f["formal"] == 3 and f["informal"] == 2 and not f["question"]
    assert stats.features(None)["words"] == 0 and stats.features("issit")["question"]


def test_accumulator_sums_and_collects_per_key():
    from tealeaves.analysis.stats import Acc
    acc = Acc()
    key = ("person", 1, "week", date(2026, 6, 8), "messages.sent")
    acc.add(key)
    acc.add(key, 2.5)
    acc.push(key, 4)
    acc.push(key, 6)
    assert acc.sums[key] == 3.5 and acc.lists[key] == [4, 6] and acc.sums[("x",)] == 0.0


@needs_db
def test_a_score_that_is_not_a_number_never_reaches_the_rollups(conn):
    ids, mids = _seed(conn)
    conn.execute("UPDATE message_scores SET sentiment = 'NaN' WHERE message_id = %s AND model = 'lex'", (mids[2],))
    _, r = _rollups(conn)
    ana = ids["ana"][1]
    assert ("person", ana, "week", WEEK, "sentiment_mean.received") not in r
    assert r[("person", ana, "week", WEEK, "sentiment_mean.sent")] == pytest.approx(0.3)
    assert all(v == v for v in r.values())  # no NaN stored anywhere


@needs_db
def test_your_style_with_a_contact_needs_five_of_your_messages(conn):
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat
    ids, _ = _seed(conn)
    eve = [(0, False, "are we still on for tonight", 0, "neutral"), (3, True, "yes see you at seven", 0, "neutral"),
           (4, True, "bring the tickets", 0, "neutral")]
    _import(conn, "api", [ParsedChat("eve", "direct", "Eve", 2, "api", "user50", "Eve", _msgs([(D1, eve)], "user50", "Eve"))])
    chat_id, pid = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = 'eve'").fetchone()
    build_sessions(conn, chat_id, 3)
    _, r = _rollups(conn)
    assert r[("person", pid, "week", WEEK, "messages.sent")] == 2
    assert [k for k in r if k[0] == "self_by_person" and k[1] == pid and k[4] != "reply_latency_median"] == []
    assert r[("self_by_person", ids["ana"][1], "all", date(1970, 1, 1), "messages_sent")] == 5


def test_figures_compare_as_postgres_compares_them():
    """#121: the comparison is made in Python now, so NULL equals NULL and NaN equals NaN, as with IS DISTINCT FROM."""
    from tealeaves.analysis.stats import _same
    nan = float("nan")
    assert _same(None, None) and _same(nan, nan) and _same(1.5, 1.5) and _same(2, 2.0)
    assert not _same(None, 0.0) and not _same(0.0, None) and not _same(nan, 1.0) and not _same(1.0, 1.0000001)


@needs_db
def test_a_rebuild_writes_no_temp_table(conn):
    """#121: comparing through a temp table wrote a file on every rebuild; the comparison needs none now."""
    from tealeaves import config as cfg
    from tealeaves import db
    from tealeaves.analysis import stats
    _seed(conn)
    c = cfg.Config(cfg.DEFAULTS)
    stats.rebuild_rollups(conn, c, db.me_person_id(conn))
    conn.execute("INSERT INTO metric_rollups (scope, person_id, chat_id, period, period_start, metric, value) "
                 "VALUES ('all', NULL, (SELECT min(id) FROM chats), 'all', '2020-01-01', 'stray', 1)")
    res = stats.rebuild_rollups(conn, c, db.me_person_id(conn))
    assert (res["added"], res["updated"], res["removed"]) == (0, 0, 1)   # a row the rebuild no longer makes goes
    assert conn.execute("SELECT count(*) FROM pg_class WHERE relpersistence = 't' AND relname = 'rollups_new'"
                        ).fetchone()[0] == 0
