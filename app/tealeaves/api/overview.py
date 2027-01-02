"""The Overview, the home page (#222): your follow-ups and what you last talked about, then what waits for
you, what changed for the people you track since your last visit, one line about your chats and one about the system
(in this order since #287, so the first screen is of use also when nothing is overdue).

Each line about a person is tagged with how it was made, in check_status's words: Counted (exact counts), Model, not
checked (the local model), or Read by two models (the reviewing model rated them too). So a reading by a model never
passes for a count, and a test over several people never passes for a check of this one (#431).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .. import config as cfg
from .. import check_status, db, eligible, follow_ups, jobs, models, not_me, outside_key, own_accounts, readiness, words as vocab
from .. import telegram_account as tg
from ..analysis import tiny
from ..analysis.sessions import SUMMARY_READ
from . import figures

VISIT_GAP = timedelta(hours=1)   # a page opened again within this is the same visit: no write
FIRST_LOOK = timedelta(days=7)   # with no earlier visit to go by, "since" is this long ago
USUAL_WEEKS = 12                 # a person's usual conversations a week, from the weeks before "since"
ENOUGH_WEEKS = 4                 # with fewer weeks before "since" than this, there is no usual to compare with
PEOPLE_ROWS = 12
FOLLOW_UP_ROWS = 3               # of those you kept, and of the suggestions
RECENT_ROWS = 5
OLD_IMPORT = timedelta(days=7)   # past this, the page says that newer messages aren't here yet

COUNTED = (check_status.STATUSES["descriptive"], check_status.TAG_CLASS["descriptive"])  # as check_status.person_tag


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


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _waits_for(conn, c) -> str:
    """Whom the requests that wait for your OK would go to."""
    if conn.execute("SELECT EXISTS (SELECT 1 FROM outbound_pending WHERE status = 'pending' AND destination <> 'outside')").fetchone()[0]:
        return "the outside model"  # some of them are for the reviewing model
    return outside_key.words(outside_key.name_of_the_oks(conn, outside_key.target(conn, c)))


def waiting(conn, c, now: datetime) -> list[dict]:
    """What waits for you, each with one action."""
    rows = []
    pending = conn.execute("SELECT count(*) FROM outbound_pending WHERE status = 'pending'").fetchone()[0]
    if pending:
        rows.append({"key": "approvals", "text": f"{_plural(pending, 'request')} to {_waits_for(conn, c)} "
                     f"{'is' if pending == 1 else 'are'} waiting for your OK.",
                     "href": "/requests#waiting", "action": "Review requests", "primary": True})
    if asked := own_accounts.open_questions(conn):  # your figures leave their messages out until you answer (#550)
        one = asked[0]["name"] if len(asked) == 1 else None
        rows.append({"key": "whose", "text": f"{len(asked):,} senders in exports you uploaded may be you." if not one else
                     f"{asked[0]['called']} wrote in an export you uploaded, and that is one of your names. Is that you?" if asked[0]["in_group"] else
                     f"An export you uploaded is from {one}. Is that also you?",
                     "href": f"/import/whose/{asked[0]['id']}" if one else "/import#whose", "action": "Answer"})
    if doubted := not_me.in_doubt(conn, c):  # taken as you before it was known who you are, so your figures have their messages (#547)
        rows.append({"key": "doubt", "text": f"Is {doubted[0]['called'][0]} also you? Their messages count as yours." if len(doubted) == 1 else
                     f"{len(doubted):,} senders in exports you uploaded count as you, and may be someone else.",
                     "href": "/import", "action": "Answer"})
    return rows


def to_follow_up(conn, today: date) -> dict:
    """What you kept, the nearest date first, then what a model suggests, the newest conversation first: the first few of
    each, and how many there are."""
    return {"kept": {"rows": follow_ups.listed(conn, "kept", today, limit=FOLLOW_UP_ROWS),
                     "total": follow_ups.counts(conn, today)["kept"]},
            "suggested": {"rows": figures.follow_ups(conn, limit=FOLLOW_UP_ROWS),
                          "total": figures.follow_up_counts(conn)[""]}}


def recent(conn, c, tz) -> list[dict]:
    """The newest one-to-one conversation with each person you talked to last, summarised or not: "coming" when it is
    still to be, and "left_out" when it won't be because you don't track that person."""
    only_tracked, model = bool(c.get("analysis.tracked_only_llm", True)), models.writes(conn, c, "session_summary")
    rows = conn.execute(
        f"""SELECT * FROM (
                SELECT DISTINCT ON (p.id) p.id, p.display_name, s.id AS sid, s.started_at, s.message_count,
                       f.payload->>'summary', {SUMMARY_READ}, p.tracked OR NOT %s AS read, {tiny.to_read_sql(c)}
                FROM sessions s JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
                LEFT JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
                WHERE ch.kind = 'direct' AND {eligible.CONVERSATION}
                ORDER BY p.id, s.started_at DESC, s.id DESC) newest
            ORDER BY started_at DESC, sid DESC LIMIT %s""", (only_tracked, RECENT_ROWS)).fetchall()
    return [{"pid": pid, "name": name, "sid": sid, "at": at.astimezone(tz), "messages": n, "summary": summary, "read": read,
             "coming": theirs and to_read and model, "left_out": not theirs}
            for pid, name, sid, at, n, summary, read, theirs, to_read in rows]


def new_chats(conn, c) -> int:
    """Chats Telegram listed that you haven't said yes or no to, when new chats are asked about."""
    if (c.get("import.platforms.telegram.selection") or "ask") != "ask":
        return 0
    return len(tg.waiting_new_chats(conn, int(c.get("filters.group_size_limit") or 50)))


