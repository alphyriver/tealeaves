"""The settings page: seven sections of settings in plain words, each with what it is set to now (#224).

Every control writes one key in UI_KEYS (config.py). A value changed here wins over config.yaml from then on: the
row says "Changed here", and one line per section counts them and offers to go back to config.yaml. A key set in the
server's environment (TEALEAVES__*, #271) wins over both: its control is shown but can't be changed. Each row's Details
say its default, where its value comes from and what a change does, from settings_list.py (#395), which also names the
settings that have no control here: Server lists those, with the line that sets each. Sign-in has a page of its own,
reached from Account.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from markupsafe import Markup, escape

from .. import config as cfg, logs, rebuild, runs, schedules, settings_list
from .. import words as vocab
from ..metrics import push
from ..privacy import outbound


@dataclass
class Field:
    key: str
    kind: str              # text_list, int, limit, date, bool, tick, choice, radio, time, hours, telegram_id
    label: str             # names the control for screen readers, and in "Changed here" notes
    unit: str = ""
    choices: tuple = ()    # (value, words) pairs for choice and radio, and for tick: ticked, then not
    low: int = 0
    high: int = 10 ** 9


@dataclass
class Row:
    id: str
    title: str
    explain: str
    fields: list[Field] = field(default_factory=list)
    less: bool = False     # under "Changed less often"
    outside: bool = False  # matters only while sending to an outside model is Yes, and shows only then


@dataclass
class Section:
    id: str
    title: str
    intro: str
    rows: list[Row]


ROUTE_ROWS = [("session_summary", "Summaries"), ("person_labels", "How someone comes across"),
              ("open_loops", vocab.FOLLOW_UPS_TITLE), ("topics", "Topics"), ("self_profile", "Your own profile"), ("ask", "Questions you ask")]

CHECK_ROWS = [("check_labels", "Conversation labels"), ("check_short", "Short conversations"),
             ("check_pairs", "Model comparison pairs"), ("check_traits", "Trait ratings"),
             ("check_politeness", "Politeness ratings")]
CHECK_CHOICES = (("none", "Off"), ("mcp", "On"))

SECTIONS = [
    Section("account", "Account", "Who you are in your chats, and who can open tealeaves.", [
        Row("names", "Your names",
            "Names and nicknames people use for you, separated by commas. Used to find your messages and to replace "
            "your name with Self in anything that leaves.",
            [Field("me.names", "text_list", "Your names, separated by commas")]),
        Row("telegram_id", "Your Telegram account",
            "Messages from this account count as yours. An export of a single chat doesn't say which account is "
            "yours, so it needs your Telegram user id here.",
            [Field("me.telegram_user_id", "telegram_id", "Telegram user id")]),
        Row("yours", "Accounts and names that count as you",
            "Take back what isn't you, and its messages go to whoever sent them."),
        Row("searches", "Recent searches", "Your last 10, shown under the search box. Off deletes them."),
        Row("signin", "Sign-in", "Accounts that may open tealeaves, and the sign-in methods."),
    ]),
    Section("importing", "Importing", "What tealeaves reads, from which chats and how far back.", [
        Row("tg_chats", "Which chats", "Chosen chat by chat, with what happens when a new chat appears."),
        Row("group_limit", "Largest group to analyse", "Groups with more members than this are left out.",
            [Field("filters.group_size_limit", "int", "Largest group to analyse", "members", low=2, high=100000)]),
        Row("also", "Also import", "Left out unless ticked.",
            [Field("filters.include_channels", "bool", "Channels"),
             Field("filters.include_bots", "bool", "Bots"),
             Field("filters.include_saved_messages", "bool", "Saved Messages")]),
        Row("history_from", "Start from", "Messages before this date are not read. Empty reads the whole history.",
            [Field("filters.history_from", "date", "Start date")]),
        Row("edits", "Look for edits", "Messages from this many days back are fetched again, so edits replace the "
            "stored copy.",
            [Field("import.edit_recheck_days", "choice", "Look for edits",
                   choices=((7, "7 days"), (30, "30 days"), (0, "Never")))]),
        Row("pictures", "Profile pictures",
            "The current picture of each person you track or analyse, and your own, kept on this server. Keeping someone "
            "out, or no longer tracking them, deletes theirs. Off deletes them all and shows initials.",
            [Field("import.platforms.telegram.profile_pictures", "choice", "Profile pictures",
                   choices=((True, "On"), (False, "Off")))]),
    ]),
    Section("schedules", "Schedules", "When each part runs, and in which time zone.", [
        Row("time_zone", "Time zone", "Every date and time in tealeaves is in it, and so are the first two schedules below."),
        Row("pull_time", "Daily pull",
            "Fetches new messages of the chats you chose from Telegram. Mood scoring and the figures follow as soon as "
            "messages come in, at any time of day.",
            [Field("import.schedule", "time", "Daily pull time")]),
        Row("llm_hours", "Hours for analysis",
            "When jobs may ask a language model: summaries, ratings, topics, follow-ups and the questions you ask. Outside "
            "these hours they wait, which leaves the graphics card free. The hours can go over midnight.",
            [Field("analysis.llm_hours", "hours", "Hours for analysis")]),
        Row("reminder", "Reminder", "A message about your follow-ups, to your phone or by email."),
        Row("backups", "Backups", "An encrypted copy of the whole database, every night, by the backup service."),
    ]),
    Section("analysis", "Analysis", "What the worker writes, and for whom.", [
        Row("who", "Who gets summaries", "Everyone takes much longer.",
            [Field("analysis.tracked_only_llm", "choice", "Who gets summaries",
                   choices=((True, "Tracked people"), (False, "Everyone")))]),
        Row("events", "Life events in summaries",
            "Stays off until testing shows summaries with events are more accurate."),
        Row("gap", "Conversation gap",
            "A longer pause starts a new conversation. Changing it regroups every chat; you see how long that takes "
            "before anything changes.",
            [Field("analysis.session_gap_hours", "int", "Conversation gap", "hours", low=1, high=72)],
            less=True),
        Row("windows", "How far back the model looks", "For ratings and for follow-ups.",
            [Field("analysis.label_window_days", "int", "Ratings", "days", low=7, high=3650),
             Field("analysis.label_min_words", "int", "Fewest words for a rating", low=0, high=10 ** 6),
             Field("analysis.open_loops_window_days", "int", vocab.FOLLOW_UPS_TITLE, "days", low=1, high=3650)],
            less=True),
        Row("length", "Conversation length",
            "In messages. Longer ones are summarised from their first and last messages; shorter ones get no summary, "
            "unless one asks a question or names a day or a time.",
            [Field("analysis.max_session_messages", "int", "Longest sent", low=20, high=5000),
             Field("analysis.summary_min_messages", "int", "Shortest summarised", low=1, high=50)],
            less=True),
        Row("runs", "Runs kept", "Past runs that keep their numbers for comparing. 0 keeps none.",
            [Field("analysis.rollup_history_runs", "int", "Runs kept", "runs", low=0, high=1000)],
            less=True),
    ]),
    Section("sharing", "Sharing", "What may be sent to an outside model or a connected app. Anything sent there uses "
            "stand-ins such as Person_001 for the names tealeaves finds, but a name can be missed. Only the privacy level As written sends the real ones.", [
        Row("level", "Privacy level", "What has to hold before text from your chats leaves."),
        Row("where", "Where text can go", ""),
        Row("outside", "Sending to an outside model",
            "With No, every job runs on your own model. With Yes, only the jobs you choose are sent to an outside "
            "one, and only while the privacy level above allows it.",
            [Field("analysis.outside.enabled", "radio", "Sending to an outside model",
                   choices=((False, "No, only my own model"), (True, "Yes, for the jobs I choose")))]),
        Row("asking", "Asking before a send", "Approve a kind of request for 30 days, or be asked about each one.",
            [Field("analysis.outside.require_preview", "choice", "Asking before a send",
                   choices=(("per_job_type", "Approve a kind for 30 days"), ("always", "Ask about every request")))],
            outside=True),
        Row("routes", "Where each job runs", "Your own model or the outside model, job by job.",
            [Field(f"analysis.routes.{j}", "choice", words, choices=(("local", "Own model"), ("outside", "Outside model")))
             for j, words in ROUTE_ROWS],
            outside=True),
        Row("budget", "Monthly budget",
            "Of the outside model alone. Requests over it wait for next month; one larger than the whole budget waits until you raise it.",
            [Field("analysis.outside.monthly_token_budget", "limit", "Monthly budget", "tokens", low=1, high=10 ** 10)],
            outside=True),
        Row("checks", "Privacy checks",
            "Anything sent to an outside model or a connected app goes through these. The extra check has your own model "
            "reread it: slower, catches more. On the level Careful, text is sent only while it is on.",
            [Field("anonymiser.presidio", "bool", "Name finder (Presidio)"),
             Field(cfg.WITHOUT_OWN_MODEL, "bool", "I have no model of my own: go without the extra check"),
             Field("anonymiser.llm_sweep", "bool", "Extra check"),
             Field("anonymiser.llm_sweep_mcp", "bool", "Extra check of figures too, for connected apps"),
             Field("anonymiser.dates", "tick", "Dates as \"3 days ago\"",
                   choices=(("relative", "as \"3 days ago\""), ("exact", "as the date")))]),
        Row("own_reads", "What your own model reads",
            "Switching writes every summary again; you see how long that takes before anything changes.",
            [Field("analysis.own_model_reads", "choice", "What your own model reads",
                   choices=(("names", "Real names"), ("stand_ins", "Stand-ins")))]),
        Row("reviewer-checks", "Checks by the reviewing model",
            "An AI client connected with a token given Checks by the reviewing model labels these. The first of each "
            "kind waits for your OK.",
            [Field(f"analysis.routes.{j}", "choice", words, choices=CHECK_CHOICES) for j, words in CHECK_ROWS]),
    ]),
    Section("models", "Models", "Which model does what, where it runs, and the line that changes it. Models are set on "
            "the server, in files or by the tool that deploys it, but for a key for an outside model.", []),
    Section("server", "Server", "How the server runs. Most of it is set in files and read at start-up.", [
        Row("timeout", "Model timeout",
            "How long to wait for one answer. A job that runs out of time three times fails, and the others go on. The "
            "model gateway has a limit of its own, and the lower of the two applies.",
            [Field("llm.timeout_seconds", "int", "Model timeout", "seconds", low=10, high=7200)]),
        Row("series", "Smallest chat on the dashboards", "Smaller chats get no series of their own in Grafana.",
            [Field("metrics.min_messages_for_series", "int", "Smallest chat on the dashboards", "messages",
                   low=0, high=10 ** 6)]),
    ]),
]

BY_ID = {s.id: s for s in SECTIONS}
# Sign-in, a page of its own under Account: its forms are in signin.py.
SIGN_IN = Section("signin", "Sign-in", "Who can open tealeaves and how they prove it.", [])
# Until 0.12.0 there were seven sections; their addresses lead to where the settings went. Schedules has a new address
# because browsers keep the redirect of the old one, which led to Importing in 0.12.0.
MOVED = {"you": "account", "schedule": "schedules", "privacy": "sharing"}
REBUILDS_FIGURES = {"importing", "analysis", "server"}
LEAVES_FIGURES = {"import.edit_recheck_days", "import.platforms.telegram.profile_pictures",
                  "llm.timeout_seconds"}  # of those sections, what no figure reads
CONFIRM = ("analysis.session_gap_hours", "analysis.own_model_reads")  # changes that rewrite summaries
NAMES = "me.names"
FIELDS = {f.key: f for s in SECTIONS for r in s.rows for f in r.fields}


NUMBER_MAX = 100  # the most characters read as a number; more is refused without being read (#320)


class Invalid(ValueError):
    pass


def daily_time(cron: str | None) -> str | None:
    """"30 3 * * *" -> "03:30"; None for anything that isn't once a day."""
    m = re.fullmatch(r"(\d{1,2}) (\d{1,2}) \* \* \*", (cron or "").strip())
    if not m or int(m[1]) > 59 or int(m[2]) > 23:
        return None
    return f"{int(m[2]):02d}:{int(m[1]):02d}"


