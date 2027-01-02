"""The name-detection model (tealeaves.privacy.names, #67), without PyTorch.

Covers the span helpers (joining, windows over long texts, widening to whole words, reading a token classifier's
output), the GLiNER and trained detectors through stand-ins for torch, transformers and gliner (they aren't
installed in CI; test_names_real.py runs the trained one for real where they are), the names service over HTTP, its
client in the anonymiser's containers, and choosing a detector from the settings. All names are invented.
"""
import json
import re
import sys
import types

import pytest
from fastapi.testclient import TestClient

from tealeaves import config as cfg
from tealeaves.privacy import names


def _cfg(**model):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"name_model": model}}))


# ---------- span helpers ----------

def test_merge_joins_overlapping_and_touching_spans_with_the_highest_score():
    assert names._merge([(10, 14, 0.6), (0, 4, 0.9), (3, 6, 0.7), (6, 8, 0.5), (20, 22, 0.8)]) == [
        (0, 8, 0.9), (10, 14, 0.6), (20, 22, 0.8)]
    assert names._merge([]) == []


def test_windows_cover_a_long_text_in_overlapping_pieces_cut_at_spaces():
    assert names.windows("short text") == [(0, "short text")]
    text = " ".join(f"word{i:03d}" for i in range(300))  # 2,399 characters
    pieces = names.windows(text, size=200, overlap=50)
    assert all(len(p) <= 200 and text[off:off + len(p)] == p for off, p in pieces)
    assert pieces[0][0] == 0 and pieces[-1][0] + len(pieces[-1][1]) == len(text)
    for (o1, p1), (o2, _p2) in zip(pieces, pieces[1:]):
        assert o2 < o1 + len(p1)  # each piece starts inside the one before: a name at a cut is read whole
        assert text[o2 - 1] == " " and not p1.endswith("word")  # cut between words
    # no spaces at all: plain cuts
    solid = "x" * 450
    assert [(o, len(p)) for o, p in names.windows(solid, size=200, overlap=50)] == [(0, 200), (150, 200), (300, 150)]


CHINESE = "今天我们一起去公园散步然后回家吃饭"
TEXTS = {
    "Chinese": CHINESE * 80,
    "mixed": ("ok lah " + CHINESE + " then lunch ") * 45,
    "a space now and then": "".join(ch + (" " if i % 97 == 0 else "") for i, ch in enumerate(CHINESE * 80)),
    "one space just before a cut": CHINESE * 35 + CHINESE[:3] + " " + CHINESE * 35,
    "English": "we went to the park and then had lunch at home " * 28,
}


