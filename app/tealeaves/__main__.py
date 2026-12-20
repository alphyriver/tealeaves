"""Command line: python -m tealeaves <command>.

  migrate                   create or upgrade the database
  import-file PATH          import one Telegram Desktop export now (the importer service does this from the inbox)
  importer                  run the importer service (inbox watcher, optional nightly pull)
  worker [--once]           run the job worker (--once drains the queues and exits)
  api                       run the settings and approvals web page
  mcp                       run the MCP server
  push-metrics              push rollups and pipeline metrics to VictoriaMetrics now
  telegram-login            log in for the Telegram API pull from a terminal (the web UI's Telegram page does the same)
  anonymiser-eval [FILE]    measure how much the anonymiser catches on a labelled test set
  model-bakeoff             summarise the same conversations with two local models, for the Checks page
  pin RUN [--note N] [--off]  pin an analysis run as a baseline (Status and /runs do the same), or unpin it
  regression --baseline RUN --candidate RUN
                            compare analysis runs with a pinned baseline; exits 1 when a tolerance is broken
  synth --out PATH          write a synthetic Telegram export for testing
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path


def _setup_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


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
        print(json.dumps(push.push(conn, c), default=str))
        conn.commit()


def cmd_telegram_login(a):
    from .importers import telegram_api

    asyncio.run(telegram_api.interactive_login(Path(a.out) if a.out else None))


def _recall(anon, rows) -> tuple[float, list[dict]]:
    total, caught, misses = 0, 0, []
    for r in rows:
        out = anon.pseudonymise(r["text"], purpose="eval", sweep=None).payload
        for s in r["must_remove"]:
            total += 1
            if s in out:
                misses.append({"text": r["text"], "left": s, "output": out})
            else:
                caught += 1
    return (caught / total if total else 1.0), misses


def cmd_anonymiser_eval(a):
    """Recall = share of the labelled identifying strings that no longer appear after anonymising."""
    from . import config as cfg
    from . import db
    from .llm import LLM
    from .privacy.anonymiser import Anonymiser

    path = Path(a.file or Path(__file__).resolve().parent.parent / "tests" / "anonymiser_testset.jsonl")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    with db.connect() as conn:
        c = cfg.Config.load(conn)
        if a.no_sweep:
            c.data.setdefault("anonymiser", {})["llm_sweep"] = False
        llm = None if a.no_sweep else LLM(c, conn)
        anon = Anonymiser(conn, c, llm=llm)
        recall, misses = _recall(anon, rows)
        conn.rollback()  # the test set's pseudonyms are not kept
        with db.tx() as c2:
            cfg.set_state(c2, "anonymiser_recall", {"recall": recall, "at": time.time(), "file": path.name,
                                                    "sweep": not a.no_sweep})
    print(f"recall {recall:.1%} on {sum(len(r['must_remove']) for r in rows)} identifying strings")
    for m in misses:
        print(f"  missed {m['left']!r} in {m['text']!r} -> {m['output']!r}")
    sys.exit(0 if recall >= a.min else 1)


def cmd_model_bakeoff(a):
    """#82: run the same conversations through two local models and put both summaries on the Checks page as a
    blind model comparison (#50). Conversations are picked across English, Singlish and Chinese where the archive
    has them. Real chat text stays in the database, never in a file."""
    from . import checks
    from . import config as cfg
    from . import db
    from .analysis import llm_jobs
    from .analysis.sessions import session_messages
    from .analysis.text import language
    from .llm import LLM, _strip_fences

    with db.connect() as conn:
        c = cfg.Config.load(conn)
        llm = LLM(c, None)
        try:
            ctx = llm_jobs.Ctx(conn, c, llm, job_id=0)
        except llm_jobs.NoOwner as e:
            sys.exit(f"model-bakeoff: {e}")
        version, template = llm_jobs.load_prompt("session_summary")
        candidates = conn.execute(
            """SELECT s.id, s.started_at, ch.counterpart_person_id, p.display_name FROM sessions s
               JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
               WHERE ch.kind = 'direct' AND ch.skipped_reason IS NULL AND NOT ch.excluded AND NOT p.excluded
                 AND p.forgotten_at IS NULL AND s.message_count >= 6
               ORDER BY random() LIMIT %s""", (a.n * 20,)).fetchall()
        by_lang: dict[str, list] = {lang: [] for lang in checks.LANGUAGES}
        texts = {}
        for row in candidates:
            rows = session_messages(conn, row[0], 200)
            texts[row[0]] = rows
            by_lang[language(" ".join(r[4] or "" for r in rows))].append(row)
        picked, per = [], -(-a.n // len(checks.LANGUAGES))
        for lang in checks.LANGUAGES:
            picked += by_lang[lang][:per]
        picked += [r for r in candidates if r not in picked]
        picked = picked[:a.n]
        sides = {"a": {"label": a.model_a, "seconds": 0.0, "failed": 0},
                 "b": {"label": a.model_b, "seconds": 0.0, "failed": 0}}
        pairs = []
        for sid, started, pid, name in picked:
            user = llm_jobs.transcript(ctx, texts[sid], started)
            system = llm_jobs.fill(template, owner=ctx.me_name)
            out = {}
            for side in ("a", "b"):
                t0 = time.time()
                try:
                    text, _ = llm.chat(sides[side]["label"], [{"role": "system", "content": system},
                                                              {"role": "user", "content": user}])
                    out[side] = checks.summary_text(json.loads(_strip_fences(text)))
                except Exception:
                    sides[side]["failed"] += 1
                sides[side]["seconds"] += time.time() - t0
            if len(out) == 2 and all(out.values()):
                pairs.append({"subject": f"a conversation with {name}, {started:%-d %b %Y}", "person_ids": [pid],
                              "session_id": sid, "text_a": out["a"], "text_b": out["b"]})
        for side in sides.values():
            side["seconds"] = round(side["seconds"], 1)
            side["notes"] = f"{side['seconds']:g} s in all, {side['failed']} failed or invalid"
        if not pairs:
            conn.rollback()
            sys.exit(f"model-bakeoff: no conversation got a valid summary from both models "
                     f"({sides['a']['failed']} and {sides['b']['failed']} failed)")
        bid = checks.create_pairs(
            conn, "model", f"Model comparison: {len(pairs)} conversations",
            "Which summary reads truer to the conversation?", {**sides, "prompt": version}, pairs,
            {"note": "The model is picked by how well it agrees with your labels; this only breaks a tie."})
        conn.commit()
    print(f"Model comparison ready on the Checks page (/checks/{bid}): {len(pairs)} pairs. "
          f"{a.model_a}: {sides['a']['notes']}; {a.model_b}: {sides['b']['notes']}.")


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


def cmd_synth(a):
    from . import synth

    print(json.dumps(synth.write(Path(a.out), later=a.later, seed=a.seed)))


def main(argv=None):
    _setup_logging()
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
    s.add_argument("--min", type=float, default=0.0, help="exit 1 if recall is below this (0 to 1)")
    s.set_defaults(fn=cmd_anonymiser_eval)
    s = sub.add_parser("model-bakeoff")
    s.add_argument("--model-a", default="local-reader")
    s.add_argument("--model-b", default="local-reader-alt")
    s.add_argument("-n", type=int, default=20, help="conversations to compare")
    s.set_defaults(fn=cmd_model_bakeoff)
    s = sub.add_parser("pin", help="pin an analysis run as a baseline, or unpin it")
    s.add_argument("run", type=int)
    s.add_argument("--note", help="why it is pinned (replaces the run's note)")
    s.add_argument("--off", action="store_true", help="unpin it instead, letting go of what the pin kept")
    s.set_defaults(fn=cmd_pin)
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
    s = sub.add_parser("synth")
    s.add_argument("--out", required=True)
    s.add_argument("--later", action="store_true")
    s.add_argument("--seed", type=int, default=7)
    s.set_defaults(fn=cmd_synth)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
