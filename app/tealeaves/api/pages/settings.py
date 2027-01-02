"""The Settings pages."""
from __future__ import annotations

from datetime import date, datetime
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ... import (config as cfg, db, jobs, model_switch, model_test, models, not_me, outside_key, own_accounts, passage_vectors, photos, readiness,
                 rebuild, reminder, schedules, search_history, who_sent)
from ... import telegram_account as tg
from ...analysis import tiny
from ...metrics import push
from ...privacy import gate, level, outbound, own_names
from .. import demo_off, guard, settings_page, signin, where_text_goes
from . import not_me as not_me_page, privacy_level
from .shared import _go, render
from .status import _day_and_time

router = APIRouter()


def _settings(request: Request, section: str, index: bool):
    sec = settings_page.SIGN_IN if section == "signin" else settings_page.BY_ID[section]
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        sources = dict(conn.execute("SELECT key, source FROM settings").fetchall())
        telegram = tg.state(tg.DbStore(conn)) == "logged_in"
        signin_ctx = signin.settings_context(request, conn, cfg.tz(c)) if section == "signin" else None
        figures_to = push.address(conn, c)
        ctx = {"approved": len(outbound.approved_types(conn)), "used": outbound.month_tokens(conn),
               "short_effect": tiny.effect_words(conn, c) if section == "analysis" else "",
               "keep_searches": search_history.kept(conn, request.state.account["id"]) if section == "account" else False,
               "signin_now": signin.summary(conn) if section == "account" else "",
               "place": gate.reader_place(c) if section == "sharing" else "",
               "where": where_text_goes.rows(conn, c) if section == "sharing" else [],
               "yours": not_me.yours(conn, c) if section == "account" else [],
               "refused": own_accounts.refused_ones(conn) if section == "account" else [],
               "left_over": not_me.left_over(conn) if section == "account" else {},
               "unknown_sender": who_sent.unknown(conn) if section == "account" else 0,
               "who": not_me_page.reading(conn, c) if section == "account" else {},
               "at": _times(conn, c) if section == "schedules" else {},
               "model": models.has_reader(conn, c), "no_own": cfg.reader_left_out(),
               "roles": models.roles(conn, c) if section == "models" else [],
               "outside_key": outside_key.page(conn, c) if section == "models" else None,
               "meaning": passage_vectors.state(conn, c) if section == "models" and not readiness.demo() else None,
               "timeouts": models.timeouts(c) if section == "models" else None,
               "switched": {"reader": model_switch.reading(conn, c), "embeddings": model_switch.search(conn, c)}
               if section == "models" else {}}
        levels = level.raised(conn, c)
        reader, known = models.reader_words(conn, c), own_names.known(conn, only_yours=True, yours=own_accounts.sure_ids(conn, c))[0]
    ctx["wrong"] = models.needs_a_look(ctx["roles"])
    now = datetime.now(cfg.tz(c))
    for role in ctx["roles"]:
        role.last = _day_and_time(role.last.astimezone(now.tzinfo), now) if role.last else None
        if role.test:
            role.test["when"] = _day_and_time(datetime.fromtimestamp(role.test["at"], now.tzinfo), now)
    ui = {key for key, source in sources.items() if source == "ui"}
    fields = {f.key: f for r in sec.rows for f in r.fields}
    changed = {key: {"label": fields[key].label, "here": settings_page.words(fields[key], settings_page.current(c, fields[key])),
                     "yaml": settings_page.words(fields[key], theirs)}
               for key, theirs in settings_page.changed_here(c, cfg.yaml_alone(), sources, sec).items()}
    r = render(request, "settings.html", sections=settings_page.SECTIONS, sec=sec, index=index, sp=settings_page, offered=lambda f: settings_page.offered(f, c),
               values={key: settings_page.current(c, f) for key, f in fields.items()}, changed=changed, telegram=telegram,
               summaries={s.id: settings_page.summary(s, c, telegram, reader, known) for s in settings_page.SECTIONS},
               known_names=settings_page.not_set(c, known), signin=signin_ctx, nightly=bool(c.get("import.platforms.telegram.api_pull")),
               details=settings_page.details(c, ui, sec), others=settings_page.others(c, ui, figures_to) if section == "server" else [],
               unread={key: u for key, f in fields.items() if (u := settings_page.unread(c, f))},
               unread_elsewhere=section == "importing" and settings_page.unread_elsewhere(c),
               tz=cfg.tz_name(c), env=c.env, rewrites=settings_page.CONFIRM, levels=levels, ways=level.ways(c), **ctx)
    if signin_ctx and (to := signin.origin(signin_ctx["oidc"]["issuer"] or "")):
        # Test sign-in posts here and is sent on to the provider; the page's form-action has to allow it
        r.headers["content-security-policy"] = guard.csp((to,))
    return r


