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

LABELS = {"emo": ("joy", "anger"), "emo-model": ("Joy", "love", "ANGER", "fear")}  # the others: what the mood model has


def _fake_ml(monkeypatch, cuda=False, sentiment=None, emotion=None, labels=None, cards=2):
    """Install stand-ins for torch and transformers. Returns the list of pipelines built (kwargs). labels: {model: its labels}."""
    built, labels = [], {**LABELS, **(labels or {})}

    def has_labels(answer, model):
        named = labels.get(model, ("negative", "neutral", "positive"))
        answer.model = types.SimpleNamespace(config=types.SimpleNamespace(id2label=dict(enumerate(named))))
        return answer

    def pipeline(task, model, device, **kw):
        built.append({"task": task, "model": model, "device": device, **kw})
        answers = sentiment if len(built) == 1 else emotion
        if isinstance(answers, dict):  # keyed by text, so the order texts arrive in doesn't matter
            return has_labels(lambda texts, batch_size: [answers[t] for t in texts], model)
        return has_labels(lambda texts, batch_size: answers[:len(texts)], model)

    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda, device_count=lambda: cards)
    torch.float16 = "float16"
    tf = types.ModuleType("transformers")
    tf.pipeline = pipeline
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", tf)
    return built


def test_transformers_backend_turns_label_probabilities_into_a_score(monkeypatch):
    sentiment = {
        "so good": [{"label": "positive", "score": 0.8}, {"label": "neutral", "score": 0.15},
                    {"label": "negative", "score": 0.05}],
        "terrible day": [{"label": "LABEL_0", "score": 0.7}, {"label": "LABEL_1", "score": 0.2},
                         {"label": "LABEL_2", "score": 0.1}],
        "我在路上": [{"label": "LABEL_0", "score": 0.1}, {"label": "LABEL_1", "score": 0.8},
                 {"label": "LABEL_2", "score": 0.1}],
    }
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
    sentiment = {t: [{"label": "positive", "score": 0.9}, {"label": "negative", "score": 0.1}] for t in ("yay", "argh")}
    emotion = {"yay": [{"label": "Joy", "score": 0.9}, {"label": "love", "score": 0.6}],
               "argh": {"label": "ANGER", "score": 0.7},  # list and dict forms
               "hmm": [{"label": "anger", "score": 0.2}, {"label": "fear", "score": 0.1}]}  # nothing clear: neutral
    sentiment["hmm"] = sentiment["yay"]
    built = _fake_ml(monkeypatch, cuda=True, sentiment=sentiment, emotion=emotion)
    clf = classifier.TransformersClassifier("xlm-t", "emo-model", device="auto")
    assert len(built) == 2 and built[1]["model"] == "emo-model" and built[1]["top_k"] is None  # every label's score
    out = clf.score(["yay", "argh", "hmm"])
    assert [o["emotion"] for o in out] == ["joy", "anger", "neutral"]


def test_texts_are_scored_shortest_first_and_answered_in_their_own_order(monkeypatch):
    seen = []
    built = _fake_ml(monkeypatch, cuda=True, sentiment={})

    def pipe(texts, batch_size):
        seen.append(list(texts))
        return [[{"label": "positive" if "good" in t else "negative", "score": 1.0}] for t in texts]

    clf = classifier.TransformersClassifier("m", None)
    clf.pipe = pipe
    out = clf.score(["a much longer good message", "bad", "good one"])
    assert seen == [["bad", "good one", "a much longer good message"]]
    assert [o["sentiment_label"] for o in out] == ["positive", "negative", "positive"]
    assert clf.score([]) == [] and "torch_dtype" not in built[0]


@pytest.mark.parametrize("cuda,half", [(True, True), (False, False)])
def test_half_precision_only_on_the_gpu(monkeypatch, cuda, half):
    built = _fake_ml(monkeypatch, cuda=cuda, sentiment=[])
    clf = classifier.TransformersClassifier("m", "emo", half=True)
    assert clf.half is half
    assert all(("torch_dtype" in b) is half for b in built)