HOURS = ("01:00", "07:00")  # what the page offers first


def hours(value: Any) -> tuple[str, str] | None:
    """"22:00-06:00" -> ("22:00", "06:00"); None for whenever there is work."""
    found = rebuild.parse_hours(value)
    return found and (f"{found[0]:%H:%M}", f"{found[1]:%H:%M}")


LIMIT = 2_000_000  # the tokens that the page offers first when there is no limit


def submitted(f: Field, form: Any) -> str | None:
    """What a form holds for a control. The hours are three of them: whenever or only between, from, and to. A limit is two: a
    number or none, and the number."""
    raw = form.get(f.key)
    if f.kind == "limit" and raw == "up_to":
        return form.get(f.key + ".most") or ""
    if f.kind == "hours" and raw == "between":
        return f"{form.get(f.key + '.from') or ''}-{form.get(f.key + '.to') or ''}"
    return raw


def to_save(c: cfg.Config, f: Field, val: Any, now: Any, form: Any) -> bool:
    """Whether to save what a page held for a control. For a switch that lets chats in, only when it was changed on that page, or
    couldn't be read there: a page that was open since before config.yaml changed would undo that (#655). One that doesn't say
    how the box was shown can only make such a switch stricter then."""
    shown = form.get(f"{f.key}.shown") if f.key in cfg.KEEPS_OUT else None
    if shown:
        return shown == "unread" or val != (shown == "on")
    return not val if unread(c, f) else val != now


