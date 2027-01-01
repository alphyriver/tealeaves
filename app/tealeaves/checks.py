"""Checks (#50): The reviewing model's checks of the local model, on the Checks page.

A batch is one check: pairs (two versions of the same thing, judged without knowing which is which: the model
comparison, #45's life events), labels for 50 conversations (follow-up questions, self-disclosure, disagreement),
short conversations (#89), the traits of the people the local model described (#37) or the politeness of each
side of English conversations (#38). Each item is one pair or one
thing to label.

Pairs are served in a shuffled order, and each pair's sides in a random order, because judges favour the first option
shown. Nothing says which side is which until every pair in the batch is judged.

The reviewing model labels every batch through the MCP server (#176, check_jobs). Batches are titled "the reviewing model's labels", and every
answer records the model, prompt version and MCP token. tealeaves doesn't ask you for labels (#39, #232).

The tables stay on this server: they aren't readable by the Grafana role and Forget deletes every item that shows the
forgotten person. Only the MCP check tools serve anything from them, to a token allowed to label checks: the
conversation and summaries of a reviewing model batch's items, with stand-ins for the names the app finds, never a subject line.
"""
from __future__ import annotations

import math
import random
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from . import config as cfg

SESSION_FIELDS = [  # what a labelled conversation records, as the session summary counts it
    ("follow_up_questions_me", "Follow-up questions you asked"),
    ("follow_up_questions_them", "Follow-up questions they asked"),
    ("self_disclosure_me", "Times you shared something personal"),
    ("self_disclosure_them", "Times they shared something personal"),
]
SHORT_FIELDS = [  # what a short conversation may hold that a summary should keep (#89)
    ("plan", "A plan, a promise or an open question"),
    ("personal", "Something personal"),
    ("disagreement", "A disagreement"),
]
LANGUAGES = ("english", "singlish", "chinese")  # what model-bakeoff samples across
SESSION_COUNT, SHORT_COUNT = 50, 100
KIND_NAMES = {"pairs": "pairs", "sentiment": "messages", "session_labels": "conversations",
              "short_sessions": "short conversations", "traits": "people", "politeness": "conversations"}
# What the reviewing model rates in a politeness batch (#38): each side of an English conversation, 1 (rude or curt) to 5 (very
# polite), set against the word-list score of the same side's English messages there.
POLITENESS_FIELDS = [("politeness_me", "Your messages"), ("politeness_them", "Their messages")]
POLITENESS_COUNT = 40
POLITENESS_MIN = 2  # English messages with text each side needs in a conversation for it to be rated
# What the reviewing model rates for each person (#37): (key, name, top of the scale), and where the local model's label finding
# holds the same rating (a key of big_five or communication_style, or the payload itself).
TRAIT_FIELDS = [
    ("openness", "Openness", 5), ("conscientiousness", "Conscientiousness", 5), ("extraversion", "Extraversion", 5),
    ("agreeableness", "Agreeableness", 5), ("emotional_stability", "Emotional stability", 5),
    ("directness", "Directness", 5), ("warmth", "Warmth", 5), ("formality", "Formality", 5),
    ("verbosity", "Writes at length", 5), ("humour_frequency", "Humour", 5), ("question_asking", "Asks questions", 5),
    ("responsiveness", "Responsiveness", 5), ("politeness", "Politeness", 5), ("self_disclosure", "Self-disclosure", 5),
    ("closeness", "Closeness", 7),
]
TRAIT_GROUPS = {**{k: "big_five" for k in ("openness", "conscientiousness", "extraversion", "agreeableness",
                                           "emotional_stability")},
                **{k: "communication_style" for k in ("directness", "warmth", "formality", "verbosity",
                                                      "humour_frequency", "question_asking")}}
