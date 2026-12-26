"""The settings page: seven sections of settings in plain words, each saying what it does and what it starts as.

Every control writes one key in UI_KEYS (config.py). A value changed here wins over config.yaml from then on;
the page says so beside it and offers to go back to the config.yaml value. A key set in the server's environment
(TEALEAVES__*, #271) wins over both: its control is shown but can't be changed. Settings the server reads only when
it starts are listed read-only, with their config.yaml key.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .. import config as cfg
from ..privacy import outbound


@dataclass
class Field:
    key: str
    kind: str              # text_list, int, date, bool, choice, radio, time, telegram_id
    label: str             # names the control for screen readers, and in "Changed here" notes
    unit: str = ""
    choices: tuple = ()    # (value, words) pairs for choice and radio
    low: int = 0
    high: int = 10 ** 9


@dataclass
class Row:
    id: str
    title: str
    explain: str
    default: str
    fields: list[Field] = field(default_factory=list)
    less: bool = False     # under "Changed less often"
    keys: str = ""         # config.yaml keys, shown on rows changed less often
    note: str = ""         # a warning shown under the default


@dataclass
class Section:
    id: str
    title: str
    intro: str
    rows: list[Row]


ROUTE_ROWS = [("session_summary", "Summaries"), ("person_labels", "How someone comes across"),
              ("open_loops", "Open loops"), ("topics", "Topics"), ("self_profile", "Your own profile"),
              ("ask", "Questions you ask")]

CHECK_ROWS = [("check_labels", "Conversation labels"), ("check_short", "Short conversations"),
             ("check_pairs", "Model comparison pairs"), ("check_traits", "Trait ratings"),
             ("check_politeness", "Politeness ratings")]
CHECK_CHOICES = (("none", "Off"), ("mcp", "On"))

SECTIONS = [
    Section("you", "You", "How tealeaves recognises you in your chats.", [
        Row("names", "Your names",
            "The names and nicknames people use for you, separated by commas. tealeaves uses them to find your "
            "messages in exports that carry no account ids, and to replace your name with Self in anything that "
            "leaves this server.",
            "Default: none; exports with account ids find you without them",
            [Field("me.names", "text_list", "Your names, separated by commas")]),
        Row("telegram_id", "Your Telegram account",
            "The number Telegram gives your account, so its messages count as yours. Full exports and the "
            "Telegram pull carry it; a single-chat export needs it set here.",
            "Default: taken from your exports",
            [Field("me.telegram_user_id", "telegram_id", "Your Telegram user id")]),
    ]),
    Section("signin", "Sign-in", "Who can open tealeaves and how they prove it.", []),
    Section("importing", "Importing", "What tealeaves reads, from which chats and how far back.", [
        Row("tg_chats", "Telegram chats",
            "Which chats get pulled, and what happens when a new chat appears, are chosen chat by chat in the "
            "Telegram chat list.",
            "Default for new chats: ask me first"),
        Row("group_limit", "Largest group to analyse",
            "Groups with more members than this are left out: big groups are mostly other people talking to "
            "each other.",
            "Default: 50 members",
            [Field("filters.group_size_limit", "int", "Largest group to analyse", "members", low=2, high=100000)]),
        Row("also", "Also import",
            "Channels are other people broadcasting, bots are automated accounts and Saved Messages are notes to "
            "yourself. All three are left out unless you tick them.",
            "Default: none of them",
            [Field("filters.include_channels", "bool", "Channels"),
             Field("filters.include_bots", "bool", "Bots"),
             Field("filters.include_saved_messages", "bool", "Saved Messages")]),
        Row("history_from", "Start from",
            "Messages before this date are not imported or analysed. Leave it empty to read the whole history.",
            "Default: the whole history",
            [Field("filters.history_from", "date", "Start date")]),
        Row("edits", "Look for edits",
            "Each Telegram pull fetches again the messages from this many days back, so edits made in Telegram "
            "replace the stored copy.",
            "Default: 7 days",
            [Field("import.edit_recheck_days", "choice", "Look for edits",
                   choices=((7, "7 days"), (30, "30 days"), (0, "Never")))]),
        Row("pictures", "Profile pictures",
            "The Telegram pull fetches the current profile picture of each person you track or analyse, and your own. "
            "The pictures stay on this server and show only on these pages. Someone you keep out or stop "
            "tracking has theirs deleted. Turning this off deletes them all, and everyone gets their initials.",
            "Default: on",
            [Field("import.platforms.telegram.profile_pictures", "choice", "Profile pictures",
                   choices=((True, "On"), (False, "Off")))]),
    ]),
    Section("schedule", "Schedule", "When the pull and the worker run.", [
        Row("pull_time", "Daily pull",
            "When the Telegram pull runs each day, in this server's time zone. It runs only while nightly pulls are "
            "on for your Telegram account.",
            "Default: 03:00",
            [Field("import.schedule", "time", "Daily pull time")]),
        Row("llm_hours", "Summaries",
            "The worker writes summaries, ratings, open loops and topics whenever there's work, or only "
            "overnight so the GPU stays free in the day. Imports and mood scoring run at any time.",
            "Default: whenever there's work",
            [Field("analysis.llm_hours", "choice", "When summaries run",
                   choices=((None, "Whenever there's work"), ("01:00-07:00", "Only 01:00 to 07:00")))]),
    ]),
    Section("analysis", "Analysis", "What the worker writes and how far back it looks.", [
        Row("who", "Who gets summaries",
            "Summaries and profiles are written for tracked people only, or for everyone. Everyone takes much "
            "longer.",
            "Default: tracked people",
            [Field("analysis.tracked_only_llm", "choice", "Who gets summaries",
                   choices=((True, "Tracked people"), (False, "Everyone")))]),
        Row("events", "Life events in summaries",
            "Summaries and profiles near an event take it into account. It stays off until testing shows "
            "that summaries written with events are more accurate than those without.",
            "Default: off"),
        Row("gap", "Conversation gap",
            "A pause longer than this starts a new conversation.",
            "Default: 3 hours",
            [Field("analysis.session_gap_hours", "int", "Conversation gap", "hours", low=1, high=72)],
            less=True, keys="analysis.session_gap_hours",
            note="Changing it groups every chat into conversations again, and the ones that change get new "
                 "summaries. Before anything changes, the next step says how long that takes."),
        Row("windows", "How far back the model looks",
            "Ratings read this many days of conversations and need at least this many words; open loops look "
            "back their own window.",
            "Default: ratings 180 days and 2,000 words; open loops 90 days",
            [Field("analysis.label_window_days", "int", "Ratings window", "days", low=7, high=3650),
             Field("analysis.label_min_words", "int", "Fewest words for a rating", "words", low=0, high=10 ** 6),
             Field("analysis.open_loops_window_days", "int", "Open loops window", "days", low=1, high=3650)],
            less=True, keys="analysis.label_window_days, analysis.label_min_words, "
                            "analysis.open_loops_window_days"),
        Row("longest", "Longest conversation sent to the model",
            "Longer conversations are summarised from their first and last messages.",
            "Default: 200 messages",
            [Field("analysis.max_session_messages", "int", "Longest conversation", "messages", low=20, high=5000)],
            less=True, keys="analysis.max_session_messages"),
        Row("short", "Shortest conversation summarised",
            "Conversations with fewer messages than this get no summary, unless a message asks a question or names a "
            "day or a time. They still count in every number and mood score. Check what they hold on the Checks page "
            "before raising it.",
            "Default: 1 message, so every conversation gets one",
            [Field("analysis.summary_min_messages", "int", "Shortest conversation summarised", "messages",
                   low=1, high=50)],
            less=True, keys="analysis.summary_min_messages"),
        Row("runs", "Runs kept",
            "How many past analysis runs keep their numbers, so you can compare. 0 keeps none.",
            "Default: 20 runs",
            [Field("analysis.rollup_history_runs", "int", "Runs kept", "runs", low=0, high=1000)],
            less=True, keys="analysis.rollup_history_runs"),
    ]),
    Section("privacy", "Privacy and sharing", "What may leave this server.", [
        Row("outside", "Sending to an outside model",
            "Whether any job may use the outside model at all. With No, every job runs on your own model and "
            "nothing is sent. With Yes, only the jobs you set to the outside model below are sent, always with stand-ins "
            "in place of names, and only while every privacy check passes.",
            "Default: no, everything stays on this server",
            [Field("analysis.outside.enabled", "radio", "Sending to an outside model",
                   choices=((False, "No, everything stays on this server"), (True, "Yes, for the jobs I choose")))]),
        Row("asking", "Asking before a send",
            "Every request to the outside model waits for your OK. You can be asked about each one, or approve a kind of "
            "request, such as summaries, so it goes without asking for 30 days and then asks again.",
            "Default: let me approve a kind for 30 days",
            [Field("analysis.outside.require_preview", "choice", "Asking before a send",
                   choices=(("per_job_type", "Let me approve a kind for 30 days"),
                            ("always", "Ask about every request")))]),
        Row("own_reads", "What your own model reads",
            "Anything that leaves this server, connected apps included, always uses stand-ins such as "
            "Person_001. Your own model reads real names unless you switch it to stand-ins too.",
            "Default: real names",
            [Field("analysis.own_model_reads", "choice", "What your own model reads",
                   choices=(("names", "Real names"), ("stand_ins", "Stand-ins")))],
            note="Switching writes every summary again. Before anything changes, the next step says how long "
                 "that takes."),
        Row("routes", "Where each job runs",
            "Your own model or the outside model, job by job. The outside model is used only while Sending to an "
            "outside model is Yes.",
            "Default: your own model for every job",
            [Field(f"analysis.routes.{j}", "choice", words, choices=(("local", "Own model"), ("outside", "Outside model")))
             for j, words in ROUTE_ROWS],
            less=True, keys="analysis.routes"),
        Row("reviewer-checks", "Checks by the reviewing model",
            "The reviewing model, an AI client connected to the tealeaves MCP server with a token given Checks by the "
            "reviewing model, labels the checks titled “The reviewing model's labels” on the Checks page. It reads each conversation with stand-ins in place of every "
            "name, and the first one of each kind waits for your approval on the Privacy page. Nothing goes until "
            "you switch a kind on here and ask the reviewing model to do the checks.",
            "Default: off for every kind",
            [Field(f"analysis.routes.{j}", "choice", words, choices=CHECK_CHOICES) for j, words in CHECK_ROWS]),
        Row("budget", "Monthly outside model budget",
            "Requests that would go over it wait until the next month. One that needs more than the whole budget waits "
            "until you raise it. 0 means no limit.",
            "Default: 2,000,000 tokens",
            [Field("analysis.outside.monthly_token_budget", "int", "Monthly outside model budget", "tokens",
                   low=0, high=10 ** 10)],
            less=True, keys="analysis.outside.monthly_token_budget"),
        Row("checks", "Checks before sending",
            "Before anything leaves, names, numbers and places are replaced. The name finder (Presidio) catches "
            "names no list holds; the extra check has your own model read each payload after the replacements "
            "and list anything still identifying, which is slower but catches more. Dates can go out as "
            "\"3 days ago\" instead of the date.",
            "Default: name finder on; extra check on for outside model jobs, off for connected apps; dates as "
            "\"3 days ago\"",
            [Field("anonymiser.presidio", "bool", "Name finder (Presidio)"),
             Field("anonymiser.llm_sweep", "bool", "Extra check for outside model jobs"),
             Field("anonymiser.llm_sweep_mcp", "bool", "Extra check for connected apps"),
             Field("anonymiser.dates", "choice", "Dates",
                   choices=(("relative", "As \"3 days ago\""), ("exact", "As the date")))],
            less=True, keys="anonymiser.presidio, anonymiser.llm_sweep, anonymiser.llm_sweep_mcp, "
                            "anonymiser.dates"),
    ]),
    Section("server", "Server and models", "How the server itself runs. Most of this is set in config.yaml.", [
        Row("timeout", "Model timeout",
            "How long to wait for one answer from the model server before giving up on it. A job that runs out of time "
            "three times fails, and the others go on. The model gateway has its own limit, request_timeout in its "
            "config: 600 seconds unless you change it there.",
            "Default: 600 seconds",
            [Field("llm.timeout_seconds", "int", "Model timeout", "seconds", low=10, high=7200)],
            keys="llm.timeout_seconds"),
        Row("series", "Smallest chat on the dashboards",
            "Chats with fewer messages than this get no series of their own in Grafana.",
            "Default: 20 messages",
            [Field("metrics.min_messages_for_series", "int", "Smallest chat on the dashboards", "messages",
                   low=0, high=10 ** 6)],
            keys="metrics.min_messages_for_series"),
    ]),
]

BY_ID = {s.id: s for s in SECTIONS}
CONFIRM = ("analysis.session_gap_hours", "analysis.own_model_reads")  # changes that rewrite summaries
FIELDS = {f.key: f for s in SECTIONS for r in s.rows for f in r.fields}


class Invalid(ValueError):
    pass


def daily_time(cron: str | None) -> str | None:
    """"30 3 * * *" -> "03:30"; None for anything that isn't once a day."""
    m = re.fullmatch(r"(\d{1,2}) (\d{1,2}) \* \* \*", (cron or "").strip())
    if not m or int(m[1]) > 59 or int(m[2]) > 23:
        return None
    return f"{int(m[2]):02d}:{int(m[1]):02d}"