def words(f: Field, value: Any) -> str:
    """A stored value in the words the page uses for it."""
    if f.kind == "bool":
        return "on" if value else "off"
    if f.kind in ("choice", "radio"):
        return next((w for v, w in f.choices if v == value), str(value))
    if f.kind == "tick":
        return next(w for v, w in f.choices if v == value)
    if f.kind == "limit" and not value:
        return "no limit"
    if f.kind in ("int", "limit"):
        return f"{int(value):,} {f.unit}".strip() if value is not None else "not set"
    if f.kind == "date":
        return str(value) if value else "the whole history"
    if f.kind == "text_list":
        return ", ".join(value) if value else "none"
    if f.kind == "time":
        return daily_time(value) or f"the schedule {value}"
    if f.kind == "hours":
        return "{} to {}".format(*hours(value)) if hours(value) else "whenever there's work"
    if f.kind == "telegram_id":
        return str(value) if value else "not set"
    return str(value)


def current(c: cfg.Config, f: Field) -> Any:
    if f.key == "analysis.outside.enabled":
        return cfg.outside_enabled(c)
    if f.key.removeprefix("analysis.routes.") in cfg.CHECK_JOB_TYPES:
        return "mcp" if c.get(f.key) == "mcp" else "none"  # unset, or anything else, is off
    v = c.get(f.key)
    if f.kind == "bool" and f.key in cfg.KEEPS_OUT:  # one that can't be read isn't ticked (#647)
        return v is True and not unread(c, f)
    if f.key == "anonymiser.dates":
        return "relative" if v == "relative" else "exact"
    return v