# The five conflict styles the local model picks from (Thomas-Kilmann), which the reviewing model picks from too in the traits
# check (#18), or says it can't tell
CONFLICT_STYLES = ("collaborating", "compromising", "accommodating", "avoiding", "competing")
CONFLICT_UNCLEAR = "unclear"
AGREE_AT = 0.5   # rank agreement (Spearman) across people at which the two raters are said to agree (#36, #37)
AGREE_FROM = 5   # fewest people rated by both before an agreement figure is given
CONTEXT_MESSAGES = 3     # earlier messages shown above a message to label
SESSION_LINES = 80       # most messages of a conversation shown for labelling


class CheckError(ValueError):
    """Something a check can't do: no messages to sample, an answer that isn't one of the choices."""


def _labels_title(what: str) -> str:
    return f"The reviewing model's labels: {what}"


# ---------------------------------------------------------------- making batches

def create_pairs(conn, purpose: str, title: str, question: str, sides: dict, pairs: list[dict],
                 rule: dict | None = None, seed: int | None = None) -> int:
    """A batch of pairs for the reviewing model to judge. Each pair: subject, text_a, text_b, and optionally person_ids and
    session_id. The order of the pairs and which side is served first are shuffled."""
    if not pairs:
        raise CheckError("no pairs to judge")
    rng = random.Random(seed)
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title, question, rule, sides)
           VALUES ('pairs', %s, %s, %s, %s, %s) RETURNING id""",
        (purpose, f"{title} (the reviewing model's labels)", question, Jsonb(rule or {}), Jsonb(sides))).fetchone()[0]
    order = list(pairs)
    rng.shuffle(order)
    for pos, p in enumerate(order, 1):
        conn.execute(
            """INSERT INTO check_items (batch_id, position, person_ids, session_id, subject, text_a, text_b, a_first)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (bid, pos, p.get("person_ids") or [], p.get("session_id"), p["subject"], p["text_a"], p["text_b"],
             rng.random() < 0.5))
    return bid


def _analysed_direct_chats() -> str:
    return """ch.kind = 'direct' AND NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL
              AND p.forgotten_at IS NULL AND NOT p.excluded"""


def conversation_subject(name: str, started: datetime, tz: ZoneInfo) -> str:
    """The line that names a conversation in a check, with the day it began in your time zone."""
    return f"a conversation with {name}, {started.astimezone(tz):%-d %b %Y}"


def create_session_batch(conn, n: int = SESSION_COUNT, seed: int | None = None) -> int:
    """Conversations to label for follow-up questions, self-disclosure and disagreement: at least six messages,
    from one-to-one chats with people you analyse, tracked people first. The subject line names the person for the
    page only: The reviewing model's labelling job never reads it."""
    rows = conn.execute(
        f"""SELECT s.id, s.started_at, ch.counterpart_person_id, p.display_name FROM sessions s
            JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE s.message_count >= 6 AND {_analysed_direct_chats()}
            ORDER BY p.tracked DESC, md5(s.id::text || %s) LIMIT %s""", (str(seed), n)).fetchall()
    if not rows:
        raise CheckError("no conversation of six messages or more can be labelled yet")
    rows = list(rows)
    random.Random(seed).shuffle(rows)
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title) VALUES ('session_labels', 'labels', %s)
           RETURNING id""", (_labels_title(f"{len(rows)} conversations"),)).fetchone()[0]
    tz = cfg.tz(cfg.Config.load(conn))
    for pos, (sid, started, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, session_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (bid, pos, [pid], sid, conversation_subject(name, started, tz)))
    return bid


def create_short_batch(conn, n: int = SHORT_COUNT, seed: int | None = None, below: int | None = None) -> int:
    """Short conversations to check (#89): the ones a minimum of `below` messages would leave without a summary
    (the suggested 4 by default), from one-to-one chats with people you analyse."""
    from .analysis import tiny

    below = below or tiny.SUGGESTED
    probe = {"analysis.summary_min_messages": below}
    rows = conn.execute(
        f"""SELECT s.id, s.started_at, ch.counterpart_person_id, p.display_name FROM sessions s
            JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE {tiny.skipped_sql(probe)} AND {_analysed_direct_chats()}
            ORDER BY md5(s.id::text || %s) LIMIT %s""", (str(seed), n)).fetchall()
    if not rows:
        raise CheckError(f"no conversation of fewer than {below} messages would go without a summary")
    title = _labels_title(f"{len(rows)} short conversations")
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title, rule)
           VALUES ('short_sessions', 'labels', %s, %s) RETURNING id""",
        (title, Jsonb({"below": below}))).fetchone()[0]
    tz = cfg.tz(cfg.Config.load(conn))
    for pos, (sid, started, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, session_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (bid, pos, [pid], sid, conversation_subject(name, started, tz)))
    return bid


