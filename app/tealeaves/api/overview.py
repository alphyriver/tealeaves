"""The Overview, the home page (#222): what waits for you, what changed for the people you track since your last
visit, one line about your chats and one about the system.

Each line about a person is tagged with how it was made: Counted (exact counts), Model, not checked (the local
model, not yet set against a second model), or Models agree / Models disagree (check_status), so a reading by a
model never passes for a count. Only counts and stand-in free page text are built here; no message text.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import check_status, db, eligible
from .. import telegram_account as tg

VISIT_GAP = timedelta(hours=1)   # a page opened again within this is the same visit: no write
FIRST_LOOK = timedelta(days=7)   # with no earlier visit to go by, "since" is this long ago
OLD_LOOP = timedelta(days=14)    # your own open loops older than this wait for you
USUAL_WEEKS = 12                 # a person's usual conversations a week, from the weeks before "since"
PEOPLE_ROWS = 12

TAGS = {"count": ("Counted", check_status.TAG_CLASS["descriptive"]),
        "unchecked": ("Model, not checked", check_status.TAG_CLASS["unchecked"]),
        "agree": ("Models agree", check_status.TAG_CLASS["agree"]),
        "disagree": ("Models disagree", check_status.TAG_CLASS["disagree"])}


def visit(conn, account_id: int | None, now: datetime) -> datetime | None:
    """When the previous visit was, for "since your last visit"; None when there is none to go by. Opening the page
    starts a visit when the last one is over an hour old: that is the only time it writes, so reloads, live checks
    and moving between pages write nothing."""
    if account_id is None:
        return None
    row = conn.execute("SELECT seen_at, seen_before FROM accounts WHERE id = %s", (account_id,)).fetchone()
    if row is None:
        return None
    seen, before = row
    if seen is None or now - seen > VISIT_GAP:
        conn.execute("UPDATE accounts SET seen_before = seen_at, seen_at = %s WHERE id = %s", (now, account_id))
        return seen
    return before


def last_visit(conn, account_id: int | None, now: datetime) -> datetime | None:
    """What visit() answers, for a page that isn't the Overview (#227): it never starts a visit, so what is new still
    waits on the Overview."""
    row = conn.execute("SELECT seen_at, seen_before FROM accounts WHERE id = %s", (account_id,)).fetchone()
    if row is None or row[0] is None:
        return None
    return row[0] if now - row[0] > VISIT_GAP else row[1]


def _status_tag(statuses: dict, keys: list[str]) -> tuple[str, str]:
    """The tag for a line made by the local model, from the stored statuses of the metrics it rests on."""
    got = [statuses.get(k, {}).get("status") for k in keys]
    if got and all(s == "agree" for s in got):
        return TAGS["agree"]
    if any(s == "disagree" for s in got):
        return TAGS["disagree"]
    return TAGS["unchecked"]


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def waiting(conn, c, now: datetime) -> list[dict]:
    """What waits for you, each with one action."""
    rows = []
    pending = conn.execute("SELECT count(*) FROM outbound_pending WHERE status = 'pending'").fetchone()[0]
    if pending:
        rows.append({"key": "approvals", "text": f"{_plural(pending, 'request')} to the outside model "
                     f"{'is' if pending == 1 else 'are'} waiting for your OK.",
                     "href": "/sharing#waiting", "action": "Review requests", "primary": True})
    old = conn.execute(
        """SELECT count(*) FROM findings f JOIN persons p ON p.id = f.person_id
           LEFT JOIN sessions s ON s.id = f.session_id
           WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.payload->>'owner' = 'me'
             AND coalesce(f.payload->>'status', 'open') = 'open' AND NOT p.excluded AND p.forgotten_at IS NULL
             AND coalesce(s.started_at, f.created_at) < %s""", (now - OLD_LOOP,)).fetchone()[0]
    if old:
        rows.append({"key": "loops", "text": f"{_plural(old, 'thing')} you said you would do "
                     f"{'is' if old == 1 else 'are'} older than two weeks.",
                     "href": "/you/owed", "action": "See what's left open", "primary": False})
    return rows


def new_chats(conn, c) -> int:
    """Chats Telegram listed that you haven't said yes or no to, when new chats are asked about."""
    if (c.get("import.platforms.telegram.selection") or "ask") != "ask":
        return 0
    return len(tg.waiting_new_chats(conn, int(c.get("filters.group_size_limit") or 50)))