@pytest.mark.parametrize("device,cuda,expected", [
    ("auto", False, -1), ("auto", True, 0), ("1", True, 1), ("cpu", True, -1), ("-1", True, -1), ("cuda", True, 0), ("cuda:0", True, 0),
    ("cuda:1", True, 1), (" CUDA ", True, 0)])
def test_transformers_backend_picks_the_device(monkeypatch, device, cuda, expected):
    built = _fake_ml(monkeypatch, cuda=cuda, sentiment=[])
    classifier.TransformersClassifier("m", None, device=device)
    assert built[0]["device"] == expected


@pytest.mark.parametrize("device,cuda,says", [
    ("cuda", False, "the worker sees no NVIDIA graphics card."), ("0", False, "sees no NVIDIA"), ("cuda:2", True, "sees only 2 NVIDIA graphics cards."),
    ("gpu", True, "it can be auto, cpu, cuda"), ("cuda:", True, "it can be auto"), ("mps", False, "it can be auto"), (" ", True, "it can be auto")])
def test_a_device_it_cant_use_is_refused_before_a_model_is_loaded(monkeypatch, device, cuda, says):
    built = _fake_ml(monkeypatch, cuda=cuda)
    with pytest.raises(classifier.CannotUse, match=says) as e:
        classifier.get_classifier(_cfg(backend="transformers", device=device))
    assert built == [] and "TEALEAVES__ANALYSIS__CLASSIFIER__DEVICE in .env" in str(e.value)
    assert classifier._cached is None  # the next job looks again


def test_the_number_of_the_first_card_isnt_taken_for_no_setting(monkeypatch):
    _fake_ml(monkeypatch, cuda=False)
    with pytest.raises(classifier.CannotUse, match="sees no NVIDIA"):
        classifier.get_classifier(_cfg(backend="transformers", device=0))
    assert [classifier.set_device(_cfg(device=d)) for d in (None, "", "auto", 1)] == ["auto", "auto", "auto", "1"]


def test_a_test_that_failed_on_the_device_isnt_about_another_one():
    from tealeaves import model_test
    auto, second = (model_test.about(_cfg(device=d), "sentiment", {}) for d in ("auto", "cuda:1"))
    assert second == f"{auto} on cuda:1" and auto.endswith("sentiment  ")  # as it was stored before


def _numbers(n):
    return tuple(f"LABEL_{i}" for i in range(n))


@pytest.mark.parametrize("key,labels,fits", [
    ("sentiment_model", ("negative", "neutral", "positive"), True), ("sentiment_model", ("NEGATIVE", "POSITIVE"), True),
    ("sentiment_model", _numbers(3), True), ("sentiment_model", ("NEG", "NEU", "POS"), False), ("sentiment_model", _numbers(2), False),
    ("sentiment_model", ("very negative", "negative", "neutral", "positive", "very positive"), False),
    ("sentiment_model", tuple(f"{n} stars" for n in range(1, 8)), False), ("emotion_model", ("joy", "anger"), True),
    ("emotion_model", _numbers(6), False),
    ("emotion_model", ("0", "1", "2"), False), ("emotion_model", ("joy", "LABEL_1"), False), ("formality_model", ("formal", "informal"), True), ("formality_model", _numbers(2), True),
    ("formality_model", ("casual", "polite"), False), ("formality_model", ("formal", "casual"), True), ("formality_model", _numbers(3), False)])
def test_a_model_whose_labels_it_cant_read_is_refused(monkeypatch, key, labels, fits):
    _fake_ml(monkeypatch, labels={"another": labels})
    c = _cfg(**{"backend": "transformers", key: "another"})
    if fits:
        assert classifier.get_classifier(c)
        return
    with pytest.raises(classifier.CannotUse, match=f"another can't be used, as its labels are .*{key.upper()} in .env") as e:
        classifier.get_classifier(c)
    assert labels[0].lower() in str(e.value) and len(str(e.value)) < 330 and classifier._cached is None


