"""Agreement with your hand labels (#82, #86): kappa and rank agreement, conversations you labelled against a
model's summaries, messages you labelled against the mood model, the regression check's label section and page,
and the bake-off scoring both models against your labels.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import json
import os

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


# ---------------------------------------------------------------- statistics, no database

def test_kappa():
    from tealeaves.agreement import kappa
    assert kappa([]) is None
    assert kappa([("a", "a"), ("b", "b")]) == 1.0
    assert kappa([("a", "a"), ("a", "a")]) == 1.0  # one label throughout, always the same
    assert kappa([(True, False), (False, True)]) == -1.0
    # 3 of 4 the same, expected 0.5: (0.75 - 0.5) / 0.5
    assert kappa([("x", "x"), ("y", "y"), ("x", "x"), ("y", "x")]) == pytest.approx(0.5)


def test_rank_agreement():
    from tealeaves.agreement import _ranks, pearson, spearman
    assert _ranks([3, 1, 3, 2]) == [3.5, 1, 3.5, 2]
    assert spearman([1, 2, 3, 4], [10, 20, 30, 400]) == pytest.approx(1.0)
    assert spearman([1, 2, 3], [3, 2, 1]) == pytest.approx(-1.0)
    assert pearson([1], [1]) is None and pearson([1, 1], [1, 2]) is None


def test_session_agreement_compares_counts_and_disagreement():
    from tealeaves.agreement import better, session_agreement
    labels = {sid: {"follow_up_questions_me": sid, "follow_up_questions_them": 1, "self_disclosure_me": sid % 3,
                    "self_disclosure_them": 0, "disagreement": sid % 2 == 0} for sid in range(1, 8)}
    exact = {sid: {"counts": {**{k: v for k, v in lab.items() if k != "disagreement"}, "follow_up_questions_them": sid},
                   "disagreement": lab["disagreement"]} for sid, lab in labels.items()}
    exact[1]["counts"]["self_disclosure_me"] = "two"  # not a number: left out of that count's figure
    exact[2]["counts"]["self_disclosure_them"] = True
    del exact[3]["disagreement"]
    res = session_agreement(labels, exact)
    assert res["compared"] == 7 and res["fields"]["follow_up_questions_me"]["spearman"] == 1.0
    assert res["fields"]["follow_up_questions_me"]["mean_gap"] == 0
    assert res["fields"]["follow_up_questions_them"]["spearman"] is None  # your counts never vary
    assert res["fields"]["self_disclosure_me"]["n"] == 6
    assert res["disagreement"] == {"n": 6, "kappa": 1.0, "share_same": 1.0}
    assert res["score"] == 1.0
    poor = {sid: {"counts": {"follow_up_questions_me": 10 - sid}, "disagreement": sid % 2 == 1} for sid in labels}
    worse = session_agreement(labels, poor)
    assert worse["score"] == -1.0 and worse["fields"]["self_disclosure_me"]["n"] == 0
    assert worse["fields"]["self_disclosure_me"]["mean_gap"] is None and worse["disagreement"]["kappa"] == -0.96
    assert better(res, worse) == "a" and better(worse, res) == "b" and better(res, res) is None
    few = session_agreement(labels, {1: exact[1]})
    assert few["compared"] == 1 and "needs 5 or more" in few["note"] and "score" not in few
    assert better(few, res) is None
    assert session_agreement(labels, {sid: "not a dict" for sid in labels})["fields"]["self_disclosure_me"]["n"] == 0


# ---------------------------------------------------------------- with the database

def _labelled_sessions(conn, n=6):
    """n conversations labelled on the Checks page, with your follow-up counts 0..n-1."""
    from test_checks import _archive
    from tealeaves import checks
    arch = _archive(conn)
    sessions = arch["sessions"]
    extra = []
    while len(sessions) + len(extra) < n:
        from test_checks import _msg, _session, T0
        from datetime import timedelta
        start = T0 + timedelta(days=40 + len(extra))
        ids = [_msg(conn, arch["chats"][0], arch["me"], arch["ana"], 2000 + len(extra) * 10 + k,
                    "how was the trip last week", is_me=k % 2 == 0, at=start + timedelta(minutes=k)) for k in range(6)]
        extra.append(_session(conn, arch["chats"][0], ids, start))
    sids = (sessions + extra)[:n]
    bid = checks.create_pairs(conn, "x", "t", "q", {}, [{"subject": "s", "text_a": "a", "text_b": "b"}])
    conn.execute("UPDATE check_batches SET kind = 'session_labels' WHERE id = %s", (bid,))
    conn.execute("DELETE FROM check_items WHERE batch_id = %s", (bid,))
    for pos, sid in enumerate(sids, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, session_id, subject, answer, answered_at)
                        VALUES (%s, %s, %s, 's', %s, now())""",
                     (bid, pos, sid, json.dumps({"follow_up_questions_me": pos, "follow_up_questions_them": 0,
                                                 "self_disclosure_me": pos % 2, "self_disclosure_them": 0,
                                                 "disagreement": pos % 3 == 0})))
    conn.commit()
    return arch, sids


