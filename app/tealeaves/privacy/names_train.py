"""Training the name-detection model on your own archive (#67).

The labels come free: every contact's name, part of a name, nickname or username in a message marks a name in
context, so nothing is labelled by hand. A small multilingual encoder (XLM-R base by default) is fine-tuned to tag
those spans, and so learns what a name looks like in these chats, lower case and Singlish included, instead of
relying on word lists.

Only contacts' names are known, so a name of someone who isn't a contact would be taught as "not a name", the
opposite of what the model is for (#66). Tokens that the other detectors read as a name (Presidio, the
capitalised-word pass and, if asked, GLiNER) are therefore left out of the loss instead, and a message without a
contact's name is used as an example of no names only when none of them finds one there (#77).

The split is by person, not by message: some contacts are held out, every message that mentions one of their names
goes to the test side, and the model never sees those names while it trains. The test side then says how many
names of people it has never seen it finds, which is what matters for someone who isn't a contact.

On a small archive the people held out may have too few mentions to measure on, so a run can measure in groups
instead (Settings.groups, #316): the named people are split into groups, one model is trained without each group and
measured with every pass on the people it never saw, and the counts are added up. The model that is served is then
trained on everyone. The models trained only to measure stay in memory and are never written anywhere, so none can
be left behind, whatever ends the run.

Runs as a one-off job with a memory limit of its own (`docker compose --profile train run --rm names-job`), never in
the worker. It starts once the GPU queue is empty and holds it until it ends, so the worker starts no GPU job
meanwhile (#78). The weights are written once, to a new folder, and loaded
read-only afterwards. Nothing from the chats is written anywhere else, and only counts are printed or kept.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import shutil
import time
import unicodedata
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace as replaced
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path

import psycopg

from .. import config as cfg
from .. import db, jobs, logs
from . import anonymiser as an
from . import gate, names, own_names

log = logging.getLogger(__name__)

BASE_MODEL = "xlm-roberta-base"
LABELS = ("O", "B-PER", "I-PER")
# Of how the training data is built; kept with the weights. 2: other detectors' names ignored (#77). 3: names right beside
# Chinese characters are seen (#489)
VERSION = "3"
# Words a name is never learned from: a contact called Joy or Will would teach the model that every "joy" and
# "will" is a name.
ORDINARY = (an.COMMON_WORDS | an.COMMON_ENGLISH | an.ORDINARY_ENGLISH | an.STOPWORDS | an.ALL_TOWNS | an.COUNTRIES
            | an.APP_WORDS | an.CAPS_ALLOW)
_CJK = re.compile(r"[\u3400-\u9fff]")
_PLACEHOLDER = re.compile(r"unknown(?:\s+\S+)?", re.IGNORECASE)


@dataclass
class Settings:
    base: str = BASE_MODEL
    device: str = "auto"
    seed: int = 7
    test_share: float = 0.2      # share of people held out; 0 when measured in groups
    groups: int = 0              # measure in this many groups instead of holding people out (#316)
    epochs: int = 3
    batch_size: int = 16
    learning_rate: float = 3e-5
    max_length: int = 128        # tokens a training message is cut to
    per_form: int = 200          # messages kept for one name before others must fill the data
    negatives: float = 0.3       # messages with no contact's name, as a share of those with one
    max_messages: int = 60_000   # messages with a name, both sides together
    max_chars: int = 1000        # characters of a message read
    flag_with_gliner: bool = False  # GLiNER also flags names to leave out of the loss (slow on the CPU)


@dataclass
class Example:
    text: str
    spans: list[tuple[int, int, bool]] = field(default_factory=list)  # (start, end, the name is a held-out person's)
    ignore: list[tuple[int, int]] = field(default_factory=list)  # names the other detectors found: not learned from


def held_out(key: int, seed: int, share: float) -> bool:
    """Whether a person (or a message with no name) is on the test side: the same answer for the same seed, on any
    machine, so anonymiser-eval can find the people the model never saw."""
    h = hashlib.sha256(f"{seed}:{key}".encode()).digest()
    return int.from_bytes(h[:8], "big") / 2 ** 64 < share


def _keep(form: str) -> bool:
    if _CJK.search(form):
        return len(form) >= 2
    words = form.lower().split()
    return len(form) >= 3 and any(ch.isalpha() for ch in form) and not all(w in ORDINARY for w in words)


def _keep_forgotten(form: str) -> bool:
    """_keep for a forgotten person's names: also those of two letters in Hangul, kana, Thai and the like (#537)."""
    return _keep(form) or (len(form) == 2 and all(map(an.UNSPACED.match, form)))


def person_forms(display: str | None, nicknames, usernames, forgotten: bool = False) -> set[str]:
    """One person's name forms, lower-cased: the display name, its parts and runs of parts, nicknames and usernames,
    without ordinary words, very short words or the importer's "Unknown 123" placeholder. name_forms reads every
    person's with it, and Forget hashes a person's with it before their names go (#255). forgotten: for that, also the
    two-letter names and given names in scripts without spaces, which are too much of a piece of other words to learn from."""
    cands: set[str] = set()
    display = an.composed(" ".join((display or "").split()))
    if display and not _PLACEHOLDER.fullmatch(display):
        parts = display.split()
        cands |= {display, *parts}
        cands |= {" ".join(parts[i:i + n]) for n in range(2, len(parts)) for i in range(len(parts) - n + 1)}
    cands |= {" ".join(n.split()) for n in (nicknames or []) if n and n.strip()}
    cands |= {u.lstrip("@") for u in (usernames or []) if u}
    if forgotten and not _PLACEHOLDER.fullmatch(display):
        cands |= {*an.given_names(display), an.run_together(display) or ""}  # as the anonymiser finds them (#536)
        words = display.split()
        cands -= {"".join(words)} if an.only_roles(words) else set()
        cands -= {"우리"} if words[:1] == ["우리"] and len(words) > 1 else set()
        cands = {c for c in cands if not an.only_roles(c.split())}  # "엄마" in "민준 엄마" is an ordinary word
    return {f.lower() for f in map(an.composed, cands) if f and (_keep_forgotten if forgotten else _keep)(f)}


