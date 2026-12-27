"""How far each metric has been checked (#36), worked out from stored results and never typed in.

Every metric the app shows is in REGISTRY with how it is made:
- an exact count or ratio, or a count of words from a published word list: **Counted** (stored as "descriptive");
- a model's output (the local LLM, the mood and emotion classifiers): **Model, not checked** until a second model's
  answers can be set against it, then **Models agreed on sampled examples** or **Models disagreed on sampled
  examples** by a stated threshold.

A status belongs to the metric, worked out over a sample, and says nothing of the one line or person it is shown
beside. So the words say "sampled examples", and wherever they show, the size of the sample and the date of the last
check are with them (basis, #290).

The second model is the reviewing model through the MCP check tools (#41): its trait ratings (#37) against the local model's
ratings of the same people, and its conversation labels against the counts in the local model's summaries. Its
model is the one the MCP client reported, which the app can't verify. Two models agreeing shows they are
consistent, not that they are right.

refresh() works the statuses out and stores a row for each metric whose status or figure changed, with the run
(and the check batch) it came from, so a page reads the newest row and the regression check can compare the
statuses as of two runs. Only numbers are stored: no message text, no names.
"""
from __future__ import annotations

import fnmatch
import logging
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from . import agreement, checks, logs

log = logging.getLogger(__name__)

STATUSES = {  # the one wording for every page, notebook and doc
    "descriptive": "Counted",
    "unchecked": "Model, not checked",
    "agree": "Models agreed on sampled examples",
    "disagree": "Models disagreed on sampled examples",
    "stable": "Stable across halves",
    "unstable": "Not stable across halves",
}
# The tag each status wears (tealeaves.css): green where two readings agree, brown where a reading still asks for
# care, and no colour for plain counting. The Overview's tags use the same ones.
TAG_CLASS = {"descriptive": "count", "unchecked": "model", "agree": "agree", "disagree": "model",
             "stable": "agree", "unstable": "model"}
KAPPA_AGREE = 0.4    # Cohen's kappa at which two raters' yes/no answers are said to agree ("moderate" from 0.41,
                     # Landis and Koch 1977)
REVIEWER = "the reviewing model, via MCP"
ONE = {"people": "person", "conversations": "conversation"}
# Runs after which a status may have changed: new summaries move the conversation-label figures, new person
# labels the trait figures. The reviewing model's answers arriving through MCP refresh too (check_jobs).
REFRESH_KINDS = ("session_summary", "person_labels", "rollups")  # rollups: style matching's halves (#38)

MAKERS = {
    "count": "counted exactly from the messages",
    "words": "counted with published word lists",
    "llm": "the local model",
    "classifier": "a classifier model",
}


@dataclass(frozen=True)
class Metric:
    key: str
    name: str
    made: str                              # a key of MAKERS
    rollups: tuple[str, ...] = ()          # metric_rollups names it covers (fnmatch patterns)
    # what it is checked against: "traits:<field>", "sessions:<field>", "politeness:<side>", "formality:<measure>"
    # or "conflict:style" (The reviewing model's answers), or
    # "halves:<rollup>" (its own earlier and later halves, for a descriptive metric: stable or not)
    compare: tuple[str, ...] = field(default=())

    @property
    def descriptive(self) -> bool:
        """Counted, or from a published word list: no model involved. Such a metric is descriptive unless the reviewing model
        rates the same thing (politeness, #38) and the two can be compared."""
        return self.made in ("count", "words")


def _m(key, name, made, rollups=(), compare=()):
    return Metric(key, name, made, tuple(rollups), tuple(compare))


