"""Importer service: watches the inbox folder for Telegram Desktop exports (result.json, an export folder
in JSON or HTML format, or a .zip of either) and, only if you turned it on,
runs the nightly Telegram API pull on its schedule.

An export dropped in the inbox is imported, then moved to inbox/done/ (or inbox/failed/ with a .error file).

It stops cleanly on SIGTERM: between jobs it exits at once, and a Telegram pull in progress closes itself as
stopped (importers/telegram_api.py). When it starts and finds the last pull stopped midway, it asks for another,
which carries on from the last message each chat stored.

Each round first deletes the hidden copies of uploads that stopped midway (importers/inbox.py).

Between rounds it tidies profile pictures (photos.housekeep): those kept anywhere but where storage.photos says go,
and the S3 deletes that are due are tried.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import signal
import time
from datetime import datetime
from pathlib import Path


from . import config as cfg
from . import db, logs, photos, schedules
from .importers import export_archive, inbox as inbox_files, telegram_desktop, telegram_html
from .importers.common import recover_interrupted

log = logging.getLogger(__name__)
_stopping = False


def _find_export(folder: Path) -> tuple[str, Path] | None:
    """("json", result.json) or ("html", folder) for an export folder, else None."""
    jsons = sorted(folder.rglob("result.json"), key=lambda p: len(p.parts))
    if jsons:
        return "json", jsons[0]
    if telegram_html.chat_dirs(folder):
        return "html", folder
    return None


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def import_path(path: Path, c: cfg.Config, work: Path) -> dict:
    """Import one inbox entry: a JSON file, a zip, or an export folder (JSON or HTML)."""
    if path.suffix.lower() == ".zip":
        dest = work / path.stem
        shutil.rmtree(dest, ignore_errors=True)
        try:
            _kind, root = export_archive.extract_export(path, dest, int(c.get("import.max_extract_bytes") or 2 * 1024 ** 3))
            found = _find_export(root)
            if found is None:  # extract_export only returns folders that hold an export
                raise export_archive.ExportArchiveError("nothing to import after extracting the zip", "not_export")
            return _import_found(found, c)
        finally:
            shutil.rmtree(dest, ignore_errors=True)
    if path.is_dir():
        found = _find_export(path)
        if found is None:
            raise export_archive.ExportArchiveError(f"{path.name} holds no result.json or messages.html", "not_export")
        return _import_found(found, c)
    return _import_found(("json", path), c)


def _import_found(found: tuple[str, Path], c: cfg.Config) -> dict:
    kind, target = found
    with db.tx() as conn:
        if kind == "html":
            return telegram_html.import_dir(conn, target, c)
        return telegram_desktop.import_file(conn, target, c)


def _candidates(inbox: Path) -> list[Path]:
    out = []
    for p in sorted(inbox.iterdir()):
        if p.name.startswith(".") or p.name in ("done", "failed") or p.name.endswith(".part"):
            continue
        if p.is_file() and p.suffix.lower() in (".json", ".zip"):
            out.append(p)
        elif p.is_dir() and _find_export(p) is not None:
            out.append(p)
    return out


REFUSED = {"not_export": "not a Telegram export: no result.json or messages.html in it",
           "locked": "the zip is password-protected: make it again without a password",
           "damaged": "the zip can't be opened: it may be cut short or damaged",
           "too_big": "too big to unpack here (import.max_extract_bytes); copy the export folder into the inbox"}


def _record_refused(path: Path, e: Exception) -> None:
    """An export refused before it was read (not an export, a damaged or locked zip): list it with the imports,
    with why, so Chats and Status show it instead of the file quietly moving to inbox/failed."""
    from .importers.common import finish_import, start_import

    why = REFUSED.get(getattr(e, "reason", ""), str(e)[:200])
    source = "desktop_html" if path.is_dir() and telegram_html.chat_dirs(path) else "desktop_json"
    try:
        with db.tx() as conn:
            iid = start_import(conn, "telegram", source, path.name, None)
            finish_import(conn, iid, None, "failed", why)
    except Exception as e:
        log.error("could not record the refused import of %s: %s", path.name, logs.what(e))


def scan_inbox(c: cfg.Config) -> list[dict]:
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    for sub in ("done", "failed", ".extract"):
        (inbox / sub).mkdir(parents=True, exist_ok=True)
    inbox_files.clear_uploads(inbox)
    results = []
    for path in _candidates(inbox):
        # Wait until it has stopped growing (still being copied in).
        size = _size(path)
        time.sleep(2)
        if _size(path) != size:
            continue
        log.info("importing %s", path)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            res = import_path(path, c, inbox / ".extract")
            results.append(res)
            log.info("import result: %s", res)
            shutil.move(str(path), str(inbox / "done" / f"{stamp}-{path.name}"))
        except Exception as e:
            log.error("import of %s failed: %s\n%s", path.name, logs.what(e), logs.where(e))
            if isinstance(e, export_archive.ExportArchiveError):
                _record_refused(path, e)
            dest = inbox / "failed" / f"{stamp}-{path.name}"
            shutil.move(str(path), str(dest))
            # As in the log: a database error quotes the row it refused, and the note stays when the export is deleted
            Path(str(dest) + ".error").write_text(logs.what(e))
    return results


def run_api_pull(c: cfg.Config, started_by: str | None = None) -> dict:
    from .importers import telegram_api
    from .telegram_account import logged_in_session, signed_out_at

    with db.tx() as conn:
        if signed_out_at(conn) and logged_in_session(conn) is None:
            # Telegram signed tealeaves out: pulls pause until you log in again on the Import page.
            return {"status": "paused", "reason": "signed out of Telegram"}
        return asyncio.run(telegram_api.pull(conn, c, started_by=started_by))


def resume_wanted(conn) -> bool:
    """Whether the last Telegram pull stopped midway and should be picked up now rather than at the next
    scheduled run. Only when it kept something: a pull that stopped without storing a message may be the thing
    stopping the importer, and asking again would loop. Needs a logged-in session."""
    from .telegram_account import logged_in_session

    last = conn.execute(
        "SELECT status, error, messages_new FROM imports WHERE source = 'api' ORDER BY id DESC LIMIT 1").fetchone()
    if not last or last[0] != "failed" or not (last[1] or "").startswith("interrupted") or not last[2]:
        return False
    return logged_in_session(conn) is not None


def request_pull(conn, reason: str = "pull_now") -> str:
    """Ask the importer for a Telegram pull. reason is what Status says started it: pull_now (the button)
    or resume (carrying on after a restart)."""
    stamp = datetime.now().isoformat(timespec="milliseconds")  # two requests in one second stay two
    cfg.set_state(conn, "telegram_pull_reason", reason)
    cfg.set_state(conn, "telegram_pull_requested_at", stamp)
    return stamp


def pull_requested() -> tuple[str, str] | None:
    """A requested pull, not yet started, as (when, reason). Marks it started before returning it."""
    with db.tx() as conn:
        requested = cfg.get_state(conn, "telegram_pull_requested_at")
        if not requested or requested == cfg.get_state(conn, "telegram_pull_started_for"):
            return None
        cfg.set_state(conn, "telegram_pull_started_for", requested)
        return requested, cfg.get_state(conn, "telegram_pull_reason") or "pull_now"


def main() -> None:
    db.wait_for_db()
    db.migrate()
    with db.tx() as conn:
        for r in recover_interrupted(conn):
            log.warning("import %(import_id)s was interrupted; kept %(messages)s messages in %(chats)s chats "
                        "and queued their analysis", r)
    with db.tx() as conn:
        if resume_wanted(conn):
            log.info("the last Telegram pull stopped midway; resuming it (%s)", request_pull(conn, "resume"))
    signal.signal(signal.SIGTERM, _on_sigterm)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
    inbox_files.clear_extracted(Path(c.get("import.inbox_dir") or "/data/inbox"))
    tz = cfg.tz(c)
    schedule, next_pull = schedules.pull_schedule(c), _next_pull(c, tz)
    log.info("importer up; inbox %s; API pull %s (next %s)", c.get("import.inbox_dir"),
             "on" if c.get("import.platforms.telegram.api_pull") else "off", next_pull)
    while True:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
        if schedules.pull_schedule(c) != schedule:  # changed on the settings page
            schedule, next_pull = schedules.pull_schedule(c), _next_pull(c, tz)
            log.info("pull schedule is now %s (next %s)", schedule, next_pull)
        try:
            scan_inbox(c)
        except Exception as e:
            log.error("inbox scan failed: %s\n%s", logs.what(e), logs.where(e))
        if (requested := pull_requested()) is not None:
            _pull(c, f"Telegram API pull asked for ({requested[0]})", requested[1])
        if next_pull and datetime.now(tz) >= next_pull:
            if c.get("import.platforms.telegram.api_pull"):
                _pull(c, "nightly Telegram API pull", "schedule")
            next_pull = _next_pull(c, tz)
        _housekeep_photos(c)
        _idle(int(c.get("import.inbox_poll_seconds") or 60))


def _next_pull(c: cfg.Config, tz) -> datetime | None:
    """When the next nightly pull is due; None, said in the log, for a schedule that can't be read. Uploads and the
    pulls you ask for go on without one."""
    if (due := schedules.next_pull(c, datetime.now(tz))) is None:
        log.error("import.schedule is %s, which can't be read, so no pull runs by itself", schedules.pull_schedule(c))
    return due


def _housekeep_photos(c: cfg.Config) -> None:
    """Each round: pictures kept anywhere but where storage.photos says are deleted, and the S3 deletes that are due
    are tried (photos.housekeep, #270). Reads only, while there is nothing to do."""
    try:
        with db.tx() as conn:
            photos.housekeep(conn, c)
    except Exception as e:
        log.error("profile picture housekeeping failed: %s\n%s", logs.what(e), logs.where(e))


def _pull(c: cfg.Config, what: str, started_by: str | None = None) -> None:
    global _stopping
    if _stopping:  # a SIGTERM arrived during the inbox scan: don't start anything new
        raise SystemExit(0)
    try:
        res = run_api_pull(c, started_by)
        log.info("%s: %s", what, res)
        if res.get("status") == "stopped":  # the pull took the SIGTERM; finish stopping here
            _stopping = True
            raise SystemExit(0)
    except SystemExit:
        raise
    except Exception as e:
        log.error("Telegram API pull failed: %s\n%s", logs.what(e), logs.where(e))


def _on_sigterm(signum, frame) -> None:
    """docker stop: leave now if idle, else after the inbox file in hand (the pull handles its own)."""
    global _stopping
    _stopping = True
    if _idling:
        raise SystemExit(0)


_idling = False


def _idle(seconds: int) -> None:
    global _idling
    if _stopping:
        raise SystemExit(0)
    _idling = True
    try:
        time.sleep(seconds)
    finally:
        _idling = False