@pytest.mark.parametrize("text", TEXTS.values(), ids=TEXTS)
@pytest.mark.parametrize("size,overlap", [(600, 150), (200, 50), (6000, 500)])
def test_a_name_on_a_cut_is_whole_in_a_piece(text, size, overlap):
    """#456: with or without spaces. Every place a name could be in is tried."""
    text = text * (1 + 3 * size // len(text))
    pieces = names.windows(text, size, overlap)
    assert len(pieces) > 1 and all(len(p) <= size and text[off:off + len(p)] == p for off, p in pieces)
    for (o1, p1), (o2, _p2) in zip(pieces, pieces[1:]):
        assert overlap // 2 <= o1 + len(p1) - o2 <= overlap
    ends = {off: off + len(p) for off, p in pieces}
    long = overlap // 2
    assert all(any(off <= at and at + long <= end for off, end in ends.items())
               for cut in ends.values() for at in range(max(0, cut - long), min(cut, len(text) - long) + 1))


def test_to_words_widens_a_span_to_whole_words_but_not_across_chinese():
    text = "ask espie's mum, 陈小明说好"
    assert names.to_words(text, [(5, 7, 0.8)]) == [(4, 9, 0.8)]  # "esp" -> "espie"
    assert names.to_words(text, [(17, 20, 0.7)]) == [(17, 20, 0.7)]  # Chinese: as found
    assert names.to_words("abc", [(0, 3, 0.5)]) == [(0, 3, 0.5)]


def test_token_spans_join_tokens_likely_to_be_a_name_and_skip_special_tokens():
    offsets = [(0, 0), (0, 3), (4, 7), (7, 9), (10, 13), (0, 0), (0, 0)]
    probs = [[0.99, 0.0, 0.01], [0.9, 0.05, 0.05], [0.1, 0.8, 0.1], [0.2, 0.1, 0.7], [0.95, 0.0, 0.05],
             [0.0, 0.9, 0.1], [1.0, 0.0, 0.0]]
    assert names.token_spans(offsets, probs, 0.5) == [(4, 9, pytest.approx(0.9))]
    # a name at the very end, and one just before a special token
    assert names.token_spans([(0, 2), (3, 5)], [[0.9, 0.1, 0.0], [0.2, 0.8, 0.0]], 0.5) == [(3, 5, pytest.approx(0.8))]
    assert names.token_spans([(0, 2), (0, 0)], [[0.1, 0.9, 0.0], [0.0, 1.0, 0.0]], 0.5) == [(0, 2, pytest.approx(0.9))]
    # the outside label need not be the first
    assert names.token_spans([(0, 2)], [[0.9, 0.1]], 0.5, outside=1) == [(0, 2, pytest.approx(0.9))]


def test_read_meta(tmp_path):
    assert names.read_meta(tmp_path) == {}
    (tmp_path / names.META_FILE).write_text(json.dumps({"name": "v1"}))
    assert names.read_meta(tmp_path) == {"name": "v1"}
    (tmp_path / names.META_FILE).write_text("{not json")
    assert names.read_meta(tmp_path) == {}


@pytest.mark.parametrize("device,cuda,expected", [("auto", True, "cuda"), ("auto", False, "cpu"), ("cpu", True, "cpu"),
                                                  ("cuda:0", False, "cuda:0"), ("", True, "cpu")])
def test_device(device, cuda, expected):
    torch = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: cuda))
    assert names._device(torch, device) == expected


# ---------- stand-ins for torch, transformers and gliner ----------

class _List(list):
    """A tensor stand-in: slices, .tolist() and .to(device)."""

    def __getitem__(self, k):
        return _List(super().__getitem__(k)) if isinstance(k, slice) else super().__getitem__(k)

    def tolist(self):
        return list(self)

    def to(self, device):
        return self


def _fake_torch(monkeypatch, cuda=False):
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda, is_bf16_supported=lambda: True)

    class NoGrad:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    torch.no_grad = NoGrad
    torch.threads = 10  # what torch picks from the host's cores
    torch.set_num_threads = lambda n: setattr(torch, "threads", n)
    torch.get_num_threads = lambda: torch.threads
    monkeypatch.setitem(sys.modules, "torch", torch)
    return torch


class FakeModule:
    """Model stand-in with .to(), .eval() and .train()."""
    moved = None

    def to(self, device):
        self.moved = device
        return self

    def eval(self):
        self.mode = "eval"
        return self

    def train(self, on=True):
        self.mode = "train"
        return self


def _fake_gliner(monkeypatch, answers):
    """GLiNER that reports each word in answers (a set) as a person, with its score."""
    mod = types.ModuleType("gliner")
    built = []

    class Model(FakeModule):
        calls: list = []

        def inference(self, texts, labels, threshold=0.5, batch_size=8):
            assert labels == [names.LABEL]
            self.calls.append((len(texts), batch_size))
            return [self._one(text, threshold) for text in texts]

        @staticmethod
        def _one(text, threshold):
            out = []
            for word, score in answers.items():
                start = text.find(word)
                while start >= 0:
                    if score >= threshold:
                        out.append({"start": start, "end": start + len(word), "score": score, "text": word})
                    start = text.find(word, start + 1)
            return out

    class GLiNER:
        @staticmethod
        def from_pretrained(name):
            built.append(name)
            return Model()

    mod.GLiNER = GLiNER
    monkeypatch.setitem(sys.modules, "gliner", mod)
    return built