def words(f: Field, value: Any) -> str:
    """A stored value in the words the page uses for it."""
    if f.kind == "bool":
        return "on" if value else "off"
    if f.kind in ("choice", "radio"):
        return next((w for v, w in f.choices if v == value), str(value))
    if f.kind == "int":
        return f"{int(value):,} {f.unit}".strip() if value is not None else "not set"
    if f.kind == "date":
        return str(value) if value else "the whole history"
    if f.kind == "text_list":
        return ", ".join(value) if value else "none"
    if f.kind == "time":
        return daily_time(value) or f"the schedule {value}"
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
    if f.kind in ("choice", "radio"):
        for v, _ in choices(f, now):
            if str(v) == raw:
                return v
        raise Invalid(f"{f.label}: pick one of the choices.")
    if f.kind == "int":
        digits = re.sub(r"[,\s]", "", raw)
        digits = re.sub(r"[^\d]+$", "", digits)  # "3 hours", "2,000 words"
        if not digits.isdigit() or not f.low <= int(digits) <= f.high:
            raise Invalid(f"{f.label}: enter a whole number from {f.low:,} to {f.high:,}.")
        return int(digits)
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
    if f.kind == "telegram_id":
        if not raw:
            return None
        if not raw.isdigit():
            raise Invalid(f"{f.label}: enter the number only, or leave it empty.")
        return int(raw)
    return raw


