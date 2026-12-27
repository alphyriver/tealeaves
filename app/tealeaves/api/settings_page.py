"""The settings page: six sections of settings in plain words, each with what it is set to now (#224).

Every control writes one key in UI_KEYS (config.py). A value changed here wins over config.yaml from then on: the
row says "Changed here", and one line per section counts them and offers to go back to config.yaml. A key set in the
server's environment (TEALEAVES__*, #271) wins over both: its control is shown but can't be changed. Settings the
server reads only when it starts are listed read-only, with their config.yaml key. Sign-in has a page of its own,
reached from Account.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .. import config as cfg, rebuild, schedules
from ..privacy import outbound


@dataclass
class Field:
    key: str
    kind: str              # text_list, int, date, bool, tick, choice, radio, time, hours, telegram_id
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
              ("open_loops", "Open loops"), ("topics", "Topics"), ("self_profile", "Your own profile")]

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
        Row("windows", "How far back the model looks", "For ratings and for open loops.",
            [Field("analysis.label_window_days", "int", "Ratings", "days", low=7, high=3650),
             Field("analysis.label_min_words", "int", "Fewest words for a rating", low=0, high=10 ** 6),
             Field("analysis.open_loops_window_days", "int", "Open loops", "days", low=1, high=3650)],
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
    Section("sharing", "Sharing", "What may leave this server. Anything that leaves uses stand-ins such as Person_001 "
            "in place of names.", [
        Row("outside", "Sending to an outside model",
            "With No, every job runs on your own model and nothing is sent to an outside one. With Yes, only the jobs you "
            "choose are sent, and only while every privacy check passes.",
            [Field("analysis.outside.enabled", "radio", "Sending to an outside model",
                   choices=((False, "No, everything stays here"), (True, "Yes, for the jobs I choose")))]),
        Row("asking", "Asking before a send", "Approve a kind of request for 30 days, or be asked about each one.",
            [Field("analysis.outside.require_preview", "choice", "Asking before a send",
                   choices=(("per_job_type", "Approve a kind for 30 days"), ("always", "Ask about every request")))],
            outside=True),
        Row("routes", "Where each job runs", "Your own model or the outside model, job by job. Questions you ask are always answered by "
            "your own model.",
            [Field(f"analysis.routes.{j}", "choice", words, choices=(("local", "Own model"), ("outside", "Outside model")))
             for j, words in ROUTE_ROWS],
            outside=True),
        Row("budget", "Monthly budget",
            "Requests over it wait for next month; one larger than the whole budget waits until you raise it. 0 means no "
            "limit.",
            [Field("analysis.outside.monthly_token_budget", "int", "Monthly budget", "tokens", low=0, high=10 ** 10)],
            outside=True),
        Row("checks", "Privacy checks",
            "Anything that leaves goes through these, answers to connected apps included. The extra check has your own "
            "model reread it: slower, catches more. Text from your conversations leaves only while it is on.",
            [Field("anonymiser.presidio", "bool", "Name finder (Presidio)"),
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
    Section("server", "Server", "How the server runs. Most of it is set in config.yaml and read at start-up.", [
        Row("timeout", "Model timeout",
            "How long to wait for one answer. A job that runs out of time three times fails, and the others go on. The "
            "model gateway's own limit (request_timeout in its config, 600 seconds) applies too.",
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
CONFIRM = ("analysis.session_gap_hours", "analysis.own_model_reads")  # changes that rewrite summaries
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


def submitted(f: Field, form: Any) -> str | None:
    """What a form holds for a control. The hours are three of them: whenever or only between, from, and to."""
    raw = form.get(f.key)
    if f.kind == "hours" and raw == "between":
        return f"{form.get(f.key + '.from') or ''}-{form.get(f.key + '.to') or ''}"
    return raw


def words(f: Field, value: Any) -> str:
    """A stored value in the words the page uses for it."""
    if f.kind == "bool":
        return "on" if value else "off"
    if f.kind in ("choice", "radio"):
        return next((w for v, w in f.choices if v == value), str(value))
    if f.kind == "tick":
        return next(w for v, w in f.choices if v == value)
    if f.kind == "int":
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
    if f.key == "anonymiser.dates":
        return "relative" if v == "relative" else "exact"
    return v


def choices(f: Field, value: Any) -> tuple:
    """The options for a choice, plus the current value when config.yaml set one the page doesn't offer."""
    if f.kind != "choice" or any(v == value for v, _ in f.choices) or value is None:
        return f.choices
    if f.key == "import.edit_recheck_days":
        return f.choices + ((value, f"{value} days"),)
    if f.key == "analysis.outside.require_preview" and value == "never":
        return f.choices + (("never", "Send without asking (set in config.yaml)"),)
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
    if f.kind == "int":
        # "3 hours", "2,000 words": the number, then anything that isn't one
        m = re.fullmatch(r"(\d+)\D*", re.sub(r"[,\s]", "", raw)) if len(raw) <= NUMBER_MAX else None
        if not m or not f.low <= int(m[1]) <= f.high:
            raise Invalid(f"{f.label}: enter a whole number from {f.low:,} to {f.high:,}.")
        return int(m[1])
    if f.kind == "date":
        if not raw:
            return None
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