def test_gliner_detector_reads_long_texts_in_windows_and_widens_finds(monkeypatch):
    torch = _fake_torch(monkeypatch, cuda=True)
    monkeypatch.setattr(names, "cpu_limit", lambda: 2)
    built = _fake_gliner(monkeypatch, {"zorbl": 0.9, "quint": 0.4})
    det = names.GlinerDetector("some/gliner", threshold=0.5, device="auto")
    assert built == ["some/gliner"] and det.device == "cuda" and det.model.moved == "cuda"
    assert torch.threads == 10  # on the GPU, torch's own thread count is left alone
    assert det.model.mode == "eval" and det.kind == "gliner" and det.name == "some/gliner"
    long = "filler " * 200 + "ask zorblax lah"
    out = det.find(["see zorblax and quint", long, "   "])
    assert out[0] == [(4, 11, 0.9)]  # "zorbl" widened to "zorblax"; quint is below the threshold
    s = long.index("zorblax")
    assert out[1] == [(s, s + 7, 0.9)]  # found in the last window, at its place in the whole text
    assert out[2] == []
    assert det.model.calls == [(1 + len(list(names.windows(long))), 16)]  # every window of every text in one call
    assert det.find([]) == [] and det.find(["   "]) == [[]] and len(det.model.calls) == 1  # nothing to ask about


def _fake_gliner_2(monkeypatch, tmp_path, content=b"weights", files=(*names.GLINER_2_NEEDS, "tokenizer.json")):
    """GLiNER 2 and a download of it, as the cache keeps one: its large file under a name that isn't the file's SHA-256. What was
    asked of each is given back."""
    import hashlib
    asked = types.SimpleNamespace(loaded=[], downloads=[], texts=[], folder=tmp_path / "snapshot")
    blob = tmp_path / ("4021a4743dff" + "0" * 52)
    blob.write_bytes(content)
    (asked.folder / "encoder_config").mkdir(parents=True)
    for name in files:
        if name == "model.safetensors":
            (asked.folder / name).symlink_to(blob)
        else:
            (asked.folder / name).write_text('{"model_name": "microsoft/mdeberta-v3-base"}')

    class Model(FakeModule):
        def set_word_splitter(self, splitter):
            self.splitter = splitter

        def batch_extract_entities(self, texts, labels, **how):
            asked.texts.append((self.splitter, texts, labels, how["threshold"]))
            return [{"entities": {"person": [{"text": "x", "confidence": 0.8, "start": s, "end": s + 2}
                                             for w in ("mei", "文斌") if (s := t.find(w)) >= 0]}} for t in texts]

    def download(repo, **how):
        asked.downloads.append((repo, how))
        return str(asked.folder)
    _fake_torch(monkeypatch)
    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=types.SimpleNamespace(
        from_pretrained=lambda where, map_location: asked.loaded.append(where) or Model())))
    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=download))
    monkeypatch.setattr(names, "GLINER_2_FILES", {name: hashlib.sha256(
        b"weights" if name == "model.safetensors" else b'{"model_name": "microsoft/mdeberta-v3-base"}').hexdigest() for name in names.GLINER_2_FILES})
    return asked


def test_gliner_2_reads_chinese_by_the_letter_and_the_rest_by_words(monkeypatch, tmp_path):
    asked = _fake_gliner_2(monkeypatch, tmp_path)
    found = names.Gliner2Detector((0.4, 0.3)).find(["ask mei", "告诉文斌", " "])
    assert found == [[(4, 7, 0.8)], [(2, 4, 0.8)], []]  # to the end of the word
    assert asked.texts == [("whitespace", ["ask mei"], ["person"], 0.4), ("char", ["告诉文斌"], ["person"], 0.3)]


