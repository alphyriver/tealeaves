"""The People list and each person's page, with forgetting and merging."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, quote_plus, urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ... import chats as chat_store, check_status, config as cfg, db, eligible, leftovers, model_errors, people_actions, people_merge, photos, readiness, runs
from ...analysis import tiny
from ...analysis.sessions import SUMMARY_READ
from ...metrics import push
from ...privacy import forget as forget_store, gate, id_key
from .. import figures, overview
from .follow_ups import local_days, note as decision_note
from .shared import _go, _int_or_none, _page_of, _today, render, TRACKED_PEOPLE

log = logging.getLogger(__name__)
router = APIRouter()

TRACKED_FIRST_ROWS = 4
TRACKED_FOUND_ROWS = 8   # people you track that a search names, above the list of everyone else
RECENT_ROWS = 8          # conversations on a person's page, after the one where you left off
PEOPLE_WHO = {"all": "Everyone", "direct": "One to one", "groups": "Only in groups", "excluded": "Kept out"}
PEOPLE_SORTS = {"messages": "Most messages", "circle": "Closest circle first", "recent": "Talked most recently",
                "name": "Name"}


def _rhythm(active_weeks: int) -> str:
    """How often you talk, from the weeks with any message out of the last 52."""
    if active_weeks >= 40:
        return "Most weeks"
    if active_weeks >= 20:
        return "Many weeks"
    if active_weeks >= 8:
        return "Every few weeks"
    return "Now and then"


def _when(then: datetime | None, now: datetime) -> str:
    """Last talked, in the words people use: Today, Yesterday, Last week, 2 Dec, Oct, Oct 2024."""
    if then is None:
        return ""
    days = (now.date() - then.date()).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return f"{then:%A}"
    if days < 14:
        return "Last week"
    if days < 60:
        return f"{then:%-d %b}"
    return f"{then:%b}" if then.year == now.year else f"{then:%b %Y}"


def _people_rows(conn, me: int | None, tz) -> list[dict]:
    """Everyone you have messages with (not you, not forgotten): their messages in any chat plus yours in your
    one-to-one chat with them, when you last talked, and the chats they are in. A chat that was skipped isn't
    counted (#312), but someone who is only in one stays on the list with no messages: this is where you forget them."""
    rows = conn.execute(
        f"""WITH live AS (SELECT id, kind, title, counterpart_person_id, skipped_reason IS NULL AS counted, {eligible.YOURS} AS yours FROM chats ch
                         WHERE NOT excluded AND deleted_at IS NULL),
                theirs AS (SELECT m.sender_person_id AS pid, m.chat_id, count(*) AS n, max(m.sent_at) AS last
                           FROM messages m JOIN live ON live.id = m.chat_id
                           WHERE m.sender_person_id IS NOT NULL AND NOT m.is_me GROUP BY 1, 2),
                mine AS (SELECT live.counterpart_person_id AS pid, live.id AS chat_id, count(*) AS n, max(m.sent_at) AS last
                         FROM messages m JOIN live ON live.id = m.chat_id
                         WHERE live.kind = 'direct' AND m.is_me AND live.counterpart_person_id IS NOT NULL GROUP BY 1, 2),
                both_ AS (SELECT pid, chat_id, n, 0 AS mine_n, last FROM theirs
                          UNION ALL SELECT pid, chat_id, 0, n, last FROM mine)
           SELECT p.id, p.display_name, p.tracked, p.excluded, p.nicknames,
                  coalesce(sum(b.n) FILTER (WHERE live.counted), 0)::int,
                  coalesce(sum(b.mine_n) FILTER (WHERE live.counted), 0)::int, max(b.last) FILTER (WHERE live.counted),
                  bool_or(live.kind = 'direct' AND live.yours),
                  array_agg(DISTINCT live.title || CASE WHEN live.counted THEN '' ELSE ' (not analysed)' END)
                      FILTER (WHERE live.kind <> 'direct' AND live.title <> '' AND live.yours),
                  (count(DISTINCT b.chat_id) FILTER (WHERE live.counted))::int
           FROM both_ b JOIN persons p ON p.id = b.pid JOIN live ON live.id = b.chat_id
           WHERE p.id IS DISTINCT FROM %s AND p.forgotten_at IS NULL
           GROUP BY p.id""", (me,)).fetchall()
    return [{"id": r[0], "name": r[1], "tracked": r[2], "excluded": r[3], "nicknames": r[4] or [],
             "theirs": r[5], "mine": r[6], "messages": r[5] + r[6], "last": r[7].astimezone(tz) if r[7] else None,
             "direct": bool(r[8]), "groups": [t for t in (r[9] or []) if t], "chats": r[10]} for r in rows]


@router.get("/people", response_class=HTMLResponse)
def people(request: Request, q: str = "", who: str = "all", sort: str = "messages", tracked: str = ""):
    """The people you track first (the 4 that changed most since your last visit), then everyone else in a table with
    pages (?page=N) that you can search, filter and sort. ?tracked=all pages through every tracked person instead
    (?tracked_page=N). Rows are selected with a checkbox and acted on together (#227, selection.js); ?done= and the
    rest say what an action did."""
    account = getattr(request.state, "account", None)
    q, who = q.strip(), who if who in PEOPLE_WHO else "all"
    sort = sort if sort in PEOPLE_SORTS else "messages"
    with db.tx() as conn:
        me = db.me_person_id(conn)
        c = cfg.Config.load(conn)
        tzname = cfg.tz_name(c)
        tz = ZoneInfo(tzname)
        now = datetime.now(tz)
        rows = _people_rows(conn, me, tz)
        everyone = figures.everyone_quieter(conn, now.date(), tzname)
        spread = figures.spread(conn, now.date())
        circles = spread["circles"] if spread else {}
        for r in rows:
            r["circle"] = (circles.get(r["id"]) or {}).get("circle")
            r["rank"] = (circles.get(r["id"]) or {}).get("rank")
        followed = [r for r in rows if r["tracked"] and not r["excluded"]]
        seen = {r["id"] for r in followed}
        followed += [{"id": pid, "name": name, "tracked": True, "excluded": False, "nicknames": nick or [],
                      "theirs": 0, "mine": 0, "messages": 0, "last": None, "direct": False, "groups": [], "chats": 0,
                      "circle": None, "rank": None}
                     for pid, name, nick in conn.execute(
                         f"SELECT id, display_name, nicknames FROM persons p WHERE id IN ({TRACKED_PEOPLE.replace('count(*)', 'id')})"
                     ).fetchall() if pid not in seen]
        strips = figures.strips(conn, [r["id"] for r in followed], now.date(), flag=everyone is None)
        pictures = photos.shown(conn, c, [r["id"] for r in rows + followed])
        topics = dict(conn.execute(
            """SELECT DISTINCT ON (person_id) person_id, payload->>'name' FROM findings
               WHERE kind = 'topic' AND superseded_by IS NULL AND person_id = ANY(%s)
               ORDER BY person_id, (payload->>'count')::int DESC NULLS LAST""",
            ([r["id"] for r in followed],)).fetchall())
        since = overview.last_visit(conn, account and account.get("id"), now)
        changed = {} if tracked == "all" or not followed else {m["pid"]: m for m in overview.changed_most(
            conn, since or now - overview.FIRST_LOOK, {i: st["drift"] for i, st in strips.items() if st["drift"]},
            {r["id"]: r["last"] for r in followed}, TRACKED_FIRST_ROWS, tz)}
        talks = dict(conn.execute(
            f"""SELECT ch.counterpart_person_id, count(*) FROM sessions s JOIN chats ch ON ch.id = s.chat_id
               WHERE ch.kind = 'direct' AND {eligible.CHAT}
                 AND ch.counterpart_person_id = ANY(%s) GROUP BY 1""", (list(changed),)).fetchall())
        note = _people_note(conn, c, request)
    for r in followed:
        st = strips.get(r["id"]) or {}
        r["strip"], r["drift"] = st.get("weeks"), st.get("drift")
        r["about"] = (_rhythm(st.get("active", 0)) + (f", mostly about {topics[r['id']]}" if topics.get(r["id"]) else "")
                      if r["messages"] else "Only in chats that aren't analysed" if r["groups"] else "No messages yet")
    # Every order ends with the id: two people who are the same in all else would change places between two pages (#600).
    followed.sort(key=lambda r: (r["drift"] is None, -(r["last"].timestamp() if r["last"] else 0), r["name"].casefold(), r["id"]))
    others = [r for r in rows if not r["tracked"] and not r["excluded"]]
    counts = {"all": len(others), "direct": sum(1 for r in others if r["direct"]),
              "groups": sum(1 for r in others if not r["direct"]),
              "excluded": sum(1 for r in rows if r["excluded"])}
    pool = [r for r in rows if r["excluded"]] if who == "excluded" else [
        r for r in others if who == "all" or (who == "direct") == r["direct"]]
    found_tracked = []   # those you track aren't in this list, so a search says where they are (#587)
    if q:
        ql = q.casefold()
        def found(among):
            return [r for r in among if ql in r["name"].casefold() or any(ql in n.casefold() for n in r["nicknames"])]
        pool = found(pool)
        if who != "excluded":
            found_tracked = sorted(found(r for r in followed if who == "all" or (who == "direct") == r["direct"]),
                                   key=lambda r: r["name"].casefold())
    if sort == "recent":
        pool.sort(key=lambda r: (r["last"] is None, -(r["last"].timestamp() if r["last"] else 0), r["name"].casefold(), r["id"]))
    elif sort == "circle":
        pool.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0, -r["messages"], r["name"].casefold(), r["id"]))
    elif sort == "name":
        pool.sort(key=lambda r: (r["name"].casefold(), r["id"]))
    else:
        pool.sort(key=lambda r: (-r["messages"], r["name"].casefold(), r["id"]))
    paged = _page_of(request, pool)
    peak = max((r["messages"] for r in pool), default=0) or 1
    for r in paged["rows"]:
        r["when"] = _when(r["last"], now)
        r["bar_mine"], r["bar_theirs"] = 100 * r["mine"] / peak, 100 * r["theirs"] / peak
    tracked_paged = _page_of(request, followed, "tracked_page") if tracked == "all" else None
    by_id = {r["id"]: r for r in followed}
    most = [{**by_id[pid], "lately": m, "talks": talks.get(pid, 0), "when": _when(by_id[pid]["last"], now)}
            for pid, m in changed.items()]
    back = {"tracked": "all", **tracked_paged["keep"]} if tracked_paged else {
        "q": q, "who": who if who != "all" else "", "sort": sort if sort != "messages" else "", **paged["keep"]}
    return render(request, "people.html", note=note, back=urlencode({k: v for k, v in back.items() if v}),
                  view="tracked" if tracked_paged else "excluded" if who == "excluded" else "everyone",
                  since=since and since.astimezone(tz), can_edit=not (account and account.get("access") == "user"),
                  tracked_rows=tracked_paged["rows"] if tracked_paged else most,
                  tracked_total=len(followed), all_tracked=tracked == "all", tracked_paged=tracked_paged, everyone=everyone, spread=spread,
                  found_tracked=found_tracked[:TRACKED_FOUND_ROWS], found_more=len(found_tracked[TRACKED_FOUND_ROWS:]),
                  with_messages=len(rows) - counts["excluded"], people=paged["rows"], paged=paged,
                  pictures=pictures, q=q, who=who, sort=sort, whos=PEOPLE_WHO, sorts=PEOPLE_SORTS, counts=counts)