REGISTRY: list[Metric] = [
    # Counts and ratios from the messages themselves
    _m("messages", "Messages, words and turns", "count",
       ("messages.*", "messages_sent", "words", "words.*", "words_all", "word_share", "turns.*", "msg_length",
        "msg_length_diff")),
    _m("share_of_messaging", "Share of your messaging", "count",
       ("share_of_my_messages", "share_of_my_words", "top*_share", "group_share", "active_contacts")),
    _m("rhythm", "Days active and conversations", "count",
       ("active_days", "days_known", "days_since_last", "sessions", "sessions.*", "session_length",
        "session_length_median", "sessions_started_by_me", "started_by_me", "initiation_ratio")),
    _m("reply_latency", "Reply time", "count", ("reply_latency", "reply_latency.*", "reply_latency_median", "reply_latency_median.*")),
    _m("questions", "Questions and unanswered messages", "count",
       ("questions.*", "question_ratio.*", "unanswered.*", "left_unanswered_rate.*")),
    _m("emoji", "Emoji", "count", ("emoji", "emoji.*", "emoji_rate", "emoji_rate.*", "emoji_rate_diff")),
    _m("tie_strength", "Tie strength", "count", ("tie_strength", "tie_*")),
    # Counts of words from published lists
    _m("style_matching", "Style matching", "words", ("style_matching", "style_matching*"),
       ("halves:style_matching_turn_halves",)),
    _m("formality_words", "Formality words", "words",
       ("formal", "formal.*", "informal", "informal.*", "formality", "formality.*", "formality_diff"),
       ("formality:words",)),
    _m("politeness_words", "Politeness in English messages", "words", ("politeness.*", "politeness_*"),
       ("politeness:politeness_me", "politeness:politeness_them")),
    _m("values_words", "Values words", "words", ("values_*",)),
    _m("word_categories", "What the words are about", "words", ("empath_*",)),
    # Classifier models
    _m("sentiment", "Mood of the messages", "classifier",
       ("sentiment", "sentiment.*", "sentiment_*", "scored.*", "negative", "negative.*")),
    _m("emotions", "Emotions in the messages", "classifier", ("emotion_*",)),
    _m("formality_model", "Formality from a classifier model", "classifier", ("formality_model*",),
       ("formality:model",)),
    # The local model's conversation summaries, counted up (#82)
    _m("follow_up_questions", "Follow-up questions in conversations", "llm", ("follow_up_rate.*",),
       ("sessions:follow_up_questions_me", "sessions:follow_up_questions_them")),
    _m("sharing_counts", "Personal sharing in conversations", "llm", ("self_disclosure_rate", "self_disclosure_rate.*",
                                                       "disclosure_share"),
       ("sessions:self_disclosure_me", "sessions:self_disclosure_them")),
    _m("disagreement", "Disagreements in conversations", "llm", (), ("sessions:disagreement",)),
    _m("summaries", "Conversation summaries", "llm"),
    _m("topics", "Topics", "llm"),
    _m("open_loops", "Things left open", "llm"),
    # The local model's reading of each person (person_labels), checked against the reviewing model's ratings (#37)
    *[_m(key, name, "llm", (), (f"traits:{key}",)) for key, name, _top in checks.TRAIT_FIELDS],
    _m("interests", "Interests", "llm"),
    _m("values", "What seems to matter to them", "llm"),
    _m("humour_styles", "Humour styles", "llm"),
    _m("conflict_handling", "Conflict handling", "llm", (), ("conflict:style",)),
    # Your own profile (self_profile): The reviewing model doesn't rate you, so nothing to compare it with yet
    _m("self_profile", "Your own profile", "llm"),
]
BY_KEY = {m.key: m for m in REGISTRY}
TRAIT_KEYS = [key for key, _name, _top in checks.TRAIT_FIELDS]


def metric_for(rollup: str) -> Metric | None:
    """The registry entry a metric_rollups name belongs to: the longest matching pattern wins."""
    best, size = None, -1
    for m in REGISTRY:
        for pat in m.rollups:
            if fnmatch.fnmatchcase(rollup, pat) and len(pat) > size:
                best, size = m, len(pat)
    return best


# ---------------------------------------------------------------- working the statuses out

def _trait_results(conn) -> dict[str, dict]:
    """{trait: figure} from the newest finished batch of the reviewing model's trait ratings."""
    row = conn.execute("""SELECT id FROM check_batches WHERE kind = 'traits'
                            AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 1""").fetchone()
    if not row:
        return {}
    bid = row[0]
    models = checks.label_models(conn, bid)
    out = {}
    for t in checks.trait_agreement(conn, bid)["traits"]:
        out[t["key"]] = {"batch": bid, "n": t["people"], "rho": None if t["rho"] is None else round(t["rho"], 2),
                         "agree": t["agree"], "models": models, "unit": "people"}
    return out


