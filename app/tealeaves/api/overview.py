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
from . import figures

VISIT_GAP = timedelta(hours=1)   # a page opened again within this is the same visit: no write
FIRST_LOOK = timedelta(days=7)   # with no earlier visit to go by, "since" is this long ago
OLD_LOOP = timedelta(days=14)    # something you offered longer ago than this waits for you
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
                     "href": "/requests#waiting", "action": "Review requests", "primary": True})
    old = conn.execute(
        f"""SELECT count(*) {figures.OPEN_LOOPS} AND {figures.FOLLOW_UP_GROUP} = 'offered'
             AND coalesce(s.started_at, f.created_at) < %s""", (now - OLD_LOOP,)).fetchone()[0]
    if old:
        rows.append({"key": "loops", "text": f"{_plural(old, 'thing')} you may have offered to do "
                     f"{'is' if old == 1 else 'are'} more than two weeks old.",
                     "href": "/you/follow-ups?show=offered", "action": "See your follow-ups", "primary": False})
    return rows


def new_chats(conn, c) -> int:
    """Chats Telegram listed that you haven't said yes or no to, when new chats are asked about."""
    if (c.get("import.platforms.telegram.selection") or "ask") != "ask":
        return 0
    return len(tg.waiting_new_chats(conn, int(c.get("filters.group_size_limit") or 50)))


def _open_now(mine: int, theirs: int) -> str:
    """What is open with someone, by who follows it up; empty when nothing is."""
    if mine and theirs:
        return f"Currently open: {_plural(mine, 'thing')} for you to follow up and {theirs:,} for them."
    if mine or theirs:
        return f"Currently open: {_plural(mine or theirs, 'thing')} for {'you' if mine else 'them'} to follow up."
    return ""


def _changes(conn, since: datetime) -> list[dict]:
    """Each tracked person, by name, with what changed since then: "lines" for the page, each with its tag, and "off",
    how many conversations one to one they are away from their usual number for that long. A count line when they had
    conversations one to one, or none against a usual one a week or more; with new conversations, a line for what is
    open now; and a line when there is a new reading of how they come across.

    Follow-ups are stored again on every run, so nothing here can tell a new one from an old one (#279)."""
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
    loops = {pid: (mine, theirs) for pid, mine, theirs in conn.execute(
        f"""SELECT f.person_id, count(*) FILTER (WHERE f.payload->>'owner' = 'me'),
                   count(*) FILTER (WHERE f.payload->>'owner' = 'them')
            {figures.OPEN_LOOPS} AND f.person_id = ANY(%s) GROUP BY 1""", (ids,))}
    reread = {r[0] for r in conn.execute(
        """SELECT DISTINCT person_id FROM findings WHERE kind = 'label' AND superseded_by IS NULL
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
        open_now = _open_now(*loops.get(pid, (0, 0)))
        if new and open_now:
            lines.append({"tag": _status_tag(statuses, ["open_loops"]), "text": open_now})
        if pid in reread:
            lines.append({"tag": _status_tag(statuses, trait_keys),
                          "text": "There is a new reading of how they come across."})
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


def budget_resets(now: datetime) -> str:
    """The day the monthly outside model budget starts again."""
    return f"{(now.replace(day=1) + timedelta(days=32)).replace(day=1):%-d %b}"


def system_line(conn, now: datetime, budget: int) -> dict:
    """One line about the worker and its jobs, for the link to Status. Jobs for the outside model that wait for your
    OK, its budget or the privacy checks are said too, with what they wait for and what to do (#279). budget: the
    outside model's tokens a month, 0 for no limit; a job that needs more than all of it waits until it is raised."""
    line = {**_worker_line(conn), "links": []}
    held = dict(conn.execute("""SELECT CASE WHEN budget_tokens > %s AND status = 'waiting_budget' THEN 'too_large'
                                            ELSE status END, count(*) FROM jobs
                                WHERE status IN ('awaiting_approval', 'waiting_budget', 'waiting_gate')
                                GROUP BY 1""", (budget,)).fetchall())
    if not budget:  # no limit any more: the worker lets them go within a minute
        held = {k: n for k, n in held.items() if k not in ("waiting_budget", "too_large")}
    approval = held.pop("awaiting_approval", 0)
    if (held or approval) and not line["busy"]:
        line["text"] = "The worker is idle."
    if approval:
        line["text"] += f" {_plural(approval, 'job')} {'waits' if approval == 1 else 'wait'} for your OK."
    if n := held.get("waiting_budget"):
        line["text"] += (f" {_plural(n, 'job')} {'is' if n == 1 else 'are'} waiting for the outside model budget and "
                         f"can go when it resets on {budget_resets(now)}, or once you raise it.")
    if n := held.get("too_large"):
        line["text"] += (f" {_plural(n, 'job')} {'needs' if n == 1 else 'need'} more than the whole outside model "
                         f"budget, so {'it waits' if n == 1 else 'they wait'} until you raise it.")
    if held.get("waiting_budget") or held.get("too_large"):
        line["links"].append(("/settings/sharing#budget", "Raise the budget"))
    if n := held.get("waiting_gate"):
        line["text"] += (f" {_plural(n, 'job')} for the outside model {'is' if n == 1 else 'are'} waiting until every "
                         f"privacy check passes.")
        line["links"].append(("/requests/checks", "See the checks"))
    return line


def _worker_line(conn) -> dict:
    running, waiting_n, failed = conn.execute(
        """SELECT count(*) FILTER (WHERE status = 'running'), count(*) FILTER (WHERE status = 'pending'),
                  count(*) FILTER (WHERE status = 'failed' AND NOT EXISTS (
                      SELECT 1 FROM jobs d WHERE d.dedupe_key = f.dedupe_key AND d.id > f.id AND d.status = 'done'))
           FROM jobs f""").fetchone()
    if failed:
        return {"ok": False, "busy": True, "text": f"{_plural(failed, 'job')} failed and {'needs' if failed == 1 else 'need'} "
                                     f"a look."}
    if running:
        more = f", with {waiting_n:,} more waiting" if waiting_n else ""
        return {"ok": True, "busy": True, "text": f"The worker is running {_plural(running, 'job')}{more}."}
    if waiting_n:
        return {"ok": True, "busy": True, "text": f"{_plural(waiting_n, 'job')} {'is' if waiting_n == 1 else 'are'} waiting for "
                                    f"the worker."}
    return {"ok": True, "busy": False, "text": "Every job is done and the worker is idle."}


def build(conn, c, tz, since: datetime | None, now: datetime) -> dict:
    first = since is None
    since = since or now - FIRST_LOOK
    lines, tracked = since_visit(conn, since)
    return {"waiting": waiting(conn, c, now), "new_chats": new_chats(conn, c), "people": by_person(lines),
            "tracked": tracked, "since": since.astimezone(tz), "first": first,
            "chats": chats_line(conn, tz),
            "system": system_line(conn, now.astimezone(tz), int(c.get("analysis.outside.monthly_token_budget") or 0)),
            "messages": conn.execute("SELECT count(*) FROM messages").fetchone()[0],
            "creds": tg.api_credentials() is not None}
