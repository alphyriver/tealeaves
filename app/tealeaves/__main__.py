"""Command line: python -m tealeaves <command>.

  migrate                   create or upgrade the database
  import-file PATH          import one Telegram Desktop export now (the importer service does this from the inbox)
  importer                  run the importer service (inbox watcher, optional nightly pull)
  worker [--once]           run the job worker (--once drains the queues and exits)
  api                       run the settings and approvals web page
  mcp                       run the MCP server
  push-metrics              push rollups and pipeline metrics to VictoriaMetrics now, even if unchanged
  telegram-login            log in for the Telegram API pull from a terminal (the web UI's Import page does the same)
  anonymiser-eval [FILE]    measure how much the anonymiser catches on a labelled test set
  anonymiser-eval --archive measure it on your own chats, with your contacts' names standing in for unknown names
  anonymiser-eval --by-language measure it on invented chats in several languages, with names in small letters apart (#8)
  names                     run the name-detection model service the anonymiser asks
  names-train               train the name-detection model on your archive, once (a one-off job, not the worker)
  model-bakeoff             summarise the same conversations with two local models, for the Checks page
  sentiment-check           compare the mood model at full and half precision before turning half on
  rescore                   score every message's mood again, then count again
  slots-check               compare summaries made one at a time and several at once, before adding model slots
  pin RUN [--note N] [--off]  pin an analysis run as a baseline (Findings and Runs do the same), or unpin it
  regression --baseline RUN --candidate RUN
                            compare analysis runs with a pinned baseline; exits 1 when a tolerance is broken
  synth --out PATH          write a synthetic Telegram export for testing
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import random
import signal
import sys
import time
from pathlib import Path


def cmd_migrate(a):
    from . import db

    db.wait_for_db()
    db.migrate()
    print("database is up to date")


def cmd_import_file(a):
    from . import config as cfg
    from . import db
    from .importers import telegram_desktop

    db.wait_for_db()
    db.migrate()
    with db.connect() as conn:
        c = cfg.Config.load(conn)
        db.ensure_me(conn, c)
        print(json.dumps(telegram_desktop.import_file(conn, Path(a.path), c), default=str))


def cmd_push_metrics(a):
    from . import config as cfg
    from . import db
    from .metrics import push

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        print(json.dumps(push.push(conn, c, force=True), default=str))  # sent even when unchanged (#124)
        conn.commit()


def cmd_telegram_login(a):
    from .importers import telegram_api
    from .telegram_account import LoginError

    try:
        asyncio.run(telegram_api.interactive_login(Path(a.out) if a.out else None))
    except LoginError as e:
        raise SystemExit(str(e)) from None


def _left(s: str, out: str) -> bool:
    """Whether s, or any word of it of three or more characters, is still in out as a whole word, in any case: a
    name only re-cased ("Zed" to "zed") or half replaced isn't caught (#3)."""
    import re

    from .privacy.anonymiser import composed, whole_words

    s = composed(s)
    parts = [s] + [p for p in s.split() if len(p) >= 3]
    return re.search(whole_words(parts, not_after=""), composed(out), re.IGNORECASE) is not None


def _recall(anon, rows) -> tuple[float, list[dict]]:
    total, caught, misses = 0, 0, []
    for r in rows:
        out = anon.pseudonymise(r["text"], purpose="eval", sweep=None).payload
        for s in r["must_remove"]:
            total += 1
            if _left(s, out):
                misses.append({"text": r["text"], "left": s, "output": out})
            else:
                caught += 1
    return (caught / total if total else 1.0), misses


def _archive_recall(conn, c, llm, n: int, seed: int = 7, detector=None, split=None, keep=None) -> dict:
    """#60: how many names the anonymiser would miss if they weren't contacts. Your contacts' first names and nicknames
    stand in for the names of people who aren't: messages that mention one are cleaned with the contacts' pass and
    the saved finds left out, so only Presidio, the local-model sweep and the capitalised-word pass can catch them.
    With a name-detection model (#67, detector), it is measured on its own and with the other passes, by mentions
    written in lower case, on held-out people (split: (name, its people) -> bool, the names a trained model never
    saw; without it their counts are None, not measured), and by the ordinary English words it replaces in n random
    messages. Only counts come back; no text or name leaves this function. It stops with NameModelUnavailable when the
    model fails once, as the counts would then say it missed what it never read (#338), and with PresidioUnavailable when
    Presidio is on and doesn't work; a message the extra check
    didn't answer for is counted without it, which can only make the shares too low. keep, when given, is
    holding_gpu's, called now and then."""
    import re

    from .privacy import anonymiser as an
    from .privacy import gate
    from .privacy import names as name_model
    from .privacy import names_train

    owners = names_train.measured_names(conn)
    names = set(owners)
    out = {"names": len(names), "messages": 0, "mentions": 0, "capitalised": 0, "missed": 0,
           "missed_capitalised": 0, "missed_with_caps": 0, "without_extra_check": 0}
    if detector is not None:
        out.update({k: 0 for k in ("model_caught", "model_caught_lower", "missed_with_model",
                                   "missed_with_model_capitalised", "missed_with_model_caps",
                                   "missed_with_model_caps_lower", "held_out_mentions", "held_out_missed",
                                   "random_messages", "random_words", "ordinary_replaced")})
        if split is None:
            out.update(held_out_mentions=None, held_out_missed=None)
    if not names:
        return out
    pattern = names_train.measured_pattern(names)
    rows = names_train.measured_messages(conn, names, n, seed)
    anon = an.Anonymiser(conn, c, llm=llm, name_detector=None, saves=False)
    # Neither contacts nor saved finds, as if nobody here were known. The sweep resets the cached list after each
    # find it saves, so the method itself is replaced on this instance rather than the cache emptied once.
    anon._known_names = lambda: []
    with_model = None
    if detector is not None:
        with_model = an.Anonymiser(conn, c, llm=llm, name_detector=detector, saves=False)
        with_model._known_names = lambda: []

    def held(f: str) -> bool:
        return split(f.lower(), owners[f.lower()])

    every = gate.every_check(c)
    every["sweep"] = every["sweep"] and bool(c.get("anonymiser.llm_sweep")) and llm is not None
    for k, body in enumerate(rows):
        if keep and k % 50 == 0:
            keep()
        found = [(m.start(), m.end(), m.group(0)) for m in pattern.finditer(body)]
        before = [f for _s, _e, f in found]
        out["messages"] += 1
        out["mentions"] += len(found)
        out["capitalised"] += sum(1 for _s, _e, f in found if f[:1].isupper())
        anon.sweep_down = None
        cleaned, capped, _ = anon.clean_steps(body, **every)
        anon.stop_without_presidio()
        left = names_train.names_left(pattern, before, cleaned)
        out["missed"] += len(left)
        out["missed_capitalised"] += sum(1 for f in left if f[:1].isupper())
        out["missed_with_caps"] += len(names_train.names_left(pattern, before, capped))
        if with_model is None:
            out["without_extra_check"] += bool(anon.sweep_down) or every["sweep"] and not anon.swept
            continue
        with_model.sweep_down = None
        cleaned, capped, _ = with_model.clean_steps(body, **every)
        with_model.stop_without_presidio()
        spans = with_model._name_model_spans(body)
        if with_model.name_model_down:
            raise name_model.NameModelUnavailable(with_model.name_model_down)
        out["without_extra_check"] += bool(anon.sweep_down or with_model.sweep_down) \
            or every["sweep"] and not (anon.swept and with_model.swept)
        left = names_train.names_left(pattern, before, cleaned)
        out["missed_with_model"] += len(left)
        out["missed_with_model_capitalised"] += sum(1 for f in left if f[:1].isupper())
        left = names_train.names_left(pattern, before, capped)
        out["missed_with_model_caps"] += len(left)
        out["missed_with_model_caps_lower"] += sum(1 for f in left if not f[:1].isupper())
        if split is not None:
            out["held_out_mentions"] += sum(1 for _s, _e, f in found if held(f))
            out["held_out_missed"] += sum(1 for f in left if held(f))
        for s, e, f in found:
            if names_train._covered(body, s, e, spans):
                out["model_caught"] += 1
                out["model_caught_lower"] += not f[:1].isupper()
    if detector is not None:
        if keep:
            keep()
        texts = names_train.random_messages(conn, n, seed + 1)
        for text, spans in zip(texts, detector.find(texts) if texts else []):
            out["random_messages"] += 1
            out["random_words"] += len(text.split())
            for s, e, _p in spans:
                out["ordinary_replaced"] += sum(1 for w in re.findall(r"[^\W\d_]+", text[s:e].lower())
                                                if w in an.ORDINARY_ENGLISH or w in an.COMMON_ENGLISH)
    return out