def _open_now(mine: int, theirs: int) -> str:
    """What is open with someone, by who follows it up; empty when nothing is."""
    if mine and theirs:
        return f"Possible {vocab.FOLLOW_UPS}. {vocab.NEXT_STEP}: {mine:,}. {vocab.WAITING_ON}: {theirs:,}."
    if mine or theirs:
        return f"Possible {vocab.FOLLOW_UPS}. {vocab.NEXT_STEP if mine else vocab.WAITING_ON}: {mine or theirs:,}."
    return ""


def _changes(conn, since: datetime, tz=None) -> list[dict]:
    """Each tracked person, by name, with what changed since then: "lines" for the page, each with its tag, and "off",
    how many conversations one to one they are away from their usual number for that long. A count line when they had
    conversations one to one, or none against a usual one a week or more, compared only once there are ENOUGH_WEEKS to
    compare with (#287); with new conversations, a line for what is open now; and a line when there is a new reading of
    how they come across.

    Follow-ups are stored again on every run, so nothing here can tell a new one from an old one (#279)."""
    me = db.me_person_id(conn)
    people = conn.execute(
        """SELECT id, display_name FROM persons WHERE tracked AND NOT excluded AND forgotten_at IS NULL
             AND id IS DISTINCT FROM %s ORDER BY lower(display_name)""", (me,)).fetchall()
    if not people:
        return []
    ids = [p[0] for p in people]
    talk = {pid: (new, usual, first) for pid, new, usual, first in conn.execute(
        f"""SELECT ch.counterpart_person_id,
                  count(*) FILTER (WHERE s.started_at >= %(since)s),
                  count(*) FILTER (WHERE s.started_at < %(since)s AND s.started_at >= %(back)s),
                  min(s.started_at)
           FROM sessions s JOIN chats ch ON ch.id = s.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE ch.kind = 'direct' AND {eligible.CONVERSATION} AND ch.counterpart_person_id = ANY(%(ids)s)
           GROUP BY 1""", {"since": since, "back": since - timedelta(weeks=USUAL_WEEKS), "ids": ids})}
    loops = figures.open_totals(conn, datetime.now(tz or since.tzinfo).date(), ids)
    reread = {r[0] for r in conn.execute(
        """SELECT DISTINCT person_id FROM findings WHERE kind = 'label' AND superseded_by IS NULL
             AND created_at >= %s AND person_id = ANY(%s)""", (since, ids))}
    # those whose current reading the reviewing model has rated too, as their page says
    rated = {r[0] for r in conn.execute(
        """SELECT f.person_id FROM check_items i JOIN findings f ON f.id = i.finding_id
           WHERE i.answered_at IS NOT NULL AND f.superseded_by IS NULL AND f.person_id = ANY(%s)""", (ids,))}
    weeks = max((datetime.now(since.tzinfo) - since).days / 7, 0)
    out = []
    for pid, name in people:
        lines = []
        new, usual_n, first = talk.get(pid, (0, 0, None))
        known = min((since - first).days / 7, USUAL_WEEKS) if first else 0  # weeks there are to compare with
        enough = known >= ENOUGH_WEEKS
        usual = usual_n / known if enough else 0
        against = ("" if not enough else f", against a usual {usual:.0f} a week" if usual >= 1
                   else ", against fewer than 1 a week usually")
        if new:
            lines.append({"tag": COUNTED,
                          "text": f"{_plural(new, 'new conversation')} one to one{against}."})
        elif usual >= 1 and weeks >= 1:
            lines.append({"tag": COUNTED,
                          "text": f"No conversations one to one in that time{against}."})
        open_now = _open_now(*loops.get(pid, (0, 0)))
        if new and open_now:
            lines.append({"tag": check_status.person_tag(["open_loops"]), "text": open_now})
        if pid in reread:
            lines.append({"tag": check_status.person_tag(check_status.TRAIT_KEYS, pid in rated),
                          "text": "There is a new reading of how they come across."})
        out.append({"pid": pid, "name": name, "lines": lines, "off": abs(new - usual * weeks) if lines else 0})
    return out