def _halves_results(conn) -> dict[str, dict]:
    """{rollup: figure} for the halves checks in the newest rollups (#38): how alike a metric ranks people in the
    earlier and later halves of each history (Spearman, worked out in stats.turn_checks). Stable at AGREE_AT or
    above; stats writes a figure only from TURN_CHECK_PEOPLE people."""
    rows = dict(conn.execute(
        """SELECT metric, value FROM metric_rollups WHERE scope = 'self' AND period = 'all'
             AND metric IN ('style_matching_turn_halves', 'style_matching_turn_halves_people')""").fetchall())
    out = {}
    if rows.get("style_matching_turn_halves") is not None:
        rho = rows["style_matching_turn_halves"]
        out["style_matching_turn_halves"] = {"n": int(rows.get("style_matching_turn_halves_people") or 0),
                                             "rho": round(rho, 2), "agree": rho >= checks.AGREE_AT,
                                             "halves": True, "models": [], "unit": "people"}
    return out


def _formality_results(conn) -> dict[str, dict]:
    """{measure: figure} from the reviewing model's formality ratings in the newest finished traits batch (#18), against the word
    list's and the model's formality of each person."""
    row = conn.execute("""SELECT id FROM check_batches WHERE kind = 'traits'
                            AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 1""").fetchone()
    if not row:
        return {}
    models = checks.label_models(conn, row[0])
    return {s["key"]: {"batch": row[0], "n": s["people"], "rho": None if s["rho"] is None else round(s["rho"], 2),
                       "agree": s["agree"], "models": models, "unit": "people"}
            for s in checks.formality_agreement(conn, row[0])["sources"]}


def formality_source(statuses: dict) -> str:
    """Which formality the figures report (#18): "model" once the classifier's agrees with the reviewing model's ratings, and
    agrees better than the word list's; "words" until then. Both stay in the rollups, so a switch shows as a change
    in the check status, never a silent jump."""
    def rho(key):
        s = statuses.get(key) or {}
        figs = (s.get("figure") or {}).get("checks") or [{}]
        return s.get("status"), figs[0].get("rho")
    m_status, m_rho = rho("formality_model")
    _w_status, w_rho = rho("formality_words")
    if m_status == "agree" and m_rho is not None and (w_rho is None or m_rho > w_rho):
        return "model"
    return "words"


def _conflict_results(conn) -> dict[str, dict]:
    """{"style": figure} from the reviewing model's conflict styles in the newest finished traits batch (#18) against the local
    model's: Cohen's kappa, agreeing at KAPPA_AGREE, and how many people the local model labelled that the reviewing model found
    unclear."""
    row = conn.execute("""SELECT id FROM check_batches WHERE kind = 'traits'
                            AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 1""").fetchone()
    if not row:
        return {}
    res = checks.conflict_agreement(conn, row[0])
    if not res["labelled"]:
        return {}
    k = res["kappa"]
    return {"style": {"batch": row[0], "n": res["people"], "kappa": None if k is None else round(k, 2),
                      "agree": None if k is None else k >= KAPPA_AGREE, "models": checks.label_models(conn, row[0]),
                      "unit": "people", "labelled": res["labelled"], "unclear": res["unclear"]}}


def _politeness_results(conn) -> dict[str, dict]:
    """{side: figure} from the newest finished batch of the reviewing model's politeness ratings (#38) against the word list."""
    row = conn.execute("""SELECT id FROM check_batches WHERE kind = 'politeness'
                            AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 1""").fetchone()
    if not row:
        return {}
    models = checks.label_models(conn, row[0])
    return {s["key"]: {"batch": row[0], "n": s["conversations"],
                       "rho": None if s["rho"] is None else round(s["rho"], 2), "agree": s["agree"],
                       "models": models, "unit": "conversations", "side": s["name"].lower()}
            for s in checks.politeness_agreement(conn, row[0])["sides"]}


