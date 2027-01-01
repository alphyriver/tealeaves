"""Importer service: watches the inbox folder for Telegram Desktop exports (result.json, an export folder
in JSON or HTML format, or a .zip of either) and, only if you turned it on,
runs the nightly Telegram API pull on its schedule.

An export dropped in the inbox is imported, then moved to inbox/done/ (or inbox/failed/ with a .error file). They are
read in the order they arrived. One that can't be moved stays, and isn't read again unless it changes: only the move is
tried again each round (until a restart, which reads it once more). One written over while it is read isn't moved, but
read again.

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
import os
import shutil
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


from . import config as cfg
from . import db, logs, photos, reminder, schedules, who_sent
from .importers import export_archive, inbox as inbox_files, telegram_desktop, telegram_html
from .importers.common import recover_interrupted
from .privacy import id_key, own_names

log = logging.getLogger(__name__)
_stopping = False
OWN_NAMES_READ = "own_names_read"  # in app state: the exports in done/ were looked at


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


def import_path(path: Path, c: cfg.Config, work: Path, then=None) -> dict:
    """Import one inbox entry: a JSON file, a zip, or an export folder (JSON or HTML). then: do that with it instead, given what
    _find_export says and the settings."""
    then = then or _import_found
    if path.suffix.lower() == ".zip":
        dest = work / inbox_files.fit(path.stem, room=inbox_files.NAME_MAX - len(".part"))  # unpacked in <dest>.part
        shutil.rmtree(dest, ignore_errors=True)
        try:
            _kind, root = export_archive.extract_export(path, dest, int(c.get("import.max_extract_bytes") or 2 * 1024 ** 3))
            found = _find_export(root)
            if found is None:  # extract_export only returns folders that hold an export
                raise export_archive.ExportArchiveError("nothing to import after extracting the zip", "not_export")
            return then(found, c)
        finally:
            shutil.rmtree(dest, ignore_errors=True)
    if path.is_dir():
        found = _find_export(path)
        if found is None:
            raise export_archive.ExportArchiveError(f"{path.name} holds no result.json or messages.html", "not_export")
        return then(found, c)
    return then(("json", path), c)


def _import_found(found: tuple[str, Path], c: cfg.Config) -> dict:
    kind, target = found
    with db.tx() as conn:
        if kind == "html":
            return telegram_html.import_dir(conn, target, c)
        return telegram_desktop.import_file(conn, target, c)


def _candidates(inbox: Path) -> list[Path]:
    """The exports waiting in the inbox, in the order they arrived: when each was last written, renamed or linked there
    (ctime), not the time inside a copied file, which a copy can keep. Ties go by name, result before result-2."""
    out = []
    for p in inbox.iterdir():
        if p.name.startswith(".") or p.name in ("done", "failed") or p.name.endswith(".part"):
            continue
        try:
            if p.is_file() and p.suffix.lower() in (".json", ".zip") or p.is_dir() and _find_export(p) is not None:
                out.append((_arrived(p), p.stem, p.suffix, p))
        except OSError as e:  # gone just now, or not to be looked at: the others are read all the same
            log.warning("%s in the inbox can't be looked at: %s", _called(p), logs.what(e))
    return [p for *_, p in sorted(out)]


def _called(path: Path) -> str:
    """An export as the log names it, by what it is and when it arrived: its own name can be a chat's (#585)."""
    try:
        what = "folder" if path.is_dir() else "zip" if path.suffix.lower() == ".zip" else "JSON file"
        return f"the {what} that arrived {datetime.fromtimestamp(path.lstat().st_ctime):%Y-%m-%d %H:%M:%S}"
    except OSError:
        return "an export that is gone or can't be looked at"


def _arrived(path: Path) -> int:
    return path.lstat().st_ctime_ns


REFUSED = {"not_export": "not a Telegram export: no result.json or messages.html in it",
           "locked": "the zip is password-protected: make it again without a password",
           "damaged": "the zip can't be opened: it may be cut short or damaged",
           "too_big": "too big to unpack here (import.max_extract_bytes); copy the export folder into the inbox"}