def _ids(values) -> list[int]:
    """People's ids from a form or an address, each once; anything that isn't one is dropped."""
    return list(dict.fromkeys(n for n in map(_int_or_none, values) if n is not None))


def _people_note(conn, c: cfg.Config, request: Request) -> dict | None:
    """What an action on people did (#227), from the address it led to. Counts and ids only: names never go in an
    address."""
    q = request.query_params
    count = lambda key: next(iter(_ids([q.get(key, "")])), 0)  # noqa: E731
    note = people_actions.note(conn, c, q.get("done", ""), _ids(q.get("ids", "").split(".")),
                               _ids(q.get("tracked_before", "").split(".")), count("same"), count("out"),
                               count("missing"))
    if note and (msg := q.get("msg")):  # said there and not at the top, as the browser goes to the note (#430)
        note["left"] = [*note["left"], msg]
    return note


def _people_back(back: str, **said) -> str:
    """Where an action on people returns to: a person's page, or People as it was (search, filter, sort and page).
    back is read, never followed, so it can't lead to another site."""
    if pid := _ids([back]):
        path, params = f"/people/{pid[0]}", {}
    else:
        given = parse_qs(back)
        path = "/people"
        params = {k: given[k][0] for k in ("q", "who", "sort", "page", "tracked", "tracked_page", "rows") if k in given}
    params |= {k: ".".join(map(str, v)) if isinstance(v, list) else v for k, v in said.items() if v}
    return path + ("?" + urlencode(params) if params else "") + ("#done" if said else "")