def offered(f: Field, c: cfg.Config) -> bool:
    """Whether the control means anything here. Where questions are answered is a choice only without a model of your own, and so is
    going without the extra check, whose own switches change nothing while that is on (#8)."""
    if f.key in ("anonymiser.llm_sweep", "anonymiser.llm_sweep_mcp"):
        return not cfg.without_own_model(c)
    return f.key not in (*cfg.OWN_MODEL_ONLY, cfg.WITHOUT_OWN_MODEL) or cfg.reader_left_out()


def unread(c: cfg.Config, f: Field) -> cfg.Unread | None:
    """What stops imports because of this switch: its value or its name can't be read. Its box is shown unticked, and saving
    the page stores that, as nothing else on it would (#655)."""
    return next((u for u in c.unread if f.key == u.looks_like or f.key in u.keys), None) if f.kind == "bool" else None


def unread_elsewhere(c: cfg.Config) -> bool:
    """Whether anything stops imports that no row of Importing says, such as a filters: that is there twice."""
    here = {f.key for f in FIELDS.values() if unread(c, f)}
    if misread(c.get("filters.history_from")):
        here.add("filters.history_from")
    return any(({u.looks_like} if u.looks_like else set(u.keys)) - here for u in c.unread)


def misread(start_date: Any) -> bool:
    """Whether the start date set in config.yaml or .env is no date, so that its control is empty (#640)."""
    return not cfg.KEEPS_OUT["filters.history_from"][0](start_date)


def choices(f: Field, value: Any) -> tuple:
    """The options for a choice, plus the current value when config.yaml set one the page doesn't offer."""
    if f.kind != "choice" or any(v == value for v, _ in f.choices) or value is None:
        return f.choices
    if f.key == "import.edit_recheck_days":
        return f.choices + ((value, f"{value} days"),)
    if f.key == "analysis.outside.require_preview" and value == "never":
        return f.choices + (("never", "Send without asking" + (", but for your questions" if cfg.reader_left_out() else "")),)
    return f.choices + ((value, str(value)),)


