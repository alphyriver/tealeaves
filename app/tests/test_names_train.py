"""Training the name model on the archive (tealeaves.privacy.names_train, #67), against a real Postgres.

Covers which names are learned from, the split by person (no held-out name in the training data), the cap per
name and the messages without names, the labels per token, the training loop through stand-ins for torch and
transformers (test_names_real.py runs it for real where they are installed), the counts on the test side, waiting
for the GPU queue, and writing the weights once. All names are invented.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import contextlib
import functools
import json
import os
import sys
import types
import weakref
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from tealeaves import config as cfg
from tealeaves import jobs
from tealeaves import db
from tealeaves.privacy import forgotten_names, names, names_train

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _person(conn, name, nicknames=(), username=None, forgotten=False):
    pid = conn.execute("INSERT INTO persons (display_name, nicknames, forgotten_at) VALUES (%s, %s, %s) RETURNING id",
                       (name, list(nicknames), datetime.now(timezone.utc) if forgotten else None)).fetchone()[0]
    if username:
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id, username) "
                     "VALUES (%s, 'telegram', %s, %s)", (pid, f"u{pid}", username))
    return pid


def _chat(conn, key, excluded=False):
    return conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, excluded) VALUES ('telegram', %s, "
                        "'direct', %s) RETURNING id", (key, excluded)).fetchone()[0]


def _messages(conn, chat, bodies, media=None):
    n = conn.execute("SELECT count(*) FROM messages").fetchone()[0]
    for k, body in enumerate(bodies):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count, "
                     "media_type) VALUES (%s, %s, true, now(), %s, 3, %s)", (chat, f"m{n + k}", body, media))


def test_held_out_is_the_same_everywhere_and_close_to_the_share():
    picks = [names_train.held_out(i, 7, 0.2) for i in range(2000)]
    assert picks == [names_train.held_out(i, 7, 0.2) for i in range(2000)]
    assert 0.17 < sum(picks) / 2000 < 0.23
    assert picks != [names_train.held_out(i, 8, 0.2) for i in range(2000)]
    assert not any(names_train.held_out(i, 7, 0.0) for i in range(100))


def test_names_come_from_contacts_without_ordinary_words_placeholders_or_forgotten_people(conn):
    a = _person(conn, "Zorblax Quintessa Vey", nicknames=["Zozo", "joy"], username="@zq_vey")
    b = _person(conn, "Joy Lim")  # every part an ordinary word or surname: nothing to learn from
    c = _person(conn, "陈小明")
    _person(conn, "Unknown 4242")
    _person(conn, "Mirelda Toviq", forgotten=True, username="mirelda_t")
    d = _person(conn, "Zozo Brannoch")
    forms = names_train.name_forms(conn)
    assert forms == {"zorblax quintessa vey": {a}, "zorblax": {a}, "quintessa": {a}, "vey": {a},
                     "zorblax quintessa": {a}, "quintessa vey": {a}, "zozo": {a, d}, "zq_vey": {a},
                     "陈小明": {c}, "zozo brannoch": {d}, "brannoch": {d}}
    assert b not in set().union(*forms.values())


def test_the_pattern_finds_names_as_whole_words_with_usernames_and_chinese():
    pat = names_train._pattern({"zorblax": {1}, "mei ling": {2}, "陈小明": {3}, "zq_vey": {1}})
    text = "ZORBLAX said mei   ling met 陈小明说 and @zq_vey, not zorblaxes or x@zorblax"
    assert [m.group(0) for m in pat.finditer(text)] == ["ZORBLAX", "mei   ling", "陈小明", "@zq_vey"]
    assert names_train._form("@ZQ_Vey") == "zq_vey" and names_train._form("Mei   Ling") == "mei ling"
    assert names_train._pattern({"陈小明": {1}}).search("陈小明")
    assert names_train._pattern({"abc": {1}}).search("abc")


def _two_sides(conn):
    """Contacts until one is held out and one isn't (seed 7, half held out), each with messages naming them."""
    people = {}
    for k, name in enumerate(["Zorblax", "Quintessa", "Mirelda", "Toviq", "Brannoch", "Ysolde", "Kadrimo"]):
        pid = _person(conn, name)
        people.setdefault(names_train.held_out(pid, 7, 0.5), []).append((pid, name.lower()))
    assert people[True] and people[False]
    return people


def test_collect_splits_by_person_caps_each_name_and_keeps_some_messages_without_names(conn):
    people = _two_sides(conn)
    held_name, kept_name = people[True][0][1], people[False][0][1]
    chat = _chat(conn, "a")
    _messages(conn, chat, [f"see you later {kept_name}" for _ in range(6)]
              + [f"{held_name} and {kept_name} are coming" for _ in range(2)]
              + [f"ask {held_name} lah" for _ in range(3)] + [f"filler {i}" for i in range(40)])
    _messages(conn, chat, [f"{kept_name} joined"], media="service")
    _messages(conn, _chat(conn, "b", excluded=True), [f"{kept_name} in an excluded chat"] * 5)
    conn.commit()
    st = names_train.Settings(test_share=0.5, per_form=4, negatives=0.5)
    train, test, counts = names_train.collect(conn, names_train.name_forms(conn), st)
    train_named = [e for e in train if e.spans]
    test_named = [e for e in test if e.spans]
    # nothing a held-out person is called is in the training data, named or unnamed
    assert not any(held_name in e.text.lower() for e in train)
    assert all(held_name in e.text.lower() for e in test_named)
    # the kept name is capped at 4 messages, counting the test side's; a message that also names someone under the
    # cap is still kept
    assert sum(kept_name in e.text.lower() and held_name not in e.text.lower() for e in train_named + test_named) <= 4
    assert sum(held_name in e.text.lower() for e in test_named) == 4
    for e in test_named:
        for s, t, held in e.spans:
            assert held == (e.text[s:t].lower() == held_name)
    assert counts["train_messages"] == len(train_named) and counts["test_messages"] == len(test_named)
    assert counts["train_without_names"] == len(train) - len(train_named) <= len(train_named) // 2 + 1
    assert counts["people"] == 7 and counts["people_held_out"] == len(people[True])
    assert counts["names"] == 7 and counts["names_held_out"] == len(people[True])
    assert "joined" not in " ".join(e.text for e in train + test)
    assert "excluded" not in " ".join(e.text for e in train + test)


def test_collect_stops_at_max_messages_and_reads_at_most_max_chars(conn):
    people = _two_sides(conn)
    name = people[False][0][1]
    _messages(conn, _chat(conn, "a"), [f"{name} " + "x" * 50 for _ in range(10)] + ["no names"])
    conn.commit()
    st = names_train.Settings(test_share=0.5, max_messages=3, max_chars=20, negatives=0.0)
    train, test, counts = names_train.collect(conn, names_train.name_forms(conn), st)
    assert counts["train_messages"] + counts["test_messages"] == 3
    assert all(len(e.text) <= 20 for e in train + test)
    assert counts["test_without_names"] == 0  # no message on the test side: none without names either


class _Presidio:
    """Presidio stand-in: every word in people is a PERSON (score 0.9), "Lowscore" scores 0.3."""
    supported_languages = ["en", "zh"]

    def __init__(self, people, fail=False):
        self.people, self.fail, self.langs = people, fail, []

    def analyze(self, text, language, entities):
        assert entities == ["PERSON"]
        self.langs.append(language)
        if self.fail:
            raise RuntimeError("model missing")
        out = []
        for w, score in [(w, 0.9) for w in self.people] + [("Lowscore", 0.3)]:
            i = text.find(w)
            if i >= 0:
                out.append(types.SimpleNamespace(start=i, end=i + len(w), score=score))
        return out


def test_the_flagger_unites_presidio_the_capitalised_word_pass_and_a_model_without_refused_words(monkeypatch):
    from tealeaves.privacy import anonymiser as an
    monkeypatch.setattr(an, "shared_presidio", lambda: _Presidio(["quintessa", "the"]))
    model = _Finder(["mirelda"])
    f = names_train.Flagger(model=model)
    text = "ask quintessa and mirelda about Ysolde and Lowscore, the bus"
    assert sorted(f.spans(text)) == [(4, 13), (18, 25), (32, 38), (43, 51)]  # "the" is refused; Lowscore is caps only
    assert f.engine.langs == ["en"]
    f.spans("陈小明说好")
    assert f.engine.langs[-1] == "zh"
    assert f.spans("   ") == []
    monkeypatch.setattr(an, "shared_presidio", lambda: _Presidio(["quintessa"], fail=True))
    # What Presidio failed on could hold any name, so no word of it is taught as an ordinary one ("ask" is refused).
    assert names_train.Flagger().spans("ask quintessa") == [(4, 13)]
    assert names_train.Flagger(presidio=False).engine is None


def test_the_flagger_skips_finds_inside_a_town_name_as_the_anonymiser_does(monkeypatch):
    from tealeaves.privacy import anonymiser as an
    monkeypatch.setattr(an, "shared_presidio", lambda: _Presidio(["Kio"]))
    f = names_train.Flagger(model=_Finder(["Mo"]), loc=an.locale(("sg",)))  # a Singapore town (#204)
    text = "near Ang Mo Kio with Ysolde"
    assert f.spans(text) == [(text.index("Ysolde"), len(text))]  # "Mo" and "Kio" lie inside the town's name