def test_gliner_2_is_one_revision_and_no_code(monkeypatch, tmp_path):
    asked = _fake_gliner_2(monkeypatch, tmp_path)
    names.load(_cfg(kind="gliner2"))
    [(repo, how)] = asked.downloads
    assert repo == "fastino/gliner2-multi-v1" and len(how["revision"]) == 40 and asked.loaded == [str(asked.folder)]
    assert {f.rsplit(".")[-1] for f in how["allow_patterns"]} == {"json", "model", "safetensors"} and "*" not in "".join(how["allow_patterns"])


def test_the_service_and_the_measurement_say_the_same_of_gliner_2(monkeypatch, tmp_path):
    """Or a measurement would never count for the model that is served. The download names its file by another hash (#8)."""
    import hashlib

    from fastapi.testclient import TestClient
    _fake_gliner_2(monkeypatch, tmp_path)
    monkeypatch.setattr(names, "version", lambda package: {"gliner2": "2.2.2"}.get(package))
    c = _cfg(kind="gliner2", enabled=True)
    measured = names.identity(names.load(c, "gliner2"))
    served = TestClient(names.build_app(names.load(c))).get("/health").json()
    assert {k: served[k] for k in measured} == measured == {
        "kind": "gliner2", "model": "fastino/gliner2-multi-v1", "threshold": 0.35, "threshold_unspaced": 0.2,
        "weights": hashlib.sha256(b"weights").hexdigest()[:12], "library": "gliner2 2.2.2"}


@pytest.mark.parametrize("own, asked_with", [(None, (0.35, 0.2)), (0.6, (0.6, 0.6)), ("", (0.35, 0.2))])
def test_a_threshold_of_your_own_holds_for_both_ways_of_reading(monkeypatch, tmp_path, own, asked_with):
    asked = _fake_gliner_2(monkeypatch, tmp_path)
    names.load(_cfg(kind="gliner2", threshold=own)).find(["ask mei", "告诉文斌"])
    assert tuple(how for *_rest, how in asked.texts) == asked_with
    assert names.thresholds(_cfg(threshold=own), "trained") == names.thresholds(_cfg(threshold=own), "gliner") == (own or 0.5,) * 2


@pytest.mark.parametrize("wrong, said", [
    ({"content": b"other weights"}, "^model.safetensors of GLiNER 2 in .* isn't what tealeaves knows"),
    ({"files": [*names.GLINER_2_NEEDS, "tokenizer.json", "adapter_config.json"]}, "^adapter_config.json of"),  # its base model would be loaded
    ({"files": [*names.GLINER_2_NEEDS, "tokenizer.json", "encoder_config/more.bin", "x.py"]}, "^encoder_config/more.bin, x.py of GLiNER 2 in .* aren't"),
    ("other words", "^tokenizer.json of"), ("a folder elsewhere", "^more of"),
    ({"files": [f for f in names.GLINER_2_NEEDS if f != "model.safetensors"] + ["spm.model"]}, "model.safetensors missing"),
    ({"files": [f for f in names.GLINER_2_NEEDS if f != "tokenizer_config.json"]}, "tokenizer_config.json, tokenizer.json or spm.model missing"),
    ("code", "names code to run")])
def test_a_wrong_download_of_gliner_2_isnt_loaded(monkeypatch, tmp_path, wrong, said):
    asked = _fake_gliner_2(monkeypatch, tmp_path, **(wrong if isinstance(wrong, dict) else {}))
    if wrong == "code":
        (asked.folder / "encoder_config" / "config.json").write_text('{"x": [{"auto\\u005fmap": {"AutoModel": "x.Y"}}]}')
    if wrong == "other words":
        (asked.folder / "tokenizer.json").write_text('{"model_name": "other"}')
    if wrong == "a folder elsewhere":
        (asked.folder / "more").symlink_to(tmp_path)
    with pytest.raises(ValueError, match=said):
        names.load(_cfg(kind="gliner2"))
    assert not asked.loaded


def test_every_file_of_gliner_2_has_a_fixed_hash():
    """Other words or settings find other names, and would load under the same identity (#8)."""
    assert all(re.fullmatch("[0-9a-f]{64}", known) for known in names.GLINER_2_FILES.values())
    assert {*names.GLINER_2_NEEDS, *names.GLINER_2_WORDS} <= set(names.GLINER_2_FILES)