@needs_db
def test_regression_reports_agreement_for_both_sides(conn):
    from test_regression import _finding, _run
    from tealeaves import regression as rg
    arch, sids = _labelled_sessions(conn)
    base, cand = _run(conn, "session_summary", pin=True), _run(conn, "session_summary")
    for pos, sid in enumerate(sids, 1):
        _finding(conn, base, "summary", {"summary": "s", "counts": {"follow_up_questions_me": pos},
                                         "disagreement": pos % 3 == 0}, session=sid)
        _finding(conn, cand, "summary", {"summary": "s", "counts": {"follow_up_questions_me": 7 - pos}}, session=sid)
    labels = rg.label_agreement(conn, [base], [cand])
    assert labels["available"] is True and labels["labelled"] == 6 and labels["change"] == -2.0
    assert labels["note"] == ("Rank agreement with your labels for 6 conversations (1 is the same order as the "
                              "labels): "
                              "baseline 1.00 over 6 conversations, candidate -1.00 over 6 conversations, "
                              "a change of -2.00.")
    one_sided = rg.label_agreement(conn, [base], [_run(conn, "session_summary")])
    assert "candidate no figure (0 of the labelled conversations summarised)" in one_sided["note"]
    assert "change" not in one_sided
    nobody = rg.label_agreement(conn, [_run(conn, "topics")], [_run(conn, "topics")])
    assert nobody["available"] is False and nobody["note"].startswith("Neither side summarised")
    rep = rg.check(conn, str(base), str(cand))
    assert "Rank agreement with your labels for 6" in rg.format_text(rep)
    rid = rg.save(conn, rep)
    conn.commit()
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    import tempfile
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "pseudonym.key"), "w") as f:
        f.write(Fernet.generate_key().decode())
    os.environ["SECRETS_DIR"] = d
    try:
        page = TestClient(app).get(f"/regression/{rid}").text
    finally:
        del os.environ["SECRETS_DIR"]
    assert "Follow-up questions you asked" in page and "1.00" in page and "-1.00" in page
    assert "kappa 1.00" in page and "Times they shared something personal" in page


@needs_db
def test_mood_model_agreement_on_the_checks_page(conn, tmp_path, monkeypatch):
    from tealeaves import agreement, checks
    from test_checks import _archive
    _archive(conn)
    bid = checks.create_sentiment_batch(conn, n=6, seed=3)
    said = ["positive", "neutral", "negative", "positive", "neutral", "unclear"]
    model = ["positive", "neutral", "positive", "positive", "neutral", "neutral"]
    for mine, theirs in zip(said, model):
        item = checks.next_item(conn, bid)
        checks.answer(conn, bid, item["id"], {"label": mine})
        conn.execute("""INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label)
                        SELECT message_id, 'org/mood-model', '1', 0, %s FROM check_items WHERE id = %s""",
                     (theirs, item["id"]))
    conn.commit()
    (m,) = agreement.sentiment_agreement(conn)
    assert (m["model"], m["n"], m["share_same"], m["enough"]) == ("org/mood-model", 5, 0.8, True)
    assert m["kappa"] is not None and sum(x["n"] for x in m["by_language"].values()) == 5
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = TestClient(app).get(f"/checks/{bid}").text
    assert "The mood model mood-model gives your label for 80% of the 5 messages you labelled (kappa" in page