@router.post("/people/act")
def act_on_people(action: str = Form(""), id: list[str] = Form([]), back: str = Form("")):
    """Track, stop tracking, keep out or include again everyone selected on People, or one person from their page."""
    ids = _ids(id)
    if action not in people_actions.SETS:
        return HTMLResponse("No such action.", status_code=400)
    if not ids or len(ids) > people_actions.MOST:
        return RedirectResponse(_people_back(back, done="many" if ids else "nobody"), status_code=303)
    with db.tx() as conn:
        res = people_actions.act(conn, action, ids)
    return RedirectResponse(_people_back(back, done=action, ids=res["changed"], same=res["same"], out=res["out"],
                                         missing=res["missing"],
                                         tracked_before=res["tracked"] if action == "exclude" else []),
                            status_code=303)


@router.post("/people/undo")
def undo_on_people(action: str = Form(""), ids: str = Form(""), tracked: str = Form(""), back: str = Form("")):
    """Undo, from the line that says what an action did."""
    if action not in people_actions.UNDO:
        return HTMLResponse("No such action.", status_code=400)
    with db.tx() as conn:
        res = people_actions.undo(conn, action, _ids(ids.split(".")), _ids(tracked.split(".")))
    return RedirectResponse(_people_back(back, done=people_actions.UNDO[action], ids=res["changed"], same=res["same"],
                                         out=res["out"], missing=res["missing"]), status_code=303)