class _Flags:
    """A flagger that reports each of words where it occurs."""

    def __init__(self, words):
        self.words, self.batches = words, []

    def spans_many(self, texts):
        self.batches.append(len(texts))
        return [[(s, e) for s, e, _p in found] for found in _Finder(self.words).find(texts)]


def test_names_other_detectors_find_are_left_out_of_the_loss_and_out_of_the_negatives(conn):
    """#77: a name that isn't a contact's must not be taught as "not a name"."""
    people = _two_sides(conn)
    kept = people[False][0][1]
    _messages(conn, _chat(conn, "a"), [f"{kept} met brannochzz at noon", "brannochzz said hi"]
              + [f"filler {i}" for i in range(6)])
    conn.commit()
    st = names_train.Settings(test_share=0.0, negatives=1.0)
    train, test, counts = names_train.collect(conn, names_train.name_forms(conn), st,
                                              _Flags(["brannochzz", kept, "noon"]))
    (named,) = [e for e in train if e.spans]
    assert named.ignore == [(named.text.index("brannochzz"), named.text.index("brannochzz") + 10),
                            (named.text.index("noon"), named.text.index("noon") + 4)]  # the contact's own name isn't
    assert not any("brannochzz" in e.text for e in train if not e.spans)  # set aside as an example of no names
    assert counts["other_names_ignored"] == 2 and counts["train_without_names_set_aside"] == 1
    (f,) = names_train.encode(_WordTokenizer(), [named], 16)
    assert f["labels"] == [-100, 1, 0, -100, 0, -100, -100]


def test_test_side_messages_without_names_keep_the_ones_other_detectors_flag(conn):
    """#77: only training drops them; on the test side they are the hard cases for the ordinary-words count."""
    people = _two_sides(conn)
    held_name, kept_name = people[True][0][1], people[False][0][1]
    _messages(conn, _chat(conn, "a"), [f"{held_name} and {kept_name} are coming" for _ in range(4)]
              + [f"brannochzz said hi {i}" for i in range(40)])
    conn.commit()
    st = names_train.Settings(test_share=0.5, negatives=100.0, per_form=10)
    train, test, counts = names_train.collect(conn, names_train.name_forms(conn), st, _Flags(["brannochzz"]))
    assert not any("brannochzz" in e.text for e in train)
    flagged_test = [e for e in test if not e.spans and "brannochzz" in e.text]
    assert flagged_test and counts["test_without_names"] == len(flagged_test)
    assert counts["train_without_names_set_aside"] == 40 - len(flagged_test)


def test_collect_hands_the_flagger_messages_in_batches(conn, monkeypatch):
    people = _two_sides(conn)
    kept = people[False][0][1]
    _messages(conn, _chat(conn, "a"), [f"{kept} met brannochzz {i}" for i in range(5)]
              + [f"brannochzz said hi {i}" for i in range(7)] + [f"filler {i}" for i in range(7)])
    conn.commit()
    monkeypatch.setattr(names_train, "FLAG_BATCH", 3)
    flags = _Flags(["brannochzz"])
    st = names_train.Settings(test_share=0.0, negatives=100.0, per_form=10)
    train, _test, counts = names_train.collect(conn, names_train.name_forms(conn), st, flags)
    assert max(flags.batches) <= 3 and sum(flags.batches) == 5 + 14  # every message once, at most 3 at a time
    assert counts["other_names_ignored"] == 5 and counts["train_without_names_set_aside"] == 7
    assert all(e.ignore for e in train if e.spans) and counts["train_without_names"] == 7


class _WordTokenizer:
    """One token per word, special tokens at both ends, cut at max_length."""

    def __call__(self, texts, truncation=True, max_length=512, return_offsets_mapping=True):
        import re
        ids, masks, offs = [], [], []
        for t in texts:
            words = [(m.start(), m.end()) for m in re.finditer(r"\S+", t)][:max_length - 2]
            offs.append([(0, 0)] + words + [(0, 0)])
            ids.append(list(range(len(words) + 2)))
            masks.append([1] * (len(words) + 2))
        return {"input_ids": ids, "attention_mask": masks, "offset_mapping": offs}


def test_encode_labels_the_first_token_of_each_name_b_and_the_rest_i():
    ex = names_train.Example("ask mei ling and zorblax", [(4, 12, False), (17, 24, True)])
    (f,) = names_train.encode(_WordTokenizer(), [ex], 16)
    assert f["labels"] == [-100, 0, 1, 2, 0, 1, -100]
    assert f["input_ids"] == list(range(7)) and f["attention_mask"] == [1] * 7
    (f,) = names_train.encode(_WordTokenizer(), [names_train.Example("no names here")], 16)
    assert f["labels"] == [-100, 0, 0, 0, -100]


# ---------- training, through stand-ins ----------

class _T(list):
    def to(self, device):
        return self


def _fake_training(monkeypatch, cuda=False, bf16=True):
    torch = types.ModuleType("torch")
    log = {"steps": 0, "lr": [], "autocast": 0, "seed": None, "clipped": 0}
    torch.manual_seed = lambda s: log.__setitem__("seed", s)
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda, is_bf16_supported=lambda: bf16)
    torch.bfloat16 = "bf16"

    class Autocast:
        def __init__(self, device, dtype):
            assert (device, dtype) == ("cuda", "bf16")

        def __enter__(self):
            log["autocast"] += 1

        def __exit__(self, *a):
            return False

    torch.autocast = Autocast

    class AdamW:
        def __init__(self, params, lr, weight_decay):
            self.lr = lr

        def step(self):
            log["steps"] += 1

        def zero_grad(self):
            pass

    class LambdaLR:
        def __init__(self, opt, fn):
            self.fn, self.k = fn, 0
            log["lr"].append(fn(0))

        def step(self):
            self.k += 1
            log["lr"].append(self.fn(self.k))

    torch.optim = types.SimpleNamespace(AdamW=AdamW, lr_scheduler=types.SimpleNamespace(LambdaLR=LambdaLR))
    torch.nn = types.SimpleNamespace(utils=types.SimpleNamespace(
        clip_grad_norm_=lambda params, norm: log.__setitem__("clipped", log["clipped"] + 1)))

    class Loss:
        def backward(self):
            pass

        def item(self):
            return 0.5

    class Model:
        def __init__(self, **kw):
            self.kw = kw

        def to(self, device):
            log["device"] = device

        def train(self):
            log["mode"] = "train"

        def eval(self):
            log["mode"] = "eval"

        def parameters(self):
            return []

        def __call__(self, **batch):
            assert set(batch) == {"input_ids", "attention_mask", "labels"}
            log.setdefault("batches", []).append(len(batch["labels"]))
            return types.SimpleNamespace(loss=Loss())

    tf = types.ModuleType("transformers")
    tf.AutoTokenizer = types.SimpleNamespace(from_pretrained=lambda base: _WordTokenizer())

    def model_from(base, num_labels, id2label, label2id):
        log["labels"] = (num_labels, id2label, label2id)
        return Model()

    tf.AutoModelForTokenClassification = types.SimpleNamespace(from_pretrained=model_from)

    def collator(tokenizer):
        return lambda feats: {k: _T([f[k] for f in feats]) for k in feats[0]}

    tf.DataCollatorForTokenClassification = collator
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", tf)
    return log


def _ex(n):
    return [names_train.Example(f"ask zorblax {i}", [(4, 11, False)]) for i in range(n)]


def test_train_runs_every_batch_for_every_epoch_with_warm_up_and_decay(monkeypatch):
    log = _fake_training(monkeypatch)
    st = names_train.Settings(base="base-x", device="auto", epochs=2, batch_size=4, seed=11)
    model, tok = names_train.train(_ex(10), st)
    assert log["seed"] == 11 and log["device"] == "cpu" and log["mode"] == "eval"
    assert log["labels"] == (3, {0: "O", 1: "B-PER", 2: "I-PER"}, {"O": 0, "B-PER": 1, "I-PER": 2})
    assert log["batches"] == [4, 4, 2] * 2 and log["steps"] == 6 and log["clipped"] == 6
    assert log["autocast"] == 0  # no GPU
    assert log["lr"][0] == 1.0 and log["lr"][-1] == 0.0 and max(log["lr"]) == 1.0
    assert isinstance(tok, _WordTokenizer)


@pytest.mark.parametrize("bf16,expected", [(True, 3), (False, 0)])
def test_train_uses_bfloat16_on_a_gpu_that_has_it(monkeypatch, bf16, expected):
    log = _fake_training(monkeypatch, cuda=True, bf16=bf16)
    names_train.train(_ex(3), names_train.Settings(epochs=3, batch_size=4))
    assert log["device"] == "cuda" and log["autocast"] == expected


