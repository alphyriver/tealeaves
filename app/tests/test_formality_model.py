"""#18: formality from a trained classifier model, beside the word list. The model scores English messages only;
both measures are set against Claude's formality rating of each person from the traits check, and the model is
reported in place of the word list only once it agrees, and agrees better. Synthetic messages only."""
from __future__ import annotations

import os
import sys
import types

import pytest

from tealeaves.analysis import classifier

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def test_the_formal_probability_is_read_by_label_name_or_as_label_0():
    # s-nlp/mdistilbert-base-formality-ranker gives no label names: LABEL_0 is formal
    assert classifier.formal_probability([{"label": "LABEL_0", "score": 0.97},
                                          {"label": "LABEL_1", "score": 0.03}]) == pytest.approx(0.97)
    assert classifier.formal_probability([{"label": "informal", "score": 0.8},
                                          {"label": "formal", "score": 0.2}]) == pytest.approx(0.2)
    assert classifier.formal_probability({"label": "LABEL_0", "score": 0.6}) == pytest.approx(0.6)


def _fake_ml(monkeypatch, answers: dict[str, dict[str, list]]):
    """Stand-ins for torch and transformers: each pipeline answers from answers[model][text]. Returns the texts
    each model was given."""
    given: dict[str, list] = {}

    def pipeline(task, model, device, **kw):
        def run(texts, batch_size):
            given.setdefault(model, []).extend(texts)
            return [answers[model][t] for t in texts]
        labels = ("LABEL_0", "LABEL_1") if model == "formality" else ("negative", "neutral", "positive")
        run.model = types.SimpleNamespace(config=types.SimpleNamespace(id2label=dict(enumerate(labels))))
        return run

    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    torch.float16 = "float16"
    tf = types.ModuleType("transformers")
    tf.pipeline = pipeline
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", tf)
    return given


def test_the_model_scores_english_messages_only_and_nothing_without_one(monkeypatch):
    neutral = [{"label": "neutral", "score": 1.0}]
    texts = ["Dear team, please find the report attached.", "lol ok see u", "我在路上"]
    given = _fake_ml(monkeypatch, {
        "xlm-t": dict.fromkeys(texts, neutral),
        "formality": {texts[0]: [{"label": "LABEL_0", "score": 0.99}, {"label": "LABEL_1", "score": 0.01}],
                      texts[1]: [{"label": "LABEL_0", "score": 0.02}, {"label": "LABEL_1", "score": 0.98}]}})
    out = classifier.TransformersClassifier("xlm-t", None, formality_model="formality").score(texts)
    assert [o["formality"] for o in out] == [pytest.approx(0.99), pytest.approx(0.02), None]
    assert sorted(given["formality"]) == sorted(texts[:2])  # the Chinese message never reaches the model
    assert all(o["formality"] is None for o in classifier.TransformersClassifier("xlm-t", None).score(texts))
    assert classifier.LexiconClassifier().score(["hello"])[0]["formality"] is None


@needs_db
def test_scoring_saves_the_formality_and_a_rescore_writes_only_what_changed(conn, monkeypatch):
    from test_emotions import _people
    from test_wording import _chat
    from tealeaves import config as cfg
    _people(conn, [_chat(961, "Gia", ["Dear Gia, thank you for your help."], ["lol ok"])])
    conn.execute("INSERT INTO message_rescore (message_id) SELECT id FROM messages ON CONFLICT DO NOTHING")

    class Fake:
        name, version = "xlm-t", "1"

        def __init__(self, formal):
            self.formal = formal

        def score(self, texts):
            return [{"sentiment": 0.0, "sentiment_label": "neutral", "emotion": None, "language": "en",
                     "formality": self.formal if t.startswith("Dear") else 0.1} for t in texts]

    monkeypatch.setattr(classifier, "get_classifier", lambda c: Fake(0.9))
    c = cfg.Config.load(conn)
    assert classifier.classify_pending(conn, c) == 2
    got = dict(conn.execute("SELECT m.body, s.formality FROM message_scores s JOIN messages m ON m.id = s.message_id"))
    assert got == {"Dear Gia, thank you for your help.": pytest.approx(0.9), "lol ok": pytest.approx(0.1)}
    conn.execute("UPDATE message_scores SET created_at = '2000-01-01'")
    conn.execute("INSERT INTO message_rescore (message_id) SELECT id FROM messages ON CONFLICT DO NOTHING")
    monkeypatch.setattr(classifier, "get_classifier", lambda c: Fake(0.8))
    classifier.classify_pending(conn, c)
    rewritten = conn.execute("SELECT count(*) FROM message_scores WHERE created_at > '2000-01-01'").fetchone()[0]
    assert rewritten == 1  # only the message whose formality moved is rewritten


def _scored(conn, formality: dict[str, float]):
    for body, f in formality.items():
        conn.execute(
            """INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, formality,
                                          language)
               SELECT id, 'xlm-t', '1', 0, 'neutral', %s, 'en' FROM messages WHERE body = %s""", (f, body))