def since_visit(conn, since: datetime, tz=None, limit: int = PEOPLE_ROWS) -> tuple[list[dict], int]:
    """(lines, tracked people): what changed for each tracked person since then, a line at a time with its tag."""
    people = _changes(conn, since, tz)
    lines = [{"pid": p["pid"], "name": p["name"], **line} for p in people for line in p["lines"]]
    return lines[:limit], len(people)


def changed_most(conn, since: datetime, quieter: dict, last: dict, limit: int, tz=None) -> list[dict]:
    """The tracked people whose chats changed most since then, for the top of People (#227): {"pid", "text", "tag"}.
    Whoever is much quieter than their own past year comes first (quieter: {person_id: that note}); then the people
    furthest from their usual number of conversations; then whoever has something new; then whoever you talked to last
    (last: {person_id: when}), so the list is full while you track enough people."""
    def talked(pid):
        return -last[pid].timestamp() if last.get(pid) else 0

    people = sorted(_changes(conn, since, tz), key=lambda p: (
        p["pid"] not in quieter, -p["off"], not p["lines"], talked(p["pid"])))
    out = []
    for p in people[:limit]:
        line = ({"text": quieter[p["pid"]], "tag": COUNTED} if p["pid"] in quieter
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


def chats_line(conn, tz, now: datetime) -> dict | None:
    """The latest finished import or pull, in one line, and whether it is long enough ago to say so."""
    row = conn.execute(
        """SELECT source, finished_at, messages_new, chats_total FROM imports
           WHERE status = 'done' AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
    if row is None:
        return None
    source, at, new, chats = row
    at = at.astimezone(tz)
    when = f"at {at:%H:%M} today" if at.date() == now.date() else f"on {at:%-d %b} at {at:%H:%M}"
    old = now - at > OLD_IMPORT and not readiness.demo()  # the demo's data stays as old as it was loaded
    since = f" That was {(now.date() - at.date()).days} days ago, so newer messages aren't here yet." if old else ""
    what = "The latest Telegram pull" if source == "api" else "The latest upload"
    where = f" from {_plural(chats, 'chat')}" if source == "api" and chats else ""
    return {"text": f"{what}, {when}, brought {_plural(new or 0, 'new message')}{where}.{since}", "old": old}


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
        to = outside_key.target(conn, cfg.Config.load(conn))
        line["text"] += (f" {_plural(n, 'job')} for {outside_key.words(to.provider)} {'is' if n == 1 else 'are'} waiting"
                         + (f", because {to.why}." if to.why else " for the privacy checks."))
        line["links"].append(("/settings/models#outside", "See the outside model") if to.why else ("/requests/checks", "See the checks"))
    return line


def failed_jobs(conn) -> int:
    """How many jobs failed for good and whose work hasn't been done since."""
    return conn.execute(f"SELECT count(*) FROM ({jobs.NOT_REDONE}) f").fetchone()[0]


def failed_words(n: int) -> str:
    return f"{_plural(n, 'job')} failed and {'needs' if n == 1 else 'need'} a look."


def _worker_line(conn) -> dict:
    running, waiting_n = conn.execute("""SELECT count(*) FILTER (WHERE status = 'running'),
                                                count(*) FILTER (WHERE status = 'pending') FROM jobs""").fetchone()
    if failed := failed_jobs(conn):
        return {"ok": False, "busy": True, "text": failed_words(failed)}
    if running:
        more = f", with {waiting_n:,} more waiting" if waiting_n else ""
        return {"ok": True, "busy": True, "text": f"The worker is running {_plural(running, 'job')}{more}."}
    if waiting_n:
        return {"ok": True, "busy": True, "text": f"{_plural(waiting_n, 'job')} {'is' if waiting_n == 1 else 'are'} waiting for "
                                    f"the worker."}
    return {"ok": True, "busy": False, "text": "Every job is done and the worker is idle."}


def demo_route(conn) -> dict:
    """The first route through the demo (#502), by what is stored: a tracked person with a follow-up, the conversation
    it was found in, and the run that read how that person comes across. A step whose data a visitor deleted is left out."""
    found = conn.execute(
        """SELECT p.id, p.display_name, f.session_id,
                  (SELECT l.run_id FROM findings l WHERE l.person_id = p.id AND l.kind = 'label'
                     AND l.superseded_by IS NULL AND l.run_id IS NOT NULL ORDER BY l.id DESC LIMIT 1)
           FROM findings f JOIN persons p ON p.id = f.person_id JOIN chats ch ON ch.id = f.chat_id
           WHERE NOT ch.excluded AND f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.session_id IS NOT NULL
             AND p.tracked AND NOT p.excluded AND p.forgotten_at IS NULL
           ORDER BY f.id LIMIT 1""").fetchone()
    return dict(zip(("pid", "name", "sid", "run"), found or (None,) * 4))


def build(conn, c, tz, since: datetime | None, now: datetime, backup: dict) -> dict:
    first = since is None
    since = since or now - FIRST_LOOK
    lines, tracked = since_visit(conn, since, tz)
    return {"route": demo_route(conn) if readiness.demo() else None,
            "setup": None if readiness.demo() else readiness.setup(conn, c, lambda: readiness.parts(conn, c, backup)),
            "follow_ups": to_follow_up(conn, now.date()), "follow_ups_next": follow_ups.any_next(conn, now.date()), "recent": recent(conn, c, tz), "tomorrow": now.date() + timedelta(days=1),
            "checked": check_status.person_lines(conn),
            "waiting": waiting(conn, c, now), "new_chats": new_chats(conn, c), "people": by_person(lines),
            "tracked": tracked, "since": since.astimezone(tz), "first": first,
            "chats": chats_line(conn, tz, now.astimezone(tz)),
            "system": system_line(conn, now.astimezone(tz), int(c.get("analysis.outside.monthly_token_budget") or 0)),
            "messages": conn.execute("SELECT count(*) FROM messages").fetchone()[0],
            "creds": tg.api_credentials() is not None}
