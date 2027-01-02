"""Requests: what waits to be sent, what was sent, the privacy checks and the names found."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote_plus, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import config as cfg, db, eligible, jobs, models, outside_key
from ...privacy import gate, level, outbound
from ...privacy.anonymiser import Anonymiser, Keyring
from .. import overview
from .shared import _int_or_none, _paged, _rows_of, render, RowsOf

router = APIRouter()

SENT_FIRST_ROWS = 8


def _raised_name(on: int | None) -> str:
    """The name of the privacy level something was made on, or nothing for Careful, which needs no word."""
    return level.NAMES.get(on, "") if on and on > level.CAREFUL else ""


def _sent_rows(conn, tz, limit: int, offset: int = 0) -> list[dict]:
    """What left this server, the newest first: requests to the outside model and answers to connected apps alike."""
    rows = conn.execute(
        """SELECT o.at, o.destination, o.purpose, o.what, o.size_bytes, o.token_count, o.approved_by, o.caught, t.name, o.level, o.provider
           FROM outbound_log o LEFT JOIN mcp_tokens t ON t.id = o.token_id
           ORDER BY o.at DESC, o.id DESC LIMIT %s OFFSET %s""", (limit, offset)).fetchall()
    now = datetime.now(tz)
    out = []
    for at, dest, purpose, what, size, n_tokens, approved_by, caught, token_name, on, provider in rows:
        local = at.astimezone(tz)
        if what and re.match(outbound.LOGGED_FOR, what, re.I):  # named wrongly when it was logged, before #438
            what = "".join([outbound.purpose_label(purpose), *what.partition(": ")[1:]])
        day = ("Today" if local.date() == now.date() else "Yesterday" if (now.date() - local.date()).days == 1
               else f"{local:%-d %b}" if local.year == now.year else f"{local:%-d %b %Y}")
        out.append({"when": f"{day} {local:%H:%M}",
                    "to": "Outside model" if dest == "outside" else "Connected app", "token": token_name or outside_key.named(provider),
                    "what": what or outbound.purpose_label(purpose),
                    "ok": {"preview": "Approved by you", "job_type_approval": "Approved for 30 days",
                           "test": "You asked for the test"}.get(approved_by or "", ""),
                    "level": _raised_name(on), "as_written": (on or 1) >= level.AS_WRITTEN, "size": n_tokens if n_tokens is not None else (size or 0) // 4, "caught": caught})
    return out


# A job's request to the outside model is two texts (llm_jobs.Ctx.run), each shown under what it is.
TEXTS = {"system": "Instructions", "user": "What the model reads"}


def _texts(body) -> list[tuple[str, str]]:
    """(heading, text) for each text of a request to the outside model; none for a body of any other shape."""
    if not isinstance(body, dict) or set(body) != set(TEXTS) or not all(isinstance(v, str) for v in body.values()):
        return []
    return [(heading, body[key]) for key, heading in TEXTS.items()]


def _goes_to(job_type: str, dest: str, outside: str) -> str:
    """outside: what the page calls the outside model."""
    if job_type in outbound.MESSAGES.values():
        return "a connected app"
    return "the reviewing model, through a connected app" if dest == "mcp" else "the reviewing model" if job_type in cfg.CHECK_JOB_TYPES else outside


def _waiting(conn, tz, pid: int | None = None, limit: int = 1, offset: int = 0) -> list[dict]:
    """Some of the requests waiting for your OK, the oldest first, or just the one with this id."""
    rows = conn.execute(
        """SELECT id, job_type, destination, payload, replacements, created_at, level, target FROM outbound_pending
           WHERE status = 'pending' AND (%s::bigint IS NULL OR id = %s) ORDER BY id LIMIT %s OFFSET %s""",
        (pid, pid, limit, offset)).fetchall()
    out = []
    now = outside_key.target(conn, cfg.Config.load(conn)) if rows else None
    for pid, job_type, dest, payload, reps, created, on, made in rows:
        body = payload.get("body", payload) if isinstance(payload, dict) else payload
        holds = payload.get("holds") if isinstance(payload, dict) else None
        out.append({"id": pid, "kind": job_type, "title": outbound.purpose_label(job_type), "what": outbound.counts(body, holds),
                    "to": _goes_to(job_type, dest, outside_key.words(now.provider if outside_key.made_for(made, now) else "")),
                    "messages": job_type in outbound.MESSAGES.values(),
                    "tokens": max(1, len(json.dumps(body, ensure_ascii=False, default=str)) // 4),
                    "level": _raised_name(on), "asked": created.astimezone(tz), "replacements": len(reps or []), "as_written": (on or 1) >= level.AS_WRITTEN, "body": body,
                    "texts": _texts(body)})
    return out


def _waiting_kinds(conn, pid: int | None = None) -> list[tuple[str, int]]:
    """Each kind of request on each privacy level, and how many of it wait for your OK, or only the one that a request is of:
    approving one for its kind approves them all, also those on another page of the list."""
    return [(outbound.purpose_label(kind) + (f" on {name}" if (name := _raised_name(on)) else ""), n) for kind, on, n in conn.execute(
        """SELECT job_type, coalesce(level, 1), count(*) FROM outbound_pending p WHERE status = 'pending'
             AND (%s::bigint IS NULL OR (job_type, coalesce(level, 1)) = (SELECT job_type, coalesce(level, 1) FROM outbound_pending WHERE id = %s))
           GROUP BY 1, 2 ORDER BY count(*) DESC, 1, 2""", (pid, pid))]


def _sample(conn, c, text: str):
    """(stored, sent out) for the anonymiser section: your own text, or a message picked from your chats."""
    if not text:
        row = conn.execute(
            f"""SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id
               LEFT JOIN persons p ON p.id = m.sender_person_id
               WHERE NOT ch.excluded AND {eligible.YOURS} AND ch.deleted_at IS NULL AND coalesce(NOT p.excluded, true)
                 AND m.media_type IS NULL AND length(m.body) BETWEEN 40 AND 280
               ORDER BY random() LIMIT 1""").fetchone()
        if not row:
            return None
        text = row[0]
    clean = Anonymiser(conn, c).pseudonymise(text, purpose="preview", sweep=False, caps=True)
    return {"stored": text, "sent": clean.payload, "replaced": len(clean.replacements)}


def _held_kinds(conn, status: str, also: str = "", args: tuple = ()) -> dict | None:
    """The requests waiting in a status, by kind: {"kinds": in words, "total", "tokens": the most one needs of the
    budget}, or None when none wait. also narrows them (SQL, with args)."""
    rows = conn.execute(f"""SELECT type, count(*), max(budget_tokens) FROM jobs WHERE status = %s {also}
                            GROUP BY type ORDER BY count(*) DESC, type""", (status, *args)).fetchall()
    if not rows:
        return None
    kinds = [outbound.purpose_label(t) + (f" ({n:,} requests)" if n > 1 else "") for t, n, _k in rows]
    return {"kinds": " and ".join(filter(None, [", ".join(kinds[:-1]), kinds[-1]])),
            "total": sum(n for _t, n, _k in rows), "tokens": max((k or 0 for _t, _n, k in rows))}


def _budget_wait(conn, c, tz) -> dict | None:
    """Requests waiting for the outside model budget, by kind and in two groups: those that wait for the next month,
    with when it starts, and those larger than the whole budget, which only a higher one lets out (#283)."""
    budget = int(c.get("analysis.outside.monthly_token_budget") or 0)
    if not budget:  # no limit any more: the worker lets them go within a minute
        return None
    later = _held_kinds(conn, "waiting_budget", "AND coalesce(budget_tokens, 0) <= %s", (budget,))
    never = _held_kinds(conn, "waiting_budget", "AND budget_tokens > %s", (budget,))
    if not (later or never):
        return None
    return {"later": later, "never": never, "resets": overview.budget_resets(datetime.now(tz)), "budget": budget,
            "left": max(budget - outbound.month_tokens(conn), 0)}


NAMES_UP = "run docker compose --profile names up -d"   # which reads .env again: a restart keeps the settings it had
USE_GLINER = f"set {cfg.env_name('anonymiser.name_model.kind')}=gliner2 in .env and {NAMES_UP}"


def _gate_rows(st: dict, tz, model: bool = True) -> list[dict]:
    """The privacy gate's checks (#3) in words: {"ok", "what", "detail"} each, with no names from the chats."""
    no_own = cfg.reader_left_out()  # (#8)
    extra = "what Settings says about a model of your own" if no_own else "the model that makes the extra check"
    rows = []
    for ch in st["checks"]:
        key, state = ch["key"], ch["state"]
        if key == "recall":
            what = "Names caught on your own chats"
            again = " On the server, train it again with names-train --replace --groups, then restart the names service."
            if state == "not_measured_without" and ch.get("groups"):
                detail = "The name model was trained in groups, and not measured then without a model of your own." + again
            elif state == "not_measured" and ch.get("groups"):
                detail = ("The name model was trained in groups, but what it caught then isn't in this database." + again)
            elif state == "not_measured" and no_own:
                detail = "Not measured yet. First say in Settings, under Privacy checks, that you have no model of your own."
            elif state == "not_measured":
                detail = ("Not measured yet with the extra check and the name model on. On the server, run "
                          "anonymiser-eval --archive with both on.")
            elif state == "not_measured_without":
                detail = ("Not measured yet without a model of your own. On the server, run anonymiser-eval --archive with the name "
                          "model on.")
            elif state in ("other_archive", "unknown_archive"):
                why = ("The name model was trained on another archive, or on this one before its database was wiped"
                       if state == "other_archive" else "It isn't known which archive the name model was trained on")
                detail = (f"{why}, so how many names it catches on your own chats can't be measured. On the server, "
                          f"train it again with names-train --replace and restart the names service, or {USE_GLINER}. Then "
                          "run anonymiser-eval --archive.")
            elif state == "unknown_names":
                detail = ("It isn't known which names the name model never saw, so how many it catches on your own chats "
                          "can't be measured. If you have just trained it again, restart the names service; if not, "
                          "train it again on the server with names-train --replace and then restart it. Then run "
                          "anonymiser-eval --archive.")
            else:
                when = ch["at"].astimezone(tz).strftime("%-d %b")
                lower = (f", {ch['lower_recall']:.1%} of those written in lower case"
                         if ch.get("lower_recall") is not None else "")
                whose = (f" of people left out of training in turn, in {ch['groups']} groups" if ch.get("groups") else
                         " of people the name model never saw in training" if ch.get("held_out") else "")
                detail = (f"{ch['recall']:.1%} of {ch['mentions']:,} names{whose}{lower}, measured {when} with "
                          f"{ch['measured']}. Needs {ch['need']:.0%}.")
                if ch.get("no_revision"):
                    detail += (" Your model server doesn't say which weights it runs, so other weights under the same name "
                               "aren't noticed.")
                other = {"unknown_models": " It was measured before this version of tealeaves, or while your own model "
                                           "changed, so it isn't known which models it was measured with.",
                         "other_reader": " Your own model, which makes the extra check, is another one now.",
                         "other_versions": " Presidio, spaCy or one of its models is another version now."}.get(state)
                if state == "unknown_reader":
                    detail += (" Which model is behind your own model's name couldn't be checked: the model gateway or "
                               "the model server didn't say. This is checked again every minute.")
                elif other and not ch.get("groups"):
                    detail += other + " On the server, run anonymiser-eval --archive again."
                if ch.get("groups"):
                    detail += other + again if other else ""
                    detail += " This measures the way the model is trained, not these exact weights."
                    detail += {"other_model": " The names service runs another model, version, threshold or training now. If you "
                                              "have just trained it again, restart the names service; if not, train "
                                              "it again on the server with names-train --replace --groups.",
                               "other_settings": f" The Presidio or regions setting, or {extra}, has changed since." + again,
                               "too_few": f" The measurement needs at least {ch.get('least', 0):,} names, and your "
                                          "chats mention fewer. Train it again once there are more, or "
                                          f"{USE_GLINER}.",
                               "old": f" It is older than {ch.get('days')} days." + again}.get(state, "")
                elif state == "other_model":
                    detail += (" The names service runs another model, version, threshold or training now; run "
                               "anonymiser-eval --archive again.")
                elif state == "other_settings":
                    detail += (f" It was measured before this version of tealeaves, or the Presidio or regions setting, or {extra}, has "
                               "changed since. On the server, run anonymiser-eval --archive again.")
                elif state == "too_few":
                    detail += f" The measurement needs at least {ch['least']:,} names; run it with a larger -n."
                    if ch.get("held_out"):
                        detail += (" If your chats name too few of those people, train the model again with "
                                   "names-train --replace --groups.")
                elif state == "old":
                    detail += f" It is older than {ch['days']} days; run it again."
        elif key == "presidio":
            what = "Name finder (Presidio)"
            where = " and of the ".join(gate.PROCESSES[p] for p in ch.get("where") or ())
            detail = {"off": "Off in Settings, under Privacy checks.",
                      "down": "On, but Presidio isn't working, so no text leaves. It is tried again every five minutes. "
                              f"The log of the {where} says why.",
                      "ok": "On: Presidio looks for names, places and organisations."}[state]
        elif key == "name_model":
            what = "Name model"
            detail = {"off": f"Off. Train it, set {cfg.env_name('anonymiser.name_model.enabled')}=true in .env and {NAMES_UP}.",
                      "down": "On, but the names service isn't answering.",
                      "outside": "On, but the names service is at an address outside your network, so it is sent "
                                 f"nothing. Set {models.setting_place('anonymiser.name_model.url')} to one on your network and "
                                 f"run {models.COMMAND}.",
                      "ok": f"On and answering ({ch.get('model')})."}[state]
            if ch.get("forgotten_since"):
                n = ch["forgotten_since"]
                detail += (f" It was trained before {n:,} {'person was' if n == 1 else 'people were'} forgotten, so "
                           f"it still holds what it learned from their names. Train it again on the server: "
                           f"names-train --replace.")
        elif key == "extra_check":
            what = "Extra check"
            detail = "Off: it needs a model of your own, and you have none. Settings can go without it." if no_own and not ch["ok"] else {
                      "off": "Off in Settings, under Privacy checks.",
                      "outside": "Off: your own model is at an outside address, or its address isn't known, so it "
                                 "never reads what the other passes missed." if model else
                                 "Off: it needs a language model, and none is set up.",
                      "down": "Off: your model isn't answering.",
                      "ok": "On: your own model reads each payload after the replacements."}[state]
        elif key == "no_own_model":
            what = "No model of your own"
            detail = {"ok": "As you said in Settings. None looks for names that the other checks missed.",
                      "here": "The model gateway lists one. Take it out there, or take LLM_READER=none out of .env, so that it makes the "
                              "extra check.",
                      "unknown": "The model gateway didn't say whether there is one. This is checked again every minute."}[state]
        elif key == "forgotten_names":
            what = "Names of people you forgot"
            detail = ("They were kept with a different pseudonym.key, so they can't be looked for in other people's messages. No text that "
                      "needs stand-ins leaves until the earlier key is back.")
        else:
            what = "Your own model"
            detail = "None is set up." if not model and state != "lan" else {
                      "lan": "On this network.",
                      "outside": "At an outside address, or the model gateway doesn't list it or doesn't show its address, so it is "
                                 "treated as outside: it reads stand-ins only. What it reads gets the check for capitalised "
                                 "words, but not the extra check.",
                      "unknown": "The app can't tell where it runs: the model gateway didn't answer, refused to say or "
                                 "gave no list of models, or an address can't be looked up. Until it can, your own model reads "
                                 "stand-ins only. What it reads gets the check for capitalised words, but not the extra check. "
                                 "List it in the model gateway with an address on your network."}[state]
        rows.append({"ok": ch["ok"], "what": what, "detail": detail})
    return rows


def _checks_now(c, st: dict, tz) -> str:
    """The privacy checks in a line: how the last test went, and where the extra check is on."""
    recall = next((ch for ch in st["checks"] if ch["key"] == "recall"), {})
    if recall.get("mentions"):
        n = recall["mentions"]
        when = recall["at"].astimezone(tz).strftime("%-d %b")
        test = f"The last test, on {when}, caught {round(recall['recall'] * n):,} of {n:,} names."
    else:
        test = "They haven't been tested on your own chats yet."
    sweep, for_apps = c.get("anonymiser.llm_sweep"), c.get("anonymiser.llm_sweep_mcp")
    where = ("on" if sweep and for_apps else "on for text, and off for answers with figures only" if sweep else
             "on for connected apps only" if for_apps else "off")
    return test + (" Your own model doesn't look for missed names here." if cfg.without_own_model(c) else f" The extra check is {where}.")


def _held_back(all_checks: dict, st: dict, to: str) -> str:
    """What stays here because of the checks, by the level of each way out."""
    if all_checks["open"]:
        return ""
    outside = f"requests to {to} wait"
    apps = "conversations and summaries don't go to the reviewing model or a connected app"
    shut = [words for way, words in (("outside", outside), ("apps", apps)) if not st[way]["open"]]
    return (f" Not every check passes yet, so {', and '.join(shut)}." if shut else
            f" Not every check passes, and on {' and '.join(level.NAMES[x] for x in sorted({s['level'] for s in st.values()}))} text leaves "
            "all the same.")


@router.get("/requests", response_class=HTMLResponse)
def requests_page(request: Request):
    """Requests (#226): the requests waiting for your OK, the kinds approved for 30 days, and one list of
    everything that left this server. Testing the checks and the names found have pages of their own."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        gate_st = gate.status(conn, c)
        on = {way: level.of(c, way) for way in level.WAYS}
        st = {way: level.narrow(gate_st, on[way]) for way in on}
        finds = _finds(conn, tz)
        paged = _paged(request, conn.execute("SELECT count(*) FROM outbound_pending WHERE status = 'pending'").fetchone()[0])
        to = outside_key.target(conn, c)
        oks_for = outside_key.name_of_the_oks(conn, to)
        ctx = {"paged": paged, "kinds": _waiting_kinds(conn), "waiting": _waiting(conn, tz, limit=paged["size"], offset=paged["offset"]),
               "approved": [{"kind": k, "title": outbound.purpose_label(k), "to": _goes_to(k, "outside", oks_for or "the outside model"), "on": was,
                             "until": (at + timedelta(days=outbound.APPROVAL_DAYS)).astimezone(tz),
                             "asks_again": level.NAMES[was] if was != on["apps" if k in outbound.TO_APPS else "outside"] else ""}
                            for (k, was), at in sorted(outbound.approvals_by_level(conn).items(), key=lambda kv: kv[1])],
               "sent_total": conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0],
               "sent": _sent_rows(conn, tz, SENT_FIRST_ROWS), "budget": _budget_wait(conn, c, tz),
               "gate_wait": _held_kinds(conn, "waiting_gate"), "unreadable": _ordinary_finds(conn, c)["unreadable"],
               "outside": to, "levels": level.raised(conn, c)}
    return render(request, "requests.html", mode=c.get("analysis.outside.require_preview") or "per_job_type",
                  asks_outside=cfg.route(c, "ask") == "outside", outside_on=cfg.outside_enabled(c), gate_open=gate_st["open"],
                  shut={way: not s["open"] for way, s in st.items()}, gate_reasons=gate.reasons(st["outside"]),
                  until="every check passes" if on["outside"] == level.CAREFUL else "those checks work",
                  checks_now=_checks_now(c, gate_st, tz) + _held_back(gate_st, st, ctx["outside"].name or "the outside model"),
                  replaced=sum(f["active"] for f in finds), retired=sum(f["retired"] for f in finds), **ctx)


@router.get("/requests/waiting/{pid}", response_class=HTMLResponse)
def requests_preview(request: Request, pid: int, page: str = "", rows: str = ""):
    """One waiting request, exactly as it would be sent, with the same answers as on the list, and the way back to it."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        found = _waiting(conn, cfg.tz(c), pid)
        kinds = _waiting_kinds(conn, pid) if found else []
    if not found:
        return _waiting_back(_rows_of(page, rows), "That request is no longer waiting.")
    return render(request, "requests_preview.html", w=found[0], kinds=kinds, keep=_rows_of(page, rows),
                  mode=c.get("analysis.outside.require_preview") or "per_job_type")


@router.get("/requests/checks", response_class=HTMLResponse)
def requests_checks(request: Request, text: str = "", sample: bool = False):
    """The privacy checks: what each says now, and a text before and after them. The example runs the
    anonymiser only when asked for (sample=1 or your own text): on every visit it loaded the name checks into this
    process and asked the names service for nothing (#161)."""
    text = text.strip()[:2000]
    asked = bool(text or sample)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        gate_st = gate.status(conn, c)
        example, model = _sample(conn, c, text) if asked else None, models.has_reader(conn, c)
        has_messages = asked or conn.execute("SELECT EXISTS (SELECT 1 FROM messages)").fetchone()[0]
        # where text leaves without the extra check: on As written, and on My own decision while it is off for that way out
        raised, goes_to = level.raised(conn, c), outside_key.in_use(conn, c)
        unread = [level.TITLES[way] for way in level.WAYS if level.of(c, way) >= level.AS_WRITTEN
                  or "extra_check" not in (gate.all_of_them(c) if level.of(c, way) == level.CAREFUL else gate.left_on(c, way))]
    return render(request, "requests_checks.html", unread=unread, gate_open=gate_st["open"], gate_rows=_gate_rows(gate_st, cfg.tz(c), model),
                  forgotten=any(ch["key"] == "forgotten_names" for ch in gate_st["checks"]), sample=example, asked=asked, has_messages=has_messages, text=text,
                  own_reads=c.get("analysis.own_model_reads") or "names", model=model, place=gate.reader_place(c),
                  levels=raised, goes_to=goes_to)


@router.get("/requests/names", response_class=HTMLResponse)
def requests_names(request: Request):
    """The names the checks found: how many are replaced in every text, and retiring a bad batch."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        tz = cfg.tz(c)
        finds, ordinary = _finds(conn, tz), _ordinary_finds(conn, c)
    return render(request, "requests_names.html", finds=finds, ordinary=ordinary, today=datetime.now(tz).date())


# Who saves finds that are then replaced in every later text, as the pages name them (#132).
FIND_SOURCES = {"presidio": "Name finder", "name_model": "Name model", "llm_sweep": "Extra check"}


def _finds(conn, tz) -> list[dict]:
    """Saved finds by who found them: how many are replaced everywhere, how many are retired, and the latest."""
    by = {r[0]: r for r in conn.execute(
        """SELECT source, count(*) FILTER (WHERE retired_at IS NULL), count(*) FILTER (WHERE retired_at IS NOT NULL),
                  max(created_at)
           FROM pseudonyms WHERE source = ANY(%s) GROUP BY source""", (list(FIND_SOURCES),))}
    return [{"source": s, "what": w, "active": by[s][1] if s in by else 0, "retired": by[s][2] if s in by else 0,
             "last": by[s][3].astimezone(tz) if s in by else None} for s, w in FIND_SOURCES.items()]


def _ordinary_finds(conn, c) -> dict:
    """The saved finds that are only ordinary English words (#138): the words replaced everywhere, for you to check,
    and how many are retired. Shown on this server only."""
    try:
        Keyring.load()
    except Exception:  # none, or one that was cut short when it was put back
        return {"words": [], "active": 0, "retired": 0, "unreadable": 0, "no_key": True}
    try:
        anon = Anonymiser(conn, c)
        active, retired = anon.ordinary_finds(), anon.ordinary_finds(retired=True)
    except Exception:
        return {"words": [], "active": 0, "retired": 0, "unreadable": 0}
    return {"words": sorted({v.lower() for _i, _s, v in active}), "active": len(active), "retired": len(retired),
            "unreadable": anon.unreadable_finds}


@router.post("/requests/names/ordinary")
def requests_ordinary_names(action: str = Form(...)):
    """Retire, or restore, just the saved finds that are only ordinary English words (#138)."""
    if action not in ("retire", "restore"):
        return RedirectResponse("/requests/names", status_code=303)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        ids = [i for i, _s, _v in Anonymiser(conn, c).ordinary_finds(retired=action == "restore")]
        if ids:
            conn.execute("UPDATE pseudonyms SET retired_at = " + ("now()" if action == "retire" else "NULL")
                         + " WHERE id = ANY(%s)", (ids,))
    n = len(ids)
    if not n:
        msg = f"No saved finds that are ordinary words were left to {action}."
    elif action == "retire":
        msg = (f"Retired {n:,} saved find{'s' if n != 1 else ''} that {'are' if n != 1 else 'is an'} ordinary "
               f"word{'s' if n != 1 else ''}. A check that finds one again still replaces it in that text.")
    else:
        msg = (f"Restored {n:,} saved find{'s' if n != 1 else ''} that {'are' if n != 1 else 'is an'} ordinary "
               f"word{'s' if n != 1 else ''}. They are replaced in every text again.")
    return RedirectResponse("/requests/names?msg=" + quote_plus(msg), status_code=303)


@router.post("/requests/names/unreadable")
def requests_unreadable_names():
    """Retire just the saved finds that the key in use can't decrypt. Going by the day they were saved would also retire
    names that can be read (#251)."""
    with db.tx() as conn:
        ids = Anonymiser(conn, cfg.Config.load(conn)).unreadable_ids()
        conn.execute("UPDATE pseudonyms SET retired_at = now() WHERE id = ANY(%s)", (ids,))
    n = len(ids)
    msg = (f"Retired {n:,} saved find{'s' if n != 1 else ''} that can't be read. A check that finds "
           f"{'one of those names' if n != 1 else 'that name'} again saves it with the key in use."
           if n else "Every saved find can be read, so none was retired.")
    return RedirectResponse("/requests/names?msg=" + quote_plus(msg), status_code=303)


@router.post("/requests/names")
def requests_retire_names(source: str = Form(...), since: str = Form(""), action: str = Form(...)):
    """Retire, or restore, one detector's finds saved on or after a day: a bad batch stops being replaced everywhere."""
    if source not in FIND_SOURCES or action not in ("retire", "restore"):
        return RedirectResponse("/requests/names", status_code=303)
    try:
        day = date.fromisoformat(since)
    except ValueError:
        return RedirectResponse("/requests/names?error=" + quote_plus("Choose the first day of the finds to "
                                                                     f"{action}."), status_code=303)
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        if action == "retire":
            n = conn.execute("""UPDATE pseudonyms SET retired_at = now()
                                WHERE source = %s AND created_at >= %s AND retired_at IS NULL""",
                             (source, start)).rowcount
        else:
            n = conn.execute("""UPDATE pseudonyms SET retired_at = NULL
                                WHERE source = %s AND created_at >= %s AND retired_at IS NOT NULL""",
                             (source, start)).rowcount
    which = f"{FIND_SOURCES[source]} finds saved on or after {day.strftime('%-d %b %Y')}"
    if not n:
        msg = f"No {which} were left to {action}."
    elif action == "retire":
        msg = (f"Retired {n:,} {which}. They are no longer replaced in every text; a check that finds one again "
               "still replaces it there.")
    else:
        msg = f"Restored {n:,} {which}. They are replaced in every text again."
    return RedirectResponse("/requests/names?msg=" + quote_plus(msg), status_code=303)


@router.get("/requests/sent", response_class=HTMLResponse)
def requests_sent(request: Request):
    """Every send, newest first."""
    with db.tx() as conn:
        tz = cfg.tz(cfg.Config.load(conn))
        paged = _paged(request, conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0])
        rows = _sent_rows(conn, tz, paged["size"], paged["offset"])
    return render(request, "requests_sent.html", sent=rows, paged=paged)


def _decide(pid: int, action: str) -> str:
    """Approve, approve the kind for 30 days, or decline one waiting request. Returns what to say."""
    with db.tx() as conn:
        conn.execute("SELECT 1 FROM outside_key WHERE id = 1 FOR SHARE")  # first, as a change of provider has it before the requests
        if action == "approve_type":  # all that it approves, in the order that the change takes them
            conn.execute("""SELECT 1 FROM outbound_pending p WHERE status = 'pending' AND (job_type, coalesce(level, 1)) =
                              (SELECT job_type, coalesce(level, 1) FROM outbound_pending WHERE id = %s) ORDER BY id FOR UPDATE OF p""", (pid,))
        # Locked: a Forget deleting this request right now (#275) finishes first, and then there is nothing to approve.
        row = conn.execute("""SELECT job_id, job_type, coalesce((payload->>'optional')::boolean, false), coalesce(level, 1), target, destination FROM outbound_pending WHERE id = %s AND status = 'pending'
                              FOR UPDATE""", (pid,)).fetchone()
        if not row:  # decided already, or deleted with what it was made from
            return "That request is no longer waiting."
        job_id, job_type, optional, on, made, dest = row
        if action != "reject" and dest == "outside" and not outside_key.made_for(made, outside_key.target(conn, cfg.Config.load(conn))):
            return "Not approved: the outside model was changed meanwhile. The request is made again, and asks again."
        label, too = outbound.purpose_label(job_type), ""
        if action in ("approve", "approve_type"):
            conn.execute("UPDATE outbound_pending SET status = 'approved', decided_at = now() WHERE id = %s", (pid,))
            if action == "approve_type":
                outbound.approve_type(conn, job_type, on)
                conn.execute("""UPDATE outbound_pending SET payload = payload || '{"kind": true}' WHERE id = %s""", (pid,))  # said of its job too
                # the other requests of this kind that were waiting go too
                held = [r[0] for r in conn.execute(
                    """UPDATE outbound_pending SET status = 'approved_by_type', decided_at = now()
                       WHERE job_type = %s AND status = 'pending' AND coalesce(level, 1) = %s RETURNING job_id""", (job_type, on))]
                if held:
                    too = (" The other one of this kind that was waiting is approved too." if len(held) == 1 else
                           f" The {len(held):,} others of this kind that were waiting are approved too.")
                    conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0
                                    WHERE id = ANY(%s) AND status = 'awaiting_approval'""", (held,))
            conn.execute("UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0 WHERE id = %s", (job_id,))
            now = level.now(conn, "apps" if job_type in outbound.TO_APPS else "outside")
            while_on = "" if on == now == level.CAREFUL else f" on {level.NAMES[on]}" + ("" if on == now else ", which is off now")
            return (f"Approved. {label} requests go without asking for {outbound.APPROVAL_DAYS} days{while_on}.{too}"
                    if action == "approve_type" else "Approved. The app gets it when it asks the same again." if job_type in outbound.MESSAGES.values()
                    else "Approved. It goes out once, exactly as previewed.")
        conn.execute("UPDATE outbound_pending SET status = 'rejected', decided_at = now() WHERE id = %s", (pid,))
        if optional:  # the rest of its job goes on without it
            row = conn.execute("""UPDATE jobs SET status = 'pending', run_after = now(), attempts = 0 WHERE id = %s
                                  RETURNING scope ? 'check'""", (job_id,)).fetchone()
            return "Declined. Nothing was sent." + ("" if row and row[0] else " The rest of the job goes on without it.")
        jobs.finish(conn, job_id, "failed", outbound.REJECTED)
        return "Declined. Nothing was sent."


def _waiting_back(rows_of: dict, msg: str = "") -> RedirectResponse:
    """Back to the requests waiting, to the rows a form was on."""
    q = urlencode(({"msg": msg} if msg else {}) | rows_of)
    return RedirectResponse("/requests" + (f"?{q}" if q else "") + "#waiting", status_code=303)


@router.post("/requests/waiting/{pid}")
def requests_decide(pid: int, rows_of: RowsOf, action: str = Form(...), kind: str = Form("")):
    """Your answer to one waiting request. kind, ticked, lets that kind go without asking for 30 days."""
    if action not in ("approve", "approve_type", "reject"):
        return _waiting_back(rows_of)
    if action == "approve" and kind:
        with db.tx() as conn:  # ticked on a page opened before Settings asked about every request
            action = "approve" if cfg.Config.load(conn).get("analysis.outside.require_preview") == "always" else "approve_type"
    return _waiting_back(rows_of, _decide(pid, action))


@router.post("/requests/waiting")
def requests_answer(rows_of: RowsOf, approve: str = Form(""), decline: str = Form(""), kind: str = Form("")):
    """The same, from the list, where one form holds every request's buttons and the one tick under them."""
    pid = _int_or_none(approve or decline)
    if pid is None:
        return _waiting_back(rows_of)
    return requests_decide(pid, rows_of, "approve" if approve else "reject", kind)


@router.post("/requests/approved/{job_type}/stop")
def requests_stop(job_type: str, on: int | None = Form(None)):
    with db.tx() as conn:
        outbound.revoke_type(conn, job_type, on)
    return RedirectResponse("/requests?msg=" + quote_plus(
        f"Stopped. {outbound.purpose_label(job_type)} requests ask you again from the next one.") + "#approved",
        status_code=303)
