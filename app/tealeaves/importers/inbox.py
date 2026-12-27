"""An upload's way into the inbox, and what a stopped one leaves there (#459).

The Import page writes an upload to a hidden file first, so that the importer never reads half an export or one that
wasn't checked. When the web app or the importer is stopped midway, that copy of the export would stay for good: the
importer skips it and no page shows it. So an upload holds a lock on its file for as long as it runs, which goes with the
process however it ends, and the importer deletes the files that nobody holds.
"""
from __future__ import annotations

import fcntl
import logging
import os
import re
import secrets
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from .. import logs

log = logging.getLogger(__name__)

UPLOAD = re.compile(r"^\.upload-\d{14}(-[0-9a-f]{8})?\.part$")  # a file; the last part is newer
PAGES = re.compile(r"^\.\d{8}-\d{6}-.*\.part$")  # the folder of an uploaded messages.html
SETTLED = 600  # seconds without a change before anything counts as left behind: an upload locks its file just after making it
UNLOCKABLE = 86400  # the same on a disk that knows no locks, where only its age can tell


@contextmanager
def uploading(inbox: Path) -> Iterator[tuple[Path, BinaryIO]]:
    """A new hidden file in the inbox for one upload, and the file to write it through, which holds the lock. What is
    still there at the end is deleted: the export was refused, or the disk is full. put() moves it on."""
    tmp = inbox / f".upload-{datetime.now():%Y%m%d%H%M%S}-{secrets.token_hex(4)}.part"  # two at once don't meet
    with open(tmp, "w+b") as f:
        try:
            _lock(f, fcntl.LOCK_EX)  # on some network disks a shared one would keep this very file from being written
            yield tmp, f
        finally:
            tmp.unlink(missing_ok=True)


def written(f: BinaryIO) -> None:
    """The upload is complete: from here its lock is shared, so that the check can read it on a disk where a lock keeps
    others out. Between the two locks its age protects it, as it was changed just now."""
    f.flush()
    _lock(f, fcntl.LOCK_UN)  # some network disks add the second lock to the first
    _lock(f, fcntl.LOCK_SH)


def put(inbox: Path, tmp: Path, f: BinaryIO, name: str) -> None:
    """Hand a checked upload to the importer, under the time and its own name."""
    os.utime(tmp)  # changed just now, so nobody takes it for a leftover without its lock
    f.close()
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    if not name.lower().endswith(".html"):
        tmp.rename(inbox / f"{stamp}-{name}")
        return
    folder = inbox / f".{stamp}-{Path(name).stem}.part"  # an HTML export is read as a folder of messages*.html pages
    folder.mkdir()
    try:
        tmp.rename(folder / "messages.html")
        folder.rename(inbox / f"{stamp}-{Path(name).stem}")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _lock(f: BinaryIO, how: int) -> bool | None:
    """Whether f could be locked. None on a disk that knows no locks."""
    try:
        fcntl.flock(f, how | fcntl.LOCK_NB)
        return True
    except (BlockingIOError, PermissionError):  # some network disks refuse a file that another holds with the second
        return False
    except OSError:
        return None


def _left(path: Path, now: float) -> bool:
    """Whether nobody is at work on this upload any more."""
    page = path / "messages.html" if path.is_dir() else path
    age = now - path.lstat().st_mtime
    if age < SETTLED:
        return False
    if not page.exists():  # ours only when it is empty
        return not any(path.iterdir())
    with open(page, "r+b") as f:  # to write, which some network disks want for a lock; nothing is written
        locked = _lock(f, fcntl.LOCK_EX)
    return bool(locked) or locked is None and age >= UNLOCKABLE


_warned: set[str] = set()  # leftovers that couldn't be deleted, so the log says it once and not every minute


def clear_uploads(inbox: Path) -> int:
    """Delete the hidden copies that stopped uploads left in the inbox. Returns how many."""
    n = 0
    now = time.time()
    for path in list(inbox.iterdir()) if inbox.is_dir() else []:
        try:
            if path.is_symlink() or not (PAGES if path.is_dir() else UPLOAD).match(path.name) or not _left(path, now):
                continue
            shutil.rmtree(path) if path.is_dir() else path.unlink()
            n += 1
        except FileNotFoundError:  # it was done just now
            continue
        except OSError as e:
            if path.name not in _warned:
                _warned.add(path.name)
                log.warning("an upload that stopped midway can't be deleted from the inbox: %s", logs.what(e))
    if n:
        log.info("deleted %s upload%s that stopped midway from the inbox", n, "" if n == 1 else "s")
    return n


def clear_extracted(inbox: Path) -> None:
    """Delete what an import that was stopped midway had taken out of its zip. Only as the importer starts, since only it
    unpacks there; the zip itself is still in the inbox and is read again."""
    try:
        left = list((inbox / ".extract").iterdir())
    except FileNotFoundError:
        return
    except OSError as e:  # the scan of the inbox will say so too; pulls go on without it
        log.warning("what a stopped import unpacked can't be looked at: %s", logs.what(e))
        return
    for path in left:
        try:
            shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
        except OSError as e:
            log.warning("what a stopped import unpacked can't be deleted: %s", logs.what(e))
