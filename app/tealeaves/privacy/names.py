"""The name-detection model (#67): finds people's names in text where the word lists and Presidio miss them, above
all names written in lower case, as most chats are typed.

Three kinds of model, all run on this server only:
- trained: a token-classification model fine-tuned on your own archive by `tealeaves names-train` (names_train.py),
  loaded read-only from anonymiser.name_model.path.
- gliner2: GLiNER 2, an off-the-shelf model that finds names without training (#8): one revision of one model, whose
  weights are checked each time they are loaded.
- gliner: GLiNER, the one before it.

The anonymiser asks the names service (`tealeaves names`, a container of its own) over HTTP, because the MCP and
web containers have no PyTorch and too little memory for a model. The service, the training job and
`anonymiser-eval --archive --name-model` load a model in this process with load().

A detector gets a list of texts and gives back, for each, the character spans it reads as a name, with a score. No
text is kept or logged here, and the service answers with offsets only.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
from pathlib import Path

from pydantic import BaseModel

from .. import logs

log = logging.getLogger(__name__)

LABEL = "person"  # GLiNER's label for the names it is asked to find
# GLiNER 2's model: this revision of it and no other. Its download holds data only: settings, words and weights (safetensors), and
# no code.
GLINER_2 = "fastino/gliner2-multi-v1"
THRESHOLD = 0.5  # how sure a finder has to be of a name, where nothing else is set
GLINER_2_THRESHOLDS = (0.35, 0.2)  # GLiNER 2's, for text with spaces and for text without, such as Chinese (#8)
GLINER_2_REVISION = "ce747d79a8e362d3dee0b0b26d1201f7f1a8615a"
GLINER_2_FILES = {name: sha for sha, name in (line.split() for line in """
    7449d789b1be1423ce23549c02cc9bd87410d0fdf525a5468dcff4f0341f2986  config.json
    298b164a1c473a38bae4a20a5300b224765bf156d5de960078b42e75e172f7ad  encoder_config/config.json
    a1c7ccb287623cccb7c03150953b6d2a09dd95122933393c9151c3a60095c97e  tokenizer.json
    ccc4ee4b3054dc0fd736a0b3d4f9e867d55e7c2589020ec790a88892d574d8e2  tokenizer_config.json
    84ea70143f533d7e99b393d87f20010887a9ac2cba955828ef313886e4e83f4f  special_tokens_map.json
    3ddf030c5aa61a4c2f6742d78b39329f8e2127bb9e212f758f968ff8787a6e03  added_tokens.json
    13c8d666d62a7bc4ac8f040aab68e942c861f93303156cc28f5c7e885d86d6e3  spm.model
    7d982cda9e478d98933854a976f777e75732bce6d9fa54c3ee243562b804b627  model.safetensors
