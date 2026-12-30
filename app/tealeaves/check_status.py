"""How far each metric has been checked (#36), worked out from stored results and never typed in.

Every metric the app shows is in REGISTRY with how it is made:
- an exact count or ratio, or a count of words from a published word list: **Counted** (stored as "descriptive");
- a model's output (the local LLM, the mood and emotion classifiers): **Model, not checked** until a second model's
  answers can be set against it, then **Tested on 7 people: similar ranking** or **different ranking** by a stated
  threshold ("similar answers" or "different answers" for a yes or no and for a choice).

A status belongs to the metric, worked out over a sample, and says nothing of the one line or person it is shown
beside. So it shows on Checks only, in words that say it is a test over several people (status_words), with the date
of the last one. A page about a person compares that person only: the person page sets the two models' scores side
by side, and its headings' tags say who read the section (person_tag, #431).

The second model is the reviewing model through the MCP check tools (#41): its trait ratings (#37) against the local model's
ratings of the same people, and its conversation labels against the counts in the local model's summaries. Its
model is the one the MCP client reported, which the app can't verify. Two models agreeing shows they are
consistent, not that they are right.

A job of the local model can be routed to an outside model. What that one made isn't compared, only the local model's:
the table on Checks names the model that made each metric's current results, by the route stored with them (#560), and says
where a figure is about the local model's alone.

refresh() works the statuses out and stores a row for each metric whose status or figure changed, with the run
(and the check batch) it came from, so a page reads the newest row and the regression check can compare the
statuses as of two runs. Only numbers are stored: no message text, no names.
"""
from __future__ import annotations

import fnmatch
import logging
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from . import agreement, checks, config as cfg, eligible, logs, words as vocab

log = logging.getLogger(__name__)