def local_score(payload: dict, key: str) -> float | None:
    """The local model's score for one of TRAIT_FIELDS in a label finding's payload, or None where it gave none."""
    group = TRAIT_GROUPS.get(key)
    r = (payload.get(group) or {}).get(key) if group else payload.get(key)
    return float(r["score"]) if isinstance(r, dict) and isinstance(r.get("score"), (int, float)) else None


def create_traits_batch(conn) -> int | None:
    """The reviewing model's trait ratings (#37): one item for each tracked person whose current label finding from the local
    model has no item yet, so a new set of labels gets a new batch. None when every finding has one. The subject
    line names the person for the page only: the check tools never read it."""
    rows = conn.execute(
        """SELECT f.id, p.id, p.display_name FROM findings f JOIN persons p ON p.id = f.person_id
           WHERE f.kind = 'label' AND f.superseded_by IS NULL AND f.route = 'local'
             AND p.tracked AND NOT p.excluded AND p.forgotten_at IS NULL
             AND NOT EXISTS (SELECT 1 FROM check_items i WHERE i.finding_id = f.id)
           ORDER BY p.id""").fetchall()
    if not rows:
        if not conn.execute("""SELECT 1 FROM findings f JOIN persons p ON p.id = f.person_id
                               WHERE f.kind = 'label' AND f.superseded_by IS NULL AND p.tracked LIMIT 1""").fetchone():
            raise CheckError("no one tracked has been described by the local model yet")
        return None
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title) VALUES ('traits', 'labels', %s)
           RETURNING id""", (_labels_title(f"traits of {len(rows)} people"),)).fetchone()[0]
    for pos, (fid, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, finding_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""", (bid, pos, [pid], fid, f"how {name} writes to you"))
    return bid


def trait_agreement(conn, bid: int) -> dict:
    """The reviewing model's ratings in a traits batch against the local model's, each against the label finding it was made for:
    per trait, the rank agreement (Spearman) across people both rated, how many, the average gap in points, and
    whether the two agree (AGREE_AT); no figure from fewer than AGREE_FROM people. Two models agreeing shows they are
    consistent, not that they are right."""
    from .agreement import spearman

    rows = conn.execute(
        """SELECT i.answer, f.payload FROM check_items i JOIN findings f ON f.id = i.finding_id
           WHERE i.batch_id = %s AND i.answered_at IS NOT NULL""", (bid,)).fetchall()
    out = []
    for key, name, top in TRAIT_FIELDS:
        pairs = [(local_score(payload or {}, key), float(answer[key]["score"])) for answer, payload in rows
                 if isinstance((answer or {}).get(key), dict)]
        pairs = [(a, b) for a, b in pairs if a is not None]
        rho = spearman([a for a, _ in pairs], [b for _, b in pairs]) if len(pairs) >= AGREE_FROM else None
        out.append({"key": key, "name": name, "top": top, "people": len(pairs), "rho": rho,
                    "gap": sum(abs(a - b) for a, b in pairs) / len(pairs) if pairs else None,
                    "agree": None if rho is None else rho >= AGREE_AT})
    return {"traits": out, "people": len(rows)}