def summary(section: Section, c: cfg.Config, telegram: bool) -> str:
    """What a section is set to now, in a few words, for the list of sections. telegram: whether it is connected."""
    if section.id == "account":
        n = len(c.get("me.names") or [])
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
    return "Mostly in config.yaml" if section.id == "server" else ""


def _sampling(c: cfg.Config) -> str:
    from ..llm import _number
    thinking = str(c.get("llm.thinking") or "").lower() in ("off", "false", "no")
    return (f"temperature {_number(c.get('llm.temperature'), 0.2):g}, ratings "
            f"{_number(c.get('llm.rating_temperature'), 0.0):g}; JSON schema "
            f"{'on' if c.get('llm.json_schema') else 'off'}, prompt cache {'on' if c.get('llm.cache_prompt') else 'off'}"
            f", thinking {'off' if thinking else 'as the model does'}")


def _outside(c: cfg.Config) -> str:
    """Why your own model is treated as outside, when the model gateway sends it to an outside address (#3) or
    doesn't list it or doesn't show its address (#467)."""
    from ..privacy import gate
    if not gate.reader_outside(c):
        return ""
    where = ("the gateway is at an address outside your network" if gate.gateway_outside(c)
             else "the gateway sends it to an address outside your network, doesn't list it or doesn't show its address")
    return (f"; {where}, so it reads stand-ins only, the extra "
            "check doesn't run and the reviewing model's label tasks wait")


def _regions(c: cfg.Config) -> str:
    regions = c.get("anonymiser.regions") or []
    regions = [regions] if isinstance(regions, str) else regions
    return ", ".join(str(r) for r in regions) if regions else "none, only the general ones"


NO_EMBEDDING = {"gateway": "; the gateway is at an address outside your network",
                "gateway_unknown": "; the gateway's own address can't be looked up from here",
                "outside": "; the gateway sends the embedding model to an address outside your network",
                "unlisted": "; the gateway doesn't say where the embedding model runs",
                "unknown": "; the embedding model's address can't be looked up from here"}


def server_rows(c: cfg.Config, refused: str | None = None) -> list[tuple[str, str, tuple[str, ...]]]:
    """Settings the server reads when it starts: (what, now, its config.yaml keys). refused: why nothing is sent to the
    embedding model (gate.embedding_refused)."""
    ms = c.get("llm.model_server") or {}
    clf = c.get("analysis.classifier") or {}
    return [
        ("Time zone for every figure", cfg.tz_name(c), ("timezone",)),
        ("Country patterns the anonymiser runs", _regions(c), ("anonymiser.regions",)),
        ("Summary model", f"{c.get('analysis.models.local')}, through the model gateway" + _outside(c),
         ("analysis.models.local",)),
        ("Outside and embedding models", f"{c.get('analysis.models.outside')}, {c.get('analysis.models.embed')}"
         + (f"{NO_EMBEDDING[refused]}, so nothing is sent to it, and questions and search by meaning are off"
            if refused else ""),
         ("analysis.models.outside", "analysis.models.embed")),
        ("Embeddings", "on" if c.get("analysis.embeddings", True) else "off", ("analysis.embeddings",)),
        ("Mood scoring model", f"{clf.get('sentiment_model') or clf.get('backend')}, device {clf.get('device')}",
         ("analysis.classifier",)),
        ("Model gateway", c.get("llm.base_url") or "", ("llm.base_url",)),
        ("Model server", f"{ms.get('kind')}" + (f", {ms.get('url')}" if ms.get("url") else ""), ("llm.model_server",)),
        ("How the model answers", _sampling(c),
         ("llm.temperature", "llm.rating_temperature", "llm.json_schema", "llm.cache_prompt", "llm.thinking")),
        ("Server for connected apps",
         (f"On, {c.get('mcp.rate_limit_per_minute')} calls a minute for each token" if c.get("mcp.enabled", True)
          else "Off") + (f", at {c.get('mcp.public_url')}" if c.get("mcp.public_url") else "")
         + (f"; the Apps page checks it at {c.get('mcp.internal_url')}" if c.get("mcp.internal_url") else ""),
         ("mcp.enabled", "mcp.rate_limit_per_minute", "mcp.public_url", "mcp.internal_url")),
    ]


def in_env(env: dict[str, str], keys) -> bool:
    """Whether the server's environment sets any of keys, or a key under one of them (llm.model_server.url under
    llm.model_server)."""
    return any(e == k or e.startswith(k + ".") for k in keys for e in env)


def changed_here(c: cfg.Config, yaml: dict, sources: dict, section: Section) -> dict[str, Any]:
    """{key: config.yaml's value} for each setting in the section changed on this page and differing from
    config.yaml. A key the server's environment sets isn't listed: the environment wins over both."""
    base = cfg.Config(yaml)
    return {f.key: current(base, f) for row in section.rows for f in row.fields
            if sources.get(f.key) == "ui" and f.key not in c.env and current(base, f) != current(c, f)}


def labels() -> dict[str, str]:
    return {j: outbound.purpose_label(j) for j, _ in ROUTE_ROWS}