def parse(f: Field, raw: str | None, now: Any) -> Any:
    """The value to store for a submitted control; raises Invalid with what to fix."""
    raw = (raw or "").strip()
    if f.kind == "bool":
        return raw == "on"
    if f.kind == "tick":
        return f.choices[0 if raw == "on" else 1][0]
    if f.kind in ("choice", "radio"):
        for v, _ in choices(f, now):
            if str(v) == raw:
                return v
        raise Invalid(f"{f.label}: pick one of the choices.")
    if f.kind == "limit" and raw == "none":
        return 0
    if f.kind in ("int", "limit"):
        # "3 hours", "2,000 words": the number, then anything that isn't one
        m = re.fullmatch(r"(\d+)\D*", re.sub(r"[,\s]", "", raw)) if len(raw) <= NUMBER_MAX else None
        if not m or not f.low <= int(m[1]) <= f.high:
            raise Invalid(f"{f.label}: enter a whole number from {f.low:,} to {f.high:,}{', or choose No limit' if f.kind == 'limit' else ''}.")
        return int(m[1])
    if f.kind == "date":
        if not raw:  # a date in config.yaml that can't be read leaves the control empty, which clears nothing
            return now if misread(now) else None
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            raise Invalid(f"{f.label}: pick a date, or leave it empty for the whole history.") from None
    if f.kind == "text_list":
        return [x.strip() for x in raw.split(",") if x.strip()]
    if f.kind == "time":
        if not raw and daily_time(now) is None:
            return now  # a config.yaml schedule the page can't show as a time, left alone
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
        if not m or int(m[1]) > 23 or int(m[2]) > 59:
            raise Invalid(f"{f.label}: enter a time such as 03:00.")
        return f"{int(m[2])} {int(m[1])} * * *"
    if f.kind == "hours":
        if raw == "any":
            return now if hours(now) is None else None
        picked = hours(raw)
        if not picked:
            raise Invalid(f"{f.label}: enter both times, such as 22:00 and 06:00.")
        if hours(now) == picked:
            return now
        if picked[0] == picked[1]:
            raise Invalid(f"{f.label}: the two times are the same. For the whole day, choose Whenever there's work.")
        return "-".join(picked)
    if f.kind == "telegram_id":
        if not raw:
            return None
        if len(raw) > NUMBER_MAX or not re.fullmatch(r"\d+", raw):
            raise Invalid(f"{f.label}: enter the number only, or leave it empty.")
        return int(raw)
    return raw


def not_set(c: cfg.Config, known: Iterable[str]) -> list[str]:
    """Your names that no setting has: from an export or your Telegram account (own_names)."""
    here = {str(name).casefold() for name in c.get("me.names") or []}
    return [name for name in known if name.casefold() not in here]


def summary(section: Section, c: cfg.Config, telegram: bool, reader: str = "", known: Iterable[str] = ()) -> str:
    """What a section is set to now, in a few words, for the list of sections. telegram: whether it is connected.
    reader: which model writes the summaries (models.reader_words). known: your names that no setting gave (own_names)."""
    if section.id == "models":
        return reader
    if section.id == "account":
        n = len(c.get("me.names") or []) + len(not_set(c, known))
        return f"{n or 'No'} name{'s' if n != 1 else ''}, Telegram {'' if telegram else 'not '}connected"
    if section.id == "importing":
        if not c.get("import.platforms.telegram.api_pull"):
            return "Pulled when you ask"
        now = datetime.now(cfg.tz(c))
        pull = schedules.next_pull(c, now)
        if pull is None:
            return "No pull by itself: its schedule can't be read"
        if not telegram:
            return "Pulls wait for Telegram"
        if daily_time(schedules.pull_schedule(c)):
            return "Pulled every day"
        return f"Next pull {schedules.when(pull, now)}"
    if section.id == "schedules":
        return f"{cfg.tz_name(c)} time"
    if section.id == "analysis":
        return words(FIELDS["analysis.tracked_only_llm"], bool(c.get("analysis.tracked_only_llm", True)))
    if section.id == "sharing":
        if not cfg.outside_enabled(c):
            return "Outside model off"
        return "Outside model, " + ("for chosen jobs" if any(cfg.route(c, j) == "outside" for j, _ in ROUTE_ROWS)
                                    else "no job chosen")
    return "Mostly set in .env" if section.id == "server" else ""


def rich(text: str) -> Markup:
    """A sentence of the settings list for the page: `code` as code, and a link's words without the docs' address."""
    text = str(escape(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)))
    return Markup(re.sub(r"`([^`]+)`", r"<code>\1</code>", text))


SOURCES = {"environment": "the server's environment", "app": "a change here", "config.yaml": "config.yaml",
           "default": "the default"}


def works_out_figures(section: str, key: str) -> bool:
    """Whether saving this key works the figures out again."""
    return section in REBUILDS_FIGURES and key not in LEAVES_FIGURES