@needs_db
def test_nothing_is_scored_by_a_model_it_cant_read_and_the_page_says_why(conn, monkeypatch):
    from tealeaves import jobs, models, worker
    _seed(conn)
    _fake_ml(monkeypatch, labels={"another": ("NEG", "POS")})
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND", "transformers")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__CLASSIFIER__SENTIMENT_MODEL", "another")
    waits = _needs(conn)
    jobs.enqueue(conn, "classify", {})
    conn.commit()
    for _ in range(9):  # as often as it is tried again
        conn.execute("UPDATE jobs SET run_after = now() - interval '1 day'")
        if (job := jobs.claim(conn, "gpu")) is None:
            break
        conn.commit()
        worker._run("gpu", conn, cfg.Config.load(conn), *job)
    assert _scores(conn) == {} and _needs(conn) == waits
    role = next(r for r in models.roles(conn, cfg.Config.load(conn)) if r.id == "sentiment")
    assert role.state == "failing" and role.note.startswith("The mood model another can't be used, as its labels are neg, pos.")
    assert role.note.endswith("TEALEAVES__ANALYSIS__CLASSIFIER__SENTIMENT_MODEL in .env.")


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
    return {r[0] for r in conn.execute("SELECT message_id FROM message_rescore")}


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
    assert classifier.active_model(conn, _cfg(backend="lexicon")) == ("lexicon", "1")


@needs_db
def test_classify_pending_works_in_batches_and_rescores_in_place(conn):
    ids = _seed(conn)
    c = _cfg(backend="lexicon")
    assert classifier.classify_pending(conn, c, limit=1) == 1
    assert set(_scores(conn)) == {ids["happy"]}
    assert classifier.classify_pending(conn, c, limit=1) == 1
    conn.execute("UPDATE messages SET body = 'so sad and angry' WHERE id = %s", (ids["happy"],))  # queued by edit
    assert classifier.classify_pending(conn, c) == 1
    assert _scores(conn)[ids["happy"]][1] == "negative"
    assert conn.execute("SELECT count(*) FROM message_scores").fetchone()[0] == 2  # updated, not added


@needs_db
def test_active_model_is_the_one_with_the_most_scores(conn):
    assert classifier.active_model(conn, _cfg(backend="lexicon")) is None
    ids = _seed(conn)
    for i, mid in enumerate(ids.values()):
        conn.execute("INSERT INTO message_scores (message_id, model, model_version) VALUES (%s, %s, '1')",
                     (mid, "xlm-t" if i < 4 else "lexicon"))
    assert classifier.active_model(conn, _cfg(backend="lexicon")) == ("xlm-t", "1")


# ---------- sentiment-check (#88) ----------

class _TwoPrecisions:
    """Stands in for the transformers classifier: half precision flips the label of texts containing 'flip'."""
    gpu = True

    def __init__(self, model, emotion, device, batch, half=False):
        self.half = half and self.gpu

    def score(self, texts):
        out = []
        for t in texts:
            s = 0.5 if "good" in t else -0.5
            flipped = self.half and "flip" in t
            out.append({"sentiment": -s if flipped else s + (0.001 if self.half else 0),
                        "sentiment_label": ("negative" if s > 0 else "positive") if flipped else
                        ("positive" if s > 0 else "negative"), "emotion": None, "language": "en"})
        return out


def _check_messages(conn, bodies):
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana Example') RETURNING id").fetchone()[0]
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id) "
                        "VALUES ('telegram', 'c', 'direct', %s) RETURNING id", (pid,)).fetchone()[0]
    for i, b in enumerate(bodies):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, sent_at, body) VALUES (%s, %s, %s, %s)",
                     (chat, str(i), T0 + timedelta(minutes=i), b))
    conn.commit()