def name_forms(conn) -> dict[str, set[int]]:
    """Each name the archive knows, lower-cased, with the people it belongs to (person_forms). Forgotten people are
    left out: their names are gone. Someone known only by the title of a chat you keep out is there by the chat's id, below 0."""
    from .. import people_merge  # here: it reads the anonymiser while it loads

    people: dict[int, list] = {-chat_id: [title, None, []] for chat_id, title in an.unlinked_titles(conn)}
    for pid, display, nicks in conn.execute(
            "SELECT id, display_name, nicknames FROM persons WHERE forgotten_at IS NULL"):
        people[pid] = [display, nicks, []]
    for pid, username in conn.execute(
            """SELECT h.person_id, h.username FROM handles h JOIN persons p ON p.id = h.person_id
               WHERE h.username IS NOT NULL AND p.forgotten_at IS NULL"""):
        people.setdefault(pid, [None, None, []])[2].append(username)
    forms: dict[str, set[int]] = defaultdict(set)
    for pid, (display, nicks, usernames) in people.items():
        for f in person_forms(display, nicks, usernames):
            forms[f].add(pid)
    for pid, name in people_merge.other_names(conn):  # what someone was called before they were merged
        for f in person_forms(name, None, None):
            forms[f].add(pid)
    for pid, kind, value in own_names.of_others(conn):  # an export's account that is someone else's here (#550)
        for f in person_forms(value, None, None) if kind == "name" else person_forms(None, None, [value]):
            forms[f].add(pid)
    if (me := db.me_person_id(conn)) is not None:  # your own (#548): unmarked, they would be taught as ordinary words
        names, usernames = own_names.known(conn)
        for f in set().union(person_forms(None, None, usernames), *(person_forms(n, None, None) for n in names)):
            forms[f].add(me)
    return dict(forms)


# ---------- forgotten people's names (#255) ----------
# Forget keeps a keyed hash of each of a forgotten person's name forms, with no link to anyone, so a later training
# run can leave their surviving mentions in other people's messages out of what it learns, instead of teaching
# their names as ordinary words. The key is derived from pseudonym.key; without it nothing is kept or matched.

FORGOTTEN_LABEL = b"tealeaves forgotten names\0"
_WORD_RUN = re.compile(r"\S+")
_UNSPACED_RUN = re.compile(an.UNSPACED.pattern + "+")
CHINESE_CHARS, UNSPACED_CHARS = 4, 16  # of the longest name looked for inside a run of Chinese characters, or of others too


def forgotten_key() -> bytes | None:
    """The key forgotten names are hashed with, or None when pseudonym.key can't be read."""
    try:
        secret = cfg.read_secret("pseudonym.key", required=False)
    except Exception:  # an unreadable secrets folder: nothing is hashed
        return None
    return hashlib.sha256(FORGOTTEN_LABEL + secret.encode()).digest() if secret else None


def form_hash(key: bytes, form: str) -> bytes:
    return _hash(key, an.composed(form))


def _hash(key: bytes, form: str) -> bytes:
    return hmac.new(key, " ".join(form.split()).lower().encode(), hashlib.sha256).digest()


def forget_names(conn, display: str | None, nicknames, usernames, also=()) -> int:
    """Keep the hashes of one person's name forms (Forget calls this before it blanks them); how many there were.
    also: other names they go by whose parts count too, as those of an export's account. Without pseudonym.key nothing is
    kept, and Forget goes on."""
    key = forgotten_key()
    forms = person_forms(display, nicknames, usernames, forgotten=True).union(
        *(person_forms(name, None, None, forgotten=True) for name in also))
    if key is None:
        if forms:
            log.warning("pseudonym.key can't be read, so %d name forms of a forgotten person weren't kept for "
                        "training", len(forms))
        return 0
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO forgotten_name_hashes (hash) VALUES (%s) ON CONFLICT DO NOTHING",
                        [(form_hash(key, f),) for f in sorted(forms)])
    return len(forms)


def _trim(word: str) -> tuple[int, int]:
    """Where the word-like part of word starts and ends: punctuation around it and a leading @ don't count."""
    s, e = 0, len(word)
    while s < e and not word[s].isalnum():
        s += 1
    while e > s and not word[e - 1].isalnum():
        e -= 1
    return s, e


class Forgotten:
    """Finds forgotten people's names in a text by their hashes: each run of one to three words, and each run of letters of
    scripts without spaces, that could have been a name form (_keep_forgotten) is hashed and looked up: two to
    CHINESE_CHARS Chinese characters, or up to UNSPACED_CHARS letters where others, such as kana, Hangul or Thai, are among
    them (#537)."""

    def __init__(self, key: bytes | None, hashes: set[bytes]):
        self.key, self.hashes = key, hashes

    @classmethod
    def load(cls, conn) -> "Forgotten":
        hashes = {bytes(r[0]) for r in conn.execute("SELECT hash FROM forgotten_name_hashes")}
        return cls(forgotten_key() if hashes else None, hashes)

    def __bool__(self) -> bool:
        return bool(self.key and self.hashes)

    def _kept(self, form: str) -> bool:
        """Whether form is one of them, also when it was kept before #526 with its accents as separate characters."""
        apart = unicodedata.normalize("NFD", form)
        return _hash(self.key, form) in self.hashes or (apart != form and _hash(self.key, apart) in self.hashes)

    def spans(self, text: str) -> list[tuple[int, int]]:
        """Where they are in text, which is as composed() has it."""
        if not self:
            return []
        out = []
        # Also with Chinese characters read as spaces, for a name in Latin letters right beside one (#489)
        for read in dict.fromkeys((text, an.UNSPACED.sub(" ", text))):
            words = []
            for m in _WORD_RUN.finditer(read):
                a, b = _trim(m.group(0))
                if a < b:
                    words.append((m.start() + a, m.start() + b))
            for i in range(len(words)):
                for n in (1, 2, 3):
                    if i + n > len(words):
                        break
                    s, e = words[i][0], words[i + n - 1][1]
                    run = " ".join(read[a:b] for a, b in words[i:i + n])
                    if _keep_forgotten(run) and self._kept(run):
                        out.append((s, e))
        for m in _UNSPACED_RUN.finditer(text):
            run = m.group(0)
            other = [i for i, ch in enumerate(run) if not _CJK.match(ch)] + [len(run)]  # where letters but Chinese ones are
            for i in range(len(run)):
                if other[0] < i:
                    other.pop(0)
                for n in range(2, min(UNSPACED_CHARS, len(run) - i) + 1):
                    if n > CHINESE_CHARS and other[0] >= i + n:
                        continue
                    if self._kept(run[i:i + n]):
                        out.append((m.start() + i, m.start() + i + n))
        return sorted(set(out))


def _pattern(forms) -> re.Pattern:
    """Any of the forms: a word-like one as whole words (with an @ before it for a username), one in a script without
    spaces anywhere; case-insensitive, any run of spaces between words."""
    return re.compile(an.whole_words(forms, spaces=True, before="@?"), re.IGNORECASE)


def _inside_pattern(forms) -> re.Pattern:
    """Any of the forms wherever a model could still learn it: in a longer name ("ann" in "mei ann"), a username
    ("ann_lee", "ann99"), beside a script without spaces and, from five letters, inside a longer word ("annabel" in
    "annabellee"). Short names are in too many ordinary words for that."""
    letter = an._LETTER
    alts = []
    for f in sorted(forms, key=len, reverse=True):
        words = re.escape(f).replace(r"\ ", r"\s+")
        alts.append(words if len(f) >= 5 or an.UNSPACED.search(f) else f"(?<!{letter}){words}(?!{letter})")
    return re.compile("|".join(alts), re.IGNORECASE)