""".strip().splitlines())}  # the files of it that are downloaded, each with its SHA-256: other words or settings find other names
GLINER_2_NEEDS = ("config.json", "encoder_config/config.json", "tokenizer_config.json", "model.safetensors")
GLINER_2_WORDS = ("tokenizer.json", "spm.model")  # and one of these
READY_MADE = ("gliner", "gliner2")  # the kinds that learned from nobody's chats
META_FILE = "tealeaves.json"  # written next to the trained weights: how they were trained, counts only
WINDOW_CHARS = 600  # GLiNER reads at most 384 words, so a long text is read in overlapping windows
OVERLAP_CHARS = 150
MAX_TEXTS = 500  # the most the service takes in one request
MAX_CHARS = 2_000_000
SEND_TEXTS = 64  # what the anonymiser sends in one request, so each answers well inside its timeout on a CPU (#101)
SEND_CHARS = 200_000
_CJK = re.compile(r"[\u3400-\u9fff]")
LEAVES_SERVER = ("mcp:", "outside:")  # payload purposes that leave the server: refused while the model can't answer


class NameModelUnavailable(RuntimeError):
    """The name model is switched on but didn't answer, so a payload that would leave the server isn't made."""


def _merge(spans: list[tuple[int, int, float]]) -> list[tuple[int, int, float]]:
    """Overlapping or touching spans joined into one, with the highest score: the union is the safe side."""
    out: list[list] = []
    for s, e, p in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
            out[-1][2] = max(out[-1][2], p)
        else:
            out.append([s, e, p])
    return [(s, e, float(p)) for s, e, p in out]


def windows(text: str, size: int = WINDOW_CHARS, overlap: int = OVERLAP_CHARS) -> list[tuple[int, str]]:
    """(offset, piece) covering text in pieces of at most size characters that overlap by overlap, or by half of it at
    least so that the next piece starts after a space. Chinese has no spaces, and overlaps as much (#456). So a name of up
    to half of overlap is whole in at least one piece, wherever the cut is."""
    if len(text) <= size:
        return [(0, text)]
    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind(" ", start + size // 2, end)
            end = cut if cut > start else end
        out.append((start, text[start:end]))
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
        space = text.find(" ", start - 1, end - overlap // 2)
        start = space + 1 if space >= 0 else start
    return out


def to_words(text: str, spans: list[tuple[int, int, float]]) -> list[tuple[int, int, float]]:
    """Each span widened to the whole words it touches, so a name never goes out half replaced ("espie's" from a
    find of "esp"). Chinese has no spaces between words, so a span in Chinese text is left as found."""
    out = []
    for s, e, p in spans:
        while s > 0 and text[s - 1].isalnum() and not _CJK.match(text[s - 1]):
            s -= 1
        while e < len(text) and text[e].isalnum() and not _CJK.match(text[e]):
            e += 1
        out.append((s, e, p))
    return _merge(out)


def token_spans(offsets: list, probs: list, threshold: float, outside: int = 0) -> list[tuple[int, int, float]]:
    """Character spans from a token classifier's output for one sequence: each token whose chance of being part of
    a name (1 - P(outside)) reaches threshold, with consecutive such tokens joined. Special and padding tokens have
    an empty offset and are skipped."""
    out: list[tuple[int, int, float]] = []
    run: list | None = None
    for (s, e), p in zip(offsets, probs):
        if s >= e:
            if run:
                out.append(tuple(run))
                run = None
            continue
        name = 1.0 - float(p[outside])
        if name >= threshold:
            if run:
                run[1] = e
                run[2] = max(run[2], name)
            else:
                run = [s, e, name]
        elif run:
            out.append(tuple(run))
            run = None
    if run:
        out.append(tuple(run))
    return out


def _device(torch, device: str):
    if device == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    return device or "cpu"


def cpu_limit(cgroup: Path = Path("/sys/fs/cgroup")) -> int:
    """How many CPUs this process may use: the container's CPU quota when one is set (cgroup v2 cpu.max, or v1
    cpu.cfs_quota_us), rounded up, otherwise the CPUs it may run on. torch counts the host's cores instead, which
    in a container limited to 2 CPUs on a 10-core host starts 10 threads that spend their time throttled (#101)."""
    n = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    for quota_file, period_file in (("cpu.max", None), ("cpu/cpu.cfs_quota_us", "cpu/cpu.cfs_period_us")):
        try:
            if period_file is None:
                quota, period = (cgroup / quota_file).read_text().split()[:2]
            else:
                quota, period = (cgroup / quota_file).read_text().strip(), (cgroup / period_file).read_text().strip()
            if quota not in ("max", "-1") and int(period) > 0:
                return max(1, min(n, math.ceil(int(quota) / int(period))))
        except (OSError, ValueError):
            continue
    return max(1, n)


def _threads(torch, device: str) -> None:
    """On the CPU, as many torch threads as the container may use."""
    if device == "cpu":
        torch.set_num_threads(cpu_limit())


# What tells one serving model from another.
IDENTITY_KEYS = ("kind", "model", "threshold", "threshold_unspaced", "trained_at", "archive_id", "groups", "weights", "library")


def version(package: str) -> str | None:
    """The installed version of a package, or None."""
    from importlib import metadata

    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def _library(package: str) -> str | None:
    return f"{package} {v}" if (v := version(package)) else None


def _weights_of(model: str) -> str | None:
    """A short hash of the weights that GLiNER loads for a name or a folder, or None when they can't be found. The download
    cache names a large file by its hash, so it is read only where it doesn't."""
    for name in ("model.safetensors", "pytorch_model.bin"):  # in GLiNER's own order
        if Path(model).is_dir():
            found = Path(model) / name
        else:
            try:
                from huggingface_hub import try_to_load_from_cache
            except ImportError:
                return None
            found = try_to_load_from_cache(model, name)
        if isinstance(found, (str, Path)) and Path(found).is_file():
            stored = Path(os.path.realpath(found)).name
            if not re.fullmatch(r"[0-9a-f]{64}", stored):
                with open(found, "rb") as f:
                    stored = hashlib.file_digest(f, "sha256").hexdigest()
            return stored[:12]
    return None


def identity(detector) -> dict:
    """What a detector is, so a measurement can be tied to the model it measured: its kind, model and threshold, and
    for a trained model when it was trained, on which archive (cfg.archive_id, None when its weights don't say) and
    which people it held out (seed and test share), or in how many groups it was measured instead (#316). Also the
    weights behind GLiNER's name, the version of the library that runs either (#457), and GLiNER 2's second threshold (#8)."""
    out = {"kind": detector.kind, "model": detector.name, "threshold": getattr(detector, "threshold", None)}
    out |= {k: v for k in ("threshold_unspaced", "weights", "library") if (v := getattr(detector, k, None))}
    meta = getattr(detector, "meta", None)
    if meta:
        out.update(_training(meta))
    return out


def _training(meta: dict) -> dict:
    saved = meta.get("settings") or {}
    out = {"trained_at": meta.get("trained_at"), "seed": saved.get("seed"), "test_share": saved.get("test_share"),
           "archive_id": meta.get("archive_id")}
    return {**out, "groups": saved["groups"]} if saved.get("groups") else out


def trained_identity(meta: dict, threshold: float) -> dict:
    """identity() of the weights meta describes, once a service loads them with this threshold."""
    library = _library("transformers")
    return {"kind": TrainedDetector.kind, "model": meta["name"], "threshold": threshold,
            **({"library": library} if library else {}), **_training(meta)}


def read_meta(path) -> dict:
    """How the weights at path were trained (names_train.py writes it), or {} when there is no such file."""
    try:
        return json.loads((Path(path) / META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class GlinerDetector:
    """GLiNER, asked for people's names. A long text is read in overlapping windows, and the windows of all the
    texts asked about go to the model in batches of batch_size."""

    kind = "gliner"

    def __init__(self, model: str, threshold: float = 0.5, device: str = "cpu", batch_size: int = 16):
        import torch
        from gliner import GLiNER

        self.name = model
        self.threshold = threshold
        self.batch_size = batch_size
        self.model = GLiNER.from_pretrained(model)
        self.weights, self.library = _weights_of(model), _library("gliner")
        self.device = _device(torch, device)
        _threads(torch, self.device)
        self.model.to(self.device)
        self.model.eval()
        log.info("name model: GLiNER %s on %s, %d threads", model, self.device, torch.get_num_threads())

    def find(self, texts: list[str]) -> list[list[tuple[int, int, float]]]:
        pieces = [(i, off, piece) for i, text in enumerate(texts) for off, piece in windows(text) if piece.strip()]
        found = self.model.inference([p for _i, _o, p in pieces], [LABEL], threshold=self.threshold,
                                     batch_size=self.batch_size) if pieces else []
        spans: list[list] = [[] for _ in texts]
        for (i, off, _p), ents in zip(pieces, found):
            spans[i] += [(off + int(e["start"]), off + int(e["end"]), float(e["score"])) for e in ents]
        return [to_words(text, _merge(s)) for text, s in zip(texts, spans)]


def gliner_2_folder() -> str:
    """The folder with GLiNER 2's model, in the models volume. names-job downloads it at the first use; the names service has
    no way to (HF_HUB_OFFLINE), and then says so."""
    from huggingface_hub import snapshot_download

    return snapshot_download(GLINER_2, revision=GLINER_2_REVISION, allow_patterns=list(GLINER_2_FILES))


def _keys(said) -> set[str]:
    """Every key in what a JSON file has."""
    if isinstance(said, dict):
        return set(said).union(*map(_keys, said.values()))
    return set().union(*map(_keys, said)) if isinstance(said, list) else set()


def _sha256(file: Path) -> str:
    with open(file, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def checked(folder: str, known: dict[str, str] | None = None) -> str:
    """The SHA-256 of the weights in a folder of GLiNER 2, read from the file itself: the download's own name for it can be
    another kind of hash. known: the files that may be there, each with its SHA-256; None for another model than tealeaves' own.
    ValueError when one of them has another, or there is any other file, as the library would go by it: an adapter_config.json
    names a folder or a place on the network whose weights it loads. And when a file is missing, as after a download that stopped,
    or one names code to run.

    The library opens the files again after this. Only who can write in this folder could change one between the two, which is the
    service itself or the machine's own admin, and they could as well change the code that checks."""
    at = Path(folder)
    missing = [name for name in GLINER_2_NEEDS if not (at / name).is_file()]
    if not any((at / name).is_file() for name in GLINER_2_WORDS):
        missing.append(" or ".join(GLINER_2_WORDS))
    if missing:
        raise ValueError(f"GLiNER 2 isn't whole in {folder}: {', '.join(missing)} missing. Run names-job anonymiser-eval "
                         "--archive --name-model gliner2, which downloads it")
    for file in at.rglob("*.json"):
        if "auto_map" in _keys(json.loads(file.read_text(encoding="utf-8"))):
            raise ValueError(f"{file.name} of this GLiNER 2 model names code to run, so it isn't loaded")
    if known is None:
        return _sha256(at / "model.safetensors")
    # Links too: one to a folder would hide what is in it
    found = sorted(x.relative_to(at).as_posix() for x in at.rglob("*") if x.is_symlink() or not x.is_dir())
    if wrong := [name for name in found if name not in known or _sha256(at / name) != known[name]]:
        raise ValueError(f"{', '.join(wrong)} of GLiNER 2 in {folder} {'is' if len(wrong) == 1 else 'are'}n't what tealeaves knows, so it "
                         "isn't loaded. Delete that folder and the files that it points to, and download the model again")
    return known["model.safetensors"]


class Gliner2Detector:
    """GLiNER 2, asked for people's names as GlinerDetector asks the first one. It reads words that stand between spaces, so a
    text in a script without spaces is given to it letter by letter. model: another one than GLINER_2, by its folder or its name on
    Hugging Face, for the comparison of names_by_language.py alone. thresholds: for the words, and for the letters."""

    kind = "gliner2"

    def __init__(self, thresholds: tuple[float, float] = GLINER_2_THRESHOLDS, device: str = "cpu", batch_size: int = 16, model: str = ""):
        import torch
        from gliner2 import AutoExtractor

        self.name, self.batch_size = model or GLINER_2, batch_size
        self.threshold, self.threshold_unspaced = thresholds
        self.library = _library("gliner2")
        folder = model or gliner_2_folder()
        self.weights = (checked(folder, None if model else GLINER_2_FILES)[:12] if Path(folder).is_dir() else _weights_of(model))
        self.device = _device(torch, device)
        _threads(torch, self.device)
        self.model = AutoExtractor.from_pretrained(folder, map_location=self.device)
        self.model.eval()
        log.info("name model: GLiNER 2 %s on %s, %d threads", self.name, self.device, torch.get_num_threads())

    def find(self, texts: list[str]) -> list[list[tuple[int, int, float]]]:
        from .anonymiser import UNSPACED  # which imports this module

        spans: list[list] = [[] for _ in texts]
        pieces = [(i, off, piece) for i, text in enumerate(texts) for off, piece in windows(text) if piece.strip()]
        for splitter, threshold in (("whitespace", self.threshold), ("char", self.threshold_unspaced)):
            part = [p for p in pieces if bool(UNSPACED.search(p[2])) == (splitter == "char")]
            if not part:
                continue
            self.model.set_word_splitter(splitter)
            found = self.model.batch_extract_entities(
                [piece for _i, _off, piece in part], [LABEL], batch_size=self.batch_size, threshold=threshold,
                include_confidence=True, include_spans=True)
            for (i, off, _piece), got in zip(part, found):
                spans[i] += [(off + int(e["start"]), off + int(e["end"]), float(e["confidence"])) for e in got["entities"].get(LABEL, [])]
        return [to_words(text, _merge(s)) for text, s in zip(texts, spans)]


class TrainedDetector:
    """The model `tealeaves names-train` fine-tuned on your archive, loaded read-only from its folder. A long text is
    read in overlapping pieces of max_length tokens, batch_size pieces at a time."""

    kind = "trained"

    def __init__(self, path: str, threshold: float = 0.5, device: str = "cpu", max_length: int = 256,
                 stride: int = 32, batch_size: int = 16):
        if not (Path(path) / "config.json").exists():
            raise FileNotFoundError(f"no trained name model at {path}: run `tealeaves names-train` first")
        from transformers import AutoModelForTokenClassification, AutoTokenizer

        self.meta = read_meta(path)
        self.name = self.meta.get("name") or Path(path).name
        self._use(AutoModelForTokenClassification.from_pretrained(path, local_files_only=True),
                  AutoTokenizer.from_pretrained(path, local_files_only=True), threshold, device, max_length, stride,
                  batch_size)

    @classmethod
    def in_memory(cls, model, tokenizer, threshold: float = 0.5, device: str = "cpu") -> "TrainedDetector":
        """A model just trained, read as it would be from its folder, without writing it anywhere (#316)."""
        self = cls.__new__(cls)
        self.meta, self.name = {}, "in memory"
        self._use(model, tokenizer, threshold, device)
        return self

    def _use(self, model, tokenizer, threshold: float, device: str, max_length: int = 256, stride: int = 32,
             batch_size: int = 16) -> None:
        import torch

        self.torch = torch
        self.threshold = threshold
        self.max_length, self.stride, self.batch_size = max_length, stride, batch_size
        self.tokenizer, self.model = tokenizer, model
        self.outside = int(self.model.config.label2id.get("O", 0))
        self.library = _library("transformers")
        self.device = _device(torch, device)
        _threads(torch, self.device)
        self.model.to(self.device)
        self.model.eval()
        log.info("name model: %s on %s, %d threads", self.name, self.device, torch.get_num_threads())

    def find(self, texts: list[str]) -> list[list[tuple[int, int, float]]]:
        found: list[list] = [[] for _ in texts]
        for g in range(0, len(texts), self.batch_size):
            group = texts[g:g + self.batch_size]
            enc = self.tokenizer(group, truncation=True, max_length=self.max_length, stride=self.stride,
                                 return_overflowing_tokens=True, return_offsets_mapping=True, padding=True,
                                 return_tensors="pt")
            sample = enc.pop("overflow_to_sample_mapping").tolist()
            offsets = enc.pop("offset_mapping").tolist()
            for b in range(0, len(sample), self.batch_size):  # a long text is many pieces: never all at once (#338)
                inputs = {k: v[b:b + self.batch_size].to(self.device) for k, v in enc.items()}
                with self.torch.no_grad():
                    probs = self.model(**inputs).logits.softmax(-1).tolist()
                for row, p in enumerate(probs, b):
                    found[g + sample[row]] += token_spans(offsets[row], p, self.threshold, self.outside)
        return [to_words(t, _merge(s)) for t, s in zip(texts, found)]


def _batches(texts: list[str]) -> list[list[str]]:
    """texts in order, in requests of at most SEND_TEXTS texts and SEND_CHARS characters, well inside what the
    service takes (MAX_TEXTS, MAX_CHARS). A single text longer than SEND_CHARS goes alone, and the service refuses
    it if it's longer than MAX_CHARS."""
    out: list[list[str]] = []
    chars = 0
    for t in texts:
        if not out or len(out[-1]) >= SEND_TEXTS or (out[-1] and chars + len(t) > SEND_CHARS):
            out.append([])
            chars = 0
        out[-1].append(t)
        chars += len(t)
    return out


# NameModelUnavailable's message when the service took the text and then didn't answer: it was too slow, or it stopped.
NO_ANSWER_RE = re.compile(r"didn't answer \((?:ReadTimeout|ReadError|RemoteProtocolError)\)")


class RemoteDetector:
    """The names service, asked over HTTP. Raises NameModelUnavailable when it doesn't answer properly, or is outside
    your network, where no text goes; the error never holds any of the text."""

    kind = "service"

    def __init__(self, url: str, timeout: float = 60.0):
        self.url = url.rstrip("/")
        self.name = logs.plain_address(self.url)
        self.timeout = timeout

    def health(self) -> dict:
        """The service's /health answer ({"ok": ..., **identity}), or {"ok": False} when it doesn't answer."""
        import httpx

        from .gate import way_to

        try:
            r = httpx.get(self.url + "/health", timeout=min(self.timeout, 3.0), **way_to(self.url))
            r.raise_for_status()
            got = r.json()
            return got if isinstance(got, dict) else {"ok": False}
        except Exception:
            return {"ok": False}

    def reads(self) -> bool:
        """Whether it can read a text now, asked with an invented one. /health says ok as soon as a model is loaded, also
        when that model fails, or is still busy with a text that takes too long."""
        try:
            RemoteDetector(self.url, min(self.timeout, 10.0)).find(["Hello there."])
            return True
        except NameModelUnavailable:
            return False

    def find(self, texts: list[str]) -> list[list[tuple[int, int, float]]]:
        import httpx

        from .gate import address_place, straight

        way = straight()
        out: list[list[tuple[int, int, float]]] = []
        for group in _batches(texts):
            if (place := address_place(self.url)) != "lan":  # the texts hold every name there is to find (#467)
                raise NameModelUnavailable(f"the names service at {self.url} " + (
                    "is outside your network, so nothing is sent to it" if place == "outside"
                    else "isn't answering: its address can't be looked up"))
            try:
                r = httpx.post(self.url + "/find", json={"texts": group}, timeout=self.timeout, **way)
                r.raise_for_status()
                spans = r.json()["spans"]
                if len(spans) != len(group):
                    raise ValueError("an answer for each text was expected")
                got = [[(int(s), int(e), float(p)) for s, e, p in row] for row in spans]
            except Exception as e:
                raise NameModelUnavailable(f"the name model at {self.name} didn't answer ({type(e).__name__})") from None
            out += got
        return out


def thresholds(c, kind: str) -> tuple[float, float]:
    """How sure a finder of this kind has to be of a name: in text with spaces, and in text without, such as Chinese. What
    anonymiser.name_model.threshold says holds for both."""
    if own := c.get("anonymiser.name_model.threshold"):
        return float(own), float(own)
    return GLINER_2_THRESHOLDS if kind == "gliner2" else (THRESHOLD, THRESHOLD)


def load(c, kind: str | None = None, device: str | None = None):
    """A detector in this process, from anonymiser.name_model (kind and device override its own)."""
    kind = kind or c.get("anonymiser.name_model.kind") or "trained"
    sure = thresholds(c, kind)
    device = device or str(c.get("anonymiser.name_model.device") or "cpu")
    if kind == "gliner":
        return GlinerDetector(c.get("anonymiser.name_model.gliner_model"), sure[0], device)
    if kind == "gliner2":
        return Gliner2Detector(sure, device)
    if kind == "trained":
        return TrainedDetector(c.get("anonymiser.name_model.path"), sure[0], device)
    raise ValueError(f"unknown name model kind {kind!r}: trained, gliner2 or gliner")


def for_anonymiser(c):
    """The names service, when anonymiser.name_model.enabled is on; otherwise None."""
    if not c.get("anonymiser.name_model.enabled"):
        return None
    return RemoteDetector(c.get("anonymiser.name_model.url") or "http://names:8082",
                          float(c.get("anonymiser.name_model.timeout_seconds") or 60))


# ---------- the service ----------

class Texts(BaseModel):
    """A request to the names service."""
    texts: list[str]


def build_app(detector, error: str | None = None):
    """The names service: POST /find {"texts": [...]} -> {"spans": [[[start, end, score], ...], ...]}, and GET
    /health. With no detector (the weights aren't there yet), /find answers 503 and the anonymiser refuses anything
    that would leave the server."""
    from fastapi import FastAPI, HTTPException

    app = FastAPI(title="tealeaves names", docs_url=None, redoc_url=None, openapi_url=None)
    lock = threading.Lock()  # one request at a time on the model: memory stays bounded

    @app.get("/health")
    def health():
        if detector is None:
            return {"ok": False, "error": error}
        return {"ok": True, **identity(detector)}

    @app.post("/find")
    def find(body: Texts):
        if detector is None:
            raise HTTPException(503, error or "no name model loaded")
        if len(body.texts) > MAX_TEXTS or sum(map(len, body.texts)) > MAX_CHARS:
            raise HTTPException(413, f"at most {MAX_TEXTS} texts and {MAX_CHARS:,} characters a request")
        with lock:
            spans = detector.find(body.texts)
        return {"spans": [[[s, e, round(p, 4)] for s, e, p in row] for row in spans]}

    return app


def main() -> None:
    import os

    import uvicorn

    from .. import config as cfg

    c = cfg.Config.load()  # config.yaml only: the name model's settings aren't changed in the web UI
    detector, error = None, None
    try:
        detector = load(c)
    except Exception as e:  # weights not trained yet, or the model isn't in the cache
        error = f"{type(e).__name__}: {e}"
        log.warning("no name model loaded (%s); /find answers 503 until it is", error)
    uvicorn.run(build_app(detector, error), host="0.0.0.0", port=int(os.environ.get("NAMES_PORT", "8082")),
                log_level="info")