def summary(section: Section, c: cfg.Config, approved: int) -> str:
    """One line on what a section is set to now, for the list of sections on a phone."""
    if section.id == "you":
        names = c.get("me.names") or []
        return (("Your names: " + ", ".join(names)) if names else "No names set") + \
            ("; Telegram id set" if c.get("me.telegram_user_id") else "")
    if section.id == "importing":
        also = [w for k, w in (("filters.include_channels", "channels"), ("filters.include_bots", "bots"),
                               ("filters.include_saved_messages", "Saved Messages")) if c.get(k)]
        days = c.get("import.edit_recheck_days")
        return (f"Groups up to {int(c.get('filters.group_size_limit') or 50):,}; "
                + (("also " + ", ".join(also)) if also else "no channels, bots or Saved Messages") + "; "
                + ("edits not rechecked" if days == 0 else f"edits rechecked for {days if days is not None else 7} days"))
    if section.id == "schedule":
        t = daily_time(c.get("import.schedule"))
        hours = c.get("analysis.llm_hours")
        return (f"Pulls at {t}" if t else f"Pulls on the schedule {c.get('import.schedule')}") + \
            ("; summaries only " + hours.replace("-", " to ") if hours else "; summaries whenever there's work")
    if section.id == "analysis":
        who = "tracked people" if c.get("analysis.tracked_only_llm", True) else "everyone"
        return f"Summaries for {who}; life events in summaries not available yet"
    if section.id == "privacy":
        reads = "; your own model reads " + ("stand-ins" if c.get("analysis.own_model_reads") == "stand_ins"
                                             else "real names")
        if not cfg.outside_enabled(c):
            return "Nothing sent to an outside model" + reads
        jobs = [w for j, w in ROUTE_ROWS if cfg.route(c, j) == "outside"]
        return ("Outside model for " + ", ".join(w.lower() for w in jobs) if jobs
                else "Outside model on, but no job set to it") + \
            f"; {approved} kind{'s' if approved != 1 else ''} approved" + reads
    if section.id == "server":
        return f"{c.get('timezone')} time; {c.get('analysis.models.local')} through {c.get('llm.base_url')}"
    return ""


