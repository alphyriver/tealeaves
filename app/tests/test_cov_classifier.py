"""Per-message sentiment scores (tealeaves.analysis.classifier).

Covers language detection, the lexicon backend (English, Singlish and Chinese words), the transformers backend
through a fake pipeline (torch and transformers aren't installed here), choosing and caching a backend, and
classify_pending against Postgres: which messages get scored, which are only marked done, and rescoring.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

from tealeaves import config as cfg
from tealeaves.analysis import classifier

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


def _cfg(**clf):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"classifier": clf}}))


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(classifier, "_cached", None)


# ---------- language ----------

def test_language_is_chinese_english_or_unknown():
    assert classifier.detect_language("see you at seven") == "en"
    assert classifier.detect_language("今天好累") == "zh"
    assert classifier.detect_language("12345 !!") == "und"
    # Chinese wins once it is at least a third as long as the Latin letters
    assert classifier.detect_language("ok lah 好的") == "zh"
    assert classifier.detect_language("that sounds like a very good plan 好") == "en"


# ---------- lexicon ----------

def test_lexicon_scores_positive_negative_and_neutral_messages():
    out = classifier.LexiconClassifier().score([
        "haha thanks, that was awesome",
        "so tired and stressed, sian",
        "meeting at the station",
        "great but so tired",
    ])
    assert [o["sentiment_label"] for o in out] == ["positive", "negative", "neutral", "neutral"]
    assert out[0]["sentiment"] == 1.0 and out[1]["sentiment"] == -1.0
    assert out[2]["sentiment"] == 0.0 and out[3]["sentiment"] == 0.0
    assert all(o["emotion"] is None and o["language"] == "en" for o in out)


def test_lexicon_reads_chinese_words_inside_a_sentence():
    pos, neg, mixed = classifier.LexiconClassifier().score(["今天很开心，谢谢你", "我好累，很烦", "开心但是累"])
    assert pos["sentiment_label"] == "positive" and pos["language"] == "zh"
    assert neg["sentiment_label"] == "negative"
    assert mixed["sentiment"] == 0.0 and mixed["sentiment_label"] == "neutral"


def test_lexicon_is_case_insensitive_and_names_itself():
    clf = classifier.LexiconClassifier()
    assert clf.name == "lexicon" and clf.version == "1"
    assert clf.score(["LOVE IT"])[0]["sentiment_label"] == "positive"
    assert clf.score([]) == []


# ---------- transformers (fake pipeline) ----------

def _fake_ml(monkeypatch, cuda=False, sentiment=None, emotion=None):
    """Install stand-ins for torch and transformers. Returns the list of pipelines built (kwargs)."""
    built = []

    def pipeline(task, model, device, **kw):
        built.append({"task": task, "model": model, "device": device, **kw})
        if len(built) == 1:
            return lambda texts, batch_size: sentiment[:len(texts)]
        return lambda texts, batch_size: emotion[:len(texts)]

    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda)
    tf = types.ModuleType("transformers")
    tf.pipeline = pipeline
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", tf)
    return built


def test_transformers_backend_turns_label_probabilities_into_a_score(monkeypatch):
    sentiment = [
        [{"label": "positive", "score": 0.8}, {"label": "neutral", "score": 0.15}, {"label": "negative", "score": 0.05}],
        [{"label": "LABEL_0", "score": 0.7}, {"label": "LABEL_1", "score": 0.2}, {"label": "LABEL_2", "score": 0.1}],
        [{"label": "LABEL_0", "score": 0.1}, {"label": "LABEL_1", "score": 0.8}, {"label": "LABEL_2", "score": 0.1}],
    ]
    built = _fake_ml(monkeypatch, cuda=True, sentiment=sentiment)
    clf = classifier.TransformersClassifier("xlm-t", None, device="auto", batch_size=8)
    assert clf.name == "xlm-t" and clf.emo is None
    assert built[0]["device"] == 0 and built[0]["top_k"] is None and built[0]["truncation"] is True
    out = clf.score(["so good", "terrible day", "我在路上"])
    assert out[0]["sentiment_label"] == "positive" and out[0]["sentiment"] == pytest.approx(0.75)
    assert out[1]["sentiment_label"] == "negative" and out[1]["sentiment"] == pytest.approx(-0.6)
    assert out[2]["sentiment_label"] == "neutral" and out[2]["sentiment"] == pytest.approx(0.0)
    assert out[2]["language"] == "zh" and all(o["emotion"] is None for o in out)


def test_transformers_backend_adds_an_emotion_when_a_model_is_set(monkeypatch):
    sentiment = [[{"label": "positive", "score": 0.9}, {"label": "negative", "score": 0.1}]] * 2
    emotion = [[{"label": "Joy", "score": 0.9}], {"label": "ANGER", "score": 0.7}]  # list and bare dict forms
    built = _fake_ml(monkeypatch, cuda=True, sentiment=sentiment, emotion=emotion)
    clf = classifier.TransformersClassifier("xlm-t", "emo-model", device="auto")
    assert len(built) == 2 and built[1]["model"] == "emo-model" and built[1]["top_k"] == 1
    out = clf.score(["yay", "argh"])
    assert [o["emotion"] for o in out] == ["joy", "anger"]


@pytest.mark.parametrize("device,cuda,expected", [("auto", False, -1), ("1", True, 1), ("cpu", True, -1)])
def test_transformers_backend_picks_the_device(monkeypatch, device, cuda, expected):
    built = _fake_ml(monkeypatch, cuda=cuda, sentiment=[])
    classifier.TransformersClassifier("m", None, device=device)
    assert built[0]["device"] == expected


# ---------- choosing a backend ----------

def test_without_torch_the_transformers_backend_falls_back_to_the_lexicon(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch raises ImportError
    clf = classifier.get_classifier(_cfg(backend="transformers"))
    assert isinstance(clf, classifier.LexiconClassifier)
    assert classifier.get_classifier(_cfg(backend="transformers")) is clf  # cached for the process


def test_lexicon_backend_is_used_when_asked(monkeypatch):
    assert isinstance(classifier.get_classifier(_cfg(backend="lexicon")), classifier.LexiconClassifier)


def test_transformers_backend_is_built_from_settings(monkeypatch):
    built = _fake_ml(monkeypatch, sentiment=[])
    clf = classifier.get_classifier(_cfg(backend="transformers", sentiment_model="sent-m", emotion_model=None,
                                         device="cpu", batch_size=16))
    assert isinstance(clf, classifier.TransformersClassifier)
    assert clf.batch_size == 16 and built[0]["model"] == "sent-m" and built[0]["device"] == -1
    assert classifier.get_classifier(_cfg(backend="lexicon")) is clf


# ---------- classify_pending (Postgres) ----------

def _seed(conn):
    """Two chats (one excluded, one skipped) with messages of every kind. Returns {name: message id}."""
    chat = lambda pid, **kw: conn.execute(  # noqa: E731
        "INSERT INTO chats (platform, platform_chat_id, kind, title, excluded, skipped_reason) "
        "VALUES ('telegram', %s, 'direct', 'Chat', %s, %s) RETURNING id",
        (pid, kw.get("excluded", False), kw.get("skipped"))).fetchone()[0]
    live, excluded, skipped = chat("1"), chat("2", excluded=True), chat("3", skipped="too big")
    ids = {}

    def msg(name, chat_id, body, media=None):
        ids[name] = conn.execute(
            "INSERT INTO messages (chat_id, platform_message_id, sent_at, body, media_type) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (chat_id, name, T0 + timedelta(minutes=len(ids)), body, media)).fetchone()[0]

    msg("happy", live, "haha thanks, so happy")
    msg("sad", live, "so tired, sian")
    msg("photo", live, None, "photo")
    msg("pinned", live, "Ana pinned a message", "service")
    msg("hidden", excluded, "love it")
    msg("big", skipped, "great")
    conn.commit()
    return ids


def _scores(conn):
    return {r[0]: r[1:] for r in conn.execute(
        "SELECT message_id, model, sentiment_label, language FROM message_scores")}


def _needs(conn):
    return {r[0] for r in conn.execute("SELECT id FROM messages WHERE needs_rescore")}


@needs_db
def test_classify_pending_scores_text_and_clears_messages_with_nothing_to_score(conn):
    ids = _seed(conn)
    c = _cfg(backend="lexicon")
    assert classifier.classify_pending(conn, c) == 2
    scores = _scores(conn)
    assert scores == {ids["happy"]: ("lexicon", "positive", "en"), ids["sad"]: ("lexicon", "negative", "en")}
    # media and service messages never need a score; excluded and skipped chats keep waiting
    assert _needs(conn) == {ids["hidden"], ids["big"]}
    assert classifier.classify_pending(conn, c) == 0
    assert classifier.active_model(conn) == ("lexicon", "1")


@needs_db
def test_classify_pending_works_in_batches_and_rescores_in_place(conn):
    ids = _seed(conn)
    c = _cfg(backend="lexicon")
    assert classifier.classify_pending(conn, c, limit=1) == 1
    assert set(_scores(conn)) == {ids["happy"]}
    assert classifier.classify_pending(conn, c, limit=1) == 1
    conn.execute("UPDATE messages SET body = 'so sad and angry', needs_rescore = true WHERE id = %s", (ids["happy"],))
    assert classifier.classify_pending(conn, c) == 1
    assert _scores(conn)[ids["happy"]][1] == "negative"
    assert conn.execute("SELECT count(*) FROM message_scores").fetchone()[0] == 2  # updated, not added


@needs_db
def test_active_model_is_the_one_with_the_most_scores(conn):
    assert classifier.active_model(conn) is None
    ids = _seed(conn)
    for i, mid in enumerate(ids.values()):
        conn.execute("INSERT INTO message_scores (message_id, model, model_version) VALUES (%s, %s, '1')",
                     (mid, "xlm-t" if i < 4 else "lexicon"))
    assert classifier.active_model(conn) == ("xlm-t", "1")