def test_covered_needs_every_letter_of_a_name():
    text = "ask mei ling now"
    assert names_train._covered(text, 4, 12, [(4, 7, 0.9), (8, 12, 0.8)])
    assert not names_train._covered(text, 4, 12, [(4, 7, 0.9)])
    assert names_train._covered(text, 4, 12, [(0, 16, 0.9)])


class _Finder:
    def __init__(self, words):
        self.words = words

    def find(self, texts):
        out = []
        for t in texts:
            spans = []
            for w in self.words:
                i = t.find(w)
                if i >= 0:
                    spans.append((i, i + len(w), 0.9))
            out.append(spans)
        return out


def test_evaluate_counts_held_out_names_by_case_and_ordinary_words_replaced():
    examples = [
        names_train.Example("ask zorblax lah", [(4, 11, True)]),
        names_train.Example("Quintessa said ok", [(0, 9, True)]),
        names_train.Example("mirelda and toviq", [(0, 7, True), (12, 17, False)]),
        names_train.Example("the house was nice"),
        names_train.Example("nothing here"),
    ]
    r = names_train.evaluate(_Finder(["zorblax", "Quintessa", "house was"]), examples)
    assert r == {"mentions": 3, "mentions_lower": 2, "mentions_capitalised": 1, "caught": 2, "caught_lower": 1,
                 "caught_capitalised": 1, "words_without_names": 6, "ordinary_replaced": 2}
    assert names_train.evaluate(_Finder([]), []) == {}
    assert names_train.recall_line(r) == (
        "names of held-out people found: 2 of 3 (66.7%); written in lower case 1 of 2 (50.0%); "
        "capitalised 1 of 1 (100.0%)")
    assert names_train.recall_line({}) == (
        "names of held-out people found: none; written in lower case none; capitalised none")


def test_gpu_free_waits_for_the_gpu_queue_or_stops(conn):
    names_train.gpu_free(conn, wait=False)  # nothing queued: returns
    jid = jobs.enqueue(conn, "classify", {})
    jobs.enqueue(conn, "rollups", {})  # the cpu queue doesn't count
    conn.commit()
    with pytest.raises(SystemExit, match="1 jobs are waiting for the GPU"):
        names_train.gpu_free(conn, wait=False)
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        conn.execute("UPDATE jobs SET status = 'done' WHERE id = %s", (jid,))
        conn.commit()

    names_train.gpu_free(conn, wait=True, poll_seconds=5, sleep=sleep)
    assert slept == [5]


def test_holding_gpu_holds_the_queue_waits_for_a_started_job_and_lets_go_however_the_block_ends(conn, monkeypatch):
    """#78: the worker claims no GPU job while training holds the queue."""
    waited = []
    monkeypatch.setattr(names_train, "gpu_free", lambda conn, wait, poll, sleep: waited.append(wait))
    started = jobs.enqueue(conn, "classify", {})  # claimed by the worker just before the hold
    conn.execute("UPDATE jobs SET status = 'running' WHERE id = %s", (started,))
    conn.commit()
    slept, held = [], []

    def sleep(seconds):
        slept.append(seconds)
        held.append(jobs.gpu_hold(conn))
        conn.execute("UPDATE jobs SET status = 'done' WHERE id = %s", (started,))
        conn.commit()

    with names_train.holding_gpu(conn, "name model training", wait=False, poll_seconds=7, sleep=sleep) as keep:
        assert waited == [False] and slept == [7] and held[0]["by"] == "name model training"
        first = jobs.gpu_hold(conn)["until"]
        keep()
        assert jobs.gpu_hold(conn)["until"] >= first
    assert jobs.gpu_hold(conn) is None
    with pytest.raises(RuntimeError):
        with names_train.holding_gpu(conn, "name model check", sleep=sleep):
            assert jobs.gpu_hold(conn)["by"] == "name model check"
            raise RuntimeError("training failed")
    assert jobs.gpu_hold(conn) is None


def test_holding_gpu_waits_for_another_jobs_hold_and_keeps_its_own(conn, monkeypatch, caplog):
    """#78: a second one-off job waits (or stops with --no-wait) while the first holds the GPU, and the first one
    letting go doesn't end the second one's hold."""
    monkeypatch.setattr(names_train, "gpu_free", lambda conn, wait, poll, sleep: None)
    jobs.hold_gpu(conn, "first", "name model training", 1)
    conn.commit()
    with pytest.raises(SystemExit, match="name model training holds the GPU"):
        with names_train.holding_gpu(conn, "name model check", wait=False):
            pass
    assert jobs.gpu_hold(conn)["id"] == "first"
    slept = []

    def sleep(seconds):  # the first job ends while the second waits
        slept.append(seconds)
        jobs.release_gpu(conn, "first")
        conn.commit()

    with names_train.holding_gpu(conn, "name model check", poll_seconds=5, sleep=sleep) as keep:
        assert slept == [5]
        mine = jobs.gpu_hold(conn)
        assert mine["by"] == "name model check"
        jobs.release_gpu(conn, "first")  # a late release by the first job
        conn.commit()
        assert jobs.gpu_hold(conn)["id"] == mine["id"]
        assert keep()
        jobs.release_gpu(conn)  # this hold lapsed and a third job took the GPU
        jobs.hold_gpu(conn, "third", "name model check", 1)
        conn.commit()
        assert not keep() and "another job holds the GPU now" in caplog.text
    assert jobs.gpu_hold(conn)["id"] == "third"  # not this job's to let go


def test_holding_gpu_looks_again_when_another_job_takes_the_gpu_first(conn, monkeypatch):
    def taken(conn, wait, poll, sleep):  # another job takes the hold between the check and this job's own
        with db.tx() as c:
            jobs.hold_gpu(c, "quick", "name model training", 1)

    monkeypatch.setattr(names_train, "gpu_free", taken)
    with pytest.raises(SystemExit, match="name model training holds the GPU"):
        with names_train.holding_gpu(conn, "name model check", wait=False):
            pass


def test_train_calls_on_epoch_after_each_epoch(monkeypatch):
    _fake_training(monkeypatch)
    calls = []
    names_train.train(_ex(3), names_train.Settings(epochs=3, batch_size=4), on_epoch=lambda: calls.append(1))
    assert calls == [1, 1, 1]


# ---------- writing the weights once ----------

class _Saved:
    def __init__(self, files):
        self.files = files

    def save_pretrained(self, path):
        os.makedirs(path, exist_ok=True)
        for f in self.files:
            (path / f).write_text("{}")


@pytest.fixture(autouse=True)
def _key(request, monkeypatch):
    """The names a run left out are kept hashed with a key; tests that forget people make their own."""
    if "test_a_forgotten" not in request.node.name and "in_groups" not in request.node.name:
        real = names_train.forgotten_key
        monkeypatch.setattr(names_train, "forgotten_key", lambda: real() or b"a synthetic key")


def _archive(conn):
    people = _two_sides(conn)
    held, kept = people[True][0][1], people[False][0][1]
    _messages(conn, _chat(conn, "a"), [f"see {kept} later"] * 3 + [f"ask {held} lah"] * 2 + ["no names"] * 4)
    conn.commit()
    return held


