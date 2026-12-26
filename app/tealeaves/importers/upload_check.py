"""Checks made on an uploaded export before it goes into the inbox (#56), so the Add chats page can say at once
what is wrong with a file instead of leaving it to fail later out of sight.

check() answers one of: ok, not_export (not a Telegram Desktop export), bad_zip, or duplicate with the date
the same export was imported. Only cheap checks: the start of a JSON file, the list of names in a zip, and a
hash of result.json (the same hash the importer uses to spot a repeat).
"""
from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

from .export_archive import ExportArchiveError, _choose

JSON_HEAD = 1 << 20
_EXPORT_KEYS = re.compile(rb'"(chats|messages|personal_information)"\s*:')
_HTML_MARK = re.compile(rb'class="(history|page_body|message )|<title>Exported Data</title>', re.I)


def _sha256_stream(f) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()


def _imported_on(conn, file_hash: str):
    row = conn.execute("SELECT finished_at FROM imports WHERE file_hash = %s AND status = 'done' ORDER BY id LIMIT 1",
                       (file_hash,)).fetchone()
    return row[0] if row else None


def check(conn, path: Path, suffix: str) -> tuple[str, object]:
    """(verdict, detail). detail is the earlier import's time for duplicate, else None."""
    if suffix == ".json":
        with open(path, "rb") as f:
            if not _EXPORT_KEYS.search(f.read(JSON_HEAD)):
                return "not_export", None
            f.seek(0)
            when = _imported_on(conn, _sha256_stream(f))
        return ("duplicate", when) if when else ("ok", None)
    if suffix == ".html":
        with open(path, "rb") as f:
            return ("ok", None) if _HTML_MARK.search(f.read(JSON_HEAD)) else ("not_export", None)
    if suffix == ".zip":
        if not zipfile.is_zipfile(path):
            return "bad_zip", None
        with zipfile.ZipFile(path) as zf:
            try:
                kind, chosen = _choose(zf.infolist())
            except ExportArchiveError:
                return "not_export", None
            if kind == "json" and not chosen[0][0].flag_bits & 0x1:
                with zf.open(chosen[0][0]) as member:
                    when = _imported_on(conn, _sha256_stream(member))
                if when:
                    return "duplicate", when
        return "ok", None
    return "not_export", None
