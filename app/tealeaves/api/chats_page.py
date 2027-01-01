"""Chats, the one list of chats (#223): every chat stored here together with every chat Telegram lists, each with how
far it is stored and what happens to it from now on: pulled each night, not pulled, or kept out.

A row is one chat, matched on its Telegram id, so an uploaded export and the pull of the same chat share it. Channels,
bots, Saved Messages and groups over the size limit are left out of analysis, so the list counts them in a line and
shows them only when asked."""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import chat_accounts, chats as chat_store
from .. import readiness, telegram_account as tg

# What can happen to a chat, as the forms send it: the pull's switch on or off, Keep out (chats.excluded), Include again.
CHOICES = ("night", "no", "out", "in")
MOST = 500  # chats the bar's buttons take at once
# The filters, in order. left is the chats never analysed, reached from the line under the list.
SHOWS = ("all", "night", "no", "out", "left")
LEFT_OUT_WHY = {"channel": "Channels aren't conversations with people, so they aren't analysed.",
                "bot": "Chats with bots aren't analysed.",
                "saved_messages": "Saved Messages are notes to yourself, so they aren't analysed.",
                chat_accounts.SECOND: "Another account of yours has this group too, and its copy counts. With both, each message would "
                                      "count twice."}
UP_TO_DATE = timedelta(minutes=5)  # Telegram's time for the last message and the stored one can differ a little


def shows(nightly: bool) -> dict[str, str]:
    """The filters' names. While nightly pulls are off, a chat is pulled when you press Pull now."""
    return {"all": "All", "night": "Pulled each night" if nightly else "Pulled when you ask", "no": "Not pulled",
            "out": "Kept out"}


def pulled_when(nightly: bool) -> str:
    return "Each night" if nightly else "When I ask"


def kind_name(kind: str, members: int | None) -> str:
    if kind == "direct":
        return "Direct"
    if kind == "group":
        return f"Group of {members}" if members else "Group"
    return {"channel": "Channel", "bot": "Bot", "saved": "Saved Messages"}[kind]


def latest(then: datetime | None, now: datetime) -> str:
    """How long ago a chat's newest message is, in words: Today, 2 days ago, Last month, Oct 2024."""
    if then is None:
        return ""
    days = (now.date() - then.date()).days
    if days < 2:
        return "Today" if days <= 0 else "Yesterday"
    if days < 7:
        return f"{days} days ago"
    if days < 28:
        return "Last week" if days < 14 else f"{days // 7} weeks ago"
    if (now.year - then.year) * 12 + now.month - then.month <= 1:
        return "Last month"
    return f"{then:%b}" if then.year == now.year else f"{then:%b %Y}"


def _day(d: datetime) -> str:
    return f"{d:%-d %b %Y}"


def _stored_state(api: bool, last: datetime, uploaded: datetime | None) -> str:
    """How a chat that isn't pulled came to be stored."""
    pulled = f"Telegram, up to {_day(last)}" if api else ""
    export = f"an export uploaded {uploaded:%-d %b}" if uploaded else ""
    return f"From {', and '.join(t for t in (pulled, export) if t)}." if pulled or export else f"Up to {_day(last)}."


def _state(row: dict, limit: int) -> tuple[str, str, str]:
    """(the state's key for its colour, the word, the line under it) for one row."""
    n, last, newest = row["messages"], row["last_stored"], row["newest"]
    if row["pull"] == "out":
        if row["forgotten"]:
            return "out", "Kept out", "Stays out while that person is forgotten."
        if row["deleted"]:
            return "out", "Deleted", (f"On {_day(row['deleted'])}. Nothing from it is stored, and no pull or upload "
                                      "brings it back.")
        return "out", "Kept out", (f"Its {n:,} message{'s stay' if n != 1 else ' stays'} stored but left out of "
                                   "analysis." if n else "No pull or upload brings it in.")
    if row["pull"] == "left":
        if row["left_for"] == chat_accounts.OTHER:
            whose = f"{row['owner']}'s account" if row["owner"] else "an account that isn't yours, as far as it shows"
            return "left", "Not yours", f"This is the chat as {whose} has it, so nothing here counts or reads it."
        return "left", "Left out", LEFT_OUT_WHY.get(row["left_for"]) or (f"More than {limit} people, so it isn't analysed. "
                                                                  "The limit is in Settings.")
    if row["now"]:
        return "partly", "Being pulled", "The pull running now is on this chat."
    if row["pull"] == "night":
        if not n:
            return "partly", "Not pulled yet", "Nothing stored yet; it comes with the next pull."
        if newest and last < newest - UP_TO_DATE:
            return "partly", "Partly pulled", f"Pulled up to {_day(last)}; the rest comes with the next pull."
        return "done", "Up to date", ""
    if n:
        return "done", "Stored", _stored_state(row["api"], last, row["uploaded"])
    return "none", "Not stored", ""