def test_run_trains_measures_and_writes_the_weights_once(conn, tmp_path, monkeypatch):
    held = _archive(conn)
    trained = []
    monkeypatch.setattr(names_train, "train", lambda ex, st, on_epoch=None: trained.append(len(ex)) or
                        (_Saved(["config.json", "model.safetensors"]), _Saved(["tokenizer.json"])))
    loaded = []

    class Det(_Finder):
        def __init__(self, path, threshold, device):
            loaded.append((os.path.basename(path), threshold, device))
            super().__init__([held])

    monkeypatch.setattr(names, "TrainedDetector", Det)
    monkeypatch.setenv("TEALEAVES_COMMIT", "abc123")
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"name_model": {"threshold": 0.4}}}))
    out = tmp_path / "names" / "v1"
    out.parent.mkdir()
    printed = []
    st = names_train.Settings(test_share=0.5, device="cpu")
    meta = names_train.run(conn, c, st, str(out), printer=printed.append)
    assert loaded == [("v1.partial", 0.4, "cpu")]  # measured from what was written, before the rename
    assert sorted(p.name for p in out.iterdir()) == ["config.json", "model.safetensors", names.META_FILE,
                                                       "tokenizer.json"]
    assert not (tmp_path / "names" / "v1.partial").exists()
    kept = json.loads((out / names.META_FILE).read_text())
    assert kept == meta and kept["name"] == "v1" and kept["commit"] == "abc123" and kept["base"] == "xlm-roberta-base"
    assert kept["settings"]["test_share"] == 0.5 and kept["held_out"]["mentions"] == 2
    assert kept["held_out"]["caught"] == 2 and kept["train_messages"] == 3 and kept["test_messages"] == 2
    assert trained == [3 + kept["train_without_names"]]
    archive = cfg.get_state(conn, "archive_id")  # which archive it was trained on (#231)
    assert archive and kept["archive_id"] == archive and names.read_meta(out)["archive_id"] == archive
    unseen = names_train.load_unseen(conn, kept["trained_at"])  # the names it can be measured on later (#337)
    assert {f for f in names_train.measured_names(conn) if unseen(f)} == {
        f for f, who in names_train.measured_names(conn).items() if any(names_train.held_out(p, 7, 0.5) for p in who)}
    assert unseen(held) and not unseen("nobody")
    text = "\n".join(printed)
    assert "left out of the loss" in text and "held out to test on" in text
    assert "names of held-out people found: 2 of 2 (100.0%)" in text
    assert f"weights written to {out}" in text and held not in text.replace(str(out), "")
    # written once: a second run stops before reading anything, unless told to replace them
    with pytest.raises(SystemExit, match="written once"):
        names_train.run(conn, c, st, str(out), printer=printed.append)
    assert trained == [trained[0]]
    # GLiNER flags on the training device and is let go before training starts
    gliners, alive, freed = [], [], []
    monkeypatch.setattr(names, "load", lambda c, kind, device: gliners.append((kind, device)) or _Finder([]))
    real_flagger = names_train.Flagger

    def flagger(**kw):
        f = real_flagger(**kw)
        alive.append(weakref.ref(f.model))
        return f

    monkeypatch.setattr(names_train, "Flagger", flagger)
    monkeypatch.setattr(names_train, "_free_gpu", freed.append)
    monkeypatch.setattr(names_train, "train", lambda ex, st, on_epoch=None: trained.append(alive[0]() is None) or
                        (_Saved(["config.json", "model.safetensors"]), _Saved(["tokenizer.json"])))
    st.flag_with_gliner = True
    names_train.run(conn, c, st, str(out), replace=True, printer=printed.append)
    assert trained[1] is True  # GLiNER was gone by the time training started
    assert (out / names.META_FILE).exists() and gliners == [("gliner", "cpu")] and freed == ["cpu"]
    again = json.loads((out / names.META_FILE).read_text())
    assert again["version"] == "3" and again["archive_id"] == archive  # the same database, the same id
    # the GPU is held from training on, entered after the data is built, its keep() given to train(); with GLiNER
    # flagging (on the GPU), from before the data is built
    steps = []

    @contextlib.contextmanager
    def gpu():
        steps.append("hold")
        yield "keep"
        steps.append("release")

    monkeypatch.setattr(names_train, "Flagger", real_flagger)
    monkeypatch.setattr(names_train, "collect", lambda *a, real=names_train.collect, **kw: steps.append("collect")
                        or real(*a, **kw))
    monkeypatch.setattr(names_train, "train", lambda ex, st, on_epoch=None: steps.append(on_epoch) or
                        (_Saved(["config.json", "model.safetensors"]), _Saved(["tokenizer.json"])))
    monkeypatch.setattr(names, "TrainedDetector", lambda *a: steps.append("measure") or _Finder([held]))
    st.flag_with_gliner = False
    names_train.run(conn, c, st, str(out), replace=True, printer=printed.append, gpu=gpu())
    assert steps == ["collect", "hold", "keep", "measure", "release"] and (out / names.META_FILE).exists()
    steps.clear()
    st.flag_with_gliner = True
    names_train.run(conn, c, st, str(out), replace=True, printer=printed.append, gpu=gpu())
    assert steps == ["hold", "collect", "keep", "measure", "release"]


def test_a_contact_added_during_training_isnt_one_of_the_names_it_left_out(conn, tmp_path, monkeypatch):
    """#337: the names are those of when the archive was read, and the record goes by the time kept with the weights,
    which a Forget under way moves back."""
    held = _archive(conn)
    me = _person(conn, "Vex Orrin", forgotten=False)
    conn.commit()

    def train(ex, st, on_epoch=None):
        conn.execute("UPDATE persons SET forgotten_at = now() - interval '1 hour', display_name = 'x' WHERE id = %s", (me,))
        for _ in range(12):  # some of them are held out by their ids
            _person(conn, "Quorra Pell")
        conn.commit()
        return _Saved(["config.json"]), _Saved(["tokenizer.json"])

    monkeypatch.setattr(names_train, "train", train)
    monkeypatch.setattr(names, "TrainedDetector", lambda *a: _Finder([held]))
    given = []
    monkeypatch.setattr(names_train, "collect", lambda *a, real=names_train.collect, **kw: given.append(kw["measured"])
                        or real(*a, **kw))
    out = tmp_path / "v1"
    before = names_train.measured_names(conn)
    meta = names_train.run(conn, cfg.Config(cfg.DEFAULTS), names_train.Settings(test_share=0.5, device="cpu"),
                           str(out), printer=lambda _m: None)
    unseen = names_train.load_unseen(conn, meta["trained_at"])
    now = names_train.measured_names(conn)
    assert any(names_train.held_out(p, 7, 0.5) for p in now["quorra"]) and not unseen("quorra")
    assert unseen(held) and given == [before]


def test_run_stops_before_training_when_the_key_cant_be_read(conn, tmp_path, monkeypatch):
    _archive(conn)
    monkeypatch.setattr(names_train, "forgotten_key", lambda: None)
    with pytest.raises(SystemExit, match="pseudonym.key can't be read"):
        names_train.run(conn, cfg.Config(cfg.DEFAULTS), names_train.Settings(test_share=0.5), str(tmp_path / "v1"))


def test_run_needs_names_and_messages_on_both_sides(conn, tmp_path):
    c = cfg.Config(cfg.DEFAULTS)
    st = names_train.Settings(test_share=0.5)
    with pytest.raises(SystemExit, match="no contact has a name"):
        names_train.run(conn, c, st, str(tmp_path / "v1"))
    _two_sides(conn)
    conn.commit()
    with pytest.raises(SystemExit, match=r"too few messages .* \(0 to train on, 0 to test on\)"):
        names_train.run(conn, c, st, str(tmp_path / "v1"))


def test_free_gpu_empties_the_cuda_cache_only_on_a_gpu(monkeypatch):
    emptied = []
    cuda = types.SimpleNamespace(is_available=lambda: True, empty_cache=lambda: emptied.append(1))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=cuda))
    names_train._free_gpu("cpu")
    assert emptied == []
    names_train._free_gpu("cuda")
    assert emptied == [1]
    cuda.is_available = lambda: False
    names_train._free_gpu("cuda")
    assert emptied == [1]
    monkeypatch.setitem(sys.modules, "torch", None)  # torch not installed: nothing to free
    names_train._free_gpu("cuda")


def test_a_run_that_fails_after_writing_the_weights_leaves_none_behind(conn, tmp_path, monkeypatch):
    _archive(conn)
    monkeypatch.setattr(names_train, "train", lambda ex, st, on_epoch=None:
                        (_Saved(["config.json", "model.safetensors"]), _Saved(["tokenizer.json"])))

    class Broken:
        def __init__(self, path, threshold, device):
            assert os.path.exists(os.path.join(path, "config.json"))  # the weights were written
            raise RuntimeError("out of memory")

    monkeypatch.setattr(names, "TrainedDetector", Broken)
    c = cfg.Config(cfg.DEFAULTS)
    out = tmp_path / "names" / "v1"
    out.parent.mkdir()
    with pytest.raises(RuntimeError):
        names_train.run(conn, c, names_train.Settings(test_share=0.5, device="cpu"), str(out), printer=lambda _m: None)
    assert list(out.parent.iterdir()) == []  # no v1, and no v1.partial


def test_person_forms_follow_the_same_rules_as_name_forms():
    forms = forgotten_names.person_forms("  Ann   Marie Example ", ["Annie", " "], ["@ann_ex"])
    assert {"ann marie example", "ann marie", "marie example", "annie", "ann_ex"} <= forms
    assert forgotten_names.person_forms("Unknown 123", [], []) == set()
    assert all(f == " ".join(f.split()).lower() for f in forms)


def test_a_forgotten_persons_mentions_are_left_out_of_the_loss_and_of_the_negatives(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    people = _two_sides(conn)
    kept = people[False][0][1]
    forgotten_names.forget_names(conn, "Zorvath Quillby", [], [])  # a forgotten person: only hashes remain
    chat = _chat(conn, "a")
    _messages(conn, chat, [f"see {kept} and zorvath later"] * 2 + ["ask zorvath quillby lah"] * 3
              + ["no names here"] * 4)
    conn.commit()
    forms = names_train.name_forms(conn)
    assert not any("zorvath" in f for f in forms)  # never a name to learn
    st = names_train.Settings(test_share=0.0, negatives=1.0)
    train, test, counts = names_train.collect(conn, forms, st, names_train.Flagger(presidio=False))
    with_names = [ex for ex in train if ex.spans]
    assert with_names and all(ex.ignore and ex.text[ex.ignore[0][0]:ex.ignore[0][1]] == "zorvath"
                              for ex in with_names)
    assert all("zorvath" not in ex.text for ex in train if not ex.spans)  # never a message with no names
    assert counts["forgotten_names_ignored"] == len(with_names)
    assert counts["without_names_set_aside_forgotten"] == 3
    # with no key, nothing is matched
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path / "none"))
    assert not forgotten_names.Forgotten.load(conn)


# ---------- measuring in groups (#316) ----------