def test_gliner_says_which_weights_and_library_it_runs(monkeypatch, tmp_path):
    """#457: weights downloaded again under the same name, or another version of the library, are another model."""
    import hashlib
    _fake_torch(monkeypatch, cuda=False)
    _fake_gliner(monkeypatch, {})
    monkeypatch.setattr(names, "version", lambda package: {"gliner": "0.2.24"}.get(package))
    folder = tmp_path / "gliner"
    folder.mkdir()
    (folder / "pytorch_model.bin").write_bytes(b"one")
    det = names.GlinerDetector(str(folder), threshold=0.5)
    was = names.identity(det)
    assert was["weights"] == hashlib.sha256(b"one").hexdigest()[:12] and was["library"] == "gliner 0.2.24"
    (folder / "pytorch_model.bin").write_bytes(b"two")
    assert names.identity(names.GlinerDetector(str(folder), threshold=0.5))["weights"] != was["weights"]
    # the download cache keeps a large file under its own hash, which is taken as it is
    blob = tmp_path / ("ab" * 32)
    blob.write_bytes(b"three")
    link = tmp_path / "model.safetensors"
    link.symlink_to(blob)
    hub = types.ModuleType("huggingface_hub")
    hub.try_to_load_from_cache = lambda model, name: str(link) if name == "model.safetensors" else None
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    assert names._weights_of("some/gliner") == "ab" * 6
    hub.try_to_load_from_cache = lambda model, name: None
    assert names._weights_of("some/gliner") is None
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    assert names._weights_of("some/gliner") is None


def _fake_transformers(monkeypatch, tmp_path, name_words=("zorblax",), labels=None):
    """A tokenizer that splits on spaces (one token per word, windows of max_length - 2 words with special tokens at
    both ends), and a classifier that gives each word in name_words B-PER."""
    tf = types.ModuleType("transformers")
    labels = labels or {"O": 0, "B-PER": 1, "I-PER": 2}

    class Tok:
        def __call__(self, texts, truncation=True, max_length=8, stride=0, return_overflowing_tokens=False,
                     return_offsets_mapping=True, padding=False, return_tensors=None):
            rows, sample, words_of = [], [], []
            for i, t in enumerate(texts):
                words = [(m.start(), m.end()) for m in __import__("re").finditer(r"\S+", t)]
                size = max_length - 2
                step = max(size - stride, 1)
                starts = list(range(0, max(len(words) - stride, 1), step)) if return_overflowing_tokens else [0]
                for st in starts:
                    piece = words[st:st + size]
                    rows.append([(0, 0)] + piece + [(0, 0)])
                    words_of.append([None] + [t[a:b] for a, b in piece] + [None])
                    sample.append(i)
            width = max(map(len, rows))
            rows = [r + [(0, 0)] * (width - len(r)) for r in rows]
            words_of = [w + [None] * (width - len(w)) for w in words_of]
            return {"input_ids": _List(words_of), "attention_mask": _List([[1] * width] * len(rows)),
                    "offset_mapping": _List(rows), "overflow_to_sample_mapping": _List(sample)}

    class Out:
        def __init__(self, probs):
            self.probs = probs

        def softmax(self, dim):
            return _List(self.probs)

    class Model(FakeModule):
        config = types.SimpleNamespace(label2id=labels)

        def __call__(self, input_ids, attention_mask):
            assert len(input_ids) == len(attention_mask)
            self.batches = [*getattr(self, "batches", []), len(input_ids)]
            o, b = labels["O"], labels["B-PER"]
            probs = []
            for row in input_ids:
                p = []
                for w in row:
                    v = [0.0] * len(labels)
                    v[b if w in name_words else o] = 1.0
                    p.append(v)
                probs.append(p)
            return types.SimpleNamespace(logits=Out(probs))

    loaded = []

    class Auto:
        def __init__(self, factory):
            self.factory = factory

        def from_pretrained(self, path, local_files_only=False, **kw):
            loaded.append((path, local_files_only))
            return self.factory()

    tf.AutoTokenizer = Auto(Tok)
    tf.AutoModelForTokenClassification = Auto(Model)
    monkeypatch.setitem(sys.modules, "transformers", tf)
    (tmp_path / "config.json").write_text("{}")
    return loaded