@router.get("/people/merge", response_class=HTMLResponse)
def merge_selected(request: Request, back: str = "", changed: int = 0):
    """The people selected on People, about to become one: who stays, who goes, and what goes with them. Anyone no
    longer here is left out and said so."""
    ids = _ids(request.query_params.getlist("id"))
    if len(ids) > people_actions.MOST:
        return RedirectResponse(_people_back(back, done="many"), status_code=303)
    with db.tx() as conn:
        here = [r[0] for r in conn.execute(
            "SELECT id FROM persons WHERE id = ANY(%s) AND forgotten_at IS NULL AND id IS DISTINCT FROM %s",
            (ids, db.me_person_id(conn))).fetchall()]
        info = people_merge.preview(conn, *here)
    if info is None:
        return RedirectResponse(_people_back(back, done="few"), status_code=303)
    return render(request, "person_merge_confirm.html", m=info, action="/people/merge", back=back, changed=changed,
                  cancel=_people_back(back), missing=len(ids) - len(here))


@router.post("/people/merge")
def merge_selected_now(id: list[str] = Form([]), keep: int = Form(0), name: str = Form(""), back: str = Form("")):
    ids = _ids(id)
    try:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
            if len(ids) > people_actions.MOST or db.me_person_id(conn) in ids:
                raise ValueError("not these people")
            res = people_merge.merge_all(conn, ids, keep, name or None)
    except (LookupError, ValueError):  # someone changed since the page was drawn: nothing is merged, look again
        return RedirectResponse("/people/merge?" + urlencode({"id": ids, "back": back, "changed": 1}, doseq=True),
                                status_code=303)
    except chat_store.Busy:
        return RedirectResponse("/people?error=" + quote_plus(chat_store.NOT_MERGED), status_code=303)
    left = push.forget_people(c, res["gone"], "the merged people's old figures")
    return RedirectResponse(_people_back(back, done="merge", ids=[res["kept"]], msg=left.strip()), status_code=303)


TRAIT_NAMES = {
    "directness": "Direct", "warmth": "Warm", "formality": "Formal", "verbosity": "Writes at length",
    "humour_frequency": "Jokes often", "question_asking": "Asks questions",
    "responsiveness": "Responsive", "politeness": "Polite", "self_disclosure": "Shares about themselves",
}


