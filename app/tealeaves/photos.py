"""Profile pictures (#156): the small Telegram picture of each tracked or analysed person, and your own.

They are kept in person_photos and shown only on the web pages. Nothing here is imported by the MCP server, the work
tasks or anything that sends data out. The Telegram pull fetches them (importers/telegram_api.py); without one, a
page shows the initials from initials().

A picture is stored only for the people wanted() returns. Forget and excluding someone delete theirs at once, and
so does switching import.platforms.telegram.profile_pictures off for all of them; the next pull deletes the picture of
anyone else no longer wanted, such as someone you stopped tracking.
"""
from __future__ import annotations

from . import config as cfg
from . import db

SETTING = "import.platforms.telegram.profile_pictures"
MAX_BYTES = 64 * 1024
BROWSER_SECONDS = 24 * 3600  # how long a browser may keep a picture, also after Forget (docs/privacy.md)
# The types served, by their first bytes. Never SVG, which can carry a script.
_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))


def on(c: cfg.Config) -> bool:
    return bool(c.get(SETTING))


def sniff(data: bytes) -> str | None:
    """The picture's type from its first bytes, or None for anything but a JPEG or a PNG."""
    return next((mime for magic, mime in _MAGIC if data.startswith(magic)), None)


def initials(name: str | None) -> str:
    """Shown in place of a picture: the first letters of the first and last words, or ? for a name without letters."""
    letters = [next(ch for ch in word if ch.isalpha()) for word in (name or "").split()
               if any(ch.isalpha() for ch in word)]
    picked = letters[:1] + letters[1:][-1:]
    return "".join(ch.upper()[:1] for ch in picked) or "?"


def wanted(conn, c: cfg.Config) -> dict[str, int]:
    """{Telegram user id: person} for everyone whose picture is fetched: you, the people you track, and, when
    summaries are written for everyone (analysis.tracked_only_llm off), whoever you have a one-to-one chat with that
    is analysed. Never excluded or forgotten people, and nobody while pictures are off."""
    if not on(c):
        return {}
    return dict(conn.execute(
        """SELECT h.platform_user_id, p.id FROM handles h JOIN persons p ON p.id = h.person_id
           WHERE h.platform = 'telegram' AND p.forgotten_at IS NULL
             AND (p.id = %s OR (NOT p.excluded AND (p.tracked OR (%s AND EXISTS (
                   SELECT 1 FROM chats ch WHERE ch.counterpart_person_id = p.id AND ch.kind = 'direct'
                     AND ch.skipped_reason IS NULL AND NOT ch.excluded)))))
           ORDER BY h.id""",
        (db.me_person_id(conn), not c.get("analysis.tracked_only_llm", True))).fetchall())


def save(conn, pid: int, photo_id: int, data: bytes) -> bool:
    """Keep a person's picture in place of any earlier one. False, and nothing kept, for one that is too large or
    neither a JPEG nor a PNG. Someone forgotten or excluded since the pull began gets none: the lock waits for a
    Forget or an exclusion under way."""
    mime = sniff(data)
    if mime is None or len(data) > MAX_BYTES:
        return False
    conn.execute(
        """INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes)
           SELECT id, %s, %s, %s FROM persons
           WHERE id = %s AND forgotten_at IS NULL AND NOT excluded FOR SHARE
           ON CONFLICT (person_id) DO UPDATE SET telegram_photo_id = EXCLUDED.telegram_photo_id,
               mime = EXCLUDED.mime, bytes = EXCLUDED.bytes, fetched_at = now()""", (photo_id, mime, data, pid))
    return True


def delete(conn, pid: int) -> None:
    conn.execute("DELETE FROM person_photos WHERE person_id = %s", (pid,))


def keep_only(conn, pids) -> int:
    """Delete every picture but those of pids, and say how many went."""
    return conn.execute("DELETE FROM person_photos WHERE NOT person_id = ANY(%s)", (list(pids),)).rowcount


def move(conn, gone: int, keep: int) -> None:
    """When two people are merged: the kept person takes the other's picture if they have none."""
    conn.execute("""UPDATE person_photos SET person_id = %(k)s WHERE person_id = %(g)s
                      AND NOT EXISTS (SELECT 1 FROM person_photos WHERE person_id = %(k)s)""", {"k": keep, "g": gone})


def stored(conn, pids=None) -> dict[int, int]:
    """{person: Telegram photo id} for the people who have a picture, or for those of pids who do."""
    return dict(conn.execute("SELECT person_id, telegram_photo_id FROM person_photos WHERE %s::bigint[] IS NULL "
                             "OR person_id = ANY(%s)", (pids, pids)).fetchall())


def shown(conn, c: cfg.Config, pids) -> dict[int, int]:
    """stored() for a page: empty while pictures are off, so everyone gets initials."""
    return stored(conn, list(pids)) if on(c) else {}


def load(conn, pid: int) -> tuple[int, str, bytes] | None:
    """(Telegram photo id, type, image) for one person, or None."""
    return conn.execute("""SELECT f.telegram_photo_id, f.mime, f.bytes FROM person_photos f
                           JOIN persons p ON p.id = f.person_id
                           WHERE f.person_id = %s AND p.forgotten_at IS NULL""", (pid,)).fetchone()