def _session_results(conn) -> dict[str, dict]:
    """{field: figure} from the reviewing model's conversation labels against the current summaries of those conversations."""
    labels = agreement.session_labels(conn)
    if not labels:
        return {}
    models = agreement.label_sources(conn)["models"]
    outputs = {sid: payload for sid, payload in conn.execute(
        """SELECT session_id, payload FROM findings WHERE kind = 'summary' AND superseded_by IS NULL
             AND session_id = ANY(%s)""", (list(labels),)).fetchall()}
    res = agreement.session_agreement(labels, outputs)
    out = {}
    for key, f in res["fields"].items():
        rho = f["spearman"]
        out[key] = {"n": f["n"], "rho": None if rho is None else round(rho, 2),
                    "agree": None if rho is None else rho >= checks.AGREE_AT, "models": models, "unit": "conversations"}
    d = res.get("disagreement")
    if d:
        k = d["kappa"] if d["n"] >= agreement.TOO_FEW else None
        out["disagreement"] = {"n": d["n"], "kappa": None if k is None else round(k, 2),
                               "agree": None if k is None else k >= KAPPA_AGREE, "models": models,
                               "unit": "conversations"}
    else:  # too few labelled conversations with a summary yet: a count, no figure
        for key in [k for k, _label in checks.SESSION_FIELDS] + ["disagreement"]:
            out[key] = {"n": res["compared"], "rho": None, "agree": None, "models": models, "unit": "conversations"}
    return out


def compute(conn) -> dict[str, dict]:
    """{metric key: {"status", "figure"}} for every metric in REGISTRY, from what is stored now."""
    results = {"traits": _trait_results(conn), "sessions": _session_results(conn),
               "politeness": _politeness_results(conn), "halves": _halves_results(conn),
               "formality": _formality_results(conn), "conflict": _conflict_results(conn)}
    out: dict[str, dict] = {}
    for m in REGISTRY:
        if m.descriptive and not m.compare:
            out[m.key] = {"status": "descriptive", "figure": None}
            continue
        figures = []
        for ref in m.compare:
            source, _, key = ref.partition(":")
            fig = results[source].get(key)
            if fig is not None:
                figures.append({"field": key, **fig})
        verdicts = [f["agree"] for f in figures]
        if m.compare and all(ref.startswith("halves:") for ref in m.compare):  # stable or not, else descriptive
            status = ("descriptive" if not figures or any(v is None for v in verdicts)
                      else "stable" if all(verdicts) else "unstable")
            out[m.key] = {"status": status, "figure": {"rater": None, "checks": figures} if figures else None}
            continue
        if figures and all(v is not None for v in verdicts) and len(figures) == len(m.compare):
            status = "agree" if all(verdicts) else "disagree"
        elif any(v is False for v in verdicts):
            status = "disagree"
        else:
            status = "descriptive" if m.descriptive else "unchecked"  # a word list stays descriptive until compared
        out[m.key] = {"status": status, "figure": {"rater": REVIEWER, "checks": figures} if figures else None}
    return out


def latest(conn, tz=None) -> dict[str, dict]:
    """{metric key: {"status", "figure", "run_id", "batch_id", "at", "checked"}}: the newest stored row of each metric.
    "checked" is the day of the last check it rests on, in tz when given: when the reviewing model gave its last answer in
    the batch behind the figure, or in a finished batch of conversation labels; None with nothing compared. A batch's own
    finish is no measure: it also finishes when what was left unanswered is taken out. "at" is only when the row changed,
    so a later check that gave the same figure leaves it behind."""
    rows = conn.execute(
        """SELECT DISTINCT ON (metric) metric, status, figure, run_id, batch_id, at FROM metric_status
           ORDER BY metric, id DESC""").fetchall()
    answered = dict(conn.execute("""SELECT batch_id, max(answered_at) FROM check_items WHERE answered_at IS NOT NULL
                                    GROUP BY batch_id""").fetchall())
    labelled = agreement.last_labelled(conn)
    out = {}
    for metric, status, figure, run_id, batch_id, at in rows:
        when = None
        if (figure or {}).get("rater"):
            when = max((answered.get(c["batch"]) if "batch" in c else labelled) or at for c in figure["checks"])
            when = (when.astimezone(tz) if tz else when).date()
        out[metric] = {"status": status, "figure": figure, "run_id": run_id, "batch_id": batch_id, "at": at,
                       "checked": when}
    return out


