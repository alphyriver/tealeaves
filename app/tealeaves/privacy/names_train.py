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

Runs as a one-off job with a memory limit of its own (`docker compose --profile train run --rm names-job`), never in
the worker. It starts once the GPU queue is empty and holds it until it ends, so the worker starts no GPU job
meanwhile (#78). The weights are written once, to a new folder, and loaded
read-only afterwards. Nothing from the chats is written anywhere else, and only counts are printed or kept.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import random
import re
import shutil
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .. import db, jobs
from . import anonymiser as an
from . import names

log = logging.getLogger(__name__)

BASE_MODEL = "xlm-roberta-base"
LABELS = ("O", "B-PER", "I-PER")
VERSION = "2"  # of how the training data is built; kept with the weights. 2: other detectors' names ignored (#77)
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
    test_share: float = 0.2      # share of people held out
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


def name_forms(conn) -> dict[str, set[int]]:
    """Each name the archive knows, lower-cased, with the people it belongs to: display names, their parts and runs
    of parts, nicknames and usernames. Ordinary words, very short words and the importer's "Unknown 123"
    placeholder are left out, and so are forgotten people (their names are gone)."""
    forms: dict[str, set[int]] = defaultdict(set)
    cands: dict[int, set[str]] = defaultdict(set)
    for pid, display, nicks in conn.execute(
            "SELECT id, display_name, nicknames FROM persons WHERE forgotten_at IS NULL"):
        display = " ".join((display or "").split())
        if display and not _PLACEHOLDER.fullmatch(display):
            parts = display.split()
            cands[pid] |= {display, *parts}
            cands[pid] |= {" ".join(parts[i:i + n]) for n in range(2, len(parts)) for i in range(len(parts) - n + 1)}
        cands[pid] |= {" ".join(n.split()) for n in (nicks or []) if n and n.strip()}
    for pid, username in conn.execute(
            """SELECT h.person_id, h.username FROM handles h JOIN persons p ON p.id = h.person_id
               WHERE h.username IS NOT NULL AND p.forgotten_at IS NULL"""):
        cands[pid].add(username.lstrip("@"))
    for pid, cs in cands.items():
        for f in cs:
            if f and _keep(f):
                forms[f.lower()].add(pid)
    return dict(forms)


def _pattern(forms) -> re.Pattern:
    """Any of the forms: a word-like one as whole words (with an @ before it for a username), a Chinese one
    anywhere; case-insensitive, any run of spaces between words."""
    latin = sorted((f for f in forms if not _CJK.search(f)), key=len, reverse=True)
    cjk = sorted((f for f in forms if _CJK.search(f)), key=len, reverse=True)
    alts = []
    if latin:
        alts.append(r"(?<![\w@])@?(?:" + "|".join(re.escape(f).replace(r"\ ", r"\s+") for f in latin) + r")(?!\w)")
    if cjk:
        alts.append("(?:" + "|".join(re.escape(f) for f in cjk) + ")")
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
            out += [(r.start, r.end) for r in an.presidio_finds(self.engine, text, ["PERSON"])]
            out += [(s, e) for s, e, _p in by_model]
            guarded = [(m.start(), m.end()) for r in (self.loc.place_re, an.APP_RE) for m in r.finditer(text)]
            result.append([(s, e) for s, e in out if not an.refused_find(text[s:e], self.loc) and not an._inside(s, e, guarded)])
        return result


def _overlaps(s: int, e: int, spans) -> bool:
    return any(s < b and e > a for a, b, *_rest in spans)


FLAG_BATCH = 256  # messages handed to the flagger at once


def collect(conn, forms: dict[str, set[int]], st: Settings,
            flagger: Flagger | None = None) -> tuple[list[Example], list[Example], dict]:
    """(train, test, counts) from the archive, read in a fixed random order. A message that names a held-out person
    goes to the test side only; a message is kept while one of its names is in fewer than st.per_form kept messages,
    so a few people don't fill the data. Messages with no contact's name teach the model what isn't a name, and on
    the test side count the ordinary words it would replace. On the training side, one in which flagger finds a
    name is set aside; the test side keeps them, as they hold the hard cases for that count. In a message with a
    contact's name, flagger's other finds are kept as spans to leave out of the loss. The flagger is asked about
    FLAG_BATCH messages at a time."""
    flagger = flagger or Flagger()
    test_forms = {f for f, owners in forms.items() if any(held_out(p, st.seed, st.test_share) for p in owners)}
    pat = _pattern(forms)
    per: Counter = Counter()
    pos = {False: [], True: []}
    neg = {False: [], True: []}
    neg_cap = int(st.negatives * st.max_messages)
    set_aside = ignored = 0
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
            ex.ignore = sorted({(s, e) for s, e in found if not _overlaps(s, e, ex.spans)})
            ignored += len(ex.ignore)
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
            text = body[:st.max_chars]
            hits = [(m.start(), m.end(), _form(m.group(0))) for m in pat.finditer(text)]
            if not hits:
                side = held_out(mid, st.seed, st.test_share)
                if sum(map(len, neg.values())) + len(to_flag) < neg_cap:
                    (neg[True] if side else to_flag).append(Example(text))
                if len(to_flag) >= FLAG_BATCH:
                    flag()
                continue
            names_here = {f for _s, _e, f in hits}
            if all(per[f] >= st.per_form for f in names_here):
                continue
            side = bool(names_here & test_forms)
            per.update(names_here)
            ex = Example(text, [(s, e, f in test_forms) for s, e, f in hits])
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
              "people_held_out": sum(1 for p in people if held_out(p, st.seed, st.test_share)),
              "names": len(forms), "names_held_out": len(test_forms),
              "train_messages": len(pos[False]), "train_without_names": len(neg[False]),
              "test_messages": len(pos[True]), "test_without_names": len(neg[True]),
              "other_names_ignored": ignored, "train_without_names_set_aside": set_aside}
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
    HOLD_HOURS; a long job calls it now and then. With wait=False, stop instead of waiting."""
    hold_id = uuid.uuid4().hex

    def keep() -> bool:
        with db.tx() as c:
            kept = jobs.hold_gpu(c, hold_id, by, HOLD_HOURS)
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
        with db.tx() as c:
            jobs.release_gpu(c, hold_id)


def recall_line(r: dict) -> str:
    def share(a, b):
        return f"{r.get(a, 0)} of {r.get(b, 0)} ({r.get(a, 0) / r[b]:.1%})" if r.get(b) else "none"
    return (f"names of held-out people found: {share('caught', 'mentions')}; written in lower case "
            f"{share('caught_lower', 'mentions_lower')}; capitalised "
            f"{share('caught_capitalised', 'mentions_capitalised')}")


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


def run(conn, c, st: Settings, out: str, replace: bool = False, printer=print, gpu=None) -> dict:
    """Build the data, train, write the weights once to out, measure them on the held-out people and keep the
    counts with the weights (names.META_FILE). Returns what was kept. gpu, when given, is a holding_gpu(...) context:
    it is entered once the data is built, so the GPU queue is held only while training and measuring use the GPU
    (before the data is built when GLiNER flags names, as it does so on the GPU), and its keep() pushes the hold on
    after each epoch."""
    target = Path(out)
    if target.exists() and not replace:
        raise SystemExit(f"{target} already holds a name model. Weights are written once; pass --replace to train "
                         f"again and replace them")
    forms = name_forms(conn)
    if not forms:
        raise SystemExit("no contact has a name the model could learn from")
    with contextlib.ExitStack() as held:
        keep = held.enter_context(gpu) if gpu is not None and st.flag_with_gliner else None
        # GLiNER flags on the training device, and is let go before training, so it never shares the GPU with it.
        flagger = Flagger(model=names.load(c, "gliner", st.device) if st.flag_with_gliner else None, loc=an.locale_for(c))
        train_ex, test_ex, counts = collect(conn, forms, st, flagger)
        del flagger
        _free_gpu(st.device)
        if not counts["train_messages"] or not counts["test_messages"]:
            raise SystemExit(f"too few messages mention contacts' names to train and test on "
                             f"({counts['train_messages']} to train on, {counts['test_messages']} to test on)")
        printer(f"{counts['people']} people with {counts['names']} names; {counts['people_held_out']} people "
                f"({counts['names_held_out']} names) held out to test on")
        printer(f"{counts['train_messages']:,} messages with names to train on and "
                f"{counts['train_without_names']:,} without; {counts['test_messages']:,} and "
                f"{counts['test_without_names']:,} to test on")
        printer(f"{counts['other_names_ignored']:,} names the other detectors found left out of the loss; "
                f"{counts['train_without_names_set_aside']:,} training messages without contacts' names set aside, "
                f"as they found one")
        if gpu is not None and keep is None:
            keep = held.enter_context(gpu)
        partial = target.with_name(target.name + ".partial")  # beside it, so the move at the end is a rename
        # Weights learned from the chats: a run that fails after writing them leaves none behind (#255).
        held.callback(shutil.rmtree, partial, ignore_errors=True)
        model, tokenizer = train(train_ex, st, keep)
        shutil.rmtree(partial, ignore_errors=True)
        model.save_pretrained(partial)
        tokenizer.save_pretrained(partial)
        detector = names.TrainedDetector(str(partial), float(c.get("anonymiser.name_model.threshold") or 0.5),
                                         st.device)
        result = evaluate(detector, test_ex)
        meta = {"name": target.name, "version": VERSION, "base": st.base, "labels": list(LABELS),
                "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "commit": os.environ.get("TEALEAVES_COMMIT", "unknown"), "settings": asdict(st), **counts,
                "held_out": result}
        (partial / names.META_FILE).write_text(json.dumps(meta, indent=2), encoding="utf-8")
        if target.exists():
            shutil.rmtree(target)
        partial.rename(target)
    printer(recall_line(result))
    printer(f"ordinary words it would replace in {counts['test_without_names']:,} messages without names: "
            f"{result.get('ordinary_replaced', 0)} in {result.get('words_without_names', 0):,} words")
    printer(f"weights written to {target}")
    return meta
