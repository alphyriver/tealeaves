"""Telegram Desktop export zips: take out only the chat data, never the media.

A zip of an export holds either a machine-readable JSON export (result.json) or an HTML export
(messages.html, messages2.html, ... per chat), plus photos, stickers and files. Only those chat files
are extracted; everything else stays in the zip, which is moved to inbox/done/ after the import.

Safety: member names are never used as paths as given. Each one is checked to be relative and free of
"..", and the bytes written are counted while copying, so a member that lies about its size (a zip
bomb) is cut off at max_bytes instead of filling the disk. The output goes to a ".part" folder that is
renamed only when complete, so the importer never sees half an export.
"""
from __future__ import annotations

import re
import shutil
import zipfile
import zlib
from pathlib import Path, PurePosixPath

JSON_NAME = "result.json"
HTML_PAGE = re.compile(r"^messages\d*\.html$")
CHUNK = 1 << 20


class ExportArchiveError(ValueError):
    """The zip is not a Telegram Desktop export this app can read, or it is unsafe to extract. reason says which, for
    the Import page: not_export, locked, damaged, too_big or other (#240)."""

    def __init__(self, message: str, reason: str = "other"):
        super().__init__(message)
        self.reason = reason


def _safe_parts(name: str) -> tuple[str, ...] | None:
    p = PurePosixPath(name.replace("\\", "/"))
    if not p.parts or p.is_absolute() or any(part in ("", "..") for part in p.parts) or ":" in p.parts[0]:
        return None
    return p.parts


def _choose(members: list[zipfile.ZipInfo]) -> tuple[str, list[tuple[zipfile.ZipInfo, tuple[str, ...]]]]:
    """Return ("json", [one result.json]) or ("html", [every messages*.html]), relative to their common root."""
    safe = [(m, parts) for m in members if not m.is_dir() and (parts := _safe_parts(m.filename))]
    jsons = sorted(((m, p) for m, p in safe if p[-1] == JSON_NAME), key=lambda mp: len(mp[1]))
    if jsons:
        return "json", [jsons[0]]
    pages = [(m, p) for m, p in safe if HTML_PAGE.match(p[-1])]
    if pages:
        return "html", pages
    raise ExportArchiveError(
        "no result.json or messages.html in this zip: is it a Telegram Desktop export?", "not_export")


def _strip_root(chosen: list[tuple[zipfile.ZipInfo, tuple[str, ...]]]) -> list[tuple[zipfile.ZipInfo, tuple[str, ...]]]:
    """Drop the folder every chosen file shares (ChatExport_2026-12-19/), keeping the rest of the layout."""
    dirs = [p[:-1] for _, p in chosen]
    common: tuple[str, ...] = dirs[0]
    for d in dirs[1:]:
        n = 0
        while n < min(len(common), len(d)) and common[n] == d[n]:
            n += 1
        common = common[:n]
    return [(m, p[len(common):]) for m, p in chosen]


def read_json(zip_path: Path, read):
    """read(the export's result.json, as a binary file) without taking it out of the zip; None for an HTML export."""
    with zipfile.ZipFile(zip_path) as zf:
        kind, chosen = _choose(zf.infolist())
        if kind != "json":
            return None
        with zf.open(chosen[0][0]) as f:
            return read(f)


def extract_export(zip_path: Path, dest: Path, max_bytes: int) -> tuple[str, Path]:
    """Extract the chat files of the export in zip_path into the new folder dest.

    Returns (kind, dest) with kind "json" or "html". Raises ExportArchiveError if the zip is not an
    export, is encrypted, or its chat files come to more than max_bytes.
    """
    if dest.exists():
        raise ExportArchiveError(f"{dest} already exists")
    part = dest.with_name(dest.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        raise ExportArchiveError(f"not a readable zip file: {e}", "damaged") from e
    with zf:
        kind, chosen = _choose(zf.infolist())
        if any(m.flag_bits & 0x1 for m, _ in chosen):
            raise ExportArchiveError("the zip is password-protected", "locked")
        declared = sum(m.file_size for m, _ in chosen)
        if declared > max_bytes:
            raise ExportArchiveError(
                f"the chat files in this zip come to {declared} bytes, over the limit of {max_bytes} "
                "(import.max_extract_bytes)", "too_big")
        written = 0
        try:
            for m, rel in _strip_root(chosen):
                out = part.joinpath(*rel)
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(m) as src, open(out, "wb") as dst:
                    while chunk := src.read(CHUNK):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ExportArchiveError(
                                f"the chat files in this zip expand past the limit of {max_bytes} bytes "
                                "(import.max_extract_bytes)", "too_big")
                        dst.write(chunk)
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:  # a chat file inside is damaged
            shutil.rmtree(part, ignore_errors=True)
            raise ExportArchiveError(f"a chat file in this zip is damaged: {e}", "damaged") from e
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
    part.rename(dest)
    return kind, dest