def _traits(labels: dict) -> list[dict]:
    """Flatten the label payload's writing-style ratings into named 1-5 ratings, in reading order. The Big Five
    are left out: the "How the models read them" section shows them with the reviewing model's (figures.model_readings)."""
    out = []
    groups = [labels.get("communication_style") or {},
              {k: labels[k] for k in ("responsiveness", "politeness", "self_disclosure") if isinstance(labels.get(k), dict)}]
    for group in groups:
        for key, r in group.items():
            if isinstance(r, dict) and isinstance(r.get("score"), (int, float)):
                out.append({"key": key, "name": TRAIT_NAMES.get(key, key.replace("_", " ").capitalize()),
                            "score": max(1, min(5, round(r["score"], 1))), "confidence": r.get("confidence"),
                            "quote": r.get("quote")})
    return out


def _span(ratings: list[tuple[str, float]]) -> str:
    """The highest and the lowest of some 1 to 5 ratings in a few words, for the line that folds them away (#286)."""
    if not ratings:
        return ""
    (top, high), (bottom, low) = max(ratings, key=lambda r: r[1]), min(ratings, key=lambda r: r[1])
    if high == low:
        return f"{'each ' if len(ratings) > 1 else ''}{high:g} of 5"
    return f"from {top} ({high:g} of 5) to {bottom} ({low:g} of 5)"


def _ago(then: datetime | None, now: datetime) -> str:
    if then is None:
        return ""
    days = (now - then).days
    if days < 1:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 45:
        return f"{days} days ago"
    if days < 548:
        return f"{round(days / 30.4)} months ago"
    return f"{round(days / 365.25)} years ago"