@contextlib.contextmanager
def _stopping_cleanly():
    """Let `docker stop` end the block as an error would, so it lets go of the GPU and leaves no half-written weights
    (#338). By default the signal ends a process at once, or is ignored by a container's first one until it is killed."""
    def stop(signum, _frame):
        signal.signal(signum, signal.SIG_IGN)  # once: a second one mustn't end the cleaning up
        sys.exit(128 + signum)

    before = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def _name_model_kind(c, kind: str | None) -> str:
    return kind or ("service" if c.get("anonymiser.name_model.enabled") else "none")


def _name_detector(conn, c, kind: str):
    """(detector, split, model) for anonymiser-eval --archive: the names service, or a model loaded here, which
    names count as held out (for a trained model, also behind the service, the ones its training left out, #337;
    else those of the default share of people; None for weights of another archive or of one they don't name, #231,
    for weights whose left-out names aren't known here, and for weights measured in groups, which held nobody out,
    #316), and what the model is (names.identity; for the service, what it says it serves)."""
    from .privacy import gate, names, names_train

    if kind == "none":
        return None, None, None
    if kind == "service":
        detector = names.for_anonymiser(c) or names.RemoteDetector(
            c.get("anonymiser.name_model.url") or "http://names:8082",
            float(c.get("anonymiser.name_model.timeout_seconds") or 60))
        if gate.address_place(detector.url) == "outside":
            sys.exit(f"anonymiser-eval: the names service at {detector.url} is outside your network, so nothing is sent to it")
        h = detector.health()
        if not h.get("ok"):
            sys.exit(f"anonymiser-eval: the names service at {detector.name} isn't answering")
        model = {k: v for k, v in h.items() if k != "ok"}
    else:
        try:
            detector = names.load(c, kind)
        except ImportError:
            sys.exit("anonymiser-eval: a name model loaded here needs the GPU image (PyTorch, transformers, GLiNER)")
        except (OSError, ValueError) as e:  # not trained yet, or not downloaded whole
            sys.exit(f"anonymiser-eval: {e}")
        model = names.identity(detector)
    if gate.archive_problem(conn, model) or model.get("groups"):
        return detector, None, model
    if model.get("kind") == "trained":
        unseen = names_train.load_unseen(conn, model.get("trained_at"))
        return detector, unseen and (lambda name, _people: unseen(name)), model
    st = names_train.Settings()
    return detector, (lambda _name, people: any(names_train.held_out(p, st.seed, st.test_share) for p in people)), model


# The regions tests/anonymiser_testset.jsonl is written for (#204), switched on when anonymiser-eval runs it.
BUILTIN_SET_REGIONS = ("sg",)


def _eval_by_language(a):
    """#8: the invented chats of names_by_language.py. It prints the table and keeps nothing."""
    from . import config as cfg
    from . import db
    from .llm import LLM
    from .privacy import names, names_by_language
    from .privacy.anonymiser import Anonymiser, PresidioUnavailable

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        no_sweep = a.no_sweep or cfg.without_own_model(c)
        own = c.data["anonymiser"] = {**c.data.get("anonymiser", {}), "llm_sweep": not no_sweep,
                                      "regions": []}  # the same for everyone who runs it
        kind = _name_model_kind(c, a.name_model)
        if a.archive or a.model and kind not in ("gliner", "gliner2"):
            sys.exit("anonymiser-eval: --by-language goes without --archive, and --model with --name-model gliner or gliner2")
        # a model loaded here runs on the processor: that is what this is to find out, and the GPU may be in use
        own["name_model"] = {**own.get("name_model", {}), "device": "cpu", **({"gliner_model": a.model} if a.model else {})}
        try:
            rows = names_by_language.read(Path(a.file) if a.file else names_by_language.CHATS)
            if kind == "gliner2" and a.model:
                detector = names.Gliner2Detector(names.thresholds(c, kind), model=a.model)
                model = names.identity(detector)
            else:
                detector, _split, model = _name_detector(conn, c, kind)
            anon = Anonymiser(conn, c, llm=None if no_sweep else LLM(c, conn), name_detector=detector, saves=False)
            counts, missed, seconds = names_by_language.measure(anon, rows, sweep=not no_sweep)
            words = names_by_language.only_words(anon, sweep=not no_sweep)
        except ImportError as e:
            sys.exit(f"anonymiser-eval: {kind} can't be loaded here: {e}")
        except (names.NameModelUnavailable, PresidioUnavailable, OSError, ValueError) as e:
            sys.exit(f"anonymiser-eval: stopped: {e}")
        finally:
            conn.rollback()
    ran = ["Presidio" if c.get("anonymiser.presidio", True) else "no Presidio", "the capitalised words",
           ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in model.items() if v) if model else "no name finder",
           "no model of your own" if no_sweep else "your own model"]
    print(f"{names_by_language.table(counts, detector is not None)}\n\nWith {'; '.join(ran)}. {len(rows)} messages, most of them short, read one "
          f"after the other. 1,000 like these take about {seconds:.0f} s.")
    print(f"Words that are names too, such as grace, mark and will, in messages where they are only words: {words['gone']} of "
          f"{words['words']} replaced ({words['gone'] / words['words']:.0%})"
          + (f", {words['by_model']} of them found by the name finder" if detector is not None else "") + ".")
    if without := sum(n["without_own_model"] for n in counts.values()):
        print(f"{without} messages were read without your own model, as it didn't answer or isn't known to be on your network.")
    for m in missed if a.missed else []:
        print(f"  {m['lang']}: missed {m['name']!r} in {m['text']!r}")
    sys.exit(0 if names_by_language.lowest(counts) >= a.min else 1)