def _sampling(c: cfg.Config) -> str:
    from ..llm import _number
    thinking = str(c.get("llm.thinking") or "").lower() in ("off", "false", "no")
    return (f"temperature {_number(c.get('llm.temperature'), 0.2):g}, ratings "
            f"{_number(c.get('llm.rating_temperature'), 0.0):g}; JSON schema "
            f"{'on' if c.get('llm.json_schema') else 'off'}, prompt cache {'on' if c.get('llm.cache_prompt') else 'off'}"
            f", thinking {'off' if thinking else 'as the model does'}")


def _outside(c: cfg.Config) -> str:
    """Why your own model is treated as outside, when the model gateway sends it to an outside address (#3)."""
    from ..privacy import gate
    if not gate.reader_outside(c):
        return ""
    return ("; the gateway sends it to an address outside your network, so it reads stand-ins only, the extra "
            "check doesn't run and the reviewing model's label tasks wait")


def _regions(c: cfg.Config) -> str:
    regions = c.get("anonymiser.regions") or []
    regions = [regions] if isinstance(regions, str) else regions
    return ", ".join(str(r) for r in regions) if regions else "none, only the general ones"


def server_rows(c: cfg.Config) -> list[tuple[str, str, tuple[str, ...]]]:
    """Settings the server reads when it starts: (what, now, its config.yaml keys)."""
    ms = c.get("llm.model_server") or {}
    clf = c.get("analysis.classifier") or {}
    return [
        ("Time zone for every figure", cfg.tz_name(c), ("timezone",)),
        ("Country patterns the anonymiser runs", _regions(c), ("anonymiser.regions",)),
        ("Summary model", f"{c.get('analysis.models.local')}, through the model gateway" + _outside(c),
         ("analysis.models.local",)),
        ("Outside and embedding models", f"{c.get('analysis.models.outside')}, {c.get('analysis.models.embed')}",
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
         + (f"; Connected apps checks it at {c.get('mcp.internal_url')}" if c.get("mcp.internal_url") else ""),
         ("mcp.enabled", "mcp.rate_limit_per_minute", "mcp.public_url", "mcp.internal_url")),
    ]


def in_env(env: dict[str, str], keys) -> bool:
    """Whether the server's environment sets any of keys, or a key under one of them (llm.model_server.url under
    llm.model_server)."""
    return any(e == k or e.startswith(k + ".") for k in keys for e in env)


def changed_here(c: cfg.Config, yaml: dict, sources: dict, section: Section) -> dict[str, str]:
    """{key: config.yaml value in words} for each setting in the section changed on this page and differing
    from config.yaml. A key the server's environment sets isn't listed: the environment wins over both."""
    out = {}
    for row in section.rows:
        for f in row.fields:
            if sources.get(f.key) != "ui" or f.key in c.env:
                continue
            base = cfg.Config(yaml)
            theirs, ours = current(base, f), current(c, f)
            if theirs != ours:
                out[f.key] = words(f, theirs)
    return out


def labels() -> dict[str, str]:
    return {j: outbound.purpose_label(j) for j, _ in ROUTE_ROWS}