PEOPLE = ["Zorblax Vey", "Quintessa Orrin", "Wrenfold Askey", "Tamsulin Bray", "Jorvik Penhal", "Maribelle Stroud",
          "Osgrim Tull"]


def _group_archive(conn, tmp_path, monkeypatch, each=20, people=PEOPLE):
    """People with invented names, each mentioned by first name in `each` messages; {first name: person id}."""
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    ids = {name.split()[0].lower(): _person(conn, name) for name in people}
    chat = _chat(conn, "g")
    _messages(conn, chat, [f"see {w} later {k}" for w in ids for k in range(each)] + ["no one here"] * 10)
    conn.commit()
    return ids


def _group_run(monkeypatch, misses=(), sweep=None):
    """Stand-ins for training and the local model. Each trained model remembers what it was trained on and finds
    every name of PEOPLE but those in misses. Returns what happened, in order."""
    import tealeaves.llm
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "reader_model", lambda c: {"model": "ollama/reader", "revision": "aaa"})
    log = types.SimpleNamespace(trained=[], measured=[], steps=[], models=[])

    class Model(_Saved):
        def __init__(self, examples):
            super().__init__(["config.json", "model.safetensors"])
            self.texts = [ex.text for ex in examples]

        def to(self, device):
            log.steps.append(f"to {device}")

    def train(examples, st, on_epoch=None):
        log.steps.append("train")
        assert all(m() is None for m in log.models)  # the last one is let go first, so two never share the GPU
        log.trained.append([ex.text for ex in examples])
        model = Model(examples)
        log.models.append(weakref.ref(model))
        return model, _Saved(["tokenizer.json"])

    class Det:
        def __init__(self, *a):
            raise AssertionError("a run in groups loads nothing from disk")

        @classmethod
        def in_memory(cls, model, tokenizer, threshold, device):
            self = cls.__new__(cls)
            self.model = model
            return self

        def find(self, texts):
            log.steps.append("find")
            log.measured.append((self.model.texts, list(texts)))
            words = [n.split()[0].lower() for n in PEOPLE if n.split()[0].lower() not in misses]
            return _Finder(words).find(texts)

    Det.kind = "trained"

    class LLM:
        def __init__(self, c, conn=None):
            pass

        def complete_json(self, job_type, messages, schema=None, route=None, with_names=True):
            log.steps.append("sweep")
            return sweep(messages[-1]["content"]) if sweep else {"items": []}

    monkeypatch.setattr(names_train, "train", train)
    monkeypatch.setattr(names, "TrainedDetector", Det)
    monkeypatch.setattr(tealeaves.llm, "LLM", LLM)
    return log


def _group_cfg(**anon):
    """A few mentions are enough to measure on, so most archives here can stay small."""
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False, "gate": {"min_mentions": 6},
                                                                    **anon}}))


def _serving(out, threshold=0.5):
    """What a names service that loaded the weights in out says it serves."""
    meta = names.read_meta(out)
    return names.identity(types.SimpleNamespace(kind="trained", name=meta["name"], threshold=threshold, meta=meta))


def _run_groups(conn, c, out, **kw):
    st = names_train.Settings(groups=5, device="cpu", negatives=1.0)
    printed = []
    return names_train.run(conn, c, st, str(out), printer=printed.append, **kw), printed


def test_each_person_is_measured_only_by_a_model_that_never_saw_them_and_the_counts_add_up(conn, tmp_path, monkeypatch):
    from tealeaves.privacy import gate
    ids = _group_archive(conn, tmp_path, monkeypatch)
    log = _group_run(monkeypatch, misses={"jorvik"})
    c, out = _group_cfg(), tmp_path / "models" / "v1"
    out.parent.mkdir()
    meta, printed = _run_groups(conn, c, out)
    assert len(log.trained) == 6 and len(log.measured) == 5
    seen = []
    for learned, texts in log.measured:
        here = {w for w in ids if any(w in t for t in texts)}
        assert here and not any(w in t for w in here for t in learned)
        assert all(any(w in t for t in learned) for w in ids.keys() - here)  # trained on everyone else
        seen += here
    assert sorted(seen) == sorted(ids)  # each person once
    assert all(any(w in t for t in log.trained[-1]) for w in ids)  # the served model learns from everyone
    # 7 people with 20 mentions each; every one of jorvik's is missed
    got = cfg.get_state(conn, gate.GROUPS_KEY)
    assert (got["held_out_mentions"], got["held_out_missed"]) == (140, 20)
    assert got["model"] == _serving(out) and got["model"]["groups"] == 5 and meta["settings"]["groups"] == 5
    assert meta["people_held_out"] == 0 and meta["settings"]["test_share"] == 0
    text = "\n".join(printed)
    assert "120 of 140 (85.7%)" in text and "6 models are trained" in text and not any(w in text for w in ids)
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0
    # one turn each on the GPU: all the training, then the local model
    assert log.steps[:11] == ["train", "find"] * 5 + ["train"] and log.steps[11] == "to cpu"
    assert set(log.steps[12:]) == {"sweep"}
    # nothing written but the served weights, and no model kept in memory
    assert [p.name for p in out.parent.iterdir()] == ["v1"] and all(m() is None for m in log.models)


def test_the_extra_check_counts_in_the_measurement_and_a_silent_one_is_counted_as_a_miss(conn, tmp_path, monkeypatch):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch)
    asked = []

    def sweep(text):
        asked.append(text)
        if len(asked) == 1:
            raise RuntimeError("down")
        return {"items": [{"text": "jorvik", "kind": "person"}] if "jorvik" in text else []}

    _group_run(monkeypatch, misses={"jorvik"}, sweep=sweep)
    names_train.an._sweep_cache_clear()
    meta, printed = _run_groups(conn, _group_cfg(), tmp_path / "v1")
    assert cfg.get_state(conn, gate.GROUPS_KEY)["held_out_missed"] == ("jorvik" in asked[0])
    assert "1 messages were measured without the extra check" in "\n".join(printed)


def test_a_shared_name_is_counted_once_and_leaves_everyone_with_it_out(conn, tmp_path, monkeypatch):
    _group_archive(conn, tmp_path, monkeypatch, each=2, people=PEOPLE[:3])
    other = _person(conn, "Mirelda Zorblax Quill", nicknames=["zorblax"])
    town = _person(conn, "Peckham Drew")
    monkeypatch.setattr(forgotten_names, "ORDINARY", forgotten_names.ORDINARY | {"peckham"})  # a name that isn't learned from
    _messages(conn, _chat(conn, "h"), ["mirelda zorblax came", "mirelda left", "in peckham now", "Peckham said hi"])
    conn.commit()
    groups = names_train.make_groups(conn, 5, 7, 300)
    listed = [w for g in groups for w in g.names]
    assert sorted(listed) == ["mirelda", "peckham", "quintessa", "wrenfold", "zorblax"]
    [shared] = [g for g in groups if "zorblax" in g.names]
    assert other in shared.people and len(shared.people) == 2
    forms = names_train.name_forms(conn)
    st = names_train.Settings(test_share=0.0, negatives=1.0)
    for g in groups:
        train, _test, _n = names_train.collect(conn, {**g.names, **forms}, st, names_train.Flagger(presidio=False),
                                               g.people)
        assert train and not any(w in ex.text.lower() for w in g.names for ex in train)
    assert any(town in g.people for g in groups)
    # and in a whole run, where the served model reads those messages as it always did
    log = _group_run(monkeypatch)
    _run_groups(conn, _group_cfg(), tmp_path / "v1")
    learned = [any("eckham" in t for t in texts) for texts in log.trained]
    assert learned.count(False) == 1 and learned[-1]


def test_a_left_out_name_inside_someone_elses_longer_one_stays_out_of_training(conn):
    a = _person(conn, "Zorblax")
    _person(conn, "Mirelda", nicknames=["big zorblax"])
    _messages(conn, _chat(conn, "a"), ["big zorblax came", "mirelda came"])
    conn.commit()
    train, test, counts = names_train.collect(conn, names_train.name_forms(conn), names_train.Settings(test_share=0.0),
                                              names_train.Flagger(presidio=False), {a})
    assert [ex.text for ex in train] == ["mirelda came"] and [ex.text for ex in test] == ["big zorblax came"]
    assert counts["people_held_out"] == 1


def test_a_held_out_name_inside_someone_elses_name_or_username_stays_out_of_ordinary_training(conn):
    """#321: the longest name wins, so only the kept person's was seen and the message went to the training side."""
    people = _two_sides(conn)
    held_name, kept = people[True][0][1], people[False][0]
    conn.execute("UPDATE persons SET nicknames = %s WHERE id = %s", ([f"big {held_name}", f"{held_name}_2"], kept[0]))
    _messages(conn, _chat(conn, "a"), [f"big {held_name} came", f"ask @{held_name}_2", f"{kept[1]} came"])
    conn.commit()
    train, test, _counts = names_train.collect(conn, names_train.name_forms(conn), names_train.Settings(test_share=0.5),
                                               names_train.Flagger(presidio=False))
    assert [ex.text for ex in train] == [f"{kept[1]} came"]
    assert sorted(ex.text for ex in test) == sorted([f"big {held_name} came", f"ask @{held_name}_2"])