def cmd_anonymiser_eval(a):
    """Recall = share of the labelled identifying strings that no longer appear after anonymising."""
    from . import config as cfg
    from . import db
    from .llm import LLM
    from .privacy import gate, names, names_train
    from .privacy.anonymiser import Anonymiser, PresidioUnavailable

    if a.by_language:
        return _eval_by_language(a)
    if a.model or a.missed:
        sys.exit("anonymiser-eval: --model and --missed go with --by-language")
    if a.name_model and not a.archive:
        sys.exit("anonymiser-eval: --name-model goes with --archive or --by-language")
    if a.archive:
        with _stopping_cleanly(), db.connect() as conn:
            c = cfg.Config.load(conn)
            without = cfg.without_own_model(c)  # the text that leaves gets no extra check either then (#8)
            no_sweep = a.no_sweep or without
            if no_sweep:
                c.data.setdefault("anonymiser", {})["llm_sweep"] = False
            kind = _name_model_kind(c, a.name_model)
            on_gpu = kind in ("trained", *names.READY_MADE) and str(c.get("anonymiser.name_model.device") or "cpu") != "cpu"
            # a model loaded here on the GPU waits for an empty GPU queue and holds it while it reads (#78)
            hold = (names_train.holding_gpu(conn, "name model check", wait=not a.no_wait) if on_gpu
                    else contextlib.nullcontext())
            passes = gate.passes(c)
            with hold as keep:
                made_with = gate.made_with(c, fresh=True)  # now, as the wait for the GPU can be long
                if not no_sweep and not made_with["reader"]:
                    print(gate.UNKNOWN_READER_LEFT_OUT if cfg.reader_left_out() else gate.UNKNOWN_READER)
                detector, split, model = _name_detector(conn, c, kind)
                try:
                    r = _archive_recall(conn, c, None if no_sweep else LLM(c, conn), a.n, detector=detector,
                                        split=split, keep=keep)
                except names.NameModelUnavailable as e:
                    sys.exit(f"anonymiser-eval: stopped, and nothing was saved: {e}. Run it again once the name model "
                             f"answers")
                except PresidioUnavailable as e:
                    sys.exit(f"anonymiser-eval: stopped, and nothing was saved: {e}. Run it again once that is fixed, or "
                             "switch it off in Settings, under Privacy checks")
                problem = gate.archive_problem(conn, model) if model else None
            conn.rollback()  # nothing found here is kept
            if not no_sweep and gate.made_with(c, fresh=True) != made_with:
                sys.exit("anonymiser-eval: stopped, and nothing was saved: another model was put behind your own model's "
                         "name while it ran, or which one it is couldn't be told. Run it again")
            with db.tx() as c2:
                cfg.set_state(c2, "anonymiser_archive_recall",
                              {**r, "at": time.time(), "sweep": not no_sweep, "model": model, "passes": passes,
                               "made_with": made_with})
        if not r["mentions"]:
            print(f"no message mentions any of {r['names']} contacts' first names or nicknames")
            sys.exit(0)

        def share(caught: int, total: int) -> str:
            return f"{caught} of {total} ({caught / total:.1%})" if total else "none"

        rec = 1 - r["missed"] / r["mentions"]
        rec_caps = 1 - r["missed_with_caps"] / r["mentions"]
        lower = r["mentions"] - r["capitalised"]
        print(f"{r['mentions']} mentions of {r['names']} contacts' first names and nicknames in {r['messages']} "
              f"messages, treated as unknown names")
        if r["without_extra_check"]:
            print(f"  {r['without_extra_check']} messages were measured without the extra check, as your model didn't "
                  f"answer or isn't known to be on your network; the shares caught may be higher than these")
        print(f"  Presidio{'' if without else ' and the sweep'}: {r['mentions'] - r['missed']} caught ({rec:.1%}), {r['missed']} missed "
              f"({r['missed_capitalised']} of them capitalised)")
        print(f"  with the capitalised-word pass: {r['mentions'] - r['missed_with_caps']} "
              f"caught ({rec_caps:.1%}), {r['missed_with_caps']} missed")
        if detector is None:
            sys.exit(0 if rec_caps >= a.min else 1)
        rec_model = 1 - r["missed_with_model"] / r["mentions"]
        rec_all = 1 - r["missed_with_model_caps"] / r["mentions"]
        print(f"  the name model alone ({detector.kind}, {detector.name}): {r['model_caught']} caught "
              f"({r['model_caught'] / r['mentions']:.1%}); written in lower case "
              f"{share(r['model_caught_lower'], lower)}")
        print(f"  with the name model{' and Presidio' if without else ', Presidio and the sweep'}: {r['mentions'] - r['missed_with_model']} caught "
              f"({rec_model:.1%}), {r['missed_with_model']} missed ({r['missed_with_model_capitalised']} of them "
              f"capitalised)")
        print(f"  with the name model and the capitalised-word pass, as everything that leaves with text in it: "
              f"{r['mentions'] - r['missed_with_model_caps']} caught ({rec_all:.1%}); written in lower case "
              f"{share(lower - r['missed_with_model_caps_lower'], lower)}")
        if problem:
            why = ("the model was trained on another archive" if problem == "other_archive"
                   else "it isn't known which archive the model was trained on")
            print(f"  people a trained model never saw: not measured, as {why}")
        elif model.get("groups"):
            print(f"  people a trained model never saw: measured in {model['groups']} groups when it was trained; the "
                  f"privacy checks show the figure")
        elif split is None:
            print("  people a trained model never saw: not measured, as it isn't known here which names those are. If "
                  "you have just trained it again, restart the names service; if not, train it again with "
                  "names-train --replace")
        else:
            print(f"  people a trained model never saw: "
                  f"{share(r['held_out_mentions'] - r['held_out_missed'], r['held_out_mentions'])} mentions caught by "
                  f"everything together")
        per = 1000 * r["ordinary_replaced"] / r["random_words"] if r["random_words"] else 0.0
        print(f"  in {r['random_messages']} random messages the name model replaced {r['ordinary_replaced']} ordinary "
              f"English words ({per:.1f} per 1,000 words)")
        sys.exit(0 if rec_all >= a.min else 1)
    path = Path(a.file or Path(__file__).resolve().parent.parent / "tests" / "anonymiser_testset.jsonl")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    with db.connect() as conn:
        c = cfg.Config.load(conn)
        if a.no_sweep:
            c.data.setdefault("anonymiser", {})["llm_sweep"] = False
        if not a.file:  # the built-in set is written with Singapore's patterns in mind (#204): run it with them on
            regions = c.get("anonymiser.regions") or []
            regions = [regions] if isinstance(regions, str) else list(regions)
            c.data.setdefault("anonymiser", {})["regions"] = sorted({*regions, *BUILTIN_SET_REGIONS})
        llm = None if a.no_sweep else LLM(c, conn)
        anon = Anonymiser(conn, c, llm=llm, saves=False)
        recall, misses = _recall(anon, rows)
        conn.rollback()  # the test set's pseudonyms are not kept
        with db.tx() as c2:
            cfg.set_state(c2, "anonymiser_recall", {"recall": recall, "at": time.time(), "file": path.name,
                                                    "sweep": not a.no_sweep and not cfg.without_own_model(c)})
    print(f"recall {recall:.1%} on {sum(len(r['must_remove']) for r in rows)} identifying strings")
    for m in misses:
        print(f"  missed {m['left']!r} in {m['text']!r} -> {m['output']!r}")
    sys.exit(0 if recall >= a.min else 1)


def _groups(value: str) -> int:
    if not value.isdecimal() or int(value) < 2:
        raise argparse.ArgumentTypeError("give a whole number of groups, at least 2")
    return int(value)


def cmd_names_train(a):
    """#67: fine-tune the name-detection model on your archive and write its weights once (names_train.py)."""
    from . import config as cfg
    from . import db
    from .privacy import names_train

    st = names_train.Settings(base=a.base, device=a.device, seed=a.seed, test_share=a.test_share, epochs=a.epochs,
                              batch_size=a.batch_size, learning_rate=a.learning_rate, max_messages=a.max_messages,
                              flag_with_gliner=a.flag_with_gliner, groups=a.groups)
    with _stopping_cleanly(), db.connect() as conn:
        c = cfg.Config.load(conn)
        # the GPU queue is held once the data is built (run() enters it); --no-wait stops before building it
        gpu = names_train.holding_gpu(conn, "name model training", wait=not a.no_wait) if a.device != "cpu" else None
        if gpu is not None and a.no_wait:
            names_train.gpu_ready(conn)
        try:
            names_train.run(conn, c, st, a.out or c.get("anonymiser.name_model.path"), replace=a.replace, gpu=gpu)
        except ImportError:
            sys.exit("names-train needs the GPU image (PyTorch and transformers)")