def _form(found: str) -> str:
    return " ".join(found.lstrip("@").split()).lower()


class Flagger:
    """Where the other detectors read a name in a text: Presidio's people (when it is installed, read as the
    anonymiser reads them), the capitalised-word pass and, when given, a name model such as GLiNER. As in the
    anonymiser, a find that is a refused word (a stopword, a common word, a town, the app's own wording) or lies
    wholly inside a town name or the app's wording doesn't count."""

    def __init__(self, presidio=True, model=None, loc: an.Locale = an.GENERAL):
        self.engine = an.shared_presidio() if presidio else None
        self.model = model
        self.loc = loc

    def spans(self, text: str) -> list[tuple[int, int]]:
        return self.spans_many([text])[0]

    def spans_many(self, texts: list[str]) -> list[list[tuple[int, int]]]:
        """spans() for each text; the model is asked about all of them at once, so it can batch them."""
        found = self.model.find(texts) if self.model is not None and texts else [[] for _ in texts]
        result = []
        for text, by_model in zip(texts, found):
            out = [(s, e) for s, e, *_rest in an.caps_spans(text, self.loc)]
            try:
                out += [(r.start, r.end) for r in an.presidio_finds(self.engine, text, ["PERSON"])]
            except an.PresidioFailed:  # any word could be a name, so none is taught as an ordinary one (#454)
                out += [m.span() for m in re.finditer(r"\w+", text)]
            out += [(s, e) for s, e, _p in by_model]
            guarded = [(m.start(), m.end()) for r in (self.loc.place_re, an.APP_RE) for m in r.finditer(text)]
            result.append([(s, e) for s, e in out if not an.refused_find(text[s:e], self.loc) and not an._inside(s, e, guarded)])
        return result


def _overlaps(s: int, e: int, spans) -> bool:
    return any(s < b and e > a for a, b, *_rest in spans)


FLAG_BATCH = 256  # messages handed to the flagger at once


def collect(conn, forms: dict[str, set[int]], st: Settings, flagger: Flagger | None = None,
            left_out: set[int] | None = None,
            measured: dict[str, set[int]] | None = None) -> tuple[list[Example], list[Example], dict]:
    """(train, test, counts) from the archive, read in a fixed random order. A message that names a held-out person
    goes to the test side only; a message is kept while one of its names is in fewer than st.per_form kept messages,
    so a few people don't fill the data. Messages with no contact's name teach the model what isn't a name, and on
    the test side count the ordinary words it would replace. On the training side, one in which flagger finds a
    name is set aside; the test side keeps them, as they hold the hard cases for that count. In a message with a
    contact's name, flagger's other finds are kept as spans to leave out of the loss. The flagger is asked about
    FLAG_BATCH messages at a time. A forgotten person's name (Forgotten, #255) is left out of the loss too, and a
    message that holds one is never used as one with no names. left_out: the people to hold out, instead of those
    held_out picks (#316). measured: measured_names, when they were read already."""
    flagger = flagger or Flagger()
    forgotten = Forgotten.load(conn)

    def held(p: int) -> bool:
        return held_out(p, st.seed, st.test_share) if left_out is None else p in left_out

    test_forms = {f for f, owners in forms.items() if any(held(p) for p in owners)}
    pat = _pattern(forms)
    # pat reads a held-out name inside a longer one as the longer one, so those names are looked for on their own
    # too: no message with one may reach the training side (#321). So are the measured names of held-out people that
    # aren't learned from, such as a first name that is also a town's: they count as names the model never saw.
    unseen = test_forms | {f for f, owners in (measured_names(conn) if measured is None else measured).items()
                           if any(held(p) for p in owners)}
    inside = _inside_pattern(unseen) if unseen else None
    per: Counter = Counter()
    pos = {False: [], True: []}
    neg = {False: [], True: []}
    neg_cap = int(st.negatives * st.max_messages)
    set_aside = ignored = forgotten_ignored = forgotten_set_aside = 0
    to_flag: list[Example] = []  # training messages without names, kept if the flagger finds nothing in them
    named: list[Example] = []  # messages with names, whose other finds the flagger fills in

    def flag() -> None:
        nonlocal set_aside, ignored
        for ex, found in zip(to_flag, flagger.spans_many([ex.text for ex in to_flag])):
            if found:
                set_aside += 1
            else:
                neg[False].append(ex)
        for ex, found in zip(named, flagger.spans_many([ex.text for ex in named])):
            other = {(s, e) for s, e in found if not _overlaps(s, e, ex.spans)} - set(ex.ignore)
            ignored += len(other)
            ex.ignore = sorted(set(ex.ignore) | other)
        to_flag.clear()
        named.clear()

    with conn.cursor(name="names_train") as cur:  # on the server's side: the archive is never read at once
        cur.itersize = 2000
        cur.execute(
            """SELECT m.id, m.body FROM messages m
               JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
               WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'
               ORDER BY md5(m.id::text || %s)""", (str(st.seed),))
        for mid, body in cur:
            text = an.composed(body)[:st.max_chars]
            hits = [(m.start(), m.end(), _form(m.group(0))) for m in pat.finditer(text)]
            gone = forgotten.spans(text)
            if not hits and gone:  # a forgotten person's name: not an example of a message with no names
                forgotten_set_aside += 1
                continue
            if not hits:
                side = held_out(mid, st.seed, st.test_share) or bool(inside and inside.search(text))
                if sum(map(len, neg.values())) + len(to_flag) < neg_cap:
                    (neg[True] if side else to_flag).append(Example(text))
                if len(to_flag) >= FLAG_BATCH:
                    flag()
                continue
            names_here = {f for _s, _e, f in hits}
            if all(per[f] >= st.per_form for f in names_here):
                continue
            side = bool(names_here & test_forms) or bool(inside and inside.search(text))
            per.update(names_here)
            ex = Example(text, [(s, e, f in test_forms) for s, e, f in hits])
            ex.ignore = [(s, e) for s, e in gone if not _overlaps(s, e, ex.spans)]
            forgotten_ignored += len(ex.ignore)
            pos[side].append(ex)
            named.append(ex)
            if len(named) >= FLAG_BATCH:
                flag()
            if len(pos[False]) + len(pos[True]) >= st.max_messages:
                break
        conn.rollback()
    flag()
    for side in (False, True):
        neg[side] = neg[side][:int(st.negatives * len(pos[side])) + 1] if pos[side] else []
    people = set().union(*forms.values()) if forms else set()
    counts = {"people": len(people),
              "people_held_out": sum(1 for p in people if held(p)),
              "names": len(forms), "names_held_out": len(test_forms),
              "train_messages": len(pos[False]), "train_without_names": len(neg[False]),
              "test_messages": len(pos[True]), "test_without_names": len(neg[True]),
              "other_names_ignored": ignored, "train_without_names_set_aside": set_aside,
              "forgotten_names_ignored": forgotten_ignored, "without_names_set_aside_forgotten": forgotten_set_aside}
    return pos[False] + neg[False], pos[True] + neg[True], counts