def test_a_measured_name_that_isnt_learned_from_stays_out_of_training_too(conn):
    """#321: "jan" is a month to the trainer and a first name to the measurement, so a kept Jan taught it."""
    pids = [_person(conn, f"Jan {last}") for last in ("Vexholm", "Toviq", "Brannoch", "Quintessa", "Zorblax", "Ysolde")]
    kept = next(p for p in pids if not names_train.held_out(p, 7, 0.5))
    assert any(names_train.held_out(p, 7, 0.5) for p in pids) and "jan" in names_train.measured_names(conn)
    assert "jan" not in names_train.name_forms(conn)
    last = conn.execute("SELECT lower(split_part(display_name, ' ', 2)) FROM persons WHERE id = %s", (kept,)).fetchone()[0]
    _messages(conn, _chat(conn, "a"), [f"jan {last} came", f"{last} came", "jan came"])
    conn.commit()
    train, _test, _counts = names_train.collect(conn, names_train.name_forms(conn), names_train.Settings(
        test_share=0.5, negatives=5.0), names_train.Flagger(presidio=False))
    assert [ex.text for ex in train] == [f"{last} came"]


def test_a_short_held_out_name_beside_chinese_characters_is_found():
    inside = names_train._inside_pattern({"vex"})
    assert inside.search("小vex 来了") and inside.search("vex说好") and not inside.search("vexed")


def test_with_nobody_held_out_every_message_can_be_trained_on(conn):
    _person(conn, "Zorblax")
    _messages(conn, _chat(conn, "a"), ["zorblax came"])
    conn.commit()
    train, test, _counts = names_train.collect(conn, names_train.name_forms(conn), names_train.Settings(test_share=0.0),
                                               names_train.Flagger(presidio=False))
    assert [ex.text for ex in train] == ["zorblax came"] and test == []


def test_a_hyphenated_name_half_replaced_is_still_left():
    pat = names_train.measured_pattern({"zor-blax", "mirelda"})
    assert names_train.names_left(pat, ["Zor-Blax", "mirelda"], "P1-Blax and P2") == ["Zor-Blax"]
    assert names_train.names_left(pat, ["Zor-Blax", "mirelda"], "Zor-Blax and mirelda") == ["Zor-Blax", "mirelda"]
    assert names_train.names_left(pat, ["Zor-Blax", "mirelda"], "P1 and P2") == []


def test_people_are_a_group_each_when_there_are_few_and_two_are_needed(conn, tmp_path, monkeypatch):
    ids = _group_archive(conn, tmp_path, monkeypatch, each=2, people=PEOPLE[:3])
    assert sorted(len(g.people) for g in names_train.make_groups(conn, 5, 7, 300)) == [1, 1, 1]
    conn.execute("UPDATE persons SET display_name = 'Forgotten person', forgotten_at = now() WHERE id <> %s",
                 (ids["zorblax"],))
    with pytest.raises(SystemExit, match="at least two contacts"):  # forgotten people are nobody to measure
        names_train.make_groups(conn, 5, 7, 300)
    conn.execute("UPDATE persons SET forgotten_at = now()")
    with pytest.raises(SystemExit, match="no contact has a name to measure on"):
        names_train.make_groups(conn, 5, 7, 300)


@pytest.mark.parametrize("fails_at", ["training", "saving"])
def test_a_failed_run_in_groups_leaves_no_weights_no_figure_and_the_model_from_before(conn, tmp_path, monkeypatch,
                                                                                      fails_at):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch, each=3)
    log = _group_run(monkeypatch)
    out = tmp_path / "models" / "v1"
    out.mkdir(parents=True)
    (out / "config.json").write_text("before")
    cfg.set_state(conn, gate.GROUPS_KEY, {"at": 1})
    conn.commit()

    def broken(*a, **k):
        raise RuntimeError("out of memory")

    if fails_at == "training":
        real = names_train.train
        monkeypatch.setattr(names_train, "train", lambda *a: broken() if len(log.trained) == 3 else real(*a))
    else:
        monkeypatch.setattr(names_train.json, "dumps", broken)
    with pytest.raises(RuntimeError):
        _run_groups(conn, _group_cfg(), out, replace=True)
    monkeypatch.undo()
    assert [p.name for p in out.parent.iterdir()] == ["v1"] and (out / "config.json").read_text() == "before"
    assert cfg.get_state(conn, gate.GROUPS_KEY) == {"at": 1}


@pytest.fixture()
def no_waits(monkeypatch):
    waited = []
    monkeypatch.setattr(names_train, "_tried", functools.partial(names_train._tried, sleep=waited.append))
    monkeypatch.setattr(names_train, "_made_with", functools.partial(names_train._made_with, sleep=waited.append))
    return waited


def _measuring_ends_with(monkeypatch, *errors):
    """measure_groups, which raises these one after the other, and works after them."""
    left, real = list(errors), names_train.measure_groups

    def measure(*a):
        if left:
            raise left.pop(0)
        return real(*a)
    monkeypatch.setattr(names_train, "measure_groups", measure)


GONE = names_train.an.PresidioUnavailable("gone"), psycopg.OperationalError("starting up")


def test_a_measurement_that_stops_is_tried_again(conn, tmp_path, monkeypatch, no_waits):
    """#511: hours of training were lost when Presidio or the database stopped for a moment at the end."""
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch, each=3)
    log = _group_run(monkeypatch)
    _measuring_ends_with(monkeypatch, *GONE)
    kept = []
    _run_groups(conn, _group_cfg(), tmp_path / "v1", gpu=contextlib.nullcontext(lambda: kept.append(1)))
    assert no_waits == [60, 300] and len(log.trained) == 6 and len(kept) >= 2  # the GPU hold is pushed on meanwhile
    assert gate._recall_check(conn, _group_cfg(), _serving(tmp_path / "v1"))["ok"]


@pytest.mark.parametrize("error,waits", [(GONE[0], 3), (GONE[1], 3), (RuntimeError("a mistake"), 0), (KeyboardInterrupt(), 0), (SystemExit(143), 0)])
def test_weights_stay_without_a_figure_when_measuring_stops_for_good(conn, tmp_path, monkeypatch, no_waits, error, waits):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch, each=3)
    log, c, out, printed = _group_run(monkeypatch), _group_cfg(), tmp_path / "models" / "v1", []
    _measuring_ends_with(monkeypatch, *[error] * 4)
    with pytest.raises(type(error)):
        names_train.run(conn, c, names_train.Settings(groups=5, device="cpu", negatives=1.0), str(out), printer=printed.append)
    assert len(no_waits) == waits and len(log.trained) == 6
    assert [p.name for p in out.parent.iterdir()] == ["v1"] and names.read_meta(out)["held_out"] is None
    assert gate._recall_check(conn, c, _serving(out))["state"] == "not_measured"  # so the gate stays shut
    assert "without a figure, as measuring stopped" in printed[-1] and "--replace --groups" in printed[-1]


def test_weights_with_a_figure_arent_replaced_by_some_without_one(conn, tmp_path, monkeypatch, no_waits):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch, each=3)
    _group_run(monkeypatch)
    c, out, printed = _group_cfg(), tmp_path / "models" / "v1", []
    _run_groups(conn, c, out)
    before = names.read_meta(out), cfg.get_state(conn, gate.GROUPS_KEY)
    conn.rollback()
    _measuring_ends_with(monkeypatch, RuntimeError("a mistake"))
    with pytest.raises(RuntimeError):
        names_train.run(conn, c, names_train.Settings(groups=5, device="cpu", negatives=1.0), str(out), replace=True, printer=printed.append)
    assert (names.read_meta(out), cfg.get_state(conn, gate.GROUPS_KEY)) == before and gate._recall_check(conn, c, _serving(out))["ok"]
    assert "the weights from before stay" in printed[-1] and [p.name for p in out.parent.iterdir()] == ["v1"]


def _trained_before(conn, tmp_path, monkeypatch):
    """(settings, folder, what the service says it serves) of weights from before that have a figure."""
    _group_archive(conn, tmp_path, monkeypatch, each=3)
    _group_run(monkeypatch)
    c, out = _group_cfg(), tmp_path / "models" / "v1"
    _run_groups(conn, c, out)
    conn.rollback()
    monkeypatch.setattr(names_train, "datetime", types.SimpleNamespace(now=lambda tz: datetime(2099, 1, 1, tzinfo=timezone.utc)))
    return c, out, _serving(out)


def _again(conn, c, out, error):
    printed = []
    with pytest.raises(error):
        names_train.run(conn, c, names_train.Settings(groups=5, device="cpu", negatives=1.0), str(out), replace=True, printer=printed.append)
    conn.rollback()
    return printed[-1]


def _no_figure(monkeypatch, *errors):
    """The database, which raises these as the figure is stored."""
    from tealeaves.privacy import gate
    real, left = cfg.set_state, list(errors)

    def set_state(conn, key, value):
        if key == gate.GROUPS_KEY and left:
            raise left.pop(0)
        return real(conn, key, value)
    monkeypatch.setattr(names_train.cfg, "set_state", set_state)