NAMES_READ = "It sends conversations with the names in them, so each model must be on your network."


def _still_on_your_network(c, alias: str) -> None:
    """gate.require_on_network, for the start of a command: a gateway that misses an answer is asked twice more, a little
    later (#408)."""
    from .llm import ModelServerDown
    from .privacy import gate

    for wait in (1, 5, None):
        try:
            return gate.require_on_network(c, alias)
        except ModelServerDown:
            if wait is None:
                raise
            time.sleep(wait)


def _on_your_network(command: str, c, *aliases: str) -> None:
    """Stop a command that sends conversations as they are, before it sends one to a model that isn't on your network
    (#408)."""
    from .llm import LLMError

    for alias in dict.fromkeys(aliases):
        try:
            _still_on_your_network(c, alias)
        except LLMError as e:
            sys.exit(f"{command}: {e}. {NAMES_READ}")


def _about_to_read(conn) -> None:
    """Keep that a command gives conversations to a model of yours: no job counts that, and Delete and Forget ask whether one ever read (#296)."""
    from . import config as cfg
    from .privacy import gate

    cfg.set_state(conn, gate.READ_BY_HAND_KEY, True)
    conn.commit()


def cmd_model_bakeoff(a):
    """#82: run the same conversations through two local models, put both summaries on the Checks page as a blind
    model comparison (#50), and score each model against the conversations the reviewing model labelled there. Conversations are
    picked across English, Singlish and Chinese where the archive has them. Real chat text stays in the database,
    never in a file. Where the reviewing model labels the Checks batches (#176), it starts any that are missing first, says when
    the reviewing model's conversation labels aren't finished, and hands the new comparison's pairs to the reviewing model to judge."""
    from . import agreement, check_jobs, checks
    from . import config as cfg
    from . import db, model_download
    from .analysis import budget as tb
    from .analysis import llm_jobs
    from .analysis.sessions import session_messages
    from .analysis.text import language
    from .llm import LLM, NotOnYourNetwork, PlaceUnknown, _strip_fences, busy

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        for name in model_download.missing(c, [a.model_a, a.model_b]):  # the second reader isn't there until now (#369)
            print(f"downloading {name}...", flush=True)
            try:
                model_download.pull(name, lambda done, total: None)
            except model_download.DownloadFailed as e:
                sys.exit(f"model-bakeoff: {name} couldn't be downloaded: {e}")
        llm = LLM(c, None)
        try:
            ctx = llm_jobs.Ctx(conn, c, llm, job_id=0)
        except llm_jobs.NoOwner as e:
            sys.exit(f"model-bakeoff: {e}")
        _on_your_network("model-bakeoff", c, a.model_a, a.model_b)
        check_jobs.start(conn, c)  # The reviewing model's labels, where that is on: a batch for each kind that has none
        conn.commit()
        waiting = [b for b in check_jobs.unfinished(conn) if b["kind"] == "session_labels"]
        version, template = llm_jobs.load_prompt("session_summary")
        system = llm_jobs.fill(template, owner=ctx.me_name)
        # both models read the same input, so it fits the smaller of their two windows (#187)
        bud = tb.Budget(llm, "local", "session_summary", system, models=(a.model_a, a.model_b))
        rows = conn.execute(
            """SELECT s.id, s.started_at, ch.counterpart_person_id, p.display_name FROM sessions s
               JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
               WHERE ch.kind = 'direct' AND ch.skipped_reason IS NULL AND NOT ch.excluded AND NOT p.excluded
                 AND p.forgotten_at IS NULL AND s.message_count >= 6""").fetchall()
        info = {r[0]: r for r in rows}
        labels = {sid: v for sid, v in agreement.session_labels(conn).items() if sid in info}
        who = agreement.whose(agreement.label_sources(conn))
        candidates = [info[sid] for sid in random.sample(sorted(info), min(len(info), a.n * 20))]
        texts = {}

        def messages(sid):
            if sid not in texts:
                texts[sid] = session_messages(conn, sid, 200)
            return texts[sid]

        by_lang: dict[str, list] = {lang: [] for lang in checks.LANGUAGES}
        for row in candidates:
            by_lang[language(" ".join(r[4] or "" for r in messages(row[0])))].append(row)
        picked, per = [], -(-a.n // len(checks.LANGUAGES))
        for lang in checks.LANGUAGES:
            picked += by_lang[lang][:per]
        picked += [r for r in candidates if r not in picked]
        picked = picked[:a.n]
        sides = {s: {"label": m, "seconds": 0.0, "calls": 0, "failed": 0, "load_seconds": None}
                 for s, m in (("a", a.model_a), ("b", a.model_b))}
        outputs: dict[str, dict[int, dict]] = {"a": {}, "b": {}}
        trimmed = 0
        # the compared conversations first, then every labelled one not among them, for agreement
        prompts = []
        for sid in [r[0] for r in picked] + [sid for sid in labels if sid not in {r[0] for r in picked}]:
            rs = messages(sid)
            if not any(r[4] for r in rs):
                continue  # nothing to read, as the summary job skips it
            sent, user = tb.keep_ends(rs, lambda x, sid=sid: llm_jobs.transcript(ctx, x, info[sid][1]), bud)
            trimmed += len(sent) < len(rs)
            prompts.append((sid, tb.shorten(user, bud)))
        _about_to_read(conn)
        # One model at a time (#175): a GPU may hold only one of them, and switching on every conversation would
        # time a model load with each summary. Whatever the server has loaded is unloaded before each model, and
        # the first call, which loads it, is timed apart.
        for side in ("a", "b"):
            llm.unload_models()
            for sid, user in prompts:
                sides[side]["calls"] += 1
                before = len(llm.requests)
                try:
                    # which asks each time where the model runs, as this can run for hours (#408, #480)
                    text, _ = llm.chat(sides[side]["label"], [{"role": "system", "content": system},
                                                              {"role": "user", "content": user}],
                                       schema=llm_jobs.SCHEMAS["session_summary"], max_tokens=bud.answer)
                    res = json.loads(_strip_fences(text))
                    if not isinstance(res, dict) or not checks.summary_text(res):
                        raise ValueError("not a summary")
                    outputs[side][sid] = res
                except (NotOnYourNetwork, PlaceUnknown) as e:
                    llm.unload_models()
                    sys.exit(f"model-bakeoff: {e}. {NAMES_READ}")
                except Exception:
                    sides[side]["failed"] += 1
                took = busy(llm.requests[before:])
                if sides[side]["load_seconds"] is None:
                    sides[side]["load_seconds"] = round(took, 1)
                else:
                    sides[side]["seconds"] += took
        llm.unload_models()  # leave the GPU as the bake-off found it: free
        pairs = []
        for sid, started, pid, name in picked:
            if sid in outputs["a"] and sid in outputs["b"]:
                pairs.append({"subject": checks.conversation_subject(name, started, ctx.tz), "person_ids": [pid],
                              "session_id": sid, "text_a": checks.summary_text(outputs["a"][sid]),
                              "text_b": checks.summary_text(outputs["b"][sid])})
        for key, side in sides.items():
            side["agreement"] = agreement.session_agreement(labels, outputs[key])
            warm = side["calls"] - 1  # the first call loads the model and is timed apart
            side["seconds_per_summary"] = (round(side["seconds"] / warm, 1) if warm > 0
                                           else side["load_seconds"])
            side["seconds"] = round(side["seconds"], 1)
            score = side["agreement"].get("score")
            side["notes"] = ((f"{side['seconds_per_summary']:g} s a summary" if side["calls"] else "no summaries")
                             + (f" after a first call of {side['load_seconds']:g} s that loaded the model"
                                if warm > 0 else "")
                             + f", {side['failed']} of {side['calls']} failed or not valid, "
                             + (f"rank agreement with {who} {score:.2f}"
                                if score is not None else "no agreement figure"))
        if not pairs:
            conn.rollback()
            sys.exit(f"model-bakeoff: no conversation got a valid summary from both models "
                     f"({sides['a']['failed']} and {sides['b']['failed']} failed)")
        winner = agreement.better(sides["a"]["agreement"], sides["b"]["agreement"])
        rule_note = (f"The model is picked by how well it agrees with {who}; this only breaks a tie. "
                     + (f"{sides[winner]['label']} agrees better." if winner
                        else "Neither agrees better yet, so this comparison decides."))
        bid = checks.create_pairs(
            conn, "model", f"Model comparison: {len(pairs)} conversations",
            "Which summary reads truer to the conversation?",
            {**sides, "prompt": version, "trimmed": trimmed, "labelled": len(labels), "whose": who}, pairs,
            {"note": rule_note})
        judged = check_jobs.start(conn, c).get("check_pairs") != "off"  # The reviewing model judges the new pairs, where on
        conn.commit()
    print(f"Model comparison ready on the Checks page (/checks/{bid}): {len(pairs)} pairs"
          f"{', which the reviewing model judges next' if judged else ', which the reviewing model judges once its work is switched on'}. "
          f"{a.model_a}: {sides['a']['notes']}; {a.model_b}: {sides['b']['notes']}.")
    for b in waiting:
        print(f"The reviewing model is still labelling conversations ({b['done']} of {b['total']} done), so scoring used only "
              "those; run this again once they are done.")
    if not labels:
        print("No labelled conversations yet: switch on labelling by the reviewing model under Settings, Sharing, "
              "let it label them, then run this again to score both models against them.")
    elif winner:
        print(f"{sides[winner]['label']} agrees better with {who} for {len(labels)} conversations.")
    else:
        print(f"Neither model agrees better with {who} for {len(labels)} conversations; the blind comparison "
              "decides.")
    if trimmed:
        print(f"{trimmed} conversation{'s were' if trimmed != 1 else ' was'} too long for the window and lost "
              "messages from the middle.")


def cmd_sentiment_check(a):
    """#88: score the same messages with the mood model at full and at half precision, and say whether half
    precision keeps the labels (at least 99.5% the same) and each person's mean score (within 0.01). Nothing is
    stored. Messages are sampled across English, Singlish and Chinese."""
    from collections import Counter, defaultdict

    from . import checks
    from . import config as cfg
    from . import db
    from .analysis import classifier
    from .analysis.text import language

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        rows = conn.execute(
            """SELECT m.id, m.body, coalesce(ch.counterpart_person_id, m.sender_person_id) FROM messages m
               JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
               WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'
               ORDER BY random() LIMIT %s""", (a.n * 10,)).fetchall()
    by_lang: dict[str, list] = {lang: [] for lang in checks.LANGUAGES}
    for r in rows:
        by_lang[language(r[1])].append(r)
    picked, per = [], -(-a.n // len(checks.LANGUAGES))
    for lang in checks.LANGUAGES:
        picked += by_lang[lang][:per]
    picked += [r for r in rows if r not in picked]
    picked = picked[:a.n]
    if not picked:
        sys.exit("sentiment-check: no messages to score yet")
    texts = [r[1][:2000] for r in picked]
    model = c.get("analysis.classifier.sentiment_model")
    device = classifier.set_device(c)
    batch = int(c.get("analysis.classifier.batch_size") or 64)
    results, speed = {}, {}
    try:
        for half in (False, True):
            clf = classifier.TransformersClassifier(model, None, device, batch, half=half)
            if half and not clf.half:
                sys.exit("sentiment-check: no GPU here, so half precision would change nothing")
            t0 = time.time()
            results[half] = clf.score(texts)
            speed[half] = len(texts) / max(time.time() - t0, 1e-9)
    except ImportError:
        sys.exit("sentiment-check: the mood model needs the GPU worker image (transformers and torch)")
    except classifier.CannotUse as e:
        sys.exit(f"sentiment-check: {e}")
    full, halfp = results[False], results[True]
    same = sum(x["sentiment_label"] == y["sentiment_label"] for x, y in zip(full, halfp)) / len(texts)
    per_person: dict = defaultdict(lambda: [0.0, 0.0, 0])
    for r, x, y in zip(picked, full, halfp):
        acc = per_person[r[2]]
        acc[0] += x["sentiment"]
        acc[1] += y["sentiment"]
        acc[2] += 1
    worst = max(abs(f - h) / n for f, h, n in per_person.values())
    ok = same >= 0.995 and worst <= 0.01
    langs = Counter(language(r[1]) for r in picked)
    print(f"{len(texts):,} messages ({', '.join(f'{langs[g]:,} {g}' for g in checks.LANGUAGES)}).")
    print(f"Labels the same at half precision: {same:.2%} (needs 99.5%).")
    print(f"Largest change in one person's mean score: {worst:.4f} (needs 0.01 or less, {len(per_person)} people).")
    print(f"Messages a second: {speed[False]:,.0f} at full precision, {speed[True]:,.0f} at half.")
    print("Half precision keeps the results: set analysis.classifier.half_precision: true." if ok else
          "Half precision changes the results: keep it off.")
    if not ok:
        sys.exit(1)


def cmd_rescore(a):
    """#88: queue every message with text for mood scoring again, for example after turning on half precision.
    The worker scores them, then counts again, so the new counting run can be checked against a pinned one."""
    from . import db, jobs

    with db.connect() as conn:
        n = conn.execute(  # a row in the small queue table per message, never a write to messages (#106)
            """INSERT INTO message_rescore (message_id)
               SELECT id FROM messages WHERE body IS NOT NULL AND coalesce(media_type, '') <> 'service'
               ON CONFLICT DO NOTHING""").rowcount
        jobs.enqueue(conn, "classify", {}, priority=20)
        conn.commit()
    print(f"{n:,} messages queued for scoring again. The worker scores them, then counts again; check that "
          "counting run against your pinned one with `tealeaves regression`.")


def _gpu_memory() -> str | None:
    """Memory in use on each GPU, from nvidia-smi, or None where there is none."""
    import subprocess
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip().replace("\n", "; ") or None if out.returncode == 0 else None


def cmd_slots_check(a):
    """#90: summarise the same conversations one at a time and then several at once, at temperature 0, and say
    whether the answers are identical and how much faster several at once are. Nothing is stored."""
    from concurrent.futures import ThreadPoolExecutor

    from . import config as cfg
    from . import db
    from .analysis import budget as tb
    from .analysis import llm_jobs
    from .analysis.sessions import session_messages
    from .llm import LLM, ModelServerDown, NotOnYourNetwork, busy
    from .worker import model_slots

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        llm = LLM(c, None)
        try:
            ctx = llm_jobs.Ctx(conn, c, llm, job_id=0)
        except llm_jobs.NoOwner as e:
            sys.exit(f"slots-check: {e}")
        _on_your_network("slots-check", c, llm.local_alias)
        slots = a.slots or max(2, model_slots(c))
        _version, template = llm_jobs.load_prompt("session_summary")
        system = llm_jobs.fill(template, owner=ctx.me_name)
        bud = ctx.budget("session_summary", system)
        rows = conn.execute(
            """SELECT s.id, s.started_at FROM sessions s JOIN chats ch ON ch.id = s.chat_id
               JOIN persons p ON p.id = ch.counterpart_person_id
               WHERE ch.kind = 'direct' AND ch.skipped_reason IS NULL AND NOT ch.excluded AND NOT p.excluded
                 AND p.forgotten_at IS NULL AND s.message_count >= 6
               ORDER BY random() LIMIT %s""", (a.n,)).fetchall()
        prompts = []
        for sid, started in rows:
            rs = session_messages(conn, sid, 200)
            if any(r[4] for r in rs):
                _sent, user = tb.keep_ends(rs, lambda x, started=started: llm_jobs.transcript(ctx, x, started), bud)
                prompts.append([{"role": "system", "content": system},
                                {"role": "user", "content": tb.shorten(user, bud)}])
        if prompts:
            _about_to_read(conn)
    if not prompts:
        sys.exit("slots-check: no conversation of six messages or more to summarise yet")
    schema = llm_jobs.SCHEMAS["session_summary"]

    def ask(msgs):
        # which asks each time where the model runs (#408, #480)
        return llm.chat(llm.local_alias, msgs, temperature=0, schema=schema, max_tokens=bud.answer)[0]

    before = _gpu_memory()
    try:
        one = [ask(m) for m in prompts]
        serial, asked = busy(llm.requests), len(llm.requests)
        with ThreadPoolExecutor(max_workers=slots) as pool:
            many = list(pool.map(ask, prompts))
        parallel = busy(llm.requests[asked:])
    except NotOnYourNetwork as e:
        sys.exit(f"slots-check: {e}. {NAMES_READ}")
    except ModelServerDown as e:
        sys.exit(f"slots-check: {e}. Run it again once it answers.")
    after = _gpu_memory()
    same = sum(x == y for x, y in zip(one, many))
    print(f"{len(prompts)} conversations, summarised at temperature 0 by {llm.local_alias}.")
    print(f"Answers identical one at a time and {slots} at once: {same} of {len(prompts)}.")
    print(f"Time: {serial:.1f} s one at a time, {parallel:.1f} s {slots} at once "
          f"({serial / parallel if parallel else 0:.2f} times as fast).")
    if before or after:
        print(f"GPU memory in use (used, total): before {before}; after {after}.")
    if same == len(prompts):
        print(f"{slots} at once keeps the answers: set analysis.model_slots: {slots} with llama-server --parallel {slots}.")
    else:
        print("Some answers changed: keep analysis.model_slots at 1.")
        sys.exit(1)


def cmd_test_model(a):
    """#392: test a model with invented text, and say which step failed and what to change. The worker runs it, as it
    does for the button on the Models page."""
    import time

    from . import config as cfg
    from . import db, model_test, models

    by_name = {name: role for role, name in model_test.ROLES.items()}
    with db.connect() as conn:
        known = {r.id: r for r in models.roles(conn, cfg.Config.load(conn))}
        wanted = [by_name[a.model]] if a.model else ["reader", "embeddings"]
        failed = False
        for role in wanted:
            if not known[role].can_test:
                sys.exit(f"{known[role].title}: there is none to test. {known[role].note}")
            job = model_test.ask(conn, role)
            conn.commit()
            print(f"{known[role].title}: testing. It starts once the model has finished the job it is doing.", flush=True)
            until = time.monotonic() + a.wait
            while (status := conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0]) in ("pending", "running"):
                conn.commit()
                if time.monotonic() > until:
                    sys.exit("No result yet. Check that the worker runs, and look on the Models page later.")
                time.sleep(1)
            conn.commit()
            if status != "done":
                sys.exit("The test itself failed. Status says why.")
            got = model_test.results(conn)[role]
            for s in got["steps"]:
                print(f"  {({True: 'ok', False: 'FAILED'}).get(s['ok'], 'not known'):<9}  {s['text']}")
            failed = failed or not got["ok"]
    if failed:
        sys.exit(1)


def cmd_pin(a):
    from . import db, runs

    with db.connect() as conn:
        if a.off:
            note = None
        elif a.note is not None:
            note = a.note
        else:  # keep the note it has
            row = conn.execute("SELECT notes FROM analysis_runs WHERE id = %s", (a.run,)).fetchone()
            note = row[0] if row else None
        if not runs.set_pin(conn, a.run, not a.off, note):
            raise SystemExit(f"no run {a.run}")
        conn.commit()
    print(f"{'unpinned' if a.off else 'pinned'} run {a.run}")
def cmd_export_run(a):

    from . import config as cfg, db, run_export

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        try:
            out = run_export.export_run(conn, a.run, a.to or c.get("exports.runs_dir") or "/data/runs",
                                        cfg.tz(c))
        except run_export.ExportError as e:
            raise SystemExit(str(e))
    files = ", ".join(f"{name} ({f['rows']} rows)" for name, f in out["files"].items())
    print(f"exported run {a.run} to {out['folder']}: {files}; "
          f"{out['payload_values_left_out']} payload values left out (text, not numbers or fixed labels)")


def cmd_regression(a):
    from . import db, regression

    with db.connect() as conn:
        try:
            report = regression.check(conn, a.baseline, a.candidate,
                                      regression.parse_limits(a.tolerance, "--tolerance"),
                                      regression.parse_limits(a.max_changed, "--max-changed"))
        except regression.CheckError as e:
            print(f"regression: {e}", file=sys.stderr)
            raise SystemExit(2)
        if not a.no_save:
            report["id"] = regression.save(conn, report)
            conn.commit()
    print(json.dumps(report, default=str, indent=2) if a.json else regression.format_text(report))
    if not a.no_save and not a.json:
        print(f"\nKept as report {report['id']} with run {max(report['candidate']['runs'])}.")
    if not report["passed"]:
        raise SystemExit(1)


def cmd_forgotten_key(a):
    """For when the pseudonym.key that the ids and names of people you forgot are under is gone for good (#596, #598): imports go on
    without recognising them, and texts without their names being looked for. On the server only, and it asks first."""
    from . import db
    from .privacy import id_key

    db.migrate()
    with db.connect() as conn:
        t, told, said = id_key.trouble(conn), id_key.waits_for(conn), id_key.for_pages(conn)
        conn.commit()
        if t is None and said:  # the import service alone: it has no key, or an earlier one
            raise SystemExit("Nothing is lost, but the import service " + (
                "can't read pseudonym.key, so imports wait. Its compose file is from before 0.14.0: take the new one, as docs/install/updating.md says "
                "(docs/install/older-installs.md with app/docker-compose.yml), and run docker compose up -d." if said["why"] == id_key.NO_KEY
                else "still has an earlier pseudonym.key, so imports wait. Run docker compose restart importer."))
        if t is None and not told[0]:
            return print("Nothing to do: nothing waits for an earlier key.")
        if (t.why if t else id_key.key() is None and id_key.NO_KEY) == id_key.NO_KEY:
            raise SystemExit("""There is no pseudonym.key that works. If you have a copy, put it back, as Import in the web app says.

Without one, have a new one made, then run this again. Take a value of PSEUDONYM_KEY out of .env first, and run:
  docker compose run --rm -T --entrypoint sh keys -c 'rm -f /keys/pseudonym.key'
  docker compose up -d
  docker compose restart api mcp worker importer
With app/docker-compose.yml: delete app/secrets/pseudonym.key, run sudo bash tools/make_secrets.sh in app/, and restart the same services.""")
        if t is not None and t.why != id_key.OTHER_KEY:
            raise SystemExit(f"This can't help here: {t}. Import, in the web app, says what to do.")
        marks, people = told
        who = f"{people:,} {'person' if people == 1 else 'people'} you forgot" if people else "people you forgot, whose chats were deleted,"
        which = "an earlier pseudonym.key" if len(marks) == 1 else f"{len(marks)} earlier keys (pseudonym.key)"
        print(f"""The ids and names of {who} are kept under {which}. Without {'it' if len(marks) == 1 else 'them'}, nobody can tell who they are, tealeaves included.

If you have a copy of {'that key' if len(marks) == 1 else 'one of them'} anywhere, don't go on. Look in your password manager, and on the server you moved from.
Import, in the web app, says how to put it back.

If you go on, imports start again, and
  - an export or a pull that has their messages brings them back, with those messages. Telegram's list of chats shows them again too.
  - you can forget them again once the names that were saved with that key are retired: in the web app, Requests, Names found.
  - their names in other people's messages are treated like a stranger's when text leaves. In small letters, one can stay.
  - training a name model can't leave their names out any more.

Nothing is deleted. If the earlier key turns up, put it back, and they are recognised again. Who came back meanwhile stays until
you forget them again.
""")
        try:
            said = input(f"If {'the key is' if len(marks) == 1 else 'they are all'} gone for good, type: the key is gone\n> ")
        except EOFError:
            said = ""
        if said.strip().lower().rstrip(".") != "the key is gone":
            raise SystemExit("Nothing was changed.")
        try:
            id_key.give_up(conn, told)
        except id_key.CantTell:
            raise SystemExit("Something changed meanwhile, so nothing was done. Run this again.") from None
        conn.commit()
        if (left := id_key.trouble(conn)) is not None and left.why == id_key.NOT_YET:  # those without a key wait for nothing else now
            id_key.update_at_start(conn)
            left = id_key.trouble(conn)
    if left is not None:
        raise SystemExit(f"That is done, but imports still wait: {left}. Import, in the web app, says what to do.")
    print("Done. What waits is imported within a minute.")


def cmd_auth(a):
    """Accounts for the web pages (#6), for when no admin can sign in to Settings: list them, let an account in,
    turn one away, or turn the built-in admin on or off."""
    from . import auth, db

    db.migrate()
    with db.connect() as conn:
        auth.ensure_builtin(conn)
        try:
            if a.action == "accounts":
                for acc in auth.accounts(conn):
                    kind = "built-in" if acc["provider"] == "builtin" else "single sign-on"
                    print(f"{acc['id']:>4}  {acc['username']:<30} {kind:<10} {acc['access']}")
                print("built-in admin: " + ("on" if auth.builtin_on(conn) else "off"))
            elif a.action in ("make-admin", "turn-away"):
                if not a.who:
                    raise SystemExit(f"usage: tealeaves auth {a.action} USERNAME_OR_ID")
                acc = auth.find(conn, a.who)
                if acc is None:
                    raise SystemExit(f"no account {a.who!r}; `tealeaves auth accounts` lists them")
                acc = auth.decide(conn, acc["id"], "admin" if a.action == "make-admin" else "turned_away")
                print(f"{acc['username']} is {'an admin now' if acc['access'] == 'admin' else 'turned away'}")
            elif a.action == "admin":
                if a.who not in ("on", "off"):
                    raise SystemExit("usage: tealeaves auth admin on|off")
                auth.set_builtin(conn, a.who == "on")
                print(f"built-in admin: {a.who}")
        except auth.AuthError as e:
            raise SystemExit(str(e))
        conn.commit()


def cmd_synth(a):
    from . import synth

    print(json.dumps(synth.write(Path(a.out), later=a.later, seed=a.seed)))


def _secrets_dir():
    from . import config as cfg

    return cfg.secrets_dir()


def cmd_keys(a):
    from . import keys

    raise SystemExit(keys.main(a.dir, a.source, a.group, a.writable, os.environ if a.env else None))


def cmd_demo(a):
    """Make the keys that are missing, then fill an empty database with the demo data (#369), for
    docker/docker-compose.demo.yml. The seed empties the database first, so it never runs on one that holds anything
    but what a first start puts there: not even a token or a changed setting."""
    from . import db, demo, keys, readiness, search_index

    if keys.main(str(_secrets_dir()), env=os.environ):
        raise SystemExit(1)
    db.wait_for_db()
    db.migrate()
    with db.connect() as conn:
        if not demo.nothing_stored(conn):
            print("the database already holds something, so it was left as it is")
            if readiness.demo():  # but for the index of words (#295), which an update can need made again: no worker does it here
                search_index.build(conn)
            return
    demo.seed()
    print("loaded the demo data: everyone in it is invented")


def cmd_config(a):
    """env: print TEALEAVES__* lines for the settings in effect that differ from their defaults (#271): config.yaml, the
    Settings page's values (when the database answers) and the environment, to move them into a compose file.
    reference: print docs/reference/settings.md (#395)."""
    if a.action == "reference":
        from . import settings_list
        print(settings_list.reference(), end="")
        return
    from . import config as cfg
    from . import db

    try:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
    except Exception as e:  # no database here: config.yaml and the environment only
        print(f"# the database didn't answer ({type(e).__name__}), so values changed on the Settings page are left out")
        c = cfg.Config.load()
    lines = cfg.env_lines(c)
    print("\n".join(lines) if lines else "# every setting has its default value; nothing to set")


def main(argv=None):
    from . import config as cfg
    from . import logs

    logs.setup()
    cfg.take_compose_settings()
    p = argparse.ArgumentParser(prog="tealeaves", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    s = sub.add_parser("import-file")
    s.add_argument("path")
    s.set_defaults(fn=cmd_import_file)
    sub.add_parser("importer").set_defaults(fn=lambda a: __import__("tealeaves.importer_service",
                                                                     fromlist=["main"]).main())
    s = sub.add_parser("worker")
    s.add_argument("--once", action="store_true")
    s.set_defaults(fn=lambda a: __import__("tealeaves.worker", fromlist=["main"]).main(once=a.once))
    sub.add_parser("api").set_defaults(fn=lambda a: __import__("tealeaves.api.app", fromlist=["main"]).main())
    sub.add_parser("mcp").set_defaults(fn=lambda a: __import__("tealeaves.mcp_server.server",
                                                                fromlist=["main"]).main())
    sub.add_parser("push-metrics").set_defaults(fn=cmd_push_metrics)
    s = sub.add_parser("telegram-login")
    s.add_argument("--out", help="also write telegram.session.enc to this folder (the database copy is the one used)")
    s.set_defaults(fn=cmd_telegram_login)
    s = sub.add_parser("anonymiser-eval")
    s.add_argument("file", nargs="?")
    s.add_argument("--no-sweep", action="store_true", help="test passes 1 and 2 only, without the local LLM")
    s.add_argument("--min", type=float, default=0.0, help="exit 1 if recall is below this (0 to 1), with --by-language in any language")
    s.add_argument("--archive", action="store_true",
                   help="measure on your own chats: contacts' first names stand in for unknown names, counts only")
    s.add_argument("--by-language", action="store_true",
                   help="measure on invented chats in eight languages, with the names in small letters apart (#8)")
    s.add_argument("--model", help="with --by-language: another GLiNER or GLiNER 2 model, by its name on Hugging Face. It can run code of "
                        "its own, so only one that you trust")
    s.add_argument("--missed", action="store_true", help="with --by-language: also print the messages with a name that wasn't caught")
    s.add_argument("-n", type=int, default=300, help="messages to check with --archive (default 300)")
    s.add_argument("--name-model", choices=["service", "trained", "gliner", "gliner2", "none"],
                   help="with --archive or --by-language: the name-detection model to measure (#67): the names service (the default "
                        "when anonymiser.name_model.enabled is on), the trained weights, GLiNER 2 or GLiNER loaded here, or none")
    s.add_argument("--no-wait", action="store_true",
                   help="with a model loaded here on the GPU: stop if the GPU queue isn't empty, instead of waiting")
    s.set_defaults(fn=cmd_anonymiser_eval)
    s = sub.add_parser("names", help="run the name-detection model service (#67)")
    s.set_defaults(fn=lambda a: __import__("tealeaves.privacy.names", fromlist=["main"]).main())
    s = sub.add_parser("names-train", help="train the name-detection model on your archive, once (#67)")
    s.add_argument("--out", help="folder for the weights (default anonymiser.name_model.path); written once")
    s.add_argument("--replace", action="store_true", help="replace weights already in that folder")
    s.add_argument("--base", default="xlm-roberta-base", help="the model to fine-tune (default xlm-roberta-base)")
    s.add_argument("--device", default="auto", help="auto, cpu or cuda (default auto)")
    s.add_argument("--epochs", type=int, default=3)
    s.add_argument("--batch-size", type=int, default=16)
    s.add_argument("--learning-rate", type=float, default=3e-5)
    s.add_argument("--test-share", type=float, default=0.2, help="share of people held out to test on (default 0.2)")
    s.add_argument("--groups", type=_groups, nargs="?", const=5, default=0, metavar="N",
                   help="for a small archive: measure in N groups of people (5 when N is left out), each with a model "
                        "trained without them, then train on everyone; trains N + 1 models and replaces --test-share")
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--max-messages", type=int, default=60_000, help="messages with names to read (default 60000)")
    s.add_argument("--flag-with-gliner", action="store_true",
                   help="leave names GLiNER finds out of the loss too, beside Presidio and the capitalised-word "
                        "pass (GLiNER runs on --device)")
    s.add_argument("--no-wait", action="store_true", help="stop if the GPU queue isn't empty, instead of waiting")
    s.set_defaults(fn=cmd_names_train)
    s = sub.add_parser("model-bakeoff")
    s.add_argument("--model-a", default="local-reader")
    s.add_argument("--model-b", default="local-reader-alt")
    s.add_argument("-n", type=int, default=20, help="conversations to compare")
    s.set_defaults(fn=cmd_model_bakeoff)
    s = sub.add_parser("sentiment-check", help="compare the mood model at full and half precision (#88)")
    s.add_argument("-n", type=int, default=2000, help="messages to score (default 2000)")
    s.set_defaults(fn=cmd_sentiment_check)
    sub.add_parser("rescore", help="score every message's mood again (#88)").set_defaults(fn=cmd_rescore)
    s = sub.add_parser("slots-check", help="compare summaries made one at a time and several at once (#90)")
    s.add_argument("-n", type=int, default=20, help="conversations to summarise (default 20)")
    s.add_argument("--slots", type=int, default=0, help="requests at once (default: analysis.model_slots, at least 2)")
    s.set_defaults(fn=cmd_slots_check)
    s = sub.add_parser("test-model", help="test a model with invented text (#392)")
    s.add_argument("model", nargs="?", choices=["reading", "search", "second", "outside", "mood", "names"],
                   help="which one; the reading and the search model when left out")
    s.add_argument("--wait", type=int, default=1800, help="seconds to wait for the result")
    s.set_defaults(fn=cmd_test_model)
    s = sub.add_parser("pin", help="pin an analysis run as a baseline, or unpin it")
    s.add_argument("run", type=int)
    s.add_argument("--note", help="why it is pinned (replaces the run's note)")
    s.add_argument("--off", action="store_true", help="unpin it instead, letting go of what the pin kept")
    s.set_defaults(fn=cmd_pin)
    s = sub.add_parser("export-run", help="write a pinned run's rollups and findings to Parquet files (#9)")
    s.add_argument("run", type=int)
    s.add_argument("--to", help="folder to write the run's folder in (default: exports.runs_dir, /data/runs)")
    s.set_defaults(fn=cmd_export_run)
    s = sub.add_parser("regression", help="compare analysis runs with a pinned baseline run (#86)")
    s.add_argument("--baseline", required=True, help="run number, range or list, e.g. 41 or 40-52,60")
    s.add_argument("--candidate", required=True, help="run number, range or list")
    s.add_argument("--tolerance", action="append", metavar="METRIC=X",
                   help="largest change allowed for a metric (* matches anything); exact when not given")
    s.add_argument("--max-changed", action="append", metavar="KIND=SHARE",
                   help="largest share of subjects whose findings of a kind may change, e.g. summary=0.1")
    s.add_argument("--json", action="store_true", help="print the report as JSON")
    s.add_argument("--no-save", action="store_true", help="don't keep the report with the candidate run")
    s.set_defaults(fn=cmd_regression)
    s = sub.add_parser("auth", help="accounts for the web pages: accounts, make-admin, turn-away, admin on|off (#6)")
    s.add_argument("action", choices=["accounts", "make-admin", "turn-away", "admin"])
    s.add_argument("who", nargs="?", help="a username or account id; for admin: on or off")
    s.set_defaults(fn=cmd_auth)
    sub.add_parser("forgotten-key", help="go on without the key that the ids of people you forgot are under, when it is gone for good (#596)"
                   ).set_defaults(fn=cmd_forgotten_key)
    s = sub.add_parser("keys", help="make the secret files tealeaves can make itself, and set out the rest (#271)")
    s.add_argument("--dir", default=None, help="the secrets folder to fill (default: SECRETS_DIR)")
    s.add_argument("--from", dest="source", default=None,
                   help="a folder of secret files you supply, copied in: outside keys each time, others if missing")
    s.add_argument("--env", action="store_true",
                   help="also take secrets from the environment (ADMIN_PASSWORD, S3_ACCESS_KEY...); these win over --from")
    s.add_argument("--group", type=int, default=None, help="the group that may read the files, such as 10001")
    s.add_argument("--writable", action="append", default=[], metavar="DIR",
                   help="a folder the group may also write in, such as the backups folder; may be given again")
    s.set_defaults(fn=lambda a: cmd_keys(argparse.Namespace(**{**vars(a), "dir": a.dir or str(_secrets_dir())})))
    s = sub.add_parser("demo", help="make the keys and fill an empty database with invented chats, for the demo (#369)")
    s.set_defaults(fn=cmd_demo)
    s = sub.add_parser("config", help="config env: print TEALEAVES__* lines for the settings in effect (#271); config reference: "
                                      "the docs' page of every setting (#395)")
    s.add_argument("action", choices=["env", "reference"])
    s.set_defaults(fn=cmd_config)
    s = sub.add_parser("synth")
    s.add_argument("--out", required=True)
    s.add_argument("--later", action="store_true")
    s.add_argument("--seed", type=int, default=7)
    s.set_defaults(fn=cmd_synth)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