def encode(tokenizer, examples: list[Example], max_length: int) -> list[dict]:
    """Token ids and a label per token: B-PER for the first token of a name, I-PER for the rest, O otherwise, and
    -100 (left out of the loss) for special tokens and for names the other detectors found."""
    enc = tokenizer([e.text for e in examples], truncation=True, max_length=max_length, return_offsets_mapping=True)
    out = []
    for i, ex in enumerate(examples):
        labels, prev = [], None
        for s, e in enc["offset_mapping"][i]:
            if s >= e:
                labels.append(-100)
                prev = None
                continue
            span = next((k for k, (a, b, _h) in enumerate(ex.spans) if s < b and e > a), None)
            if span is None and _overlaps(s, e, ex.ignore):
                labels.append(-100)
            else:
                labels.append(0 if span is None else 2 if span == prev else 1)
            prev = span
        out.append({"input_ids": enc["input_ids"][i], "attention_mask": enc["attention_mask"][i], "labels": labels})
    return out


def train(examples: list[Example], st: Settings, on_epoch=None):
    """The fine-tuned model and its tokenizer: AdamW with a linear warm-up and decay, a fixed seed, and bfloat16 on
    a GPU that has it. on_epoch is called after each epoch (holding_gpu's keep pushes the hold on)."""
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer, DataCollatorForTokenClassification

    torch.manual_seed(st.seed)
    rng = random.Random(st.seed)
    tokenizer = AutoTokenizer.from_pretrained(st.base)
    model = AutoModelForTokenClassification.from_pretrained(
        st.base, num_labels=len(LABELS), id2label=dict(enumerate(LABELS)),
        label2id={label: i for i, label in enumerate(LABELS)})
    device = names._device(torch, st.device)
    model.to(device)
    model.train()
    feats = encode(tokenizer, examples, st.max_length)
    collate = DataCollatorForTokenClassification(tokenizer)
    steps = math.ceil(len(feats) / st.batch_size) * st.epochs
    warm = max(1, steps // 10)
    opt = torch.optim.AdamW(model.parameters(), lr=st.learning_rate, weight_decay=0.01)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda k: min((k + 1) / warm, max(0.0, (steps - k) / max(1, steps - warm))))
    bf16 = device.startswith("cuda") and torch.cuda.is_bf16_supported()
    log.info("training on %s messages for %d epochs on %s%s", f"{len(feats):,}", st.epochs, device,
             " in bfloat16" if bf16 else "")
    order = list(range(len(feats)))
    for epoch in range(st.epochs):
        rng.shuffle(order)
        total, n = 0.0, 0
        for b in range(0, len(order), st.batch_size):
            batch = {k: v.to(device) for k, v in collate([feats[i] for i in order[b:b + st.batch_size]]).items()}
            with torch.autocast("cuda", dtype=torch.bfloat16) if bf16 else contextlib.nullcontext():
                loss = model(**batch).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            total, n = total + loss.item(), n + 1
        log.info("epoch %d of %d: mean loss %.4f", epoch + 1, st.epochs, total / max(n, 1))
        if on_epoch:
            on_epoch()
    model.eval()
    return model, tokenizer


def _covered(text: str, s: int, e: int, spans) -> bool:
    """Whether every letter or digit of text[s:e] is inside one of spans: a name half replaced still leaks."""
    return all(any(a <= i < b for a, b, _p in spans) for i in range(s, e) if text[i].isalnum())


def evaluate(detector, examples: list[Example]) -> dict:
    """Counts on the test side: held-out names found (all, written in lower case, capitalised), and on messages with
    no contact's name, how many ordinary English words the model would replace."""
    found = detector.find([e.text for e in examples]) if examples else []
    out = Counter()
    for ex, spans in zip(examples, found):
        if not ex.spans:
            out["words_without_names"] += len(ex.text.split())
            for s, e, _p in spans:
                out["ordinary_replaced"] += sum(1 for w in re.findall(r"[^\W\d_]+", ex.text[s:e].lower())
                                                if w in an.ORDINARY_ENGLISH or w in an.COMMON_ENGLISH)
            continue
        for s, e, held in ex.spans:
            if not held:
                continue
            case = "lower" if not any(ch.isupper() for ch in ex.text[s:e]) else "capitalised"
            out["mentions"] += 1
            out[f"mentions_{case}"] += 1
            if _covered(ex.text, s, e, spans):
                out["caught"] += 1
                out[f"caught_{case}"] += 1
    return dict(out)


def gpu_free(conn, wait: bool = True, poll_seconds: int = 60, sleep=time.sleep) -> None:
    """Return once no job is waiting or running on the GPU queue, so training doesn't take the GPU from the worker
    and the local model. With wait=False, stop instead."""
    while True:
        n = conn.execute(
            "SELECT count(*) FROM jobs WHERE queue = 'gpu' AND status IN ('pending', 'running')").fetchone()[0]
        conn.rollback()
        if not n:
            return
        if not wait:
            raise SystemExit(f"{n} jobs are waiting for the GPU; run this again once the queue is empty "
                             f"(Status shows it), or leave out --no-wait to wait for them")
        log.info("%d jobs are waiting for the GPU; checking again in %ds", n, poll_seconds)
        sleep(poll_seconds)


def _held_by(other: dict) -> str:
    return (f"{other['by']} holds the GPU; run this again once it ends (Status shows it), or leave out --no-wait to "
            f"wait for it")


def gpu_ready(conn) -> None:
    """Stop at once if another one-off job holds the GPU or jobs wait for it: --no-wait checks this before the
    data is built, not after."""
    other = jobs.gpu_hold(conn)
    conn.rollback()
    if other is not None:
        raise SystemExit(_held_by(other))
    gpu_free(conn, wait=False)


HOLD_HOURS = 3  # how long a hold lasts unless pushed on: a job that dies lets the worker go on by then


