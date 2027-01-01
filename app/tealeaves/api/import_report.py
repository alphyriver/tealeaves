"""One import in words, for its own page (#404): what it read, added, skipped and couldn't read, as it was counted when
the import ended (importers.common.ImportStats.report). A setting changed since doesn't change it."""
from __future__ import annotations

from datetime import date, datetime

from .. import own_accounts, people_actions
from ..privacy.forget import PREFIX

# Why a chat was skipped: (one, more than one, why, what decides it: its address and the words of the link)
SKIPPED = {
    "group_size": ("group over the size limit", "groups over the size limit", "More than {limit} people.",
                   "/settings/importing#group_limit", "Change the limit"),
    "channel": ("channel", "channels", "Left out of an export unless you ask for them.",
                "/settings/importing#also", "Import channels too"),
    "bot": ("chat with a bot", "chats with bots", "Left out of an export unless you ask for them.",
            "/settings/importing#also", "Import bots too"),
    "saved_messages": ("chat with yourself", "chats with yourself", "Saved Messages are left out of an export unless you "
                       "ask for them.", "/settings/importing#also", "Import Saved Messages too"),
    "excluded": ("chat kept out by you", "chats kept out by you", "Nothing is added to a chat you keep out.",
                 "/chats?show=out", "See the chats kept out"),
    "deleted": ("chat you deleted", "chats you deleted", "A chat you deleted here isn't stored again.",
                "/chats?show=out", "See the chats deleted"),
    "second_copy": ("group that is here from another account of yours", "groups that are here from another account of yours",
                    "Both accounts have the same messages, so a second copy would count them twice.", None, None),
    "forgotten": ("chat with or from someone you asked to forget", "chats with or from people you asked to forget",
                  "Nothing is stored about someone you asked to forget, or from an export of their account.", None, None),
}

# A pull never reads these kinds, whatever the setting for exports says.
NOT_BY_PULL = ("channel", "bot", "saved_messages")
PULL_WHY = ("A Telegram pull doesn't read these. An uploaded export can bring them in.", "/import#upload", "Upload an export")

# Content that isn't text, by the media types the importers store
UNREAD = {"photo": ("photo", "photos"), "voice_message": ("voice message", "voice messages"),
          "video_file": ("video", "videos"), "video_message": ("video message", "video messages"),
          "animation": ("GIF", "GIFs"), "sticker": ("sticker", "stickers"), "audio_file": ("audio file", "audio files"),
          "file": ("file", "files"), "poll": ("poll", "polls"), "location": ("location", "locations"),
          "contact": ("contact card", "contact cards")}
OTHER = ("other attachment", "other attachments")

KINDS = {"direct": ("one-to-one chat", "one-to-one chats"), "group": ("group", "groups"), "channel": ("channel", "channels"),
         "bot": ("chat with a bot", "chats with bots"), "saved": ("chat with yourself", "chats with yourself")}
SAME_NAME_ROWS = 8
CHAT_ROWS = 20


def _count(n: int, words: tuple) -> str:
    return f"{n:,} {words[0] if n == 1 else words[1]}"


def _list(parts: list[str]) -> str:
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _day(stamp: str | None, tz) -> str:
    d = datetime.fromisoformat(stamp).astimezone(tz) if stamp else None
    return f"{d:%-d %b %Y}" if d else ""


def _setting_day(value: str | None) -> str:
    """The start date that was set, or the setting as it stood: config.yaml takes a year alone too."""
    try:
        return f"{date.fromisoformat((value or '')[:10]):%-d %b %Y}"
    except ValueError:
        return value or ""