@router.get("/people/{pid}", response_class=HTMLResponse)
def person(request: Request, pid: int):
    with db.tx() as conn:
        me = db.me_person_id(conn)
        row = conn.execute(
            "SELECT id, display_name, tracked, excluded, nicknames FROM persons WHERE id = %s AND forgotten_at IS NULL",
            (pid,)).fetchone()
        if row is None or pid == me:
            return RedirectResponse("/people?error=No+such+person.", status_code=303)
        left = leftovers.can_stay(conn, cfg.Config.load(conn), person=True, files=forget_store.file_names_kept(conn, pid))
        stats = conn.execute(
            f"""SELECT count(m.id), count(m.id) FILTER (WHERE m.sender_person_id = %s),
                      min(m.sent_at), max(m.sent_at)
               FROM chats ch JOIN messages m ON m.chat_id = ch.id
               WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct' AND {eligible.YOURS}""", (pid, pid)).fetchone()
        sess = conn.execute(
            f"""SELECT count(*), count(*) FILTER (WHERE s.initiator_is_me)
               FROM sessions s JOIN chats ch ON ch.id = s.chat_id
               WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct' AND {eligible.YOURS}""", (pid,)).fetchone()
        topics = [p for (p,) in conn.execute(
            """SELECT payload FROM findings WHERE kind = 'topic' AND person_id = %s AND superseded_by IS NULL
               ORDER BY (payload->>'count')::int DESC, payload->>'name' LIMIT 12""", (pid,)).fetchall()]
        saved = conn.execute("SELECT count(*) FROM follow_ups WHERE person_id = %s", (pid,)).fetchone()[0]
        follow_ups = figures.open_with(conn, pid, row[1], _today(conn))
        label = conn.execute(
            f"""SELECT payload, confidence, created_at, {figures.SUMMARIES_READ}, id FROM findings
               WHERE kind = 'label' AND person_id = %s AND superseded_by IS NULL
               ORDER BY created_at DESC LIMIT 1""", (pid,)).fetchone()
        recent = conn.execute(
            f"""SELECT s.started_at, s.message_count, f.payload, s.id, {SUMMARY_READ} FROM findings f
               JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
               WHERE f.kind = 'summary' AND f.superseded_by IS NULL
                 AND ch.counterpart_person_id = %s AND ch.kind = 'direct' AND {eligible.CHAT}
               ORDER BY s.started_at DESC LIMIT {RECENT_ROWS + 1}""", (pid,)).fetchall()
        # where you left off (#286): the newest conversation, summarised or not; the recent ones are those before it.
        # A chat that is kept out counts for neither, as for the follow-ups.
        c = cfg.Config.load(conn)
        to_read = row[2] or not c.get("analysis.tracked_only_llm", True)
        left_off = None if row[3] else conn.execute(
            f"""SELECT s.started_at, s.message_count, f.payload, s.id, {SUMMARY_READ}, %s AND {tiny.to_read_sql(c)}
               FROM sessions s
               JOIN chats ch ON ch.id = s.chat_id
               LEFT JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
               WHERE ch.counterpart_person_id = %s AND ch.kind = 'direct' AND {eligible.CHAT}
               ORDER BY s.started_at DESC, s.id DESC LIMIT 1""", (to_read, pid)).fetchone()
        recent = [r for r in recent if not left_off or r[3] != left_off[3]][:RECENT_ROWS]
        # the lists of every conversation (#450): one for each one-to-one chat, as two of them can belong to one person after a merge
        lists = conn.execute(
            f"""SELECT ch.id, ch.title, max(s.started_at) FROM chats ch JOIN persons p ON p.id = ch.counterpart_person_id
                JOIN sessions s ON s.chat_id = ch.id
                WHERE p.id = %s AND ch.kind = 'direct' AND {eligible.CONVERSATION}
                GROUP BY ch.id ORDER BY 3 DESC, 1""", (pid,)).fetchall()
        shown = [r[3] for r in ([left_off] if left_off else []) + recent]
        tz = cfg.tz(c)
        # every day on the page is one of yours, as on the conversation's own page; the database answers in its own zone
        left_off = left_off and (left_off[0].astimezone(tz), *left_off[1:])
        recent = [(r[0].astimezone(tz), *r[1:]) for r in recent]
        lists = [(cid, title, at.astimezone(tz)) for cid, title, at in lists]
        total, theirs, first, last = stats
        first = first and first.astimezone(tz)
        for g in follow_ups:
            local_days(g["rows"], tz)
        picture = photos.shown(conn, c, [pid]).get(pid)
        today = datetime.now(tz).date()
        monthly = figures.person_monthly(conn, pid, today)
        together = figures.years_together(conn, pid)
        events = figures.life_events(conn, pid, together["first"], together["span"], tz) if together else []
        when = figures.clock(conn, pid, tz)
        give = figures.give_and_take(conn, pid, today)
        topics = figures.topic_months(conn, topics, today)
        loops_read = figures.loops_read(conn, pid)
        split = figures.session_split(conn, shown)
        made = runs.person_provenance(conn, pid, shown, tz)
        finding = label[4] if label else None  # the reading shown: only a rating of it is set beside it (#431)
        readings = figures.model_readings(conn, label[0] if label else None, finding)
        talked = figures.talked(conn)
        now = datetime.now(tz)
        tie = figures.tie_strength(conn, pid, talked, now)
        words = figures.wording(conn, pid)
        emotions = figures.emotions(conn, pid)
        rated = figures.reviewer_rating(conn, finding)
        note = _people_note(conn, c, request)
        decision = decision_note(conn, request)
        merges = [{**m, "at": m["at"].astimezone(tz)} for m in people_merge.merges(conn, pid)]
    traits = _traits(label[0]) if label else []
    for t in traits:  # the reviewing model's score for the same trait, where it rated this person (#431)
        t["reviewer"] = figures.rated_score(rated, t["key"], 5)
    close = (readings or {}).get("closeness") or {}
    scores = {"five": [(t["local"], t["reviewer"]) for t in (readings or {}).get("five", [])],
              "closeness": [(close.get("local"), close.get("reviewer"))],
              "traits": [(t["score"], t["reviewer"]) for t in traits]}
    with db.connect() as conn:
        # which model read each part, as its stored results say (#545); before the first reading, the one that will. A search
        # for follow-ups that found none leaves no result, so its run's record says which model searched (#560)
        read_by = {s: (made[k] or {}).get("routes") or [cfg.route(c, job)] for s, k, job in (
            ("recent", "summaries", "session_summary"), ("loops", "loops", "open_loops"), ("topics", "topics", "topics"))}
        if not made["loops"] and (searched := runs.person_route(conn, "open_loops", pid)):
            read_by["loops"] = [searched]
        label_route = (made["label"] or {}).get("routes") or [cfg.route(c, "person_labels")]
        read_by.update(dict.fromkeys(("five", "closeness", "traits", "leanings"), label_route))
        checked = check_status.person_lines(conn, scores, read_by)
    five = [(t["name"], round(t["local"] if t["local"] is not None else t["reviewer"], 1))
            for t in (readings or {}).get("five", [])]
    profile = {
        "id": row[0], "name": row[1], "tracked": row[2], "excluded": row[3], "nicknames": row[4] or [],
        "picture": picture, "messages": total, "theirs": theirs, "first": first, "last": last, "last_ago": _ago(talked[pid][1] if pid in talked else last, now),
        "sessions": sess[0], "i_started": sess[1],
        "topics": topics, "follow_ups": follow_ups, "saved": saved, "loops_read": loops_read,
        "left_off": left_off, "recent": recent, "lists": lists,
        "labels": label[0] if label else None, "label_confidence": label[1] if label else None,
        "label_made": label[2] if label else None, "label_read": label[3] if label else None,
        "traits": traits, "traits_span": _span([(t["name"], t["score"]) for t in traits]), "five_span": _span(five),
        "monthly": monthly, "together": together, "events": events, "clock": when, "give": give,
        "split": split, "today": today, "tomorrow": today + timedelta(days=1), "made": made, "readings": readings, "tie": tie, "wording": words,
        "emotions": emotions, "checked": checked, "reader": label_route[0], "merges": merges,
    }
    return render(request, "person.html", p=profile, note=note, decision=decision, left=left)