@contextlib.contextmanager
def holding_gpu(conn, by: str, wait: bool = True, poll_seconds: int = 60, sleep=time.sleep):
    """Hold the GPU queue for the block (#78): wait while another one-off job holds it and until the queue is empty
    (gpu_free), hold it so the worker claims no GPU job, wait for any job the worker claimed just before the hold to
    finish, and let go of this hold at the end, however the block ends. Yields keep(), which pushes the hold on by
    HOLD_HOURS; a long job calls it now and then. A database that doesn't answer for a moment ends neither the job nor
    its result: the hold stands until it runs out, so the next keep() pushes it on. With wait=False, stop instead of
    waiting."""
    hold_id = uuid.uuid4().hex

    def keep() -> bool:
        try:
            with db.tx() as c:
                kept = jobs.hold_gpu(c, hold_id, by, HOLD_HOURS)
        except psycopg.OperationalError:
            log.warning("the database didn't answer, so this job's GPU hold wasn't pushed on; trying again later")
            return False
        if not kept:
            log.warning("this job's GPU hold ran out and another job holds the GPU now")
        return kept

    while True:
        other = jobs.gpu_hold(conn)
        conn.rollback()
        if other is None:
            gpu_free(conn, wait, poll_seconds, sleep)
            with db.tx() as c:
                if jobs.hold_gpu(c, hold_id, by, HOLD_HOURS):
                    break
            continue  # another job took it in between: say so on the next look
        if not wait:
            raise SystemExit(_held_by(other))
        log.info("%s holds the GPU; checking again in %ds", other["by"], poll_seconds)
        sleep(poll_seconds)
    try:
        while (n := jobs.gpu_running(conn)):
            conn.rollback()
            log.info("waiting for %d GPU job%s the worker had started", n, "s" if n != 1 else "")
            sleep(poll_seconds)
        conn.rollback()
        yield keep
    finally:
        try:
            with db.tx() as c:
                jobs.release_gpu(c, hold_id)
        except psycopg.OperationalError:
            log.warning("the database didn't answer, so this job's GPU hold stands until it runs out")


def recall_line(r: dict) -> str:
    def share(a, b):
        return f"{r.get(a, 0)} of {r.get(b, 0)} ({r.get(a, 0) / r[b]:.1%})" if r.get(b) else "none"
    return (f"names of held-out people found: {share('caught', 'mentions')}; written in lower case "
            f"{share('caught_lower', 'mentions_lower')}; capitalised "
            f"{share('caught_capitalised', 'mentions_capitalised')}")


# ---------- the names a measurement on your own chats counts (#60, #316) ----------

def measured_names(conn) -> dict[str, set[int]]:
    """The names that stand in for unknown people's in a measurement on your own chats, lower-cased, with the people
    they belong to: contacts' first names and nicknames, without ordinary words. Forgotten people have none left."""
    me = db.me_person_id(conn)
    owners: dict[str, set[int]] = {}
    for pid, display, nicks in conn.execute(
            "SELECT id, display_name, nicknames FROM persons WHERE forgotten_at IS NULL").fetchall() + [
            (-chat_id, title, None) for chat_id, title in an.unlinked_titles(conn)]:
        if pid == me or _PLACEHOLDER.fullmatch((display or "").strip()):
            continue
        for w in (display or "").split()[:1] + list(nicks or []):
            low = w.lower()
            if re.fullmatch(r"[A-Za-z][A-Za-z'-]{2,}", w) and low not in an.COMMON_WORDS \
                    and low not in an.ORDINARY_ENGLISH and low not in an.STOPWORDS:
                owners.setdefault(low, set()).add(pid)
    return owners


def measured_pattern(words) -> re.Pattern:
    # ASCII inside, as the names are: otherwise "i" also finds a dotted capital I, which isn't one of words lower-cased
    return re.compile(an.WORD_START + "(?<!@)(?ai:" + "|".join(re.escape(x) for x in sorted(words, key=len, reverse=True))
                      + ")" + an.WORD_END)


# The messages training reads (collect), and so the ones a measurement reads (#337): no service lines, whose full,
# capitalised names are easy to catch, and nothing from chats that are kept out or skipped.
_READ = """FROM messages m JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
           WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'"""


def random_messages(conn, n: int, seed: int) -> list[str]:
    """n messages, the same ones for the same seed."""
    return [an.composed(body) for (body,) in conn.execute(
        f"SELECT m.body {_READ} ORDER BY md5(m.id::text || %s) LIMIT %s", (str(seed), n))]


def measured_messages(conn, words, n: int, seed: int) -> list[str]:
    """n messages that mention one of words, the same ones for the same seed. The database's search also finds messages
    that only hold one as a username ("@name"), which measured_pattern doesn't count, so those are passed over (#338)."""
    pattern = measured_pattern(words)
    with conn.cursor(name="measured_messages") as cur:  # on the server's side: only as many as needed are read
        cur.itersize = n
        cur.execute(f"SELECT m.body {_READ} AND m.body ~* %s ORDER BY md5(m.id::text || %s)",
                    (an.WORD_START + "(" + "|".join(re.escape(x) for x in words) + ")" + an.WORD_END, str(seed)))
        return list(islice((text for (body,) in cur if pattern.search(text := an.composed(body))), n))


# ---------- the names a trained model never saw (#337) ----------

UNSEEN_KEY = "name_model_unseen"  # in app state: training time -> the names that run left out
UNSEEN_RUNS = 5  # runs kept, so a model still served can be measured after another one is trained


def _key_check(key: bytes) -> str:
    return hmac.new(key, b"key check", hashlib.sha256).hexdigest()[:16]


def keep_unseen(conn, key: bytes, trained_at: str, unseen: set[str]) -> None:
    """Keep which measured names a training run left out, as keyed hashes. Who has a name changes afterwards (a new
    contact, two people merged), so it can't be worked out again later."""
    kept = {**(cfg.get_state(conn, UNSEEN_KEY) or {}),
            trained_at: {"key": _key_check(key), "names": sorted(form_hash(key, f).hex() for f in unseen)}}
    cfg.set_state(conn, UNSEEN_KEY, {at: kept[at] for at in sorted(kept)[-UNSEEN_RUNS:]})


def load_unseen(conn, trained_at) -> Callable[[str], bool] | None:
    """Whether the model trained at that time never saw a name, or None when that isn't known here: nothing was kept
    for that run, or pseudonym.key can't be read or is another one than then."""
    kept = (cfg.get_state(conn, UNSEEN_KEY) or {}).get(str(trained_at))
    key = forgotten_key() if kept else None
    if key is None or kept["key"] != _key_check(key):
        return None
    hashes = set(kept["names"])
    return lambda name: form_hash(key, name).hex() in hashes


# ---------- whether a name model learned from these chats ----------

def in_use(c) -> bool:
    """Whether the anonymiser asks a model that was trained here: while it doesn't answer, no free text is sent."""
    return bool(c.get("anonymiser.name_model.enabled")
                and (c.get("anonymiser.name_model.kind") or "trained") == "trained")


def trained_here(conn, c) -> bool:
    """Whether a name model was trained on these chats: a training run left its record, alone or in groups (#316), one
    is in use, or the last measurement was of one (before 0.12.0 a training run left no record)."""
    measured = (cfg.get_state(conn, "anonymiser_archive_recall") or {}).get("model")
    return bool(in_use(c) or cfg.get_state(conn, UNSEEN_KEY) or cfg.get_state(conn, gate.GROUPS_KEY)
                or (isinstance(measured, dict) and measured.get("kind") == "trained"))