def test_trained_detector_needs_its_weights(tmp_path):
    with pytest.raises(FileNotFoundError, match="names-train"):
        names.TrainedDetector(str(tmp_path / "missing"))


def test_trained_detector_reads_texts_in_overlapping_pieces(tmp_path, monkeypatch):
    torch = _fake_torch(monkeypatch)
    monkeypatch.setattr(names, "cpu_limit", lambda: 2)
    loaded = _fake_transformers(monkeypatch, tmp_path)
    (tmp_path / names.META_FILE).write_text(json.dumps({"name": "v1"}))
    det = names.TrainedDetector(str(tmp_path), threshold=0.5, device="auto", max_length=6, stride=1, batch_size=2)
    assert loaded == [(str(tmp_path), True), (str(tmp_path), True)]  # read-only, never downloaded
    assert det.name == "v1" and det.device == "cpu" and det.model.mode == "eval" and det.outside == 0
    assert torch.threads == 2  # on the CPU, as many threads as the container may use (#101)
    long = "a b c d e f g h zorblax i"
    out = det.find(["hi zorblax", long, "nothing here", "zorblax"])
    assert out[0] == [(3, 10, 1.0)]
    s = long.index("zorblax")
    assert out[1] == [(s, s + 7, 1.0)]
    assert out[2] == [] and out[3] == [(0, 7, 1.0)]


def test_trained_detector_reads_a_long_text_a_batch_of_pieces_at_a_time(tmp_path, monkeypatch):
    """#338: all the pieces of a long text went to the model at once."""
    _fake_torch(monkeypatch)
    _fake_transformers(monkeypatch, tmp_path)
    long = " ".join(["a", "b", "zorblax", "c", "d"] * 20)
    all_at_once = names.TrainedDetector(str(tmp_path), max_length=6, stride=1, batch_size=1000)
    det = names.TrainedDetector(str(tmp_path), max_length=6, stride=1, batch_size=4)
    texts = ["hi zorblax", long, "nothing", "zorblax"]
    assert det.find(texts) == all_at_once.find(texts) and len(det.find([long])[0]) == 20
    assert len(all_at_once.model.batches) == 1 and all_at_once.model.batches[0] > 30
    assert max(det.model.batches) == 4


def test_trained_detector_without_meta_is_named_after_its_folder(tmp_path, monkeypatch):
    _fake_torch(monkeypatch)
    _fake_transformers(monkeypatch, tmp_path, labels={"B-PER": 0, "I-PER": 1, "O": 2})
    det = names.TrainedDetector(str(tmp_path))
    assert det.name == tmp_path.name and det.outside == 2
    assert det.find(["ask zorblax"]) == [[(4, 11, 1.0)]]


def test_a_model_just_trained_is_read_without_its_folder(tmp_path, monkeypatch):
    _fake_torch(monkeypatch)
    loaded = _fake_transformers(monkeypatch, tmp_path)
    tf = sys.modules["transformers"]
    det = names.TrainedDetector.in_memory(tf.AutoModelForTokenClassification.factory(), tf.AutoTokenizer.factory(), 0.4)
    assert loaded == [] and det.threshold == 0.4 and det.meta == {} and det.model.mode == "eval"
    assert det.find(["ask zorblax"]) == [[(4, 11, 1.0)]]


# ---------- the service and its client ----------