def details(c: cfg.Config, ui: set[str], section: Section) -> dict[str, dict]:
    """What each row's Details say (#395): {row id: each field's default, where its value comes from and its line for
    .env, and what follows a change}."""
    yaml, out = set(cfg.flatten(cfg.own_yaml())), {}
    for row in section.rows:
        here = [f for f in row.fields if offered(f, c)]
        fields, after, locked = [], [], all(f.key in c.env for f in here)
        for f in here:
            unless = settings_list.BY_KEY[f.key].unless
            fields.append({"label": f.label, "default": words(f, settings_list.default(f.key, here=True)) +
                           (f", unless {unless}" if unless else ""),
                           "source": SOURCES[settings_list.source(c, ui, yaml, f.key)],
                           "line": cfg.env_line(f.key, current(c, f))})
            after.append(settings_list.after(f.key, works_out_figures(section.id, f.key), in_file=locked))
        if fields:
            out[row.id] = {"fields": fields, "locked": locked,
                           "after": " ".join(dict.fromkeys(a for a in after if a))}
    return out


def _said(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "none"
    return settings_list.as_written(value)


def is_address(key: str) -> bool:
    return key.endswith(("url", "endpoint"))


def _now(c: cfg.Config, key: str, figures_to: str = "") -> str:
    """A setting's value now, with what the server makes of it where that is more than the value. An address is shown
    without a name and password in it. figures_to: where the figures go (push.address)."""
    if key.startswith("llm.model_server.") and key != "llm.model_server.ids":
        try:
            kind, url = runs.model_server(c)
        except ValueError as e:  # a kind it doesn't know: Settings says so instead of failing
            kind, url = str(e), ""
        return kind if key.endswith("kind") else logs.plain_address(url) or "not set"
    if key == "timezone":
        return cfg.tz_name(c) + (f", as {name} isn't known" if (name := cfg.unknown_zone(c)) else "")
    value = figures_to or c.get(key) if key == push.ADDRESS else c.get(key)
    return _said(logs.plain_address(value) if is_address(key) and value else value)


def _source(c: cfg.Config, key: str, source: str, now: str) -> str:
    """Where the value now comes from. An unset model server is the reading model's own (runs.model_server), and figures
    can go on to the address they had before 0.13.0 (push.settle_address)."""
    if source == "default" and key in ("llm.model_server.kind", "llm.model_server.url") and now != _said(c.get(key)):
        return "the reading model's lines in .env" if os.environ.get("READER_API_BASE") else "the bundled Ollama"
    if source == "default" and key == push.ADDRESS and now != _said(c.get(key)):
        return "before 0.13.0, when it was the default"
    return SOURCES[source]


def others(c: cfg.Config, ui: set[str], figures_to: str = "") -> list[tuple[str, list[dict]]]:
    """The settings without a control on this page, by group: what each is, its value now and its default. figures_to:
    where the figures go (push.address)."""
    yaml, out = set(cfg.flatten(cfg.own_yaml())), []
    for group, (title, _about) in settings_list.GROUPS.items():
        rows = [{"name": s.name, "what": rich(f"{s.what}. {s.again}".strip()), "key": s.key, "now": (now := _now(c, s.key, figures_to)),
                 "default": _said(settings_list.default(s.key, here=True)),
                 "source": _source(c, s.key, settings_list.source(c, ui, yaml, s.key), now), "line": cfg.env_name(s.key),
                 "elsewhere": settings_list.ELSEWHERE.get(s.key)}
                for s in settings_list.SETTINGS
                if s.group == group and s.key not in FIELDS and not settings_list.in_env_only(s.key)]
        out.append((title, rows))
    return out


def changed_here(c: cfg.Config, yaml: dict, sources: dict, section: Section) -> dict[str, Any]:
    """{key: config.yaml's value, or the default} for each setting in the section changed on this page and differing
    from it. A key the server's environment sets isn't listed: the environment wins over both."""
    base = cfg.Config(yaml)
    return {f.key: current(base, f) for row in section.rows for f in row.fields
            if sources.get(f.key) == "ui" and f.key not in c.env and not unread(c, f) and current(base, f) != current(c, f)}


def names_gone(c: cfg.Config, changes: dict[str, Any]) -> list[str]:
    """Your names that these changes (changed_here) would clear."""
    if NAMES not in changes:
        return []
    stay = {str(name).casefold() for name in changes[NAMES] or []}
    return [str(name) for name in c.get(NAMES) or [] if str(name).casefold() not in stay]


def labels() -> dict[str, str]:
    return {j: outbound.purpose_label(j) for j, _ in ROUTE_ROWS}