def _record_refused(path: Path, e: Exception) -> None:
    """An export refused before it was read (not an export, a damaged or locked zip): list it with the imports,
    with why, so Chats and Status show it instead of the file quietly moving to inbox/failed."""
    from .importers.common import finish_import, start_import

    why = REFUSED.get(getattr(e, "reason", ""), str(e)[:200])
    try:
        source = "desktop_html" if path.is_dir() and telegram_html.chat_dirs(path) else "desktop_json"
        with db.tx() as conn:
            iid = start_import(conn, "telegram", source, path.name, None)
            finish_import(conn, iid, None, "failed", why)
    except Exception as e:
        log.error("could not record the refused import of %s: %s", _called(path), logs.what(e))


@dataclass
class _Waiting:
    """An export that has been read and is on its way to done/ or failed/."""
    sub: str  # done or failed
    name: str  # what it is to be called there, before it is cut to fit
    note: str | None = None  # why it failed, for the .error file
    seen: tuple = ()  # what it looked like when it was read
    copied: bool = False  # it is there already, on another disk, but couldn't be removed from the inbox


_stuck: dict[Path, _Waiting] = {}  # read, but still in the inbox: not to be read again


def _signature(path: Path) -> tuple:
    """Changes when the entry is replaced or written to."""
    try:
        files = [p.stat() for p in path.rglob("*") if p.is_file()] if path.is_dir() else [path.stat()]
        return path.lstat().st_ino, sum(s.st_size for s in files), max((s.st_mtime_ns for s in files), default=0)
    except OSError:
        return ()


def _write_note(dest: Path, note: str | None) -> None:
    if note is None:
        return
    try:
        Path(str(dest) + inbox_files.NOTE).write_text(note)
    except OSError as e:  # the list of imports says why too
        log.warning("the note beside %s can't be written: %s", _called(dest), logs.what(e))


def _move_on(path: Path, inbox: Path, w: _Waiting) -> None:
    """Move a read export to done/ or failed/. Where that fails, it is remembered, said once in the log."""
    try:
        dest = inbox_files.set_aside(path, inbox / w.sub, w.name, lambda: _signature(path) == w.seen)
        _write_note(dest, w.note)
    except inbox_files.Changed:
        log.info("%s changed while it was read, so it is read again", _called(path))
    except inbox_files.NotRemoved as e:
        _write_note(e.dest, w.note)
        log.error("%s is in %s/ now but can't be removed from the inbox (%s): delete it there yourself. It isn't read "
                  "again unless it changes", _called(path), w.sub, logs.what(e.__cause__))
        w.copied = True
        if path.is_dir():  # part of it may be gone
            w.seen = _signature(path)
        _stuck[path] = w
        return
    except Exception as e:  # whatever it is: an entry that was read and is still here must not be read every round
        if path not in _stuck:
            log.error("%s was read but can't be moved to %s/: %s. It isn't read again unless it changes; the move is "
                      "tried again each round", _called(path), w.sub, getattr(e, "strerror", None) or logs.what(e))
        _stuck[path] = w
        return
    _stuck.pop(path, None)


def _take(path: Path, inbox: Path, c: cfg.Config) -> dict | None:
    """Import one entry and move it on. Returns the import's result, or None where there is none. Raises id_key.CantTell, and
    leaves the entry where it is, when it can't be told who was forgotten."""
    if (w := _stuck.get(path)) is not None and w.seen == _signature(path):
        if not w.copied:
            _move_on(path, inbox, w)
        return None
    # Wait until it has stopped growing (still being copied in).
    size = _size(path)
    time.sleep(2)
    if _size(path) != size:
        return None
    _stuck.pop(path, None)  # changed since it couldn't be moved: it is read afresh
    log.info("importing %s", _called(path))
    w = _Waiting("done", f"{datetime.now():%Y%m%d-%H%M%S}-{path.name}", seen=_signature(path))  # before it is read
    res = None
    try:
        res = import_path(path, c, inbox / ".extract")
        log.info("import result: %s", res)
    except id_key.CantTell:
        raise
    except Exception as e:
        log.error("import of %s failed: %s\n%s", _called(path), logs.what(e), logs.where(e))
        if isinstance(e, export_archive.ExportArchiveError):
            _record_refused(path, e)
        # As in the log: a database error quotes the row it refused, and the note stays when the export is deleted
        w.sub, w.note = "failed", logs.what(e)
    _move_on(path, inbox, w)
    return res