# ---------- measuring in groups (#316) ----------

GROUP_MESSAGES = 300  # messages read to measure, all groups together, as anonymiser-eval --archive reads


@dataclass
class Group:
    """Names measured by one model, which is trained without every person any of them belongs to."""
    names: dict[str, set[int]] = field(default_factory=dict)  # each name with its people
    messages: list[str] = field(default_factory=list)         # those that mention one of the names
    found: dict[str, list] = field(default_factory=dict)      # what the group's model found in each message

    @property
    def people(self) -> set[int]:
        return set().union(*self.names.values())

    def find(self, texts: list[str]) -> list[list]:
        """The kept finds, as a detector gives them, so the anonymiser can run once the model is gone."""
        return [self.found[t] for t in texts]


def make_groups(conn, n: int, seed: int, messages: int) -> list[Group]:
    """The people named in a sample of messages, split into n groups (one each when there are fewer). Each name is in
    one group only, so each mention is counted once; a name two people share is in the group of one of them, and that
    group's model is trained without both."""
    owners = measured_names(conn)
    if not owners:
        raise SystemExit("no contact has a name to measure on")
    bodies = measured_messages(conn, owners, messages, seed)
    pattern = measured_pattern(owners)
    mentioned = [{f.lower() for f in pattern.findall(body)} for body in bodies]
    first = {w: min(owners[w]) for w in set().union(*mentioned)}
    people = sorted(set(first.values()), key=lambda p: hashlib.sha256(f"{seed}:{p}".encode()).digest())
    if len(people) < 2:
        raise SystemExit("measuring in groups needs messages that mention at least two contacts")
    groups = [Group() for _ in range(min(n, len(people)))]
    place = {p: groups[i % len(groups)] for i, p in enumerate(people)}
    for w in sorted(first):
        place[first[w]].names[w] = owners[w]
    for g in groups:
        g.messages = [body for body, words in zip(bodies, mentioned) if words & g.names.keys()]
    return groups


def group_mentions(groups: list[Group]) -> int:
    """How many mentions measure_groups will count, known before anything is trained."""
    pattern = measured_pattern(set().union(*(g.names for g in groups)))
    return sum(f.lower() in g.names for g in groups for body in g.messages for f in pattern.findall(body))


def _parts(name: str) -> list[str]:
    """The parts of a hyphenated name: "ann-marie" is "ann" and "marie"."""
    return [p for p in re.split(r"[-']", name) if len(p) >= 2]


def _parts_left(name: str, cleaned: str) -> list[str]:
    """The parts of a hyphenated name still in the text, as they are written there: "ann-marie" replaced by half leaves
    "marie". A name left whole counts once for each part, so there can only be too many."""
    parts = _parts(name)
    return [f for p in parts for f in measured_pattern([p]).findall(cleaned)] if parts != [name] else []


def names_left(pattern: re.Pattern, before: list[str], cleaned: str) -> list[str]:
    """The names pattern still finds in a cleaned text, and each hyphenated one of before (the names found in the text
    as it was) with a part left: half replaced isn't caught (#321). When one is written in two ways, the way whose
    parts are left is the one given (#338)."""
    left = pattern.findall(cleaned)
    whole: dict[str, list[str]] = {}
    for f in left:
        whole.setdefault(f.lower(), []).append(f)
    was: dict[str, list[str]] = {}
    for f in before:
        was.setdefault(f.lower(), []).append(f)
    for f, written in was.items():
        parts, still = Counter(_parts_left(f, cleaned)), whole.get(f, [])
        more = min(len(written), parts.total()) - len(still)
        if more <= 0:
            continue
        for w in still:  # their parts aren't what is left of another
            parts.subtract(_parts(w))
        half, rest = [], []
        for w in (Counter(written) - Counter(still)).elements():
            if part := next((p for p in _parts(w) if parts[p] > 0), None):
                parts[part] -= 1
                half.append(w)
            else:
                rest.append(w)
        left += (half + rest)[:more]
    return left


def measure_groups(conn, c, groups: list[Group], llm, keys, keep=None) -> dict:
    """The groups' counts added up: mentions of their names, and those left after every pass (Presidio, the finds of
    the model that never saw them, the extra check and the capitalised-word pass), with contacts and saved finds left
    out as in anonymiser-eval --archive. A message the extra check didn't answer for is counted without it, which can
    only lower the share caught. Counts only; nothing found is kept."""
    out = {"mentions": 0, "missed": 0, "without_extra_check": 0}
    pattern = measured_pattern(set().union(*(g.names for g in groups)))
    read = 0
    for g in groups:
        anon = an.Anonymiser(conn, c, keyring=keys, llm=llm, name_detector=g, saves=False)
        anon._known_names = lambda: []  # the method, as a sweep find resets the cached list
        for body in g.messages:
            if keep and read % 50 == 0:
                keep()
            read += 1
            before = [f.lower() for f in pattern.findall(body)]
            anon.sweep_down = None
            cleaned, _ = anon.clean_text(body, **gate.EVERY_CHECK)
            anon.stop_without_presidio()
            out["mentions"] += sum(1 for f in before if f in g.names)
            here = Counter(f for f in before if f in g.names)
            # A name that wasn't there before is what is left of a longer one replaced by half: missed too.
            missed = sum(f in here or f not in before for f in map(str.lower, names_left(pattern, before, cleaned)))
            out["missed"] += min(missed, here.total())
            out["without_extra_check"] += bool(anon.sweep_down) or not anon.swept
        conn.rollback()
    return out


WAITS = 60, 300, 900  # seconds before each new try at what comes after hours of training


def _tried(what, keep=None, sleep=time.sleep):
    """What what() gives, tried again when Presidio or the database doesn't answer: it runs after hours of training (#511)."""
    for wait in (*WAITS, None):
        try:
            return what()
        except (an.PresidioUnavailable, psycopg.OperationalError, psycopg.InterfaceError) as e:
            if wait is None:
                raise
            log.warning("%s: trying again in %d seconds", logs.what(e), wait)
        sleep(wait)
        if keep:
            keep()


def _made_with(c, known: bool, sleep=time.sleep) -> dict:
    """gate.made_with now. known: whether the gateway could say which model answers for your own when the run began, so that one
    missed answer doesn't make the figure count for nothing."""
    for wait in (5, 30, 60):
        if (found := gate.made_with(c, fresh=True))["reader"] or not known:
            return found
        sleep(wait)
    return gate.made_with(c, fresh=True)


def _figure_before(c, target: Path, threshold: float, ask: bool) -> str:
    """Whether the privacy gate has a figure for the weights at target: "yes", "no", or "unknown" where that can't be told now,
    or ask is False, as a run that was told to stop has a few seconds left."""
    meta = names.read_meta(target)
    if not meta or meta.get("held_out") is None:
        return "no"
    if not ask:
        return "unknown"
    try:
        with db.tx() as tc:
            check = gate._recall_check(tc, c, names.trained_identity(meta, threshold), gate.reader_place(c))
    except psycopg.Error:
        return "unknown"
    return "yes" if check["ok"] else "unknown" if check["state"] in ("unknown_reader", "unknown_models") else "no"