def _times(conn, c) -> dict:
    """The clock now, and when each schedule runs next, in the app's time zone."""
    now = datetime.now(cfg.tz(c))
    hours, backup = schedules.analysis(c, now), schedules.backup(conn, c, now)
    pull = schedules.next_pull(c, now)
    zone = "the server's environment" if "timezone" in c.env else "config.yaml" if cfg.in_yaml("timezone") else ""
    return {"now": f"{now:%H:%M}", "zone_from": zone, "unknown": cfg.unknown_zone(c),
            "pull": pull and schedules.when(pull, now), "pull_schedule": schedules.pull_schedule(c),
            "hours": hours and {**hours, "next": schedules.when(hours["next"], now)},
            "reminder": reminder.in_words(conn),
            "backup": {**backup, "next": schedules.when(backup["next"], now),
                       "silent": backup["silent"] and schedules.when(backup["silent"], now)}
            if backup and "next" in backup else backup}


@router.get("/settings", response_class=HTMLResponse)
def settings_index(request: Request):
    """The list of sections; on a computer the first section opens beside it."""
    return _settings(request, settings_page.SECTIONS[0].id, index=True)


@router.get("/settings/{section}", response_class=HTMLResponse)
def settings_section(request: Request, section: str):
    if section in settings_page.MOVED:
        return RedirectResponse(f"/settings/{settings_page.MOVED[section]}", status_code=308)
    if section not in settings_page.BY_ID and section != "signin":
        return RedirectResponse("/settings", status_code=303)
    return _settings(request, section, index=False)


def _after_settings(conn, section: str, changed) -> str:
    """Start the work a section's changed settings call for; says what was started."""
    after, notes = cfg.Config.load(conn), ""
    if any(settings_page.works_out_figures(section, key) for key in changed):
        jobs.enqueue(conn, "rollups", {}, priority=30)
        notes += " " + readiness.figures("The figures are being rebuilt.")
    if photos.SETTING in changed and not photos.on(after):
        photos.keep_only(conn, [])
    if "analysis.session_gap_hours" in changed:
        notes += f" {rebuild.regroup_all(conn):,} chats are being grouped into conversations again."
    if "analysis.own_model_reads" in changed:
        n = rebuild.after_reads(conn, after)
        notes += (f" Summaries in {n:,} chats are being written again." if n is not None else
                  " The summaries are written again once the app knows that your own model is on your network.")
    return notes


@router.post("/settings/models/test")
def test_model(role: str = Form("")):
    """Ask the worker to test one model (#392)."""
    with db.tx() as conn:
        known = {r.id: r for r in models.roles(conn, cfg.Config.load(conn))}
        if role not in known or not known[role].can_test:
            return RedirectResponse("/settings/models?error=" + quote_plus("There is no model to test there."), status_code=303)
        model_test.ask(conn, role)
    return RedirectResponse(f"/settings/models#{known[role].id}", status_code=303)