def names_in_read_exports(conn, inbox: Path) -> None:
    """Once: your name from the exports that were read before it was kept (#548), as far as they are still in done/. Only
    the start of each is read. When the folder or a file couldn't be opened, all are looked at again at the next start; one
    that is no export, or is damaged, won't get better."""
    if cfg.get_state(conn, OWN_NAMES_READ) or id_key.trouble(conn) is not None:  # or one could be of someone you forgot
        return
    try:
        paths = sorted((inbox / "done").iterdir())
    except OSError as e:
        if not (isinstance(e, FileNotFoundError) and inbox.is_dir()):   # a new inbox has no done/ yet, and nothing in it
            log.warning("the exports in done/ can't be looked at for your name: %s", logs.what(e))
        return
    all_opened, infos = True, []
    for path in paths:
        try:
            if path.is_dir():
                os.listdir(path)  # an error here; looking for the export in it would find none
            if path.suffix.lower() == ".zip":
                info = export_archive.read_json(path, telegram_desktop.account_information)
            else:
                found = _find_export(path) if path.is_dir() else ("json", path) if path.suffix.lower() == ".json" else None
                if found is None or found[0] != "json":
                    continue
                with open(found[1], "rb") as f:
                    info = telegram_desktop.account_information(f)
        except Exception as e:  # one that can't be read is no reason not to start
            log.warning("an export in done/ can't be looked at for your name: %s", logs.what(e))
            all_opened = all_opened and not isinstance(e, OSError)
            continue
        infos.append(info)
    for info in infos:  # after the last file, as nobody can be forgotten from the first name on
        own_names.keep_from_export(conn, info)
    if all_opened:
        cfg.set_state(conn, OWN_NAMES_READ, True)


def read_again(c: cfg.Config) -> None:
    """Read the exports in done/ again, where you asked for it, to find out which account of yours sent the messages from before
    0.14.0 (who_sent.py). One that a restart stopped starts anew, but not one that the importer didn't survive, such as one that
    took a minute to open a file while Docker waited for it to stop."""
    with db.tx() as conn:
        if not who_sent.waits(conn):
            return
        if who_sent.state(conn).get("began"):
            who_sent.note(conn, done=who_sent.now(), failed=True)
            log.error("the exports in done/ weren't read again to the end, as the importer was stopped hard. Was there enough memory for the largest one?")
            return
        who_sent.note(conn, began=who_sent.now())
    inbox, files, unreadable = Path(c.get("import.inbox_dir") or "/data/inbox"), 0, 0
    with db.tx() as conn:
        reading = who_sent.Reading(conn)

        def stop_if_asked() -> None:
            """A restart: what was read is kept, and the next start begins anew."""
            if _stopping:
                who_sent.note(conn, began=None)
                conn.commit()
                raise SystemExit(0)

        def look(found: tuple[str, Path], c: cfg.Config) -> None:
            for chat in (telegram_html if found[0] == "html" else telegram_desktop).parsed(found[1], c):
                stop_if_asked()  # a large file takes longer than Docker waits for a stop (stop_grace_period)
                reading.read(chat)
        for path in sorted((inbox / "done").iterdir()) if (inbox / "done").is_dir() else []:
            stop_if_asked()
            if not (path.is_dir() and _find_export(path) or path.is_file() and path.suffix.lower() in (".json", ".zip")):
                continue
            files += 1
            try:
                import_path(path, c, inbox / ".extract", look)
            except Exception as e:  # the others are read all the same
                conn.rollback()
                unreadable += 1
                log.warning("%s in done/ can't be read again: %s", _called(path), logs.what(e))
        who_sent.note(conn, done=who_sent.now(), files=files, unreadable=unreadable, found=reading.found)
    log.info("read %d exports again: they say who sent %d older messages of yours", files, reading.found)