def _changes(conn, since: datetime) -> list[dict]:
    """Each tracked person, by name, with what changed since then: "lines" for the page, each with its tag, and "off",
    how many conversations one to one they are away from their usual number for that long. A count line when they had
    conversations one to one, or none against a usual one a week or more; a line for new things left open; and a
    line when how they come across was read again."""
    me = db.me_person_id(conn)
    people = conn.execute(
        """SELECT id, display_name FROM persons WHERE tracked AND NOT excluded AND forgotten_at IS NULL
             AND id IS DISTINCT FROM %s ORDER BY lower(display_name)""", (me,)).fetchall()
    if not people:
        return []
    ids = [p[0] for p in people]
    talk = {pid: (new, usual) for pid, new, usual in conn.execute(
        f"""SELECT ch.counterpart_person_id,
                  count(*) FILTER (WHERE s.started_at >= %(since)s),
                  count(*) FILTER (WHERE s.started_at < %(since)s AND s.started_at >= %(back)s)
           FROM sessions s JOIN chats ch ON ch.id = s.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE ch.kind = 'direct' AND {eligible.CONVERSATION} AND ch.counterpart_person_id = ANY(%(ids)s)
             AND s.started_at >= %(back)s
           GROUP BY 1""", {"since": since, "back": since - timedelta(weeks=USUAL_WEEKS), "ids": ids})}
    loops = dict(conn.execute(
        """SELECT person_id, count(*) FROM findings WHERE kind = 'open_loop' AND superseded_by IS NULL
             AND created_at >= %s AND person_id = ANY(%s) GROUP BY 1""", (since, ids)).fetchall())
    reread = {r[0] for r in conn.execute(
        """SELECT DISTINCT person_id FROM findings WHERE kind = 'person_labels' AND superseded_by IS NULL
             AND created_at >= %s AND person_id = ANY(%s)""", (since, ids))}
    statuses = check_status.latest(conn)
    trait_keys = [key for key, _name, _top in check_status.checks.TRAIT_FIELDS]
    weeks = max((datetime.now(since.tzinfo) - since).days / 7, 0)
    out = []
    for pid, name in people:
        lines = []
        new, usual_n = talk.get(pid, (0, 0))
        usual = usual_n / USUAL_WEEKS
        usual_text = f"a usual {usual:.0f} a week" if usual >= 1 else "fewer than 1 a week usually"
        if new:
            lines.append({"tag": TAGS["count"],
                          "text": f"{_plural(new, 'new conversation')} one to one, against {usual_text}."})
        elif usual >= 1 and weeks >= 1:
            lines.append({"tag": TAGS["count"],
                          "text": f"No conversations one to one in that time, against {usual_text}."})
        if loops.get(pid):
            lines.append({"tag": _status_tag(statuses, ["open_loops"]),
                          "text": f"{_plural(loops[pid], 'new thing')} left open."})
        if pid in reread:
            lines.append({"tag": _status_tag(statuses, trait_keys),
                          "text": "How they come across was read again."})
        out.append({"pid": pid, "name": name, "lines": lines, "off": abs(new - usual * weeks) if lines else 0})
    return out


def since_visit(conn, since: datetime, limit: int = PEOPLE_ROWS) -> tuple[list[dict], int]:
    """(lines, tracked people): what changed for each tracked person since then, a line at a time with its tag."""
    people = _changes(conn, since)
    lines = [{"pid": p["pid"], "name": p["name"], **line} for p in people for line in p["lines"]]
    return lines[:limit], len(people)