def one(conn, c, tz, chat_id: int) -> dict | None:
    """The row of one stored chat, without counting the messages of every other (#450)."""
    return next((r for r in rows(conn, c, tz, only=chat_id) if r["id"] == chat_id), None)


def rows(conn, c, tz, only: int | None = None) -> list[dict]:
    """Every chat, the ones with the most messages first, then the newest; deleted chats' nameless stubs last. pull is
    night, no, out or left. Only a chat Telegram lists has the switch; a chat left out or deleted can't be selected.
    only: of the stored chats, just this one."""
    limit = int(c.get("filters.group_size_limit") or 50)
    mode = c.get("import.platforms.telegram.selection") or "ask"
    running = conn.execute("SELECT current_chat FROM imports WHERE status = 'running' AND source = 'api' "
                           "ORDER BY id DESC LIMIT 1").fetchone()
    current = running[0] if running else None
    dialogs = {r[0]: r for r in conn.execute(
        """SELECT platform_chat_id, kind, title, member_count, last_message_at, include, exclude,
                  first_seen_at > now() - interval '7 days'
                    AND first_seen_at > (SELECT min(first_seen_at) FROM telegram_dialogs) + interval '1 hour'
           FROM telegram_dialogs""")}
    signed_in = chat_accounts.signed_in(conn)
    stored = conn.execute(
        f"""SELECT ch.id, ch.platform, split_part(ch.platform_chat_id, '@', 1), ch.platform_chat_id LIKE '%%@%%', ch.account, ch.shared_numbers, ch.kind, ch.title, ch.member_count, ch.size_confirm_needed,
                  ch.excluded, ch.skipped_reason, ch.deleted_at, coalesce(s.n, 0), s.last, coalesce(s.api, false),
                  s.uploaded, ch.counterpart_person_id, o.display_name,
                  CASE WHEN ch.created_at < (SELECT applied_at FROM schema_migrations WHERE name = '066_chats_by_account.sql') THEN 'before' ELSE 'unsaid' END,
                  ch.mixed AND ch.account IS NULL AND EXISTS (SELECT 1 FROM chats a WHERE a.platform = ch.platform AND a.account IS NOT NULL
                    AND a.deleted_at IS NULL AND split_part(a.platform_chat_id, '@', 1) = split_part(ch.platform_chat_id, '@', 1))
           FROM chats ch LEFT JOIN handles h ON h.id = ch.account LEFT JOIN persons o ON o.id = h.person_id LEFT JOIN (
               SELECT m.chat_id, count(*) AS n, max(m.sent_at) AS last, bool_or(i.source = 'api') AS api,
                      max(i.started_at) FILTER (WHERE i.source <> 'api') AS uploaded
               FROM messages m LEFT JOIN imports i ON i.id = m.import_id {'WHERE m.chat_id = %(only)s' if only is not None else ''}
               GROUP BY m.chat_id) s ON s.chat_id = ch.id
           {'WHERE ch.id = %(only)s' if only is not None else ''}""", {"only": only}).fetchall()

    def local(d):
        return d.astimezone(tz) if d else None

    def row(dialog, cid=None, pid=None, kind=None, title=None, members=None, confirm=False, excluded=False, reason=None,
            deleted=None, n=0, last=None, api=False, uploaded=None, person=None, owner=None,
            since=None, left_over=False) -> dict:
        pullable = on = new = False
        newest = None
        if dialog:
            _pid, d_kind, d_title, d_members, newest, include, exclude, new = dialog
            kind, members = kind or d_kind, members or d_members
            title = title if cid else d_title
            pullable = tg.pullable(d_kind, d_members, limit)
            on = pullable and tg.wanted(mode, pid, {pid} if include else set(), {pid} if exclude else set())
        left = bool(reason and (reason in (*chat_store.LEFT_OUT, *chat_accounts.APART) or reason.startswith("group_size>"))) or (
            cid is None and not pullable)
        gone = deleted is not None
        if kind == "saved" and not gone:
            title = title or "Saved Messages"
        pull = "out" if excluded or gone else "left" if left else "night" if on else "no"
        out = {"id": cid, "pid": pid, "key": f"c{cid}" if cid else f"t{pid}", "title": title,
               "owner": owner, "left_over": since if left_over and n > 0 else None, "left_for": reason or {"saved": "saved_messages"}.get(kind, kind),
               "kind": kind_name(kind, members), "members": members, "person": person, "messages": n,
               "last_stored": local(last), "newest": local(newest), "last": local(max(filter(None, (last, newest)), default=None)),
               "once": bool(uploaded and not api),  # only ever uploaded, so nothing newer comes by itself
               "api": api, "uploaded": local(uploaded), "deleted": local(deleted), "forgotten": reason == "forgotten",
               "confirm": confirm, "pull": pull, "pullable": pullable, "new": new and not gone,
               "now": bool(dialog and current == pid),
               "switch": pullable and pull in ("night", "no"), "pick": not gone and pull != "left"}
        out["state"], out["word"], out["note"] = _state(out, limit)
        return out

    out = []
    # As telegram_listed_chat() has it: the chat of the account you signed in with, or the one from before with that id
    mine = {r[0] for r in conn.execute("SELECT split_part(platform_chat_id, '@', 1) FROM chats WHERE account = %s", (signed_in,))}
    for cid, platform, pid, apart, account, shared, *rest in stored:
        listed = platform == "telegram" and (account is not None and account == signed_in or pid not in mine and not apart
                                             and (account is None or shared or signed_in is None))
        out.append(row(dialogs.pop(pid, None) if listed else None, cid, pid, *rest))
    out += [row(d, pid=pid) for pid, d in dialogs.items()]
    out.sort(key=lambda r: (r["deleted"] is not None, -r["messages"], -(r["last"].timestamp() if r["last"] else 0),
                            r["id"] or 0, r["pid"]))
    return out