class _StaysAsItWas(SystemExit):
    """The weights from before stay, in place of new ones whose figure wouldn't count."""


class _Remembering:
    """A flagger that reads each message once, as a run in groups collects its data once for each model."""

    def __init__(self, flagger):
        self.flagger, self.seen = flagger, {}

    def spans_many(self, texts: list[str]) -> list[list[tuple[int, int]]]:
        new = [t for t in dict.fromkeys(texts) if t not in self.seen]
        self.seen.update(zip(new, self.flagger.spans_many(new)))
        return [self.seen[t] for t in texts]


def _train_groups(groups: list[Group], data: list[list[Example]], st: Settings, threshold: float, keep,
                  printer) -> None:
    """Train one model without each group and keep only what it finds in that group's messages. The local model has
    no part in this, so it needs the GPU once, after all the training (measure_groups)."""
    for i, (g, examples) in enumerate(zip(groups, data), 1):
        printer(f"group {i} of {len(groups)}: training without {len(g.people)} people, on {len(examples):,} messages")
        model, tokenizer = train(examples, st, keep)
        texts = list(dict.fromkeys(g.messages))
        g.found = dict(zip(texts, names.TrainedDetector.in_memory(model, tokenizer, threshold, st.device).find(texts)))
        del model, tokenizer
        _free_gpu(st.device)


def _free_gpu(device: str) -> None:
    """Give back GPU memory held by models no longer referenced (GLiNER after flagging)."""
    import gc

    gc.collect()
    if device != "cpu":
        try:
            import torch
        except ImportError:
            return
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def _beside(target: Path) -> tuple[Path, Path]:
    """Where new weights are written, and where the ones from before wait while they are replaced: beside target, so
    each move is a rename."""
    return target.with_name(target.name + ".partial"), target.with_name(target.name + ".replaced")


def _settle(target: Path) -> None:
    """Leave one set of weights at target, the new ones or the ones from before, and no other: both were learned from
    the chats (#255)."""
    partial, old = _beside(target)
    if old.exists() and not target.exists():
        old.rename(target)
        log.warning("the weights from before are back at %s, as replacing them wasn't finished", target)
    for folder in (partial, old):
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            log.warning("%s holds name model weights and couldn't be deleted: delete it by hand", folder)