def conflict_agreement(conn, bid: int) -> dict:
    """The reviewing model's conflict style for each person in a traits batch (#18) against the local model's, where the local
    model gave one: Cohen's kappa over the people both gave a style (no figure from fewer than AGREE_FROM), and how
    many of the people the local model labelled the reviewing model found unclear. Many unclear says the label claims more than
    the conversations show."""
    from .agreement import kappa

    rows = conn.execute(
        """SELECT i.answer, f.payload FROM check_items i JOIN findings f ON f.id = i.finding_id
           WHERE i.batch_id = %s AND i.answered_at IS NOT NULL""", (bid,)).fetchall()
    labelled = [(str((p or {}).get("conflict_handling", {}).get("style")), (a or {}).get("conflict_handling"))
                for a, p in rows if isinstance((p or {}).get("conflict_handling"), dict)
                and (p or {})["conflict_handling"].get("style") in CONFLICT_STYLES]
    answered = [(mine, theirs) for mine, theirs in labelled if theirs is not None]  # batches before #18 have none
    pairs = [(mine, theirs) for mine, theirs in answered if theirs in CONFLICT_STYLES]
    return {"people": len(pairs), "kappa": kappa(pairs) if len(pairs) >= AGREE_FROM else None,
            "labelled": len(answered), "unclear": sum(theirs == CONFLICT_UNCLEAR for _m, theirs in answered)}


def politeness_scores(conn, sid: int) -> dict[str, dict]:
    """The word-list politeness of each side of one conversation (#38): the mean score of that side's English
    messages (wording.politeness, from Danescu-Niculescu-Mizil et al. 2013), over the messages the reviewing model is served, and
    how many there were. {field: {"score": mean or None, "messages": n}}."""
    from .analysis import wording
    from .analysis.sessions import session_messages
    from .analysis.text import language
    from .check_jobs import TRANSCRIPT_MESSAGES

    got: dict[str, list[float]] = {"politeness_me": [], "politeness_them": []}
    for row in session_messages(conn, sid, TRANSCRIPT_MESSAGES):
        body = row[4]
        if body and language(body) == "english":
            got["politeness_me" if row[3] else "politeness_them"].append(wording.politeness(wording.strategies(body)))
    return {k: {"score": sum(v) / len(v) if v else None, "messages": len(v)} for k, v in got.items()}