def narrow(every: list[dict], show: str, q: str, keep: str = "") -> list[dict]:
    """The rows a filter and a search leave. All is every chat but the ones left out of analysis. keep is the row that
    was just changed: it stays in its place, though it may no longer fit the filter, so it can be changed back."""
    q = q.lower()
    return [r for r in every if r["key"] == keep or (r["pull"] != "left" if show == "all" else r["pull"] == show)
            and (not q or q in (r["title"] or "").lower())]


def said(row: dict | None, done: str, nightly: bool) -> str | None:
    """What a change to one chat did, for the line above the list."""
    if row is None or done not in CHOICES:
        return None
    name, n = row["title"] or "That chat", row["messages"]
    kept = f"Its {n:,} message{'s stay' if n != 1 else ' stays'} stored" if n else ""
    if done == "out":
        said = (f"Kept out {name}. {kept} but left out of analysis, and no pull or upload adds to it." if n
                else f"Kept out {name}. No pull or upload brings it in.")
        return f"{said} {readiness.figures('')}".rstrip()
    if done == "night":
        return f"{name} is pulled {'each night, ' if nightly else ''}from the next pull on."
    if done == "in":
        counts = " " + readiness.figures(f"Its {n:,} message{'s count' if n != 1 else ' counts'} from the next figures on.") if n else ""
        off = " It isn't pulled until you switch it on." if row["switch"] and row["pull"] == "no" else ""
        return f"{name} is included again.{counts}{off}"
    return f"{name} isn't pulled. {kept}." if n else f"{name} isn't pulled."


def said_many(done: str, n: int, nightly: bool, out: int = 0, fixed: int = 0, lost: int = 0) -> str:
    """What a change to several chats did: n are as asked now, and how many were left as they are, being kept out, not
    in Telegram's list, or gone."""
    chats, are = f"{n:,} chat{'s' if n != 1 else ''}", "are" if n != 1 else "is"
    did = {"night": f"{chats} {are} pulled {'each night, ' if nightly else ''}from the next pull on.",
           "no": f"{chats} {are}n't pulled. What is stored stays.",
           "out": f"{chats} {are} kept out. What is stored stays, left out of analysis, and no pull or upload adds to it.",
           "in": (f"{chats} {are} included again. {readiness.figures('')}" if readiness.demo() else
                  f"{chats} {are} included again, and count{'s' if n == 1 else ''} from the next figures on.")}[done]
    said = [did if n else "Nothing changed."]
    if n and done == "out" and readiness.figures(""):
        said.append(readiness.figures(""))
    if out:
        said.append(f"{out:,} {'is' if out == 1 else 'are'} kept out, so not pulled. Include {'it' if out == 1 else 'them'} "
                    "again first.")
    if fixed:
        said.append(f"{fixed:,} {'is' if fixed == 1 else 'are'}n't in Telegram's chat list, so can't be pulled.")
    if lost:
        said.append(f"{lost:,} {'is' if lost == 1 else 'are'} no longer here.")
    return " ".join(said)