class StubDetector:
    kind = "trained"
    name = "v1"
    threshold = 0.5

    def __init__(self):
        self.calls = []
        self.meta = {"trained_at": "2026-12-20T00:00:00+00:00", "settings": {"seed": 7, "test_share": 0.2},
                     "archive_id": "archive-a"}

    def find(self, texts):
        self.calls.append(list(texts))
        return [[(t.find("zorblax"), t.find("zorblax") + 7, 0.91234)] if "zorblax" in t else [] for t in texts]


def test_the_service_answers_with_offsets_only():
    det = StubDetector()
    client = TestClient(names.build_app(det))
    assert client.get("/health").json() == {"ok": True, "kind": "trained", "model": "v1", "threshold": 0.5,
                                            "trained_at": "2026-12-20T00:00:00+00:00", "seed": 7, "test_share": 0.2,
                                            "archive_id": "archive-a"}
    r = client.post("/find", json={"texts": ["ask zorblax lah", "nothing"]})
    assert r.status_code == 200 and r.json() == {"spans": [[[4, 11, 0.9123]], []]}
    assert client.post("/find", json={"texts": ["x"] * (names.MAX_TEXTS + 1)}).status_code == 413
    assert client.post("/find", json={"texts": ["x" * (names.MAX_CHARS + 1)]}).status_code == 413
    assert client.post("/find", json={"nope": 1}).status_code == 422
    assert client.get("/docs").status_code == 404


def test_the_service_without_a_model_says_why_and_refuses():
    client = TestClient(names.build_app(None, "FileNotFoundError: no trained name model"))
    assert client.get("/health").json() == {"ok": False, "error": "FileNotFoundError: no trained name model"}
    r = client.post("/find", json={"texts": ["a"]})
    assert r.status_code == 503 and "no trained name model" in r.json()["detail"]
    assert TestClient(names.build_app(None)).post("/find", json={"texts": ["a"]}).json()["detail"] == \
        "no name model loaded"


def test_main_serves_the_model_from_the_settings_or_says_why_not(monkeypatch):
    import uvicorn
    served = []
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, log_level: served.append((app, host, port)))
    monkeypatch.setenv("NAMES_PORT", "9099")
    det = StubDetector()
    monkeypatch.setattr(names, "load", lambda c: det)
    names.main()
    app, host, port = served[-1]
    assert (host, port) == ("0.0.0.0", 9099)
    assert TestClient(app).get("/health").json()["ok"] is True

    def missing(c):
        raise FileNotFoundError("no trained name model at /models/names/v1")

    monkeypatch.setattr(names, "load", missing)
    names.main()
    assert TestClient(served[-1][0]).get("/health").json() == {
        "ok": False, "error": "FileNotFoundError: no trained name model at /models/names/v1"}


class _Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"status {self.status}")

    def json(self):
        return self.payload


def test_batches_are_small_enough_to_answer_inside_the_timeout(monkeypatch):
    assert names.SEND_TEXTS <= names.MAX_TEXTS and names.SEND_CHARS <= names.MAX_CHARS
    assert names.SEND_TEXTS <= 64   # a 500-text request outlasted the 60 s timeout on a 2-CPU server (#101)
    monkeypatch.setattr(names, "SEND_TEXTS", 3)
    monkeypatch.setattr(names, "SEND_CHARS", 10)
    texts = ["aaaa", "bbbb", "cc", "d", "eeeeeeeeeeee", "f", "g", "h", "i"]
    assert names._batches(texts) == [["aaaa", "bbbb", "cc"], ["d"], ["eeeeeeeeeeee"], ["f", "g", "h"], ["i"]]
    assert names._batches([]) == []


def test_remote_detector_asks_the_service_in_batches(monkeypatch, server_here):
    import httpx
    sent = []

    def post(url, json, timeout, **way):
        sent.append((url, len(json["texts"]), timeout))
        return _Resp({"spans": [[[0, 3, 0.9]] for _ in json["texts"]]})

    monkeypatch.setattr(httpx, "post", post)
    det = names.RemoteDetector("http://names:8082/", timeout=5)
    out = det.find(["abc"] * (names.SEND_TEXTS + 2))
    assert len(out) == names.SEND_TEXTS + 2 and out[0] == [(0, 3, 0.9)]
    assert sent == [("http://names:8082/find", names.SEND_TEXTS, 5), ("http://names:8082/find", 2, 5)]
    assert det.kind == "service" and det.name == "http://names:8082"