def create_politeness_batch(conn, n: int = POLITENESS_COUNT, seed: int | None = None) -> int:
    """English conversations for the reviewing model to rate for politeness (#38): six messages or more, from one-to-one chats
    with people you analyse, where each side wrote at least POLITENESS_MIN English messages with text. Tracked
    people first. The subject line names the person for the page only: The reviewing model's job never reads it."""
    candidates = conn.execute(
        f"""SELECT s.id, s.started_at, ch.counterpart_person_id, p.display_name FROM sessions s
            JOIN chats ch ON ch.id = s.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE s.message_count >= 6 AND {_analysed_direct_chats()}
            ORDER BY p.tracked DESC, md5(s.id::text || %s) LIMIT %s""", (str(seed), n * 10)).fetchall()
    rows = []
    for row in candidates:
        if len(rows) >= n:
            break
        if all(v["messages"] >= POLITENESS_MIN for v in politeness_scores(conn, row[0]).values()):
            rows.append(row)
    if not rows:
        raise CheckError(f"no conversation where each side wrote {POLITENESS_MIN} English messages or more yet")
    random.Random(seed).shuffle(rows)
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title) VALUES ('politeness', 'labels', %s)
           RETURNING id""", (_labels_title(f"politeness in {len(rows)} conversations"),)).fetchone()[0]
    tz = cfg.tz(cfg.Config.load(conn))
    for pos, (sid, started, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, session_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (bid, pos, [pid], sid, conversation_subject(name, started, tz)))
    return bid


def politeness_agreement(conn, bid: int) -> dict:
    """The reviewing model's politeness ratings in a batch against the word-list score of the same side of each conversation:
    per side, the rank agreement (Spearman) across conversations, how many, and whether the two agree (AGREE_AT);
    no figure from fewer than AGREE_FROM conversations. A side with no English message left is skipped."""
    from .agreement import spearman

    rows = conn.execute("""SELECT session_id, answer FROM check_items WHERE batch_id = %s AND answered_at IS NOT NULL
                             AND session_id IS NOT NULL ORDER BY position""", (bid,)).fetchall()
    scores = {sid: politeness_scores(conn, sid) for sid, _a in rows}
    out = []
    for key, name in POLITENESS_FIELDS:
        pairs = [(scores[sid][key]["score"], float(answer[key])) for sid, answer in rows
                 if isinstance((answer or {}).get(key), (int, float)) and scores[sid][key]["score"] is not None]
        rho = spearman([a for a, _ in pairs], [b for _, b in pairs]) if len(pairs) >= AGREE_FROM else None
        out.append({"key": key, "name": name, "conversations": len(pairs), "rho": rho,
                    "agree": None if rho is None else rho >= AGREE_AT})
    return {"sides": out, "conversations": len(rows)}


FORMALITY_SOURCES = [("words", "The formality word list"), ("model", "The formality model")]


def _formality_ratings(conn, bid: int) -> dict[int, float]:
    """{person: the reviewing model's rating} in a traits batch. Of two people who were merged since, the rating of the one who
    stayed: the reading that the other was rated for is gone (#673)."""
    rows = conn.execute("""SELECT person_ids[1], answer FROM check_items WHERE batch_id = %s
                             AND answered_at IS NOT NULL AND cardinality(person_ids) = 1
                           ORDER BY finding_id IS NOT NULL, id""", (bid,)).fetchall()
    return {pid: float(a["formality"]["score"]) for pid, a in rows
            if isinstance((a or {}).get("formality"), dict) and a["formality"].get("score") is not None}


def formality_agreement(conn, bid: int) -> dict:
    """The reviewing model's formality ratings in a traits batch (#18) against each person's formality as the word list and the
    classifier model measure it over all their messages to you: per measure, the rank agreement (Spearman) across
    people, how many, and whether the two agree (AGREE_AT); no figure from fewer than AGREE_FROM people. The model
    replaces the word list only if it agrees better (check_status.formality_source)."""
    from .agreement import spearman

    reviewer = _formality_ratings(conn, bid)
    # the word list's share of formal words is kept per quarter, not over all time: add its counts up
    words = conn.execute(
        """SELECT person_id, sum(value) FILTER (WHERE metric = 'formal.received'), sum(value) FROM metric_rollups
           WHERE scope = 'person' AND period = 'quarter' AND metric IN ('formal.received', 'informal.received')
             AND person_id = ANY(%s) GROUP BY person_id""", (list(reviewer),)).fetchall()
    model = conn.execute(
        """SELECT person_id, value FROM metric_rollups WHERE scope = 'person' AND period = 'all'
             AND metric = 'formality_model.received' AND person_id = ANY(%s)""", (list(reviewer),)).fetchall()
    by = {"words": {pid: (formal or 0) / both for pid, formal, both in words if both},
          "model": {pid: v for pid, v in model if v is not None}}
    out = []
    for key, name in FORMALITY_SOURCES:
        pairs = [(v, reviewer[pid]) for pid, v in by[key].items()]
        rho = spearman([a for a, _ in pairs], [b for _, b in pairs]) if len(pairs) >= AGREE_FROM else None
        out.append({"key": key, "name": name, "people": len(pairs), "rho": rho,
                    "agree": None if rho is None else rho >= AGREE_AT})
    return {"sources": out, "people": len(reviewer)}


# ---------------------------------------------------------------- reading batches

BATCH_COLUMNS = """b.id, b.kind, b.purpose, b.title, b.question, b.rule, b.sides, b.created_at, b.finished_at,
                   (SELECT count(*) FROM check_items i WHERE i.batch_id = b.id),
                   (SELECT count(*) FROM check_items i WHERE i.batch_id = b.id AND i.answered_at IS NOT NULL)"""


def _batch(row) -> dict:
    (bid, kind, purpose, title, question, rule, sides, created, finished, total, done) = row
    return {"id": bid, "kind": kind, "purpose": purpose, "title": title, "question": question, "rule": rule or {},
            "sides": sides or {}, "created_at": created, "finished_at": finished, "total": total, "done": done,
            "finished": total > 0 and done == total, "unit": KIND_NAMES[kind]}


def batches(conn) -> list[dict]:
    """The reviewing model's batches, unfinished ones first, newest first."""
    rows = conn.execute(f"""SELECT {BATCH_COLUMNS} FROM check_batches b
                            ORDER BY b.finished_at IS NOT NULL, b.id DESC""")
    return [_batch(r) for r in rows.fetchall()]


def get_batch(conn, bid: int) -> dict | None:
    row = conn.execute(f"SELECT {BATCH_COLUMNS} FROM check_batches b WHERE b.id = %s", (bid,)).fetchone()
    return _batch(row) if row else None


# What the connected client gives as its model is text of its own, and it is kept with each answer. So it is kept only when every
# part of it is known from the names of models: one of their families, and words and short version numbers from lists, each once.
NO_MODEL, OTHER_MODEL = "not given", "another model"
MODEL_MAX = 80
_MODELS = frozenset("""
chatgpt claude codestral cohere command dbrx deepseek devstral ernie exaone falcon fable gemini gemma glm gpt granite grok haiku
hermes hunyuan internlm jamba kimi llama magistral minimax ministral mistral mixtral mythos nemotron nova olmo opus phi pixtral qwen
qwq reviewer seed solar sonar sonnet starling yi o1 o3 o4
""".split())
_MODEL_WORDS = _MODELS | frozenset("""
ai air alibaba amazon anthropic aws azure base bedrock chat code codex coder deep distill example experimental fast flash
fp16 gguf google groq heavy high hf instant instruct it large latest light lite local low max medium meta micro microsoft mini
model moe moonshot moonshotai nano next nvidia ollama omni openai openrouter oss plus preview pro qat reasoner reasoning router small
super think thinking tiny tts turbo ultra us versatile vertex vision vl xai xhigh zai
""".split())
_MODEL_NUMBER = re.compile(r"v?\d{1,2}(?:\.\d{1,2})?|4o|[rkm]\d(?:\.\d)?")   # 5, 4.1, v3, r1, k2
_MODEL_SIZE = re.compile(r"(?:\d{1,2}x|[er])?\d{1,3}(?:\.\d)?b|a\d{1,2}b|3n")   # 70b, 8x7b, e4b, a22b
_MODEL_PACKED = re.compile(r"[-_:]i?q[2-8](?:_(?:[01]|k(?:_[sml])?))?(?![a-z0-9_])")  # q4_k_m
_MODEL_DATE = re.compile(r"20[2-4]\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|2[3-9](?:0[1-9]|1[0-2])|(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])")


def model_name(said) -> str:
    """The name of a model as a client gave it, or that it was none that looks like one."""
    name = " ".join(str(said or "").split())
    if not name:
        return NO_MODEL
    parts = []
    for part in re.split(r"[-_ /:@()]+|\.(?!\d)", _MODEL_PACKED.sub("", name.lower(), count=1)):
        joined = re.fullmatch(r"([a-z]{3,})(\d.*)", part)  # "gpt5", "llama3.1"
        parts += joined.groups() if joined else [part] if part else []
    if "command" in parts:  # the models of this family have a letter as their name
        parts = [p for p in parts if p not in ("r", "r+", "a")] + (["plus"] if "r+" in parts else [])
    words = [p for p in parts if p in _MODEL_WORDS]
    others = [p for p in parts if p not in _MODEL_WORDS]
    kinds = [sum(1 for p in others if kind.fullmatch(p)) for kind in (_MODEL_NUMBER, _MODEL_SIZE, _MODEL_DATE)]
    fits = (len(name) <= MODEL_MAX and name.isascii() and not _MODELS.isdisjoint(parts) and len(words) == len({*words}) and sum(kinds) == len(others)
            and kinds[0] <= 2 and kinds[1] <= 2 and kinds[2] <= 1 and (len(parts) > 1 or "command" not in parts and parts[0] in ("o1", "o3", "o4")))
    if not fits and "/" in name:  # whose it is, before it, can be any word
        return model_name(name.rsplit("/", 1)[1] or "-")
    return name if fits else OTHER_MODEL


def clean_model_names(conn) -> None:
    """The same for the names kept with earlier answers, which could be any text."""
    for name, in conn.execute("SELECT DISTINCT label_model FROM check_items WHERE label_model IS NOT NULL").fetchall():
        if (kept := model_name(name)) != name:
            conn.execute("UPDATE check_items SET label_model = %s WHERE label_model = %s", (kept, name))


def record_reviewer(conn, bid: int, iid: int, value: dict, model: str, prompt_version: str,
                  token_id: int | None) -> None:
    """Store the reviewing model's answer to one item of a reviewing model batch, with the model (as the MCP client reported it), the
    prompt version and the MCP token it came through."""
    conn.execute(
        """UPDATE check_items SET answer = %s, answered_at = now(), label_model = %s,
                  prompt_version = %s, label_token_id = %s
           WHERE id = %s AND batch_id = %s AND answered_at IS NULL""",
        (Jsonb(value), model_name(model), prompt_version, token_id, iid, bid))
    finish_if_done(conn, bid)


def finish_if_done(conn, bid: int) -> None:
    """Mark a batch finished once every item is answered. A batch the reviewing model finished may change how far the metrics
    have been checked (#36), so the statuses are worked out again."""
    done = conn.execute(
        """UPDATE check_batches SET finished_at = now() WHERE id = %s AND finished_at IS NULL
             AND EXISTS (SELECT 1 FROM check_items WHERE batch_id = %s)
             AND NOT EXISTS (SELECT 1 FROM check_items WHERE batch_id = %s AND answered_at IS NULL)
           RETURNING id""", (bid, bid, bid)).fetchone()
    if done:
        from . import check_status
        check_status.refresh_quietly(conn, batch_id=bid)


def pick_for(shown: str, a_first: bool) -> str:
    """Which version a pick of the first or second side shown means: a, b or same."""
    return "same" if shown == "same" else ("a" if (shown == "first") == bool(a_first) else "b")


def judged_pairs(conn, bid: int) -> list[dict]:
    """A pair batch's judged pairs in order, each version under its own side (a, b), with the pick and any note.
    Shown only once every pair is judged, so knowing which is which can't sway a pick."""
    rows = conn.execute(
        """SELECT position, subject, text_a, text_b, answer->>'pick', note FROM check_items
           WHERE batch_id = %s AND answered_at IS NOT NULL AND text_a IS NOT NULL ORDER BY position""",
        (bid,)).fetchall()
    return [{"position": pos, "subject": subject, "a": a, "b": b, "pick": pick, "note": note}
            for pos, subject, a, b, pick, note in rows]


def label_models(conn, bid: int) -> list[str]:
    """The models that gave the reviewing model's answers in a batch."""
    return [r[0] for r in conn.execute(
        """SELECT DISTINCT label_model FROM check_items WHERE batch_id = %s AND label_model IS NOT NULL
           ORDER BY 1""", (bid,)).fetchall()]


# ---------------------------------------------------------------- results

def chance_at_least(k: int, n: int) -> float:
    """How likely k or more of n decided pairs favour one side if both sides were equally good."""
    if n <= 0 or k <= 0:
        return 1.0
    return sum(math.comb(n, i) for i in range(k, n + 1)) / 2 ** n


def needed(share: float, n: int) -> int:
    """Pairs one side must win out of n for a share given in whole percent: 74% of 23 is 17 (73.9%, which rounds
    to 74%), as the rule's wording says."""
    return max(1, round(share * n))


def chance_words(p: float) -> str:
    """'about 1 in 60' for a chance, as the page says it."""
    if p >= 0.5:
        return "more often than not"
    return f"about 1 in {round(1 / p):,}"


def pair_result(conn, batch: dict) -> dict:
    """Counts for each side and ties; for a batch with a rule, whether the side the rule favours won."""
    counts = dict(conn.execute(
        """SELECT answer->>'pick', count(*) FROM check_items WHERE batch_id = %s AND answered_at IS NOT NULL
           GROUP BY 1""", (batch["id"],)).fetchall())
    a, b, same = counts.get("a", 0), counts.get("b", 0), counts.get("same", 0)
    out: dict[str, Any] = {"a": a, "b": b, "same": same, "decided": a + b}
    rule = batch["rule"]
    side = rule.get("side")
    if side in ("a", "b"):
        wins = a if side == "a" else b
        out["wins"] = wins
        out["share"] = wins / (a + b) if a + b else None
        out["chance"] = chance_words(chance_at_least(wins, a + b))
        if same > rule.get("max_ties", 10 ** 9):
            out["verdict"], out["passed"] = "no clear difference: too many pairs were about the same", False
        elif a + b < rule.get("min_decided", 0):
            out["verdict"], out["passed"] = "too few pairs told apart to decide", False
        else:
            out["needed"] = needed(rule.get("share", 0.5), a + b)
            out["passed"] = a + b > 0 and wins >= out["needed"]
            out["verdict"] = "the rule is met" if out["passed"] else "the rule is not met"
    return out


def label_result(conn, batch: dict) -> dict:
    """What the labels say so far: what short conversations held, averages for conversations, trait agreement. Agreement with the
    models is worked out where it's used (#82, #86)."""
    if batch["kind"] == "traits":
        return trait_agreement(conn, batch["id"])
    if batch["kind"] == "politeness":
        return politeness_agreement(conn, batch["id"])
    rows = conn.execute("SELECT answer FROM check_items WHERE batch_id = %s AND answered_at IS NOT NULL",
                        (batch["id"],)).fetchall()
    answers = [r[0] for r in rows]
    if batch["kind"] == "short_sessions":
        return {"held": {key: sum(1 for a in answers if a.get(key)) for key, _ in SHORT_FIELDS},
                "any": sum(1 for a in answers if any(a.get(key) for key, _ in SHORT_FIELDS))}
    means = {key: (sum(a.get(key, 0) for a in answers) / len(answers) if answers else None)
             for key, _ in SESSION_FIELDS}
    return {"means": means, "disagreements": sum(1 for a in answers if a.get("disagreement"))}


def unit_words(batch: dict) -> str:
    return f"{batch['done']:,} of {batch['total']:,} {batch['unit']} " + \
        ("judged" if batch["kind"] == "pairs" else "rated" if batch["kind"] in ("traits", "politeness") else "labelled")


NOT_STARTED = [  # (kind, what the batch holds, what it checks), for the kinds of labels the reviewing model has no batch of yet
    ("session_labels", f"{SESSION_COUNT} conversations",
     "The measure the summary model is picked by: follow-up questions, personal sharing and disagreements."),
    ("short_sessions", f"{SHORT_COUNT} short conversations",
     "Before conversations of a few messages go without a summary, the reviewing model checks they hold nothing a summary "
     "should keep."),
    ("traits", "traits of the people described", "The reviewing model rates each person again from the same summaries."),
    ("politeness", f"politeness in {POLITENESS_COUNT} conversations",
     "The reviewing model rates how polite each side of an English conversation is, against the politeness word list."),
]


def not_started(conn) -> list[tuple[str, str, str]]:
    """The kinds of labels the reviewing model has no batch of yet, for the Checks page."""
    have = {r[0] for r in conn.execute("SELECT DISTINCT kind FROM check_batches").fetchall()}
    return [row for row in NOT_STARTED if row[0] not in have]


def summary_text(payload: dict) -> str:
    """A session summary as one paragraph to judge: the summary, then its mood and topics."""
    text = str(payload.get("summary", "")).strip()
    extra = []
    if payload.get("mood"):
        extra.append(f"Mood: {payload['mood']}.")
    if payload.get("topics"):
        extra.append("Topics: " + ", ".join(str(t) for t in payload["topics"]) + ".")
    return " ".join([text] + extra).strip()