def test_a_figure_that_cant_be_stored_at_once_is_stored_later(conn, tmp_path, monkeypatch, no_waits):
    from tealeaves.privacy import gate
    c, out, before = _trained_before(conn, tmp_path, monkeypatch)
    _no_figure(monkeypatch, GONE[1])
    _run_groups(conn, c, out, replace=True)
    assert no_waits == [60] and gate._recall_check(conn, c, _serving(out))["ok"] and _serving(out) != before


@pytest.mark.parametrize("error", [GONE[1], KeyboardInterrupt(), SystemExit(143)])
def test_a_figure_that_cant_be_stored_at_all_leaves_the_model_from_before(conn, tmp_path, monkeypatch, no_waits, error):
    from tealeaves.privacy import gate
    c, out, before = _trained_before(conn, tmp_path, monkeypatch)
    _no_figure(monkeypatch, *[error] * 4)
    assert "the weights from before stay" in _again(conn, c, out, type(error))
    assert _serving(out) == before and gate._recall_check(conn, c, before)["ok"] and [p.name for p in out.parent.iterdir()] == ["v1"]


def test_a_model_that_cant_be_asked_for_doesnt_cost_the_figure_from_before(conn, tmp_path, monkeypatch, no_waits):
    """The gateway is away: whether the figure from before counts can't be told, and the new one wouldn't."""
    from tealeaves.privacy import gate
    c, out, before = _trained_before(conn, tmp_path, monkeypatch)
    known = gate.reader_model
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    with monkeypatch.context() as m:  # it stops with the measuring
        _measuring_ends_with(m, RuntimeError("a mistake"))
        answers = iter([known(c)] * 2)
        m.setattr(gate, "reader_model", lambda c: next(answers, None))
        assert "can't be told now" in _again(conn, c, out, RuntimeError)
    answers = iter([known(c)] * 2)  # and just after it: asked again three times
    with monkeypatch.context() as m:
        m.setattr(gate, "reader_model", lambda c: next(answers, None))
        assert "the figure won't open the privacy gate" in _again(conn, c, out, SystemExit)
        assert no_waits[-3:] == [5, 30, 60]
    assert _serving(out) == before and gate._recall_check(conn, c, before)["ok"]
    answers = iter([known(c), None])  # one missed answer costs nothing
    monkeypatch.setattr(gate, "reader_model", lambda c: next(answers, known(c)))
    _run_groups(conn, c, out, replace=True)
    assert _serving(out) != before and gate._recall_check(conn, c, _serving(out))["ok"]


def test_a_database_that_is_gone_after_training_costs_no_weights(conn, tmp_path, monkeypatch, no_waits):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch, each=3)
    log, c, out = _group_run(monkeypatch), _group_cfg(), tmp_path / "models" / "v1"
    real = db.connect
    monkeypatch.setattr(db, "connect", lambda *a, **k: real(*a, **k) if len(log.trained) < 6 else (_ for _ in ()).throw(GONE[1]))
    for _ in range(2):  # the second time there are weights from before, which have no figure either
        log.trained.clear()
        log.models.clear()
        assert "without a figure" in _again(conn, c, out, psycopg.OperationalError)
        meta = names.read_meta(out)
        assert meta["held_out"] is None and datetime.fromisoformat(meta["trained_at"]) < datetime.now(timezone.utc) - timedelta(hours=23)
    monkeypatch.setattr(db, "connect", real)
    assert gate._recall_check(conn, c, _serving(out))["state"] == "not_measured"  # and whoever was forgotten meanwhile counts as since


def test_a_run_in_groups_checks_what_it_needs_before_training(conn, tmp_path, monkeypatch):
    from tealeaves import health
    _group_archive(conn, tmp_path, monkeypatch, each=2)
    log = _group_run(monkeypatch)
    with pytest.raises(SystemExit, match="needs the extra check: the extra check is off"):
        _run_groups(conn, _group_cfg(llm_sweep=False), tmp_path / "v1")
    health.mark_down(conn, "gone")
    conn.commit()
    with pytest.raises(SystemExit, match="your model isn't answering"):
        _run_groups(conn, _group_cfg(), tmp_path / "v1")
    health.mark_ok(conn)
    # nobody left to learn from without one of the groups
    conn.execute("DELETE FROM messages WHERE body NOT LIKE '%%zorblax%%'")
    _messages(conn, _chat(conn, "z"), ["zorblax and quintessa"] * 3)
    conn.commit()
    with pytest.raises(SystemExit, match="without each group in turn"):
        _run_groups(conn, _group_cfg(), tmp_path / "v1")
    assert log.trained == [] and not (tmp_path / "v1").exists()


def test_a_run_in_groups_holds_the_gpu_once_and_pushes_the_hold_on(conn, tmp_path, monkeypatch):
    _group_archive(conn, tmp_path, monkeypatch)
    log = _group_run(monkeypatch)

    @contextlib.contextmanager
    def gpu():
        log.steps.append("hold")
        yield lambda: log.steps.append("keep")
        log.steps.append("release")

    _run_groups(conn, _group_cfg(), tmp_path / "v1", gpu=gpu())
    assert log.steps[0] == "hold" and log.steps[-1] == "release" and log.steps.count("hold") == 1
    assert log.steps.count("keep") == 3  # 140 messages, every 50


def test_messages_are_flagged_once_for_all_the_groups():
    asked = []

    class Flags:
        def spans_many(self, texts):
            asked.append(list(texts))
            return [[(0, len(t))] for t in texts]

    f = names_train._Remembering(Flags())
    assert f.spans_many(["a", "bb", "a"]) == [[(0, 1)], [(0, 2)], [(0, 1)]]
    assert f.spans_many(["bb", "ccc"]) == [[(0, 2)], [(0, 3)]] and asked == [["a", "bb"], ["ccc"]]


def test_the_gate_reads_the_figure_a_run_in_groups_kept(conn, tmp_path, monkeypatch):
    """End to end: 140 mentions all caught open the recall check for these weights only."""
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch)
    _group_run(monkeypatch)
    c, out = _group_cfg(), tmp_path / "v1"
    _run_groups(conn, c, out)
    first = _serving(out)
    check = gate._recall_check(conn, c, first)
    assert check["ok"] and check["mentions"] == 140 and check["groups"] == 5
    monkeypatch.setattr(names_train, "datetime", types.SimpleNamespace(
        now=lambda tz: datetime(2099, 1, 1, tzinfo=timezone.utc)))
    _run_groups(conn, c, out, replace=True)
    assert gate._recall_check(conn, c, _serving(out))["ok"]
    assert gate._recall_check(conn, c, first)["state"] == "other_model"  # the service hasn't loaded the new ones yet


def test_a_figure_in_groups_says_which_model_made_the_extra_check(conn, tmp_path, monkeypatch):
    """#457: another model behind the same name doesn't answer for this figure, and one swapped in meanwhile voids it."""
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch)
    _group_run(monkeypatch)
    c, out = _group_cfg(), tmp_path / "v1"
    _run_groups(conn, c, out)
    assert cfg.get_state(conn, gate.GROUPS_KEY)["made_with"]["reader"] == {"model": "ollama/reader", "revision": "aaa"}
    monkeypatch.setattr(gate, "reader_model", lambda c: {"model": "ollama/reader", "revision": "bbb"})
    assert gate._recall_check(conn, c, _serving(out))["state"] == "other_reader"
    answers = iter(["aaa", "bbb", "ccc"])   # when training starts, when measuring starts, and at its end
    monkeypatch.setattr(gate, "reader_model", lambda c: {"model": "ollama/reader", "revision": next(answers, "ccc")})
    _meta, printed = _run_groups(conn, c, out, replace=True)
    assert cfg.get_state(conn, gate.GROUPS_KEY)["made_with"] is None
    assert any("another model was put behind" in line for line in printed) and out.exists()
    assert gate._recall_check(conn, c, _serving(out))["state"] == "unknown_models"
    answers = iter(["aaa"])   # another model while it trained: only the new one measured
    monkeypatch.setattr(gate, "reader_model", lambda c: {"model": "ollama/reader", "revision": next(answers, "bbb")})
    _run_groups(conn, c, out, replace=True)
    assert cfg.get_state(conn, gate.GROUPS_KEY)["made_with"]["reader"]["revision"] == "bbb"
    monkeypatch.setattr(gate, "reader_model", lambda c: None)
    assert gate.UNKNOWN_READER in _run_groups(conn, c, out, replace=True)[1]


def test_someone_forgotten_while_a_run_trains_counts_as_forgotten_since(conn, tmp_path, monkeypatch):
    from tealeaves.privacy import gate
    ids = _group_archive(conn, tmp_path, monkeypatch, each=2)
    _group_run(monkeypatch)
    real = names_train.train

    def train(*a):
        with db.tx() as other:
            other.execute("UPDATE persons SET forgotten_at = now() + interval '1 second' WHERE id = %s",
                          (ids["zorblax"],))
        return real(*a)

    monkeypatch.setattr(names_train, "train", train)
    _run_groups(conn, _group_cfg(), tmp_path / "v1")
    assert gate.forgotten_since(conn, _serving(tmp_path / "v1")) == 1