@pytest.mark.parametrize("answer", [
    _Resp({"spans": [[[0, 3, 0.9]]]}),        # one answer for two texts
    _Resp({"detail": "no name model"}, 503),  # the service has no model
    _Resp({"wrong": []}),                     # not an answer at all
    ConnectionError("refused"),               # not running
])
def test_remote_detector_raises_without_the_text_when_the_service_fails(monkeypatch, server_here, answer):
    import httpx

    def post(url, json, timeout, **way):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(names.NameModelUnavailable) as e:
        names.RemoteDetector("http://names:8082").find(["ask zorblax", "two"])
    assert "zorblax" not in str(e.value) and "http://names:8082" in str(e.value)


def test_load_and_for_anonymiser_follow_the_settings(monkeypatch, tmp_path):
    made = []
    monkeypatch.setattr(names, "GlinerDetector", lambda m, t, d: made.append(("gliner", m, t, d)) or "g")
    monkeypatch.setattr(names, "TrainedDetector", lambda p, t, d: made.append(("trained", p, t, d)) or "t")
    c = _cfg(path=str(tmp_path), threshold=0.4, device="cuda")
    assert names.load(c) == "t" and names.load(c, "gliner") == "g"
    assert made == [("trained", str(tmp_path), 0.4, "cuda"), ("gliner", "urchade/gliner_multi-v2.1", 0.4, "cuda")]
    assert names.load(_cfg(kind=None, threshold=None, device=None)) == "t"
    assert made[-1][2:] == (0.5, "cpu")
    names.load(c, "gliner", "cuda:1")  # the caller's device wins over the setting's
    assert made[-1][3] == "cuda:1"
    monkeypatch.setattr(names, "Gliner2Detector", lambda t, d: made.append(("gliner2", t, d)) or "g2")
    assert names.load(c, "gliner2") == "g2" and made[-1] == ("gliner2", (0.4, 0.4), "cuda")
    with pytest.raises(ValueError, match="unknown name model kind"):
        names.load(c, "spacy")
    assert names.for_anonymiser(_cfg()) is None
    remote = names.for_anonymiser(_cfg(enabled=True, url=None, timeout_seconds=None))
    assert isinstance(remote, names.RemoteDetector) and remote.url == "http://names:8082" and remote.timeout == 60


@pytest.mark.parametrize("files, expected", [
    ({"cpu.max": "200000 100000\n"}, 2),                    # cgroup v2, a 2-CPU limit
    ({"cpu.max": "150000 100000\n"}, 2),                    # 1.5 CPUs rounds up
    ({"cpu.max": "max 100000\n"}, 8),                       # no limit: the CPUs it may run on
    ({"cpu/cpu.cfs_quota_us": "100000", "cpu/cpu.cfs_period_us": "100000"}, 1),   # cgroup v1
    ({"cpu/cpu.cfs_quota_us": "-1", "cpu/cpu.cfs_period_us": "100000"}, 8),       # v1, no limit
    ({"cpu.max": "1600000 100000\n"}, 8),                   # a quota above the CPUs it may run on
    ({"cpu.max": "nonsense"}, 8),
    ({}, 8),                                                # no cgroup files at all
])
def test_cpu_limit_reads_the_containers_quota(tmp_path, monkeypatch, files, expected):
    monkeypatch.setattr(names.os, "sched_getaffinity", lambda pid: set(range(8)), raising=False)
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert names.cpu_limit(tmp_path) == expected


def test_cpu_limit_without_affinity_counts_the_cpus(tmp_path, monkeypatch):
    monkeypatch.delattr(names.os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(names.os, "cpu_count", lambda: None)
    assert names.cpu_limit(tmp_path) == 1