def scan_inbox(c: cfg.Config) -> list[dict]:
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    for sub in ("done", "failed", ".extract"):
        (inbox / sub).mkdir(parents=True, exist_ok=True)
    inbox_files.clear_uploads(inbox)
    for path in [p for p in _stuck if not os.path.lexists(p)]:  # someone else moved or deleted it
        del _stuck[path]
    results = []
    for path in _candidates(inbox):
        try:
            if (res := _take(path, inbox, c)) is not None:
                results.append(res)
        except id_key.CantTell as e:  # it waits with the ones after it, and is read from its start then
            log.warning("%s waits in the inbox: %s", _called(path), e)
            break
        except Exception as e:  # one entry never stops the ones after it
            log.error("%s in the inbox couldn't be handled: %s\n%s", _called(path), logs.what(e), logs.where(e))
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
    stop = threading.Event()  # ends the reminder's thread with this one
    try:
        _main(stop)
    finally:
        stop.set()


def _main(stop: threading.Event) -> None:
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
        names_in_read_exports(conn, Path(c.get("import.inbox_dir") or "/data/inbox"))
    inbox_files.clear_extracted(Path(c.get("import.inbox_dir") or "/data/inbox"))
    threading.Thread(target=reminder.run, args=(stop,), name="reminder", daemon=True).start()  # an import can take hours (#593)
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
        if _forgotten_cant_be_told(c):  # exports, a pull that was asked for and the nightly one wait until their key is back (#596)
            _housekeep_photos(c)
            _idle(int(c.get("import.inbox_poll_seconds") or 60))
            continue
        if c.unread:  # exports, a pull that was asked for and the nightly one wait until it is corrected (#639, #640)
            _housekeep_photos(c)
            _idle(int(c.get("import.inbox_poll_seconds") or 60))
            continue
        try:
            scan_inbox(c)
        except Exception as e:
            log.error("inbox scan failed: %s\n%s", logs.what(e), logs.where(e))
        try:
            read_again(c)
        except Exception as e:
            log.error("the exports in done/ couldn't be read again: %s\n%s", logs.what(e), logs.where(e))
            with db.tx() as conn:  # not each round
                who_sent.note(conn, done=who_sent.now(), failed=True)
        if (requested := pull_requested()) is not None and not _pull(c, f"Telegram API pull asked for ({requested[0]})", requested[1]):
            with db.tx() as conn:
                cfg.set_state(conn, "telegram_pull_started_for", None)
        if next_pull and datetime.now(tz) >= next_pull:
            if not c.get("import.platforms.telegram.api_pull") or _pull(c, "nightly Telegram API pull", "schedule"):
                next_pull = _next_pull(c, tz)
        _housekeep_photos(c)
        _idle(int(c.get("import.inbox_poll_seconds") or 60))


def _forgotten_cant_be_told(c: cfg.Config) -> bool:
    """Whether nothing may be imported, as tealeaves can't tell who you forgot (privacy/id_key.py). Looked at each round, so
    that what waits goes on by itself once it can."""
    with db.tx() as conn:
        return id_key.note_paused(conn, int(c.get("import.inbox_poll_seconds") or 60)) is not None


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


def _pull(c: cfg.Config, what: str, started_by: str | None = None) -> bool:
    """Whether the pull is over, one way or another. Not when it can't be told who was forgotten: then it is still to come."""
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
    except id_key.CantTell as e:
        log.warning("%s waits: %s", what, e)
        return False
    except Exception as e:
        log.error("Telegram API pull failed: %s\n%s", logs.what(e), logs.where(e))
    return True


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