def test_a_left_out_name_inside_a_username_or_a_longer_word_stays_out_of_its_groups_model(conn):
    vex, zorblax = _person(conn, "Vex"), _person(conn, "Zorblax")
    _person(conn, "Mirelda Quill", username="zorblax_quill")
    _person(conn, "Osgrim Tull", nicknames=["big vex"])
    _person(conn, "Vexford Bray")
    texts = ["ask @zorblax_quill now", "zorblaxes came", "big vex left", "see vex_99", "vexford came", "mirelda came"]
    _messages(conn, _chat(conn, "u"), texts)
    conn.commit()
    train, _test, _n = names_train.collect(conn, names_train.name_forms(conn), names_train.Settings(
        test_share=0.0, negatives=5.0), names_train.Flagger(presidio=False), {vex, zorblax})
    assert sorted(ex.text for ex in train) == ["mirelda came", "vexford came"]


def test_a_letter_outside_ascii_that_folds_to_one_inside_it_isnt_a_measured_name(conn):
    _person(conn, "Ibrahim Vey")
    _person(conn, "Quintessa Orrin")
    _messages(conn, _chat(conn, "i"), ["quintessa and \u0130brahim came", "ibrahim left"])
    conn.commit()
    assert sorted(w for g in names_train.make_groups(conn, 5, 7, 300) for w in g.names) == ["ibrahim", "quintessa"]


def test_a_hyphenated_name_replaced_by_half_is_missed(conn, tmp_path, monkeypatch):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch, people=["Zorblax-Umbriel Vey", "Quintessa Orrin"])
    _group_run(monkeypatch)  # finds "zorblax" only
    _run_groups(conn, _group_cfg(), tmp_path / "v1")
    got = cfg.get_state(conn, gate.GROUPS_KEY)
    assert (got["held_out_mentions"], got["held_out_missed"]) == (40, 20)


def test_a_lost_connection_during_training_doesnt_lose_a_run_in_groups(conn, tmp_path, monkeypatch):
    from tealeaves.privacy import gate
    _group_archive(conn, tmp_path, monkeypatch)
    _group_run(monkeypatch)
    train, opened = names_train.train, db.connect()

    def cut(*a):
        with db.tx() as other:
            other.execute("SELECT pg_terminate_backend(%s)", (opened.info.backend_pid,))
        return train(*a)

    monkeypatch.setattr(names_train, "train", cut)
    _run_groups(opened, _group_cfg(), tmp_path / "v1")
    assert cfg.get_state(conn, gate.GROUPS_KEY)["held_out_missed"] == 0


def test_a_forget_under_way_when_training_starts_still_counts_as_since(conn, tmp_path, monkeypatch):
    from tealeaves.privacy import gate
    ids = _group_archive(conn, tmp_path, monkeypatch, each=4)
    _group_run(monkeypatch)
    train, forget = names_train.train, db.connect()
    forget.execute("SELECT now()")  # Forget has begun; it commits once training has read the names
    forget.execute("UPDATE persons SET forgotten_at = now() - interval '5 seconds' WHERE id = %s", (ids["zorblax"],))

    def then_commit(*a):
        forget.commit()
        return train(*a)

    monkeypatch.setattr(names_train, "train", then_commit)
    _run_groups(conn, _group_cfg(), tmp_path / "v1")
    forget.close()
    assert gate.forgotten_since(conn, _serving(tmp_path / "v1")) == 1


def test_each_half_left_of_a_hyphenated_name_counts():
    assert names_train._parts_left("ann-marie", "[P]-Marie met ann-[P]") == ["ann", "Marie"]
    assert names_train._parts_left("ann-marie", "[P] met [P]") == [] == names_train._parts_left("ann", "ann")


@pytest.mark.parametrize("cleaned,left", [
    ("Zor-Blax and P1-blax", ["Zor-Blax", "zor-blax"]),        # one whole, half of the other
    ("P1 and P1-blax", ["zor-blax"]),
    ("P1-Blax and P1", ["Zor-Blax"]),
    ("P1-Blax and zor-P2", ["Zor-Blax", "zor-blax"]),
    ("P1-BLAX and P1", ["Zor-Blax"]),                          # written in neither way: the first
    ("P1 and P1", []),
])
def test_a_half_replaced_name_is_given_as_it_was_written_there(cleaned, left):
    """#338: the first spelling was given, so a lower-case miss could count as a capitalised one."""
    pat = names_train.measured_pattern({"zor-blax"})
    assert names_train.names_left(pat, ["Zor-Blax", "zor-blax"], cleaned) == left


# ---------- #338: runs that are stopped, killed or cut off ----------

def test_a_run_in_groups_with_too_few_mentions_stops_before_training(conn, tmp_path, monkeypatch):
    """What the measurement will count is known beforehand, and a username isn't counted."""
    _group_archive(conn, tmp_path, monkeypatch, each=2)
    _messages(conn, _chat(conn, "at"), ["ping @zorblax"] * 400 + ["zorblax asked zorblax"])
    conn.commit()
    log = _group_run(monkeypatch)
    groups = names_train.make_groups(conn, 5, 7, 300)
    assert names_train.group_mentions(groups) == 16 and not any("@" in m for g in groups for m in g.messages)
    with pytest.raises(SystemExit, match="at least 17 mentions .* your chats have 16. Nothing was trained"):
        _run_groups(conn, _group_cfg(gate={"min_mentions": 17}), tmp_path / "v1")
    assert log.trained == []
    _run_groups(conn, _group_cfg(gate={"min_mentions": 16}), tmp_path / "v1")
    from tealeaves.privacy import gate
    assert cfg.get_state(conn, gate.GROUPS_KEY)["held_out_mentions"] == 16


def _weights(folder, text):
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(text)


@pytest.mark.parametrize("replace", [True, False])
def test_weights_are_never_deleted_before_the_new_ones_are_in_place(conn, tmp_path, monkeypatch, replace):
    _group_archive(conn, tmp_path, monkeypatch, each=2)
    _group_run(monkeypatch)
    out = tmp_path / "models" / "v1"
    _weights(out, "before")
    real, moves = names_train.Path.rename, []

    def rename(self, to):
        moves.append((self.name, to.name))
        if self.name == "v1.partial":
            raise OSError("no space left")
        return real(self, to)

    monkeypatch.setattr(names_train.Path, "rename", rename)
    with pytest.raises(OSError if replace else SystemExit):
        _run_groups(conn, _group_cfg(), out, replace=replace)
    assert moves == ([("v1", "v1.replaced"), ("v1.partial", "v1"), ("v1.replaced", "v1")] if replace else [])
    assert [p.name for p in out.parent.iterdir()] == ["v1"] and (out / "config.json").read_text() == "before"


def test_what_a_killed_run_left_is_cleared_when_the_next_one_starts(tmp_path, caplog):
    out = tmp_path / "models" / "v1"
    _weights(out.with_name("v1.partial"), "half")
    _weights(out.with_name("v1.replaced"), "before")  # killed between the two moves
    with names_train._writing(out):
        assert [p.name for p in out.parent.iterdir()] == ["v1"] and (out / "config.json").read_text() == "before"
        assert "the weights from before are back" in caplog.text
        with pytest.raises(SystemExit, match="another training run is writing to"):
            with names_train._writing(out):
                pass
        _weights(out.with_name("v1.replaced"), "older")
    assert [p.name for p in out.parent.iterdir()] == ["v1"] and (out / "config.json").read_text() == "before"


def test_a_folder_that_cant_be_locked_or_cleared_is_said(tmp_path, monkeypatch, caplog):
    out = tmp_path / "v1"
    _weights(out.with_name("v1.partial"), "half")

    def no_locks(*a):
        raise OSError("not supported")

    monkeypatch.setattr(names_train.fcntl, "flock", no_locks)
    monkeypatch.setattr(names_train.shutil, "rmtree", lambda *a, **kw: None)
    with names_train._writing(out):
        assert "can't be locked" in caplog.text and "delete it by hand" not in caplog.text  # another run may be writing
    assert "delete it by hand" in caplog.text


def test_a_database_that_is_away_for_a_moment_ends_neither_the_training_nor_its_result(conn, monkeypatch, caplog):
    import psycopg
    real = names_train.db.tx

    def away():
        raise psycopg.OperationalError("connection refused")

    with names_train.holding_gpu(conn, "name model training") as keep:
        first = jobs.gpu_hold(conn)["until"]
        conn.rollback()
        monkeypatch.setattr(names_train.db, "tx", away)
        assert keep() is False and "trying again later" in caplog.text
        monkeypatch.setattr(names_train.db, "tx", real)
        assert keep() and jobs.gpu_hold(conn)["until"] > first
        conn.rollback()
        monkeypatch.setattr(names_train.db, "tx", away)
    assert "stands until it runs out" in caplog.text