@needs_db
def test_sentiment_check_passes_when_half_precision_keeps_the_labels(conn, monkeypatch, capsys):
    from tealeaves.__main__ import main
    _check_messages(conn, ["good day", "bad day", "can lah good", "好累 bad"] * 5)
    monkeypatch.setattr(classifier, "TransformersClassifier", _TwoPrecisions)
    main(["sentiment-check", "-n", "12"])
    out = capsys.readouterr().out
    assert "12 messages (4 english, 4 singlish, 4 chinese)." in out
    assert "Labels the same at half precision: 100.00% (needs 99.5%)." in out
    assert "Largest change in one person's mean score: 0.0010 (needs 0.01 or less, 1 people)." in out
    assert "set analysis.classifier.half_precision: true." in out


@needs_db
def test_sentiment_check_fails_when_labels_change_and_explains_other_stops(conn, monkeypatch, capsys):
    from tealeaves.__main__ import main
    monkeypatch.setattr(classifier, "TransformersClassifier", _TwoPrecisions)
    with pytest.raises(SystemExit, match="no messages to score yet"):
        main(["sentiment-check"])
    _check_messages(conn, ["good flip", "good day", "bad day"])
    with pytest.raises(SystemExit) as e:
        main(["sentiment-check", "-n", "3"])
    assert e.value.code == 1 and "Half precision changes the results: keep it off." in capsys.readouterr().out
    monkeypatch.setattr(_TwoPrecisions, "gpu", False)
    with pytest.raises(SystemExit, match="no GPU here"):
        main(["sentiment-check", "-n", "3"])

    def no_torch(*a, **kw):
        raise ImportError("torch")

    monkeypatch.setattr(classifier, "TransformersClassifier", no_torch)
    with pytest.raises(SystemExit, match="needs the GPU worker image"):
        main(["sentiment-check", "-n", "3"])


@needs_db
def test_rescore_queues_every_message_with_text_and_a_scoring_job(conn, capsys):
    from tealeaves.__main__ import main
    ids = _seed(conn)
    classifier.classify_pending(conn, _cfg(backend="lexicon"))
    conn.commit()
    main(["rescore"])
    assert "2 messages queued for scoring again." in capsys.readouterr().out  # the two scored; two still wait
    assert _needs(conn) == {ids["happy"], ids["sad"], ids["hidden"], ids["big"]}
    assert conn.execute("SELECT type FROM jobs").fetchall() == [("classify",)]



@needs_db
def test_a_rescore_never_writes_to_messages_and_unchanged_scores_are_left_alone(conn):
    """#106: one rescore used to rewrite every message twice, flag set and flag cleared. Now messages keeps its row
    versions, and a score that comes out the same isn't written again."""
    ids = _seed(conn)
    c = _cfg(backend="lexicon")
    classifier.classify_pending(conn, c)
    conn.commit()
    msgs = dict(conn.execute("SELECT id, xmin::text FROM messages").fetchall())
    scores = dict(conn.execute("SELECT message_id, xmin::text FROM message_scores").fetchall())
    conn.execute("""INSERT INTO message_rescore (message_id) SELECT id FROM messages
                    WHERE body IS NOT NULL AND coalesce(media_type, '') <> 'service' ON CONFLICT DO NOTHING""")
    conn.commit()
    assert classifier.classify_pending(conn, c) == 2
    conn.commit()
    assert dict(conn.execute("SELECT id, xmin::text FROM messages").fetchall()) == msgs
    assert dict(conn.execute("SELECT message_id, xmin::text FROM message_scores").fetchall()) == scores
    assert _needs(conn) == {ids["hidden"], ids["big"]}   # excluded and skipped chats still wait


@needs_db
def test_new_and_edited_messages_wait_for_a_score_and_text_less_ones_never_do(conn):
    ids = _seed(conn)
    assert {ids["happy"], ids["sad"]} <= _needs(conn)
    assert not ({ids[k] for k in ids if k not in ("happy", "sad", "hidden", "big")} & _needs(conn))
    classifier.classify_pending(conn, _cfg(backend="lexicon"))
    conn.execute("UPDATE messages SET word_count = 9 WHERE id = %s", (ids["happy"],))   # not an edit of the text
    assert ids["happy"] not in _needs(conn)
    conn.execute("UPDATE messages SET body = body WHERE id = %s", (ids["happy"],))      # the same text again
    assert ids["happy"] not in _needs(conn)
    conn.execute("UPDATE messages SET body = 'edited' WHERE id = %s", (ids["happy"],))
    assert ids["happy"] in _needs(conn)
    conn.execute("DELETE FROM messages WHERE id = %s", (ids["happy"],))
    assert ids["happy"] not in _needs(conn)   # gone with its message