def as_of(conn, run_id: int) -> dict[str, str]:
    """{metric key: status} as stored up to and including a run: what the regression check compares."""
    rows = conn.execute(
        """SELECT DISTINCT ON (metric) metric, status FROM metric_status WHERE run_id <= %s
           ORDER BY metric, id DESC""", (run_id,)).fetchall()
    return dict(rows)


def refresh(conn, run_id: int | None = None, batch_id: int | None = None) -> int:
    """Work the statuses out and store a row for each metric whose status or figure changed; returns how many.
    Without a run, the row is kept with the newest finished run, so as_of() still places it."""
    if run_id is None:
        row = conn.execute("SELECT max(id) FROM analysis_runs WHERE status = 'done'").fetchone()
        run_id = row[0] if row else None
    now, before = compute(conn), latest(conn)
    changed = 0
    for key, v in now.items():
        old = before.get(key)
        if old and old["status"] == v["status"] and old["figure"] == v["figure"]:
            continue
        conn.execute("""INSERT INTO metric_status (metric, status, figure, run_id, batch_id)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (key, v["status"], Jsonb(v["figure"]) if v["figure"] is not None else None, run_id, batch_id))
        changed += 1
    return changed


def refresh_quietly(conn, run_id: int | None = None, batch_id: int | None = None) -> None:
    """refresh() for the end of a job or a check: a problem is logged, never raised, so the work it follows is
    still recorded. The status stays as it was until the next refresh."""
    try:
        with conn.transaction():
            refresh(conn, run_id, batch_id)
    except Exception as e:  # noqa: BLE001 - a status is never worth failing a finished job for
        log.warning("could not refresh the check statuses after run %s: %s", run_id, logs.what(e))


# ---------------------------------------------------------------- words for the pages

def _names(keys: list[str]) -> str:
    lowered = [BY_KEY[k].name[0].lower() + BY_KEY[k].name[1:] for k in keys]
    return lowered[0] if len(lowered) == 1 else ", ".join(lowered[:-1]) + " and " + lowered[-1]


def _models(statuses: dict, keys: list[str]) -> list[str]:
    seen: list[str] = []
    for k in keys:
        for c in ((statuses.get(k) or {}).get("figure") or {}).get("checks", []):
            for m in c.get("models") or []:
                if m not in seen:
                    seen.append(m)
    return seen


def _sample(statuses: dict, keys: list[str]) -> str:
    """'7 people', '12 conversations' or '5 to 7 people': how many examples the comparisons of these metrics rest on."""
    found = [c for k in keys for c in ((statuses.get(k) or {}).get("figure") or {}).get("checks", [])]
    found = [c for c in found if c.get("agree") is not None] or found  # those with a verdict, where any has one
    if not found:
        return ""
    unit = found[0].get("unit", "people")
    sizes = [c["n"] for c in found if c.get("unit", "people") == unit]
    low, high = min(sizes), max(sizes)
    return f"{f'{low} to {high}' if low != high else high} {unit if high != 1 else ONE[unit]}"


def _checked(statuses: dict, keys: list[str]) -> str:
    """The day of the last check of these metrics, '18 Dec 2026'; empty when none is known."""
    days = [d for k in keys if (d := (statuses.get(k) or {}).get("checked"))]
    return f"{max(days):%-d %b %Y}" if days else ""


def basis(statuses: dict, keys: list[str]) -> str:
    """What stands beside a tag that says models agreed or disagreed: 'over 7 people, last checked on 18 Dec 2026'."""
    sample, day = _sample(statuses, keys), _checked(statuses, keys)
    return ", ".join(p for p in (f"over {sample}" if sample else "", f"last checked on {day}" if day else "") if p)


def tag(statuses: dict, keys: list[str]) -> tuple[str, str, str]:
    """(words, class, basis) of the tag for a line that rests on these metrics (the Overview, People)."""
    got = [statuses.get(k, {}).get("status") for k in keys]
    status = ("agree" if got and all(s == "agree" for s in got) else
              "disagree" if any(s == "disagree" for s in got) else "unchecked")
    return STATUSES[status], TAG_CLASS[status], basis(statuses, keys) if status != "unchecked" else ""


def line(statuses: dict, keys: list[str]) -> dict | None:
    """One line for a section of a page: its overall status and a sentence that stands on its own. statuses is
    latest(); keys are the metrics the section shows."""
    keys = [k for k in keys if k in BY_KEY]
    if not keys:
        return None
    got = {k: (statuses.get(k) or {}).get("status") or ("descriptive" if BY_KEY[k].descriptive else "unchecked")
           for k in keys}
    groups: dict[str, list[str]] = {}
    for k in keys:
        groups.setdefault(got[k], []).append(k)
    if set(groups) & {"stable", "unstable"} and set(groups) <= {"descriptive", "stable", "unstable"}:
        held = [k for k in keys if got[k] in ("stable", "unstable")]
        c = ((statuses.get(held[0]) or {}).get("figure") or {}).get("checks", [{}])[0]
        how = "holds" if not groups.get("unstable") else "doesn't hold"
        return {"status": "unstable" if groups.get("unstable") else "stable",
                "text": f"Counted, with no model involved. How it ranks people {how} between the earlier and "
                        f"later halves of each history" + (f" (rank agreement {c['rho']:.2f} over {c['n']} people)"
                                                            .replace("-", "−") if c.get("rho") is not None else "")
                        + "."}
    if set(groups) == {"descriptive"}:
        makers = {BY_KEY[k].made for k in keys}
        how = MAKERS["words"] if makers == {"words"} else (MAKERS["count"] if makers == {"count"} else
                                                           "counted from the messages and with published word lists")
        return {"status": "descriptive", "text": f"{how[0].upper() + how[1:]}, with no model involved."}
    makers = sorted({MAKERS[BY_KEY[k].made] for k in keys if not BY_KEY[k].descriptive})
    maker = " and ".join(makers)
    if set(groups) <= {"unchecked", "descriptive"}:
        return {"status": "unchecked",
                "text": f"{STATUSES['unchecked']}: made by {maker}, with no second model's answers to compare yet."}
    models = _models(statuses, keys)
    who = f"{REVIEWER}" + (f" ({', '.join(models)}, as the client reported it)" if models else "")
    compared = [k for k in keys if got[k] != "descriptive"]
    rests = basis(statuses, compared)
    parts = []
    n = len(compared)
    mixed = n < len(keys)  # descriptive metrics beside them: name the compared ones
    if groups.get("agree"):
        a = len(groups["agree"])
        on = _names(groups["agree"]) if mixed else "" if n == 1 else f"all {a}" if a == n else f"{a} of {n}"
        parts.append(STATUSES["agree"] + (f" for {on}" if on else ""))
    if groups.get("disagree"):
        names = _names(groups["disagree"])
        parts.append(f"disagreed on {names}" if groups.get("agree") else
                     STATUSES["disagree"] + ("" if n == 1 and not mixed else f" for {names}"))
    if groups.get("unchecked"):
        parts.append(f"not compared yet: {_names(groups['unchecked'])}")
    status = "disagree" if groups.get("disagree") else "agree"
    first = "The local model" if any(BY_KEY[k].made in ("llm", "classifier") for k in compared) else "The word list"
    text = "; ".join(parts) + f". {first} against {who}" + (f", {rests}" if rests else "") + \
        ". Agreeing shows the two are consistent, not that they are right."
    if mixed and groups.get("descriptive"):
        rest = _names(groups["descriptive"])
        text += f" {rest[0].upper() + rest[1:]} {'is' if len(groups['descriptive']) == 1 else 'are'} counted."
    return {"status": status, "text": text[0].upper() + text[1:]}


BIG_FIVE = ["openness", "conscientiousness", "extraversion", "agreeableness", "emotional_stability"]
STYLE = ["directness", "warmth", "formality", "verbosity", "humour_frequency", "question_asking", "responsiveness",
         "politeness", "self_disclosure"]
PERSON_SECTIONS = {  # the metrics each section of a person's page shows
    "together": ["messages", "rhythm"], "clock": ["messages"], "give": ["messages", "questions"],
    "topics": ["topics"], "loops": ["open_loops"], "five": BIG_FIVE, "traits": STYLE + ["interests", "values"],
    "politeness": ["politeness_words"], "words": ["values_words", "word_categories"], "emotions": ["emotions"],
    "recent": ["summaries"], "closeness": ["closeness"], "tie": ["tie_strength"],
}


def person_lines(conn, tz=None) -> dict[str, dict]:
    """{section: line} for a person's page, each with the "tag" its heading wears (#286), as tag() gives one. The
    statuses are the same for everyone: they say how far a metric is checked across the people compared, not for one
    person."""
    statuses = latest(conn, tz)
    out = {}
    for section, keys in PERSON_SECTIONS.items():
        said = line(statuses, keys)
        assert said is not None  # every section names metrics of the registry
        status = said["status"]
        if status == "agree" and any(BY_KEY[k].compare and (statuses.get(k) or {}).get("status")
                                     in (None, "unchecked") for k in keys):
            status = "unchecked"  # one the models agreed on doesn't speak for the rest; the line names each, and
            # also what no second model reads (interests and values)
        rests = basis(statuses, keys) if status in ("agree", "disagree") else ""
        out[section] = {**said, "tag": (STATUSES[status], TAG_CLASS[status], rests)}
    return out


def table(statuses: dict) -> list[dict]:
    """Every metric with its status, for the checks page."""
    out = []
    for m in REGISTRY:
        s = statuses.get(m.key) or {}
        status = s.get("status") or ("descriptive" if m.descriptive else "unchecked")
        checks_ = (s.get("figure") or {}).get("checks", [])
        figure = None
        if checks_:
            parts: list[str] = []
            for c in checks_:
                v = c.get("rho", c.get("kappa"))
                what = "kappa" if "kappa" in c else ("rank agreement between halves" if c.get("halves")
                                                     else "rank agreement")
                unit = c.get("unit", "people") if c["n"] != 1 else ONE[c.get("unit", "people")]
                text = (f"{what} {v:.2f} over {c['n']} {unit}".replace("-", "−") if v is not None
                        else f"{c['n']} {unit} so far")
                if c.get("side"):  # politeness has one figure per side: name it, so equal figures both show
                    text = f"{c['side']}: {text}"
                if c.get("labelled"):  # conflict handling: how often the reviewing model couldn't tell a style (#18)
                    text += f", unclear to the reviewing model for {c['unclear']} of {c['labelled']} people the model labelled"
                if text not in parts:
                    parts.append(text)
            figure = "; ".join(parts)
            if status in ("agree", "disagree") and (day := _checked(statuses, [m.key])):
                figure += f"; last checked on {day}"
        out.append({"key": m.key, "name": m.name, "made": MAKERS[m.made][0].upper() + MAKERS[m.made][1:],
                    "status": status,
                    "status_name": STATUSES[status], "tag": TAG_CLASS[status], "figure": figure})
    return out


REFERENCE_START = "<!-- check-status: made from tealeaves.check_status.REGISTRY; keep in step with reference_table() -->"
REFERENCE_END = "<!-- /check-status -->"


def reference_table() -> str:
    """The table in docs/reference/metrics-reference.md: every metric, how it is made and what checks it."""
    rows = [REFERENCE_START, "", "| Metric | Made by | Status it starts with | Checked against |", "|---|---|---|---|"]
    for m in REGISTRY:
        against = "; ".join(_against(ref) for ref in m.compare) or ("not needed" if m.descriptive else "nothing yet")
        made = MAKERS[m.made][0].upper() + MAKERS[m.made][1:]
        rows.append(f"| {m.name} | {made} | {STATUSES['descriptive' if m.descriptive else 'unchecked']} "
                    f"| {against} |")
    return "\n".join(rows + ["", REFERENCE_END])


def _against(ref: str) -> str:
    source, _, key = ref.partition(":")
    if source == "traits":
        return "The reviewing model's trait ratings"
    if source == "halves":
        return "Its own earlier and later halves of each history (stability)"
    if source == "conflict":
        return "The reviewing model's conflict style for each person, from the traits check"
    if source == "politeness":
        return "The reviewing model's politeness ratings (" + dict(checks.POLITENESS_FIELDS)[key].lower() + ")"
    if source == "formality":
        return "The reviewing model's formality rating of each person, from the traits check"
    names = dict(checks.SESSION_FIELDS) | {"disagreement": "Whether the two sides disagreed"}
    return f"The reviewing model's conversation labels ({names[key][0].lower() + names[key][1:]})"