STATUSES = {  # the one wording for every page, notebook and doc
    "descriptive": "Counted",
    "unchecked": "Model, not checked",
    "agree": "Tested: similar ranking",
    "disagree": "Tested: different ranking",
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
# The findings a metric can rest on, each with the job that writes them.
JOBS = {"summary": "session_summary", "topic": "topics", "open_loop": "open_loops", "label": "person_labels",
        "self_profile": "self_profile"}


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
    rests_on: str | None = None            # for "llm": the kind of finding it is read from, a key of JOBS

    @property
    def descriptive(self) -> bool:
        """Counted, or from a published word list: no model involved. Such a metric is descriptive unless the reviewing model
        rates the same thing (politeness, #38) and the two can be compared."""
        return self.made in ("count", "words")


def _m(key, name, made, rollups=(), compare=(), rests_on=None):
    return Metric(key, name, made, tuple(rollups), tuple(compare), rests_on)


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
    # The conversation summaries, counted up (#82)
    _m("follow_up_questions", "Follow-up questions in conversations", "llm", ("follow_up_rate.*",),
       ("sessions:follow_up_questions_me", "sessions:follow_up_questions_them"), "summary"),
    _m("sharing_counts", "Personal sharing in conversations", "llm", ("self_disclosure_rate", "self_disclosure_rate.*",
                                                       "disclosure_share"),
       ("sessions:self_disclosure_me", "sessions:self_disclosure_them"), "summary"),
    _m("disagreement", "Disagreements in conversations", "llm", (), ("sessions:disagreement",), "summary"),
    _m("summaries", "Conversation summaries", "llm", rests_on="summary"),
    _m("topics", "Topics", "llm", rests_on="topic"),
    _m("open_loops", vocab.FOLLOW_UPS_TITLE, "llm", rests_on="open_loop"),
    # The reading of each person (person_labels), checked against the reviewing model's ratings (#37)
    *[_m(key, name, "llm", (), (f"traits:{key}",), "label") for key, name, _top in checks.TRAIT_FIELDS],
    _m("interests", "Interests", "llm", rests_on="label"),
    _m("values", "What seems to matter to them", "llm", rests_on="label"),
    _m("humour_styles", "Humour styles", "llm", rests_on="label"),
    _m("conflict_handling", "Conflict handling", "llm", (), ("conflict:style",), "label"),
    # Your own profile (self_profile): The reviewing model doesn't rate you, so nothing to compare it with yet
    _m("self_profile", "Your own profile", "llm", rests_on="self_profile"),
]
BY_KEY = {m.key: m for m in REGISTRY}
TRAIT_KEYS = [key for key, _name, _top in checks.TRAIT_FIELDS]
ANSWERS = ("disagreement", "conflict_handling")  # compared answer by answer (kappa), not as a ranking
TWO_MODELS = "Read by two models"  # on a page about one person, where both models' answers about them show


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
    """{field: figure} from the reviewing model's conversation labels against the local model's current summaries of those
    conversations. One that an outside model wrote isn't compared (#560)."""
    labels = agreement.session_labels(conn)
    if not labels:
        return {}
    models = agreement.label_sources(conn)["models"]
    outputs = {sid: payload for sid, payload in conn.execute(
        """SELECT session_id, payload FROM findings WHERE kind = 'summary' AND superseded_by IS NULL AND route = 'local'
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
    Without a run (a finished check batch, the worker's start), the row is kept with the newest finished run, so as_of()
    still places it, and gives the newer status for that run from then on."""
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

def readers(routes: list[str] | None) -> str:
    """The models that made something, by the routes stored with it: 'the local model and the outside model'. Local where
    none is given."""
    return " and ".join(f"the {r} model" for r in routes or ["local"])


def made_through(conn, c) -> dict[str, list[str]]:
    """{kind of finding: the routes its current ones took}, over every chat and person that is analysed now (#560). Where
    there is none yet, the route its job would take."""
    out: dict[str, list[str]] = {}
    for kind, route in conn.execute(
            f"""SELECT DISTINCT f.kind, f.route FROM findings f LEFT JOIN sessions s ON s.id = f.session_id
                LEFT JOIN chats ch ON ch.id = coalesce(s.chat_id, f.chat_id)
                LEFT JOIN persons p ON p.id = coalesce(f.person_id, ch.counterpart_person_id)
                WHERE f.superseded_by IS NULL AND f.kind = ANY(%s) AND (ch.id IS NULL OR {eligible.CHAT})
                  AND {eligible.PERSON} ORDER BY 1, 2""", (list(JOBS),)).fetchall():
        out.setdefault(kind, []).append(route)
    return {kind: out.get(kind) or [cfg.route(c, job)] for kind, job in JOBS.items()}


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


def status_words(key: str, status: str, sample: str = "") -> str:
    """A metric's status in words: 'Tested on 7 people: similar ranking'. A yes or no and a choice aren't ranked, so
    theirs say "similar answers"."""
    said = STATUSES[status]
    if status not in ("agree", "disagree"):
        return said
    if key in ANSWERS:
        said = said.replace("ranking", "answers")
    return said.replace("Tested:", f"Tested on {sample}:") if sample else said


def _checked(statuses: dict, keys: list[str]) -> str:
    """The day of the last check of these metrics, '18 Dec 2026'; empty when none is known."""
    days = [d for k in keys if (d := (statuses.get(k) or {}).get("checked"))]
    return f"{max(days):%-d %b %Y}" if days else ""


BIG_FIVE = ["openness", "conscientiousness", "extraversion", "agreeableness", "emotional_stability"]
STYLE = ["directness", "warmth", "formality", "verbosity", "humour_frequency", "question_asking", "responsiveness",
         "politeness", "self_disclosure"]
PERSON_SECTIONS = {  # the metrics each section of a person's page shows
    "together": ["messages", "rhythm"], "clock": ["messages"], "give": ["messages", "questions"],
    "topics": ["topics"], "loops": ["open_loops"], "five": BIG_FIVE, "traits": STYLE, "leanings": ["interests", "values"],
    "politeness": ["politeness_words"], "words": ["values_words", "word_categories"], "emotions": ["emotions"],
    "recent": ["summaries"], "closeness": ["closeness"], "tie": ["tie_strength"],
}


def person_tag(keys: list[str], two_models: bool = False) -> tuple[str, str]:
    """(words, class) of the tag on a page about one person, for a section or a line that rests on these metrics.
    It says who read it for this person, never how a test over several people came out (#431): two_models is whether
    the reviewing model's own answer about them is shown there beside the local model's."""
    if all(BY_KEY[k].descriptive for k in keys):
        return STATUSES["descriptive"], TAG_CLASS["descriptive"]
    return (TWO_MODELS if two_models else STATUSES["unchecked"]), TAG_CLASS["unchecked"]


def person_lines(conn, scores: dict[str, list[tuple]] | None = None,
                 routes: dict[str, list[str]] | None = None) -> dict[str, dict]:
    """{section: line} for a person's page: the "tag" its heading wears (#286), the sentence folded under it, and
    whether any of its metrics has been tested over several people (the page then links to Checks). scores holds,
    for the sections that show scores, the (local model's, reviewing model's) pair of each one shown, None where a
    model gave none. routes holds, for the sections a model read, the routes its stored results took ("local" or
    "outside"; local where none is given), so that the line names the model that did read it (#545)."""
    statuses = latest(conn)
    out = {}
    for section, keys in PERSON_SECTIONS.items():
        pairs = (scores or {}).get(section, [])
        two = any(a is not None and b is not None for a, b in pairs)
        local, reviewer = (any(p[i] is not None for p in pairs) for i in (0, 1))
        makers = {BY_KEY[k].made for k in keys}
        read_by = readers((routes or {}).get(section))
        if all(BY_KEY[k].descriptive for k in keys):
            how = MAKERS["words"] if makers == {"words"} else (
                MAKERS["count"] if makers == {"count"} else "counted from the messages and with published word lists")
            status, text = "descriptive", f"{how[0].upper() + how[1:]}, with no model involved."
        elif two:
            status, text = "two", (
                "The local model and the reviewing model each read this. A score both gave is compared beside it. "
                "Two models answering the same shows they are consistent, not that they are right.")
        else:
            made = " and ".join(sorted({read_by if BY_KEY[k].made == "llm" else MAKERS[BY_KEY[k].made]
                                        for k in keys if not BY_KEY[k].descriptive}))
            without = "no second model's answer about this person here"
            if reviewer:  # the reviewing model scored something here, and no score has both
                made = f"{made} and the reviewing model" if local else "the reviewing model"
                without = "no score both gave" if local else "no score from the local model"
            status, text = "unchecked", f"{STATUSES['unchecked']}: made by {made}, with {without} to compare."
        tested = any((statuses.get(k) or {}).get("status") in ("agree", "disagree") for k in keys)
        out[section] = {"status": status, "text": text, "tested": tested, "tag": person_tag(keys, two)}
    return out


def table(statuses: dict, routes: dict[str, list[str]] | None = None) -> list[dict]:
    """Every metric with its status, for the checks page. routes says which models made the current results
    (made_through; the local model where none is given). An outside model's are never compared, so a figure says that it is
    about the local model's once an outside model made some too. Where it made them all, the metric as it is now isn't checked: a figure from before is
    given as one about the local model's earlier results."""
    out = []
    for m in REGISTRY:
        s = statuses.get(m.key) or {}
        status = s.get("status") or ("descriptive" if m.descriptive else "unchecked")
        checks_ = (s.get("figure") or {}).get("checks", [])
        took = (routes or {}).get(m.rests_on or "") or ["local"]
        made = readers(took) if m.made == "llm" else MAKERS[m.made]
        about = ""
        if "local" not in took:
            status, about = "unchecked", "the local model's earlier results only: "
            checks_ = [c for c in checks_ if c["n"]]
        elif len(took) > 1:
            about = "the local model's results only: "
        figure = None
        sample = _sample(statuses, [m.key])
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
            figure = about + "; ".join(parts)
            if s.get("status") in ("agree", "disagree") and (day := _checked(statuses, [m.key])):
                figure += f"; last checked on {day}"
        out.append({"key": m.key, "name": m.name, "made": made[0].upper() + made[1:], "status": status,
                    "status_name": status_words(m.key, status, sample), "tag": TAG_CLASS[status], "figure": figure})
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