def view(conn, rep: dict | None, tz, pull: bool = False) -> dict | None:
    """The report as the page shows it, or None for an import without one. pull: it came from Telegram itself."""
    if not rep or "read" not in rep:  # kept before anything was counted, by one that hasn't ended or was stopped
        return None
    read, skipped, unread = rep.get("read") or {}, rep.get("skipped") or {}, rep.get("unread") or {}
    not_pulled, left_out = rep.get("not_pulled") or {}, rep.get("left_out") or {}
    chats, out = sum(read.values()), sum(skipped.values())
    first, last = _day(rep.get("first"), tz), _day(rep.get("last"), tz)
    kinds = [_count(read[kind], words) for kind, words in KINDS.items() if read.get(kind)]
    others: dict[tuple, int] = {}
    for kind, n in unread.items():
        others[UNREAD.get(kind, OTHER)] = others.get(UNREAD.get(kind, OTHER), 0) + n
    rows = []
    for why, n in sorted(skipped.items(), key=lambda x: (-x[1], x[0])):
        one, many, because, href, link = SKIPPED.get(why, ("other chat", "other chats", "", None, None))
        if pull and why in NOT_BY_PULL:
            because, href, link = PULL_WHY
        rows.append({"why": why, "what": _count(n, (one, many)), "because": because.format(limit=rep.get("group_limit")),
                     "href": href, "link": link})
    since = rep.get("history_from")
    return {"found": chats + out, "read": chats, "kinds": _list(kinds),
            "dates": first if first == last else f"{first} to {last}", "skipped": rows, "out": out,
            "off": not_pulled.get("off", 0),
            "gone": _list([_count(not_pulled[k], SKIPPED[k][:2]) for k in ("deleted", "forgotten") if not_pulled.get(k)]),
            "before": left_out.get("before", 0), "since": _setting_day(since),
            "forgotten": left_out.get("forgotten", 0),
            "someone_elses": rep.get("someone_elses", 0), "unsure": rep.get("unsure", 0), "beside": rep.get("beside", 0),
            "owner": rep.get("owner"), "guess": _guess(conn, rep.get("owner_guess")),
            "unread": [_count(n, words) for words, n in sorted(others.items(), key=lambda x: (-x[1], x[0]))],
            "same_name": _same_name(conn, rep.get("same_name") or [])}


def _guess(conn, guess: dict | None) -> dict | None:
    """Who was taken as you, with the title the chat that showed it has now: none once that chat is deleted.
    Nothing when that was someone you forgot since."""
    if not guess or guess["id"].startswith(PREFIX):
        return None
    row = conn.execute("SELECT title FROM chats WHERE platform = 'telegram' AND split_part(platform_chat_id, '@', 1) = %s "
                       "AND deleted_at IS NULL ORDER BY id LIMIT 1", (guess["chat"],)).fetchone()
    handle = own_accounts.handle(conn, guess["id"])
    return guess | {"handle": handle, "yours": guess["id"] in own_accounts.handles(conn), "number": guess["id"].removeprefix("user"), "title": row and row[0]}


def asked(conn, rep: dict | None) -> dict | None:
    """The question whether an import's sender is you, with your answer (#550). Also for one that was stopped."""
    q = own_accounts.question(conn, rep["asked"]) if rep and rep.get("asked") else None
    return q and q | {"in_group": bool(rep.get("asked_in_group"))}  # another import can ask about them in the other way


def chats_of(conn, iid: int) -> dict:
    """The chats an import added messages to that are still here: {"only": those that hold nothing else, "shared": those with
    messages from other imports, "more": how many aren't listed}. Until 0.14.0, someone else's chat with a contact of yours
    landed in yours."""
    rows = [{"id": i, "title": title, "messages": n, "others": others} for i, title, n, others in conn.execute(
        """SELECT ch.id, ch.title, count(*) FILTER (WHERE m.import_id = %(i)s),
                  count(*) FILTER (WHERE m.import_id IS DISTINCT FROM %(i)s)
           FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE ch.deleted_at IS NULL AND ch.id IN (SELECT chat_id FROM messages WHERE import_id = %(i)s)
           GROUP BY ch.id ORDER BY 3 DESC, ch.id""", {"i": iid})]
    return {"only": [r for r in rows if not r["others"]][:CHAT_ROWS], "shared": [r for r in rows if r["others"]][:CHAT_ROWS],
            "more": sum(max(0, sum(bool(r["others"]) == shared for r in rows) - CHAT_ROWS) for shared in (False, True))}


def _same_name(conn, groups: list[list[int]]) -> list[dict]:
    """The people the import couldn't tell apart who are still two: one line for each name, with everyone who has it. A
    pair that was merged, renamed or forgotten since is no longer listed."""
    ids = {i for group in groups for i in group}
    people = {pid: (name, n) for pid, name, n in conn.execute(
        """SELECT p.id, p.display_name, (SELECT count(*) FROM messages m WHERE m.sender_person_id = p.id)
           FROM persons p WHERE p.id = ANY(%s) AND p.forgotten_at IS NULL""", (list(ids),))} if ids else {}
    out = []
    for group in groups:
        by_name: dict[str, list[int]] = {}
        for i in group:
            if i in people:
                by_name.setdefault(people[i][0].casefold(), []).append(i)
        for same in by_name.values():
            if len(same) > 1:
                same.sort(key=lambda i: (-people[i][1], i))
                out.append({"name": people[same[0]][0], "ids": same[:people_actions.MOST],
                            "messages": [people[i][1] for i in same]})
    return sorted(out, key=lambda r: (r["name"].casefold(), r["ids"]))
