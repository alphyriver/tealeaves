"""Importer service: watches the inbox folder for Telegram Desktop exports and, only if you turned it on,
runs the nightly Telegram API pull on its schedule.

An export dropped in the inbox is imported, then moved to inbox/done/ (or inbox/failed/ with a .error file).
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from croniter import croniter

from . import config as cfg
from . import db
from .importers import telegram_desktop

log = logging.getLogger(__name__)


def scan_inbox(c: cfg.Config) -> list[dict]:
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    (inbox / "done").mkdir(parents=True, exist_ok=True)
    (inbox / "failed").mkdir(parents=True, exist_ok=True)
    results = []
    candidates = sorted(list(inbox.glob("*.json")) + list(inbox.glob("*/result.json")))
    for path in candidates:
        if path.parent.name in ("done", "failed"):
            continue
        # Wait until the file has stopped growing (still being copied in).
        size = path.stat().st_size
        time.sleep(2)
        if path.stat().st_size != size:
            continue
        log.info("importing %s", path)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        src = path if path.parent == inbox else path.parent
        try:
            with db.tx() as conn:
                res = telegram_desktop.import_file(conn, path, c)
            results.append(res)
            log.info("import result: %s", res)
            shutil.move(str(src), str(inbox / "done" / f"{stamp}-{src.name}"))
        except Exception as e:
            log.exception("import of %s failed", path)
            dest = inbox / "failed" / f"{stamp}-{src.name}"
            shutil.move(str(src), str(dest))
            Path(str(dest) + ".error").write_text(repr(e))
    return results


def run_api_pull(c: cfg.Config) -> dict:
    from .importers import telegram_api

    with db.tx() as conn:
        return asyncio.run(telegram_api.pull(conn, c))


def main() -> None:
    db.wait_for_db()
    db.migrate()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
    tz = ZoneInfo(c.get("timezone") or "Asia/Singapore")
    schedule = c.get("import.schedule") or "0 3 * * *"
    it = croniter(schedule, datetime.now(tz))
    next_pull = it.get_next(datetime)
    log.info("importer up; inbox %s; API pull %s (next %s)", c.get("import.inbox_dir"),
             "on" if c.get("import.platforms.telegram.api_pull") else "off", next_pull)
    while True:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
        try:
            scan_inbox(c)
        except Exception:
            log.exception("inbox scan failed")
        if datetime.now(tz) >= next_pull:
            if c.get("import.platforms.telegram.api_pull"):
                try:
                    log.info("nightly Telegram API pull: %s", run_api_pull(c))
                except Exception:
                    log.exception("Telegram API pull failed")
            next_pull = croniter(schedule, datetime.now(tz)).get_next(datetime)
        time.sleep(int(c.get("import.inbox_poll_seconds") or 60))