@router.post("/settings/models/meaning")
def index_by_meaning(on: str = Form("")):
    """Start or stop the index by meaning of your messages where there is no graphics card (#295)."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        now = passage_vectors.state(conn, c)
        if on == "1" and now and now["asks"]:
            passage_vectors.start(conn, c)
        elif on == "0":
            passage_vectors.stop(conn)
    return RedirectResponse("/settings/models#embeddings", status_code=303)


@router.post("/settings/models/again")
def make_again(request: Request, confirmed: str = Form("")):
    """Make the summaries of an earlier reading model again (#411): what that does and how long it takes first."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        switch = model_switch.reading(conn, c)
        if switch is None or switch["running"]:
            return RedirectResponse("/settings/models?msg=" + quote_plus(
                "They are being made again already." if switch else "No summary is left to make again."), status_code=303)
        if confirmed != "1":
            n, each = switch["left"], switch["each"]
            lines = [f"{n:,} conversation{'s get' if n != 1 else ' gets'} a new summary, {switch['takes']} on your own model.",
                     "Until each one is made again, its old summary stays. Topics, follow-ups and ratings follow for each person, "
                     "and your own profile at the end."]
            if not switch["own_pace"]:
                lines.append(f"{switch['new']} may be faster or slower: it hasn't written enough summaries yet to time it.")
            return render(request, "settings_confirm.html", sec=settings_page.BY_ID["models"], action="/settings/models/again",
                          items=[{"title": f"Summaries by {' and '.join(switch['old'])}, made again with {switch['new']}", "lines": lines}],
                          switch=switch, fields=[], window=_window(c, n * each), each=_each(each),
                          measured=each != rebuild.FALLBACK_SECONDS, saves=False)
        n = model_switch.make_again(conn, c)
    return RedirectResponse("/settings/models?msg=" + quote_plus(
        f"Summaries in {n:,} chat{'s' if n != 1 else ''} are being made again.") + "#reader", status_code=303)


@router.post("/settings/models/keep")
def keep_earlier():
    """Leave the earlier model's summaries as they are, so that Status stops asking (#411)."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if (switch := model_switch.reading(conn, c)) and switch["by_itself"]:  # a page from before that was so
            return RedirectResponse("/status?msg=" + quote_plus("They can't all be kept: some are made again by themselves."),
                                    status_code=303)
        model_switch.keep(conn, c)
    return RedirectResponse("/status?msg=" + quote_plus("The earlier summaries stay as they are. Settings, under Models, can "
                                                        "still make them again."), status_code=303)


@router.post("/settings/models/hide")
def hide_switch():
    """Put the notice about the earlier model's summaries away (#511)."""
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        if not (switch := model_switch.reading(conn, c)) or not switch["by_itself"]:  # a page from before that was so
            return RedirectResponse("/status?msg=" + quote_plus("Nothing was hidden, as that notice has changed."), status_code=303)
        model_switch.hide(conn, c)
    return RedirectResponse("/status?msg=" + quote_plus("Hidden. Settings, under Models, still says how many summaries are by the earlier model."),
                            status_code=303)


@router.post("/settings/{section}")
async def save_settings(request: Request, section: str):
    """Save one section. Nothing is stored unless every value in it is valid."""
    if section in settings_page.MOVED:  # a form left open over the upgrade, whose fields are in other sections now
        return RedirectResponse(f"/settings/{settings_page.MOVED[section]}?error=" + quote_plus(
            "Settings moved while that page was open, so nothing was saved. Make the change here."), status_code=303)
    sec = settings_page.BY_ID.get(section)
    if sec is None:
        return RedirectResponse("/settings", status_code=303)
    form = await request.form()
    if moved := next((s for s in settings_page.SECTIONS if s is not sec and any(f.key in form for r in s.rows for f in r.fields)), None):
        return RedirectResponse(f"/settings/{moved.id}?error=" + quote_plus(
            "Settings moved while that page was open, so nothing was saved. Make the change here."), status_code=303)
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        changes = {}
        try:
            for row in sec.rows:
                for f in row.fields:
                    now = settings_page.current(c, f)
                    # set in the server's environment, which wins, or switched off in the demo: its control is disabled
                    if f.key in form.getlist("not_offered"):  # the page had no box for it, which isn't one left unticked
                        continue
                    if f.key in c.env or not settings_page.offered(f, c) or (f.key in settings_page.CONFIRM and demo_off.reason("rewrite")):
                        continue
                    if f.kind not in ("bool", "tick") and f.key not in form:  # a control the page left out or disabled
                        continue
                    val = settings_page.parse(f, settings_page.submitted(f, form), now)
                    if settings_page.to_save(c, f, val, now, form):
                        changes[f.key] = val
        except settings_page.Invalid as e:
            return _go(f"/settings/{section}?error={quote_plus(str(e))}", "/settings")
        rewrites = [k for k in settings_page.CONFIRM if k in changes]
        if rewrites and form.get("confirmed") != "1":
            return _settings_confirm(request, conn, c, sec, form, changes, rewrites)
        if (off := privacy_level.drops(c, changes)) and (ask := privacy_level.proof(request, conn, c, sec, form, off, request.url.path)):
            return ask
        for key, val in changes.items():
            cfg.set_ui_setting(conn, key, val)
        msg = "Saved." + _after_settings(conn, section, changes) if changes else "Nothing changed."
    return _go(f"/settings/{section}?msg={quote_plus(msg)}", "/settings")


def _settings_confirm(request, conn, c, sec, form, changes, rewrites, action=""):
    """Before a change that rewrites summaries: what it does and how long it takes, with the form kept. action is
    where the answer goes when it isn't the section's own save."""
    secs = rebuild.seconds_per_summary(conn)
    items = []
    for key in rewrites:
        f = settings_page.FIELDS[key]
        if key == "analysis.session_gap_hours":
            now = conn.execute("SELECT count(*) FROM sessions").fetchone()[0]
            total, summarised = rebuild.conversations_with_gap(conn, c, float(changes[key]))
            items.append({"title": f"Conversation gap: {settings_page.words(f, settings_page.current(c, f))} "
                                   f"to {settings_page.words(f, changes[key])}",
                          "lines": [f"Conversations now: {now:,}. With the new gap: {total:,}, of which "
                                    f"{summarised:,} are in chats that get summaries.",
                                    f"Every conversation that changes gets a new summary: up to {summarised:,}, "
                                    f"{rebuild.how_long(summarised * secs)} on your own model."],
                          "seconds": summarised * secs})
        else:
            n = rebuild.summaries_now(conn, c)
            waits = changes[key] == "names" and not gate.reader_on_network(c)
            items.append({"title": f"What your own model reads: {settings_page.words(f, changes[key]).lower()}",
                          "lines": [f"Every summary is written again: {n:,} conversations, "
                                    f"{rebuild.how_long(n * secs)} on your own model.",
                                    "Until each one is rewritten, its old summary stays.",
                                    *([f"This waits until the app knows that your own model is on your network. Now "
                                       f"{gate.why_stand_ins(c)}, so it goes on reading stand-ins. Settings, Models says "
                                       "what to check."] if waits else [])],
                          "seconds": n * secs})
    fields = [(k, v) for k, v in form.multi_items() if k != "confirmed"]
    return render(request, "settings_confirm.html", sec=sec, action=action or f"/settings/{sec.id}", items=items, fields=fields,
                  window=_window(c, sum(i["seconds"] for i in items)), each=_each(secs),
                  measured=secs != rebuild.FALLBACK_SECONDS, saves=True)


def _names_confirm(request, conn, c, sec, changes, gone):
    """Before going back clears any of your names: which ones, whether the app knows each from elsewhere, and what else
    goes back."""
    known = {name.casefold() for names in own_names.known(conn) for name in names}
    others = [f"{f.label}: {settings_page.words(f, settings_page.current(c, f))} to {settings_page.words(f, theirs)}"
              for key, theirs in changes.items() if key != settings_page.NAMES for f in [settings_page.FIELDS[key]]]
    return render(request, "settings_names_confirm.html", sec=sec, action=request.url.path, others=others,
                  names={name: name.casefold() in known for name in gone},
                  stay=", ".join(changes[settings_page.NAMES] or []))


def _each(seconds: float) -> str:
    n = round(seconds)
    return f"about {n} second{'s' if n != 1 else ''}" if n else "less than a second"


def _window(c, seconds: float) -> str | None:
    """How many days that much work takes when model jobs have set hours."""
    hours = rebuild.parse_hours(c.get("analysis.llm_hours"))
    if not hours or hours[0] == hours[1]:  # the same time twice is the whole day
        return None
    span = (datetime.combine(date.today(), hours[1]) - datetime.combine(date.today(), hours[0])).seconds
    days = max(1, -(-int(seconds) // max(span, 1)))
    return (f"Summaries run only {hours[0]:%H:%M} to {hours[1]:%H:%M}, {cfg.tz_name(c)} time, so this takes about {days} "
            f"day{'s' if days != 1 else ''}.")


@router.post("/settings/{section}/reset")
@router.post("/settings/{section}/reset/{key}")
async def reset_settings(request: Request, section: str, key: str = ""):
    """Go back to config.yaml, or to the default without one, for one setting or for every one changed in the section:
    drop what the page stored. It asks first where that writes summaries again, as saving the same value would, and where
    it clears any of your names (#623). Going back for every setting never switches sending to an outside model on: that
    takes its own button, or Yes on the page."""
    if key in cfg.OWN_MODEL_ONLY and not cfg.reader_left_out():  # a choice that Settings doesn't offer here (#400): Status has the button
        with db.tx() as conn:
            conn.execute("DELETE FROM settings WHERE key = %s AND source = 'ui'", (key,))
            cfg.sync_yaml_to_settings(conn)
        return RedirectResponse("/status?msg=" + quote_plus("Cleared the old choice. Your own model answers questions, "
                                                            "as before."), status_code=303)
    sec = settings_page.BY_ID.get(section)
    if sec is None or (key and all(key != f.key for r in sec.rows for f in r.fields)):
        return RedirectResponse("/settings", status_code=303)
    form = await request.form()
    with db.tx() as conn:
        c = cfg.Config.load(conn)
        sources = dict(conn.execute("SELECT key, source FROM settings").fetchall())
        changes = settings_page.changed_here(c, cfg.yaml_alone(), sources, sec)
        if key:
            changes = {k: v for k, v in changes.items() if k == key}
        changes = {k: v for k, v in changes.items() if not (k in settings_page.CONFIRM and demo_off.reason("rewrite"))}
        stays_off = not key and changes.get("analysis.outside.enabled") is True
        if stays_off:
            del changes["analysis.outside.enabled"]
        rewrites = [k for k in settings_page.CONFIRM if k in changes]
        if rewrites and form.get("confirmed") != "1":
            return _settings_confirm(request, conn, c, sec, form, changes, rewrites, action=request.url.path)
        # the answer says which names it showed, so one added since is asked about too
        if (gone := settings_page.names_gone(c, changes)) and not set(gone) <= set(form.getlist("cleared")):
            return _names_confirm(request, conn, c, sec, changes, gone)
        if (off := privacy_level.drops(c, changes)) and (ask := privacy_level.proof(request, conn, c, sec, form, off, request.url.path)):
            return ask
        conn.execute("DELETE FROM settings WHERE key = ANY(%s) AND source = 'ui'", (list(changes),))
        cfg.sync_yaml_to_settings(conn)
        notes = _after_settings(conn, section, changes) if changes else ""
    n = len(changes)
    before = "the config.yaml value" if cfg.has_yaml() else "the default"
    msg = (f"{settings_page.FIELDS[key].label} uses {before} again." if key else
           f"{n} setting{'s use' if n != 1 else ' uses'} {before} again." if n else "Nothing changed.")
    if stays_off:
        notes += (" Sending to an outside model stays No here, though config.yaml says Yes. To switch it on, choose Yes, "
                  "or use its own button under See what differs.")
    return RedirectResponse(f"/settings/{sec.id}?msg={quote_plus(msg + notes)}", status_code=303)


@router.post("/settings/revoke/{job_type}")
def revoke(job_type: str):
    with db.tx() as conn:
        outbound.revoke_type(conn, job_type)
    return RedirectResponse("/requests#approved", status_code=303)