@needs_db
def test_bakeoff_scores_both_models_against_your_labels(conn, monkeypatch, capsys, tmp_path):
    import tealeaves.llm
    from cryptography.fernet import Fernet
    from tealeaves import checks
    from tealeaves import config as cfg
    from tealeaves.__main__ import main
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    arch, sids = _labelled_sessions(conn)
    cfg.set_state(conn, "me_person_id", arch["me"])
    conn.commit()
    order = {sid: pos for pos, sid in enumerate(sids, 1)}
    calls = []

    class TwoModels:
        def __init__(self, c, conn=None):
            pass

        def unload_models(self):
            calls.append("unload")

        def chat(self, model, messages, schema=None, max_tokens=None):
            assert schema is not None and "summary" in schema["properties"]  # as the summary job sends it
            assert max_tokens == 1024  # capped at the summary's answer room (#200)
            calls.append(model)
            # the second model counts your follow-up questions in your order, the first in reverse
            first = messages[1]["content"]
            sid = next((s for s in sids if f"#{s}#" in first), None)
            pos = order.get(sid, 1)
            n = pos if model == "local-reader-alt" else 10 - pos
            return json.dumps({"summary": "they talked", "mood": "warm", "counts": {"follow_up_questions_me": n}}), {}

    monkeypatch.setattr(tealeaves.llm, "LLM", TwoModels)
    from tealeaves.analysis import llm_jobs
    real = llm_jobs.transcript

    def tagged(ctx, rows, started):  # mark which conversation a call reads, for the stand-in models
        sid = conn.execute("SELECT id FROM sessions WHERE first_message_id = %s", (rows[0][0],)).fetchone()
        return f"#{sid[0] if sid else 0}# " + real(ctx, rows, started)

    monkeypatch.setattr(llm_jobs, "transcript", tagged)
    main(["model-bakeoff", "-n", "2"])
    out = capsys.readouterr().out
    assert "local-reader-alt agrees better with your labels for 6 conversations." in out
    assert "rank agreement with your labels 1.00" in out and "rank agreement with your labels -1.00" in out
    (batch,) = [b for b in checks.batches(conn) if b["purpose"] == "model"]
    assert batch["sides"]["labelled"] == 6 and batch["sides"]["b"]["agreement"]["score"] == 1.0
    assert batch["sides"]["a"]["calls"] == batch["sides"]["b"]["calls"] >= 6
    assert batch["rule"]["note"].endswith("local-reader-alt agrees better.")
    n = batch["sides"]["a"]["calls"]
    # one model at a time, with the server asked to unload before each and after (#175)
    assert calls == ["unload"] + ["local-reader"] * n + ["unload"] + ["local-reader-alt"] * n + ["unload"]
    assert batch["sides"]["a"]["load_seconds"] is not None
    assert "s a summary after a first call of " in out and "s that loaded the model" in out


@needs_db
def test_bakeoff_with_a_tie_skips_empty_conversations_and_counts_shortened_ones(conn, monkeypatch, capsys, tmp_path):
    import tealeaves.llm
    from cryptography.fernet import Fernet
    from tealeaves import checks
    from tealeaves import config as cfg
    from tealeaves.__main__ import main
    from tealeaves.analysis import budget as tb
    from test_checks import _msg, _session, T0
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    arch, sids = _labelled_sessions(conn)
    cfg.set_state(conn, "me_person_id", arch["me"])
    photos = [_msg(conn, arch["chats"][1], arch["me"], arch["ben"], 3000 + k, None, at=T0.replace(year=2027)
                   .replace(minute=k), media="photo") for k in range(6)]
    _session(conn, arch["chats"][1], photos, T0.replace(year=2027))
    conn.commit()
    answers = iter(['["a list"]'] + ['{"summary": "same", "counts": {"follow_up_questions_me": 1}}'] * 200)

    class Same:
        def __init__(self, c, conn=None):
            pass

        def unload_models(self):
            pass

        def chat(self, model, messages, schema=None, max_tokens=None):
            assert "<photo>" not in messages[1]["content"] or "line" in messages[1]["content"]
            return next(answers), {}

    monkeypatch.setattr(tealeaves.llm, "LLM", Same)
    monkeypatch.setattr(tb, "keep_ends", lambda items, render, budget: (items[1:], render(items[1:])))
    main(["model-bakeoff", "-n", "8"])
    out = capsys.readouterr().out
    assert "Neither model agrees better with your labels for 6 conversations; the blind comparison decides." in out
    assert "conversations were too long for the window and lost messages from the middle." in out
    (batch,) = [b for b in checks.batches(conn) if b["purpose"] == "model"]
    assert batch["sides"]["a"]["failed"] == 1 and batch["rule"]["note"].endswith("so this comparison decides.")
    assert batch["sides"]["trimmed"] == batch["sides"]["a"]["calls"]  # the photo-only conversation was never sent