@needs_db
def test_the_figures_use_the_model_that_is_set_once_it_has_caught_up(conn, monkeypatch):
    """#458. Until then those of the one before, and the Models page says so."""
    from tealeaves import db, models, runs
    from tealeaves.analysis import stats

    def score(model, *names):
        for name in names:
            conn.execute("INSERT INTO message_scores (message_id, model, model_version, sentiment) VALUES (%s, %s, '1', 0) ON CONFLICT DO NOTHING",
                         (ids[name], model))

    def counted():
        run = runs.start(conn, "rollups", c, models={"sentiment": "@".join(classifier.active_model(conn, c) or ()) or None})
        stats.rebuild_rollups(conn, c, db.ensure_me(conn, c), run_id=run)
        runs.finish(conn, run, "done")
        conn.commit()
        return next(r for r in models.roles(conn, c) if r.id == "sentiment").note

    ids = _seed(conn)
    c = _cfg(backend="transformers", sentiment_model="maker/second")
    assert classifier.active_model(conn, c) is None and "still use" not in counted()
    score("maker/first", "happy", "sad", "hidden", "big", "pinned")  # three of them nothing scores again: a chat kept out, one too big, a service message
    score("maker/second", "sad")
    assert classifier.active_model(conn, c) == ("maker/first", "1")
    assert ("The figures still use the scores of first. This one takes over once it has scored your earlier messages too, "
            "which the last command starts.") in counted()
    score("maker/second", "happy")
    assert classifier.active_model(conn, c) == ("maker/second", "1") and "still use" not in counted()
    assert classifier.active_model(conn, _cfg(backend="transformers", sentiment_model="maker/first")) == ("maker/first", "1")
    # the word list, and back: a worker without PyTorch stores its scores under its own name, whatever is set
    c = _cfg(backend="lexicon", sentiment_model="maker/second")
    score("lexicon", "sad")
    assert classifier.active_model(conn, c)[0] != "lexicon" and "still use the scores of" in counted()
    score("lexicon", "happy")
    assert classifier.active_model(conn, c) == ("lexicon", "1") and "still use" not in counted()


@needs_db
def test_new_messages_dont_make_a_model_catch_up(conn):
    """Those are scored by the one that is set alone. The history would lose its mood while most of it has only the other's."""
    c = _cfg(backend="transformers", sentiment_model="second")
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', '1', 'direct') RETURNING id").fetchone()[0]

    def score(model, first, last):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sent_at, body) SELECT %s, g, now(), 'hi' FROM generate_series(%s::int, %s::int) g
                        ON CONFLICT DO NOTHING""", (chat, first, last))
        conn.execute("""INSERT INTO message_scores (message_id, model, model_version) SELECT id, %s, '1' FROM messages
                        WHERE platform_message_id::int BETWEEN %s AND %s""", (model, first, last))
        return classifier.active_model(conn, c)[0]
    assert score("first", 1, 200) == "first"
    assert score("second", 201, 400) == "first"  # as many, and none that the other has
    assert score("second", 1, 197) == "second"  # the rest was scored again, but for a few
    conn.execute("DELETE FROM message_scores WHERE model = 'second' AND message_id IN (SELECT id FROM messages WHERE platform_message_id::int <= 200)")
    assert score("second", 1, 190) == "second"  # by now it has scored the most
    conn.execute("DELETE FROM message_scores WHERE model = 'second' AND message_id IN (SELECT id FROM messages WHERE platform_message_id::int > 200)")
    assert classifier.active_model(conn, c)[0] == "first"  # 190 of 200 aren't enough
    assert score("second", 191, 198) == "second"  # all but a few are