def changed_most(conn, since: datetime, quieter: dict, last: dict, limit: int) -> list[dict]:
    """The tracked people whose chats changed most since then, for the top of People (#227): {"pid", "text", "tag"}.
    Whoever is much quieter than their own past year comes first (quieter: {person_id: that note}); then the people
    furthest from their usual number of conversations; then whoever has something new; then whoever you talked to last
    (last: {person_id: when}), so the list is full while you track enough people."""
    def talked(pid):
        return -last[pid].timestamp() if last.get(pid) else 0

    people = sorted(_changes(conn, since), key=lambda p: (
        p["pid"] not in quieter, -p["off"], not p["lines"], talked(p["pid"])))
    out = []
    for p in people[:limit]:
        line = ({"text": quieter[p["pid"]], "tag": TAGS["count"]} if p["pid"] in quieter
                else p["lines"][0] if p["lines"] else {"text": "Nothing new.", "tag": None})
        out.append({"pid": p["pid"], **line})
    return out


def by_person(lines: list[dict]) -> list[dict]:
    """The lines grouped under each person, in the order they came, so a name shows once."""
    out: list[dict] = []
    for line in lines:
        if not out or out[-1]["pid"] != line["pid"]:
            out.append({"pid": line["pid"], "name": line["name"], "lines": []})
        out[-1]["lines"].append({"text": line["text"], "tag": line["tag"]})
    return out


def chats_line(conn, tz) -> dict | None:
    """The latest finished import or pull, in one line."""
    row = conn.execute(
        """SELECT source, finished_at, messages_new, chats_total FROM imports
           WHERE status = 'done' AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
    if row is None:
        return None
    source, at, new, chats = row
    at = at.astimezone(tz)
    today = datetime.now(tz).date()
    when = f"at {at:%H:%M} today" if at.date() == today else f"on {at:%-d %b} at {at:%H:%M}"
    what = "The latest Telegram pull" if source == "api" else "The latest upload"
    where = f" from {_plural(chats, 'chat')}" if source == "api" and chats else ""
    return {"text": f"{what}, {when}, brought {_plural(new or 0, 'new message')}{where}."}


def system_line(conn) -> dict:
    """One line about the worker and its jobs, for the link to Status."""
    running, waiting_n, failed = conn.execute(
        """SELECT count(*) FILTER (WHERE status = 'running'), count(*) FILTER (WHERE status = 'pending'),
                  count(*) FILTER (WHERE status = 'failed' AND NOT EXISTS (
                      SELECT 1 FROM jobs d WHERE d.dedupe_key = f.dedupe_key AND d.id > f.id AND d.status = 'done'))
           FROM jobs f""").fetchone()
    if failed:
        return {"ok": False, "text": f"{_plural(failed, 'job')} failed and {'needs' if failed == 1 else 'need'} "
                                     f"a look."}
    if running:
        more = f", with {waiting_n:,} more waiting" if waiting_n else ""
        return {"ok": True, "text": f"The worker is running {_plural(running, 'job')}{more}."}
    if waiting_n:
        return {"ok": True, "text": f"{_plural(waiting_n, 'job')} {'is' if waiting_n == 1 else 'are'} waiting for "
                                    f"the worker."}
    return {"ok": True, "text": "Every job is done and the worker is idle."}


def build(conn, c, tz, since: datetime | None, now: datetime) -> dict:
    first = since is None
    since = since or now - FIRST_LOOK
    lines, tracked = since_visit(conn, since)
    return {"waiting": waiting(conn, c, now), "new_chats": new_chats(conn, c), "people": by_person(lines),
            "tracked": tracked, "since": since.astimezone(tz), "first": first,
            "chats": chats_line(conn, tz), "system": system_line(conn),
            "messages": conn.execute("SELECT count(*) FROM messages").fetchone()[0],
            "creds": tg.api_credentials() is not None}