@needs_db
def test_rollups_average_the_models_formality_per_side_and_against_your_own(conn):
    from test_emotions import _rebuild, _people, _value
    from test_wording import _chat
    mine_h = ["Good morning, the meeting is at nine.", "Thank you, noted.", "see u", "ok", "on my way"]
    mine_k = ["lol", "haha ok", "can", "sure sure", "omw"]
    ids = _people(conn, [_chat(971, "Hana", mine_h, ["Dear all, please confirm.", "unscored"]),
                         _chat(972, "Kai", mine_k, ["sup"])])
    _scored(conn, dict(zip(mine_h, [0.9, 0.8, 0.1, 0.1, 0.1])) | dict.fromkeys(mine_k, 0.05)
            | {"Dear all, please confirm.": 1.0, "sup": 0.0})
    _rebuild(conn)
    hana, kai = ids["Hana"], ids["Kai"]
    assert _value(conn, hana, "formality_model.sent") == pytest.approx(0.4)
    assert _value(conn, hana, "formality_model.received") == pytest.approx(1.0)  # the unscored one isn't counted
    assert _value(conn, hana, "formality_model.sent", "quarter") == pytest.approx(0.4)
    assert _value(conn, hana, "formality_model.sent", "month") is None  # quarters and all time only
    assert _value(conn, kai, "formality_model.received") == pytest.approx(0.0)

    def self_by(pid, metric):
        row = conn.execute("""SELECT value FROM metric_rollups WHERE scope = 'self_by_person' AND person_id = %s
                              AND metric = %s""", (pid, metric)).fetchone()
        return row[0] if row else None
    average = (0.9 + 0.8 + 0.1 * 3 + 0.05 * 5) / 10
    assert self_by(hana, "formality_model") == pytest.approx(0.4)
    assert self_by(hana, "formality_model_diff") == pytest.approx(0.4 - average)
    assert self_by(kai, "formality_model_diff") == pytest.approx(0.05 - average)


def _traits_batch(conn, ratings: dict[int, int]) -> int:
    bid = conn.execute("""INSERT INTO check_batches (kind, purpose, title, finished_at)
                          VALUES ('traits', 'labels', 'The reviewing model''s labels: traits', now()) RETURNING id"""
                       ).fetchone()[0]
    for pos, (pid, score) in enumerate(ratings.items()):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, answer, answered_at, label_model)
                        VALUES (%s, %s, %s, %s, now(), 'reviewer-test')""",
                     (bid, pos, [pid], __import__("json").dumps({"formality": {"score": score}})))
    return bid


def _measured(conn, metric: str, values: dict[int, float]):
    for pid, v in values.items():
        conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                        VALUES ('person', %s, 'all', '1970-01-01', %s, %s)""", (pid, metric, v))


@needs_db
def test_both_measures_are_set_against_reviewers_ratings_and_the_better_one_is_reported(conn):
    from tealeaves import check_status as cs
    from tealeaves import checks
    people = [conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (f"P{i}",)).fetchone()[0]
              for i in range(6)]
    assert cs.compute(conn)["formality_model"] == {"status": "unchecked", "figure": None}
    assert cs.compute(conn)["formality_words"] == {"status": "descriptive", "figure": None}
    assert cs.formality_source(cs.compute(conn)) == "words"
    bid = _traits_batch(conn, dict(zip(people, [1, 2, 3, 4, 5, 5])))
    # the word list loosely, from its quarterly counts: formal words out of formal and informal ones
    for pid, (formal, informal) in zip(people, [(3, 7), (1, 9), (5, 5), (2, 8), (6, 4), (4, 6)]):
        for metric, (q1, q2) in (("formal.received", (formal, 0)), ("informal.received", (informal - 1, 1))):
            for start, v in (("2026-01-01", q1), ("2026-04-01", q2)):
                conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                                VALUES ('person', %s, 'quarter', %s, %s, %s)""", (pid, start, metric, v))
    _measured(conn, "formality_model.received", dict(zip(people[:4], [0.1, 0.2, 0.3, 0.4])))  # four people only
    res = {s["key"]: s for s in checks.formality_agreement(conn, bid)["sources"]}
    assert res["words"]["people"] == 6 and res["words"]["agree"] is True and res["words"]["rho"] < 0.9
    assert res["model"]["people"] == 4 and res["model"]["rho"] is None  # fewer than 5: no figure yet
    s = cs.compute(conn)
    assert s["formality_words"]["status"] == "agree" and s["formality_model"]["status"] == "unchecked"
    assert cs.formality_source(s) == "words"
    _measured(conn, "formality_model.received", dict(zip(people[4:], [0.5, 0.6])))  # it follows Claude closely
    s = cs.compute(conn)
    assert s["formality_model"]["status"] == "agree" and cs.formality_source(s) == "model"
    (fig,) = s["formality_model"]["figure"]["checks"]
    assert fig["field"] == "model" and fig["n"] == 6 and fig["models"] == ["reviewer-test"]
    conn.execute("UPDATE metric_rollups SET value = 1 - value WHERE metric = 'formality_model.received'")
    s = cs.compute(conn)
    assert s["formality_model"]["status"] == "disagree" and cs.formality_source(s) == "words"
    assert cs.refresh(conn) >= 2  # the statuses can be stored
    row = next(r for r in cs.table(cs.latest(conn)) if r["key"] == "formality_model")
    assert row["name"] == "Formality from a classifier model" and row["figure"].startswith("rank agreement −")


def test_the_model_replaces_the_word_list_only_when_it_agrees_better():
    from tealeaves import check_status as cs

    def st(status, rho):
        return {"status": status, "figure": {"checks": [{"rho": rho}]}}
    assert cs.formality_source({}) == "words"
    assert cs.formality_source({"formality_model": st("agree", 0.7)}) == "model"
    assert cs.formality_source({"formality_model": st("agree", 0.7), "formality_words": st("agree", 0.8)}) == "words"
    assert cs.formality_source({"formality_model": st("agree", 0.8), "formality_words": st("agree", 0.7)}) == "model"
    assert cs.formality_source({"formality_model": st("disagree", 0.3), "formality_words": st("disagree", 0.1)}) \
        == "words"