@contextlib.contextmanager
def _writing(target: Path):
    """The block writes target, and nobody else does meanwhile: a second run stops. What a run that was killed left
    behind is cleared first, and whatever ends this one is cleared after it (#338)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = os.open(target.parent, os.O_RDONLY)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)  # let go of when the process ends, however it ends
        except BlockingIOError:
            raise SystemExit(f"another training run is writing to {target.parent}; run this again once it ends") from None
        except OSError:  # a file system without locks: another run could be writing, so nothing is cleared yet
            log.warning("%s can't be locked, so make sure only one training run writes to it", target.parent)
        else:
            _settle(target)
        try:
            yield
        finally:
            _settle(target)
    finally:
        os.close(folder)


def run(conn, c, st: Settings, out: str, replace: bool = False, printer=print, gpu=None) -> dict:
    """Build the data, train, write the weights once to out, measure them on the held-out people and keep the
    counts with the weights (names.META_FILE). Returns what was kept. gpu, when given, is a holding_gpu(...) context:
    it is entered once the data is built, so the GPU queue is held only while training and measuring use the GPU
    (before the data is built when GLiNER flags names, as it does so on the GPU), and its keep() pushes the hold on
    after each epoch.

    With st.groups (#316) nobody is held out of the weights that are written. A model is trained without each group
    first, and what they caught together is kept for the privacy gate (gate.GROUPS_KEY). A run that fails while it trains keeps
    neither weights nor a figure, and leaves the weights and the figure from before as they were. One that fails while it
    measures keeps the weights without a figure, so that the gate stays shut, unless those from before have one (#511)."""
    target = Path(out)
    with _writing(target):
        return _run(conn, c, st, target, replace, printer, gpu)


def _run(conn, c, st: Settings, target: Path, replace: bool, printer, gpu) -> dict:
    if target.exists() and not replace:
        raise SystemExit(f"{target} already holds a name model. Weights are written once; pass --replace to train "
                         f"again and replace them")
    with db.tx() as tc:  # kept with the weights: who was held out is known by ids, which mean this archive's people
        archive = cfg.archive_id(tc)
    # When the names are read, not when training ends: someone forgotten in between is still in these weights, and
    # the gate counts the people forgotten since (gate.forgotten_since).
    names_read = datetime.now(timezone.utc)
    trained_at = names_read.isoformat(timespec="seconds")
    forms = name_forms(conn)
    if not forms:
        raise SystemExit("no contact has a name the model could learn from")
    measured = measured_names(conn)
    key = forgotten_key()
    if key is None and not st.groups:  # checked now, not after hours of training
        raise SystemExit("pseudonym.key can't be read, and the names held out are kept hashed with it")
    threshold = float(c.get("anonymiser.name_model.threshold") or 0.5)
    groups: list[Group] = []
    if st.groups:  # whatever the measurement needs is checked now, not after hours of training
        from ..llm import LLM

        extra = gate._extra_check(conn, c, gate.reader_place(c))
        if not extra["ok"]:
            raise SystemExit(f"measuring in groups needs the extra check: {gate.REASONS['extra_check', extra['state']]}")
        if c.get("anonymiser.presidio", True) and not an.presidio_works():
            raise SystemExit("measuring in groups needs the name finder: Presidio is on, and it isn't working")
        keys, passes = an.Keyring.load(), gate.passes(c)
        if not (reader_known := bool(gate.reader_model(c))):
            printer(gate.UNKNOWN_READER)
        # each message has at least one name, so this many messages hold the mentions the gate needs, if any do
        least = int(c.get("anonymiser.gate.min_mentions") or 100)
        groups = make_groups(conn, st.groups, st.seed, max(GROUP_MESSAGES, least))
        if (mentions := group_mentions(groups)) < least:
            raise SystemExit(f"measuring in groups needs at least {least} mentions of contacts' first names and "
                             f"nicknames, and your chats have {mentions}. Nothing was trained")
        st = replaced(st, groups=len(groups), test_share=0.0)
    with contextlib.ExitStack() as held:
        keep = held.enter_context(gpu) if gpu is not None and st.flag_with_gliner else None
        # GLiNER flags on the training device, and is let go before training, so it never shares the GPU with it.
        flagger = Flagger(model=names.load(c, "gliner", st.device) if st.flag_with_gliner else None, loc=an.locale_for(c))
        if groups:
            flagger = _Remembering(flagger)
        group_data = []
        for g in groups:
            # with the measured names that aren't learned from (a town's, say), so messages with them stay out too
            examples, _test, n = collect(conn, {**g.names, **forms}, st, flagger, g.people)
            if not n["train_messages"]:
                raise SystemExit("too few messages mention contacts' names to train without each group in turn")
            group_data.append(examples)
        train_ex, test_ex, counts = collect(conn, forms, st, flagger, measured=measured)
        del flagger
        _free_gpu(st.device)
        if not counts["train_messages"] or not (counts["test_messages"] or groups):
            raise SystemExit(f"too few messages mention contacts' names to train and test on "
                             f"({counts['train_messages']} to train on, {counts['test_messages']} to test on)")
        if groups:
            printer(f"{counts['people']} people with {counts['names']} names; measured in {len(groups)} groups, so "
                    f"{len(groups) + 1} models are trained")
            printer(f"{counts['train_messages']:,} messages with names to train on and "
                    f"{counts['train_without_names']:,} without")
        else:
            printer(f"{counts['people']} people with {counts['names']} names; {counts['people_held_out']} people "
                    f"({counts['names_held_out']} names) held out to test on")
            printer(f"{counts['train_messages']:,} messages with names to train on and "
                    f"{counts['train_without_names']:,} without; {counts['test_messages']:,} and "
                    f"{counts['test_without_names']:,} to test on")
        printer(f"{counts['other_names_ignored']:,} names the other detectors found left out of the loss; "
                f"{counts['train_without_names_set_aside']:,} training messages without contacts' names set aside, "
                f"as they found one")
        if counts["forgotten_names_ignored"] or counts["without_names_set_aside_forgotten"]:
            printer(f"{counts['forgotten_names_ignored']:,} names of forgotten people left out of the loss; "
                    f"{counts['without_names_set_aside_forgotten']:,} messages naming only them set aside")
        if gpu is not None and keep is None:
            keep = held.enter_context(gpu)
        _train_groups(groups, group_data, st, threshold, keep, printer)
        partial, old = _beside(target)
        model, tokenizer = train(train_ex, st, keep)
        if groups:  # the local model reads what the groups' models left, so the GPU is given back to it first
            model.to("cpu")
            _free_gpu(st.device)
        shutil.rmtree(partial, ignore_errors=True)
        model.save_pretrained(partial)
        tokenizer.save_pretrained(partial)

        def under_way():
            """When a Forget began that was under way when the names were read: it has an earlier time, yet the weights hold the name."""
            with db.tx() as tc:
                return tc.execute("SELECT min(forgotten_at) FROM persons WHERE id = ANY(%s) AND forgotten_at <= %s",
                                  (sorted(set().union(*forms.values())), trained_at)).fetchone()[0]

        def measure():
            """(the counts, which models made them)"""
            with contextlib.closing(db.connect()) as fresh:  # conn was opened before hours of training
                made_with = _made_with(c, reader_known)  # now, as only the measurement uses these
                return measure_groups(fresh, c, groups, LLM(c, fresh), keys, keep), made_with

        def write_meta(began, result) -> dict:
            at = trained_at
            if began:
                at = (began - timedelta(seconds=1)).astimezone(timezone.utc).isoformat(timespec="seconds")
            meta = {"name": target.name, "version": VERSION, "base": st.base, "labels": list(LABELS),
                    "trained_at": at, "archive_id": archive,
                    "commit": os.environ.get("TEALEAVES_COMMIT", "unknown"), "settings": asdict(st), **counts,
                    "held_out": result}
            (partial / names.META_FILE).write_text(json.dumps(meta, indent=2), encoding="utf-8")
            return meta

        def keep_figure():
            with db.tx() as tc:
                cfg.set_state(tc, gate.GROUPS_KEY, {
                    "at": measured_at, "sweep": True, "held_out_mentions": result["mentions"],
                    "held_out_missed": result["missed"], "model": names.trained_identity(meta, threshold),
                    "passes": passes, "made_with": made_with})

        stopped = None  # what ended the measuring in groups. The weights are good all the same (#511)
        if not groups:
            result = evaluate(names.TrainedDetector(str(partial), threshold, st.device), test_ex)
            meta = write_meta(_tried(under_way), result)
            with db.tx() as tc:  # before the weights are in place, so they are never there without it
                keep_unseen(tc, key, meta["trained_at"], {f for f, owners in measured.items()
                                                  if any(held_out(p, st.seed, st.test_share) for p in owners)})
        else:
            began = names_read - timedelta(days=1)  # until it is known: early enough for any Forget
            meta = write_meta(began, None)
            try:
                began = _tried(under_way, keep)
                meta = write_meta(began, None)
                result, made_with = _tried(measure, keep)
                measured_at = time.time()
                if _made_with(c, reader_known) != made_with:
                    made_with = None
                if made_with is None or not made_with["reader"] and reader_known:
                    printer("another model was put behind your own model's name while this measured, or which one it is "
                            "couldn't be told, so the figure won't open the privacy gate")
                    if _figure_before(c, target, threshold, True) != "no":
                        raise _StaysAsItWas("the weights from before stay, as they were measured")
                meta = write_meta(began, result)
                _tried(keep_figure, keep)  # before the weights are in place: it counts for these alone
            except _StaysAsItWas:
                raise
            except BaseException as e:  # also one that says to stop
                stopped, before = e, _figure_before(c, target, threshold, isinstance(e, Exception))
                if before != "no":
                    printer(f"measuring stopped ({logs.what(e)}), so the weights from before stay: " + (
                        "the privacy gate has a figure for them, and none for the new ones" if before == "yes" else
                        "they were measured, and whether that figure still counts can't be told now"))
                    raise
                meta = write_meta(began, None)
        if target.exists():  # kept until the new weights are in place (_settle)
            target.rename(old)
        partial.rename(target)
    if stopped:
        printer(f"weights written to {target}, without a figure, as measuring stopped ({logs.what(stopped)}). They find names, but "
                "the privacy gate stays shut with them. For a figure, train again with names-train --replace --groups")
        raise stopped
    if groups:
        caught = result["mentions"] - result["missed"]
        printer(f"names caught by every pass, each by a model trained without the people it belongs to: {caught} of "
                f"{result['mentions']} ({caught / max(1, result['mentions']):.1%})")
        if result["without_extra_check"]:
            printer(f"{result['without_extra_check']} messages were measured without the extra check, as your model "
                    f"didn't answer; the share caught may be higher than this")
    else:
        printer(recall_line(result))
        printer(f"ordinary words it would replace in {counts['test_without_names']:,} messages without names: "
                f"{result.get('ordinary_replaced', 0)} in {result.get('words_without_names', 0):,} words")
    printer(f"weights written to {target}")
    return meta