@router.get("/people/{pid}/photo")
def person_photo(request: Request, pid: int):
    """A person's profile picture (#156), yours included. The pages link it with ?v=<Telegram photo id>, so a new
    picture has a new address; the browser keeps its copy to itself (private). A picture kept in S3 (#270) is fetched
    and decrypted here, after the database connection is given back: the browser never talks to S3. One that S3 has
    lost is marked for the next pull to fetch again (#281)."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        found = photos.load(conn, pid) if photos.on(c) else None
    if found is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    headers = {"Cache-Control": f"private, max-age={photos.BROWSER_SECONDS}", "ETag": f'"{found.photo_id}"'}
    if headers["ETag"] in re.split(r"\s*,\s*", request.headers.get("if-none-match", "").replace("W/", "")):
        return Response(status_code=304, headers=headers)
    try:
        data = photos.image(c, found)
    except photos.S3Error as e:
        log.warning("a profile picture could not be read from S3 (%s)", e)
        return Response(status_code=503, headers={"Cache-Control": "no-store"})
    except photos.Lost as e:
        with db.tx() as conn:
            if photos.delete_lost(conn, pid, found):
                log.warning("%s; the next pull fetches it again", e)
        data = None
    if data is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return Response(data, media_type=found.mime, headers=headers)


@router.post("/people/{pid}/nicknames")
def set_nicknames(pid: int, nicknames: str = Form("")):
    names = [n.strip() for n in nicknames.split(",") if n.strip()]
    with db.tx() as conn:
        conn.execute("UPDATE persons SET nicknames = %s WHERE id = %s", (names, pid))
    return _go(f"/people/{pid}?msg=Nicknames+saved.", "/people")


CANT_FORGET = "Nobody can be forgotten now, and nothing was deleted. What is kept of a forgotten person, so that no import brings them back, is kept under pseudonym.key. "
WHY_NOT = {id_key.NO_KEY: "There is none here that works.", id_key.NAMES: "The one here isn't the one that the names found so far were saved with.",
           id_key.OTHER_KEY: "The one here isn't the one used before.", id_key.NOT_YET: "Something stops tealeaves from putting those forgotten before under it, and its log says what."}


@router.post("/people/{pid}/forget")
def forget(pid: int, confirm: str = Form("")):
    if confirm.strip().lower() != "forget":
        return _go(f"/people/{pid}?error=Type+forget+in+the+box+to+confirm.", "/people")
    try:
        with db.tx() as conn:
            c = cfg.Config.load(conn)
            chat_store.hold_people(conn, alone=True, wait_s=chat_store.PAGE_WAITS_S)  # nothing is changed if this can't be had
            model_errors.clear_stored()
            left = leftovers.can_stay(conn, c, person=True)
            gate.before_a_delete(conn, c)
            try:
                res = forget_store.forget(conn, pid)
            except ValueError:
                return _go(f"/people/{pid}?error=You+can%27t+forget+yourself.", "/people")
            except LookupError:
                return RedirectResponse("/people?error=No+such+person.", status_code=303)
    except chat_store.Busy as e:
        return _go(f"/people/{pid}?error=" + quote_plus(str(e)), "/people")
    except id_key.CantTell as e:  # Import has the steps where someone was forgotten before, and Names found where nobody was
        where = " Requests, Names found, says what to do." if e.trouble.why == id_key.NAMES or not e.trouble.kept else " Import says what to do."
        return _go(f"/people/{pid}?error=" + quote_plus(CANT_FORGET + WHY_NOT[e.trouble.why] + where), "/people")
    still_there = push.forget_people(c, [pid])
    msg = (f"Forgotten. {res['messages']} messages and everything made from them are deleted, "
           "and later imports leave this person out." + still_there + leftovers.words(left))
    return RedirectResponse("/people?msg=" + quote_plus(msg), status_code=303)


@router.get("/people/{pid}/merge", response_class=HTMLResponse)
def merge_pick(request: Request, pid: int, q: str = ""):
    """Pick who to merge this person with: people with the same name first, or a search."""
    q = q.strip()
    with db.tx() as conn:
        me = db.me_person_id(conn)
        row = conn.execute("SELECT id, display_name FROM persons WHERE id = %s AND forgotten_at IS NULL",
                           (pid,)).fetchone()
        if row is None or pid == me:
            return RedirectResponse("/people?error=No+such+person.", status_code=303)
        tz = cfg.tz(cfg.Config.load(conn))
        others = [r for r in _people_rows(conn, me, tz) if r["id"] != pid]
    name = row[1].casefold()
    if q:
        ql = q.casefold()
        found = [r for r in others if ql in r["name"].casefold() or any(ql in n.casefold() for n in r["nicknames"])]
    else:
        found = [r for r in others if r["name"].casefold() == name
                 or name in (n.casefold() for n in r["nicknames"])]
    found.sort(key=lambda r: (r["name"].casefold() != name, -r["messages"], r["name"].casefold(), r["id"]))
    return render(request, "person_merge.html", person={"id": row[0], "name": row[1]}, q=q,
                  paged=_page_of(request, found))


@router.get("/people/{pid}/merge/{other}", response_class=HTMLResponse)
def merge_confirm(request: Request, pid: int, other: int):
    with db.tx() as conn:
        info = people_merge.preview(conn, pid, other)
    if info is None:
        return _go(f"/people/{pid}/merge?error=" + quote_plus("Those two can't be merged."), "/people")
    return render(request, "person_merge_confirm.html", m=info, action=f"/people/{pid}/merge/{other}",
                  pick=f"/people/{pid}/merge", cancel=f"/people/{pid}")


@router.post("/people/{pid}/merge/{other}")
def merge_people(pid: int, other: int, name: str = Form("")):
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if people_merge.preview(conn, pid, other) is None:
            return _go(f"/people/{pid}/merge?error=" + quote_plus("Those two can't be merged."), "/people")
        keep, gone = people_merge.which_stays(conn, pid, other)
        try:
            res = people_merge.merge_all(conn, (keep, gone), keep, name or None)
        except (LookupError, ValueError):
            return _go(f"/people/{pid}/merge?error=" + quote_plus("Those two can't be merged."), "/people")
        except chat_store.Busy:
            conn.rollback()
            return _go(f"/people/{pid}/merge?error=" + quote_plus(chat_store.NOT_MERGED), "/people")
    left = push.forget_people(c, [gone], "the merged person's old figures")
    again = f"Figures are counted again{', and the profile is rebuilt' if res.get('rebuild') else ''}."
    msg = f"Merged into {res['name']}. {readiness.figures(again)}"
    msg += left
    return RedirectResponse(f"/people/{keep}?msg=" + quote_plus(msg), status_code=303)
