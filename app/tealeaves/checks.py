"""Checks (#50): judging two versions blind, and hand labels, on the Checks page.

A batch is one check: pairs (two versions of the same thing, judged without knowing which is which: the model
comparison, later #45's life events), sentiment labels for 200 of your messages, or labels for 50 conversations
(follow-up questions, self-disclosure, disagreement). Each item is one pair or one thing to label. The page shows
the first unanswered item, so a batch can be judged over several visits.

Pairs are shown in a shuffled order, and each pair's sides in a random order, because people favour the first
option shown. Nothing on the page says which side is which until every pair in the batch is judged.

A batch is labelled by you, or by Claude through the MCP server (#176, check_jobs): Claude's batches are titled
"Claude's labels", every answer records who gave it (labelled_by, and for Claude's the model, prompt version and MCP
token), and the page shows their progress instead of a form, so an item never gets two answers.

The tables stay on this server: they aren't readable by the Grafana role and Forget deletes every item that shows the
forgotten person. Only the MCP check tools serve anything from them, to a token allowed to label checks: the
conversation and summaries of a Claude batch's items, with stand-ins in place of every name, never a subject line.
"""
from __future__ import annotations

import math
import random
from typing import Any

from psycopg.types.json import Jsonb

from .analysis.text import language

SENTIMENT_LABELS = [("positive", "Positive"), ("neutral", "Neutral"), ("negative", "Negative"),
                    ("unclear", "Can't tell")]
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
LANGUAGES = ("english", "singlish", "chinese")
SENTIMENT_COUNT, SESSION_COUNT, SHORT_COUNT = 200, 50, 100
LABELLERS = ("you", "claude")
KIND_NAMES = {"pairs": "pairs", "sentiment": "messages", "session_labels": "conversations",
              "short_sessions": "short conversations", "traits": "people"}
# What Claude rates for each person (#37): (key, name, top of the scale), and where the local model's label finding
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
AGREE_AT = 0.5   # rank agreement (Spearman) across people at which the two raters are said to agree (#36, #37)
AGREE_FROM = 5   # fewest people rated by both before an agreement figure is given
CONTEXT_MESSAGES = 3     # earlier messages shown above a message to label
SESSION_LINES = 80       # most messages of a conversation shown for labelling


class CheckError(ValueError):
    """Something a check can't do: no messages to sample, an answer that isn't one of the choices."""


def _labels_title(labeller: str, what: str) -> str:
    return f"{'Claude' + chr(39) + 's' if labeller == 'claude' else 'Your'} labels: {what}"


# ---------------------------------------------------------------- making batches

def create_pairs(conn, purpose: str, title: str, question: str, sides: dict, pairs: list[dict],
                 rule: dict | None = None, seed: int | None = None) -> int:
    """A batch of pairs. Each pair: subject, text_a, text_b, and optionally person_ids and session_id. The order of
    the pairs and which side shows as Version A are shuffled."""
    if not pairs:
        raise CheckError("no pairs to judge")
    rng = random.Random(seed)
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title, question, rule, sides) VALUES ('pairs', %s, %s, %s, %s, %s)
           RETURNING id""", (purpose, title, question, Jsonb(rule or {}), Jsonb(sides))).fetchone()[0]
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


def create_sentiment_batch(conn, n: int = SENTIMENT_COUNT, seed: int | None = None) -> int:
    """Your messages to label for sentiment, as evenly as the archive allows across English, Singlish and Chinese,
    from one-to-one chats with people you analyse."""
    rng = random.Random(seed)
    rows = conn.execute(
        f"""SELECT m.id, m.body, ch.counterpart_person_id, p.display_name FROM messages m
            JOIN chats ch ON ch.id = m.chat_id JOIN persons p ON p.id = ch.counterpart_person_id
            WHERE m.is_me AND m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service' AND m.word_count >= 3
              AND {_analysed_direct_chats()}
            ORDER BY md5(m.id::text || %s) LIMIT 20000""", (str(seed),)).fetchall()
    if not rows:
        raise CheckError("none of your messages can be labelled yet: import a one-to-one chat first")
    by_lang: dict[str, list] = {lang: [] for lang in LANGUAGES}
    for row in rows:
        by_lang[language(row[1])].append(row)
    chosen, per = [], -(-n // len(LANGUAGES))
    for lang in LANGUAGES:
        chosen += [(lang, r) for r in by_lang[lang][:per]]
    rest = [(language(r[1]), r) for r in rows if r[0] not in {c[1][0] for c in chosen}]
    chosen = (chosen + rest)[:n]
    rng.shuffle(chosen)
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title) VALUES ('sentiment', 'labels', %s) RETURNING id""",
        (f"Your labels: {len(chosen)} messages",)).fetchone()[0]
    for pos, (lang, (mid, _body, pid, name)) in enumerate(chosen, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, message_id, language, subject)
                        VALUES (%s, %s, %s, %s, %s, %s)""", (bid, pos, [pid], mid, lang, f"to {name}"))
    return bid


def create_session_batch(conn, n: int = SESSION_COUNT, seed: int | None = None, labeller: str = "you") -> int:
    """Conversations to label for follow-up questions, self-disclosure and disagreement: at least six messages,
    from one-to-one chats with people you analyse, tracked people first. The subject line names the person for the
    page only: Claude's labelling job never reads it."""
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
        """INSERT INTO check_batches (kind, purpose, title, labeller) VALUES ('session_labels', 'labels', %s, %s)
           RETURNING id""", (_labels_title(labeller, f"{len(rows)} conversations"), labeller)).fetchone()[0]
    for pos, (sid, started, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, session_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (bid, pos, [pid], sid, f"a conversation with {name}, {started:%-d %b %Y}"))
    return bid


def create_short_batch(conn, n: int = SHORT_COUNT, seed: int | None = None, below: int | None = None,
                       labeller: str = "you") -> int:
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
    title = (_labels_title(labeller, f"{len(rows)} short conversations") if labeller == "claude"
             else f"Short conversations: {len(rows)}")
    bid = conn.execute(
        """INSERT INTO check_batches (kind, purpose, title, rule, labeller)
           VALUES ('short_sessions', 'labels', %s, %s, %s) RETURNING id""",
        (title, Jsonb({"below": below}), labeller)).fetchone()[0]
    for pos, (sid, started, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, session_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""",
                     (bid, pos, [pid], sid, f"a conversation with {name}, {started:%-d %b %Y}"))
    return bid


def local_score(payload: dict, key: str) -> float | None:
    """The local model's score for one of TRAIT_FIELDS in a label finding's payload, or None where it gave none."""
    group = TRAIT_GROUPS.get(key)
    r = (payload.get(group) or {}).get(key) if group else payload.get(key)
    return float(r["score"]) if isinstance(r, dict) and isinstance(r.get("score"), (int, float)) else None


def create_traits_batch(conn, labeller: str = "claude") -> int | None:
    """Claude's trait ratings (#37): one item for each tracked person whose current label finding from the local
    model has no item yet, so a new set of labels gets a new batch. None when every finding has one. The subject
    line names the person for the page only: the work queue never reads it."""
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
        """INSERT INTO check_batches (kind, purpose, title, labeller) VALUES ('traits', 'labels', %s, %s)
           RETURNING id""", (_labels_title(labeller, f"traits of {len(rows)} people"), labeller)).fetchone()[0]
    for pos, (fid, pid, name) in enumerate(rows, 1):
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, finding_id, subject)
                        VALUES (%s, %s, %s, %s, %s)""", (bid, pos, [pid], fid, f"how {name} writes to you"))
    return bid


def trait_agreement(conn, bid: int) -> dict:
    """Claude's ratings in a traits batch against the local model's, each against the label finding it was made for:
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


# ---------------------------------------------------------------- reading batches

BATCH_COLUMNS = """b.id, b.kind, b.purpose, b.title, b.question, b.rule, b.sides, b.created_at, b.finished_at,
                   b.labeller,
                   (SELECT count(*) FROM check_items i WHERE i.batch_id = b.id),
                   (SELECT count(*) FROM check_items i WHERE i.batch_id = b.id AND i.answered_at IS NOT NULL)"""


def _batch(row) -> dict:
    (bid, kind, purpose, title, question, rule, sides, created, finished, labeller, total, done) = row
    return {"id": bid, "kind": kind, "purpose": purpose, "title": title, "question": question, "rule": rule or {},
            "sides": sides or {}, "created_at": created, "finished_at": finished, "total": total, "done": done,
            "finished": total > 0 and done == total, "unit": KIND_NAMES[kind], "labeller": labeller,
            "claude": labeller == "claude"}


def batches(conn) -> list[dict]:
    """Every batch, unfinished ones first, newest first."""
    rows = conn.execute(f"SELECT {BATCH_COLUMNS} FROM check_batches b ORDER BY b.finished_at IS NOT NULL, b.id DESC")
    return [_batch(r) for r in rows.fetchall()]


def get_batch(conn, bid: int) -> dict | None:
    row = conn.execute(f"SELECT {BATCH_COLUMNS} FROM check_batches b WHERE b.id = %s", (bid,)).fetchone()
    return _batch(row) if row else None


def next_item(conn, bid: int) -> dict | None:
    """The first unanswered item of a batch, ready to show: a pair's versions in the order they are shown, or the
    message or conversation to label."""
    row = conn.execute(
        """SELECT id, position, session_id, message_id, language, subject, text_a, text_b, a_first
           FROM check_items WHERE batch_id = %s AND answered_at IS NULL ORDER BY position LIMIT 1""",
        (bid,)).fetchone()
    if row is None:
        return None
    iid, pos, sid, mid, lang, subject, text_a, text_b, a_first = row
    item: dict[str, Any] = {"id": iid, "position": pos, "subject": subject, "language": lang}
    if text_a is not None:
        item["shown"] = [text_a, text_b] if a_first else [text_b, text_a]
    if mid is not None:
        item["message"], item["context"] = _message_with_context(conn, mid)
    if sid is not None and text_a is None:
        item["lines"] = _session_lines(conn, sid)
    return item


def _message_with_context(conn, mid: int) -> tuple[dict, list[dict]]:
    row = conn.execute("SELECT chat_id, sent_at, body FROM messages WHERE id = %s", (mid,)).fetchone()
    chat_id, sent_at, body = row
    before = conn.execute(
        """SELECT m.is_me, p.display_name, m.body, m.media_type FROM messages m
           LEFT JOIN persons p ON p.id = m.sender_person_id
           WHERE m.chat_id = %s AND (m.sent_at, m.id) < (%s, %s) AND coalesce(m.media_type, '') <> 'service'
           ORDER BY m.sent_at DESC, m.id DESC LIMIT %s""", (chat_id, sent_at, mid, CONTEXT_MESSAGES)).fetchall()
    context = [{"me": me, "who": name, "text": text or f"<{media or 'media'}>"} for me, name, text, media in before]
    return {"at": sent_at, "text": body}, context[::-1]


def _session_lines(conn, sid: int) -> list[dict]:
    from .analysis.sessions import session_messages
    return [{"me": r[3], "who": r[5], "at": r[1], "text": r[4] or f"<{r[6] or 'media'}>"}
            for r in session_messages(conn, sid, SESSION_LINES)]


# ---------------------------------------------------------------- answering

def answer(conn, bid: int, iid: int, form: dict) -> None:
    """Record your answer to one item from the page's form, then mark the batch finished when nothing is left."""
    row = conn.execute(
        """SELECT b.kind, i.a_first, b.labeller FROM check_items i JOIN check_batches b ON b.id = i.batch_id
           WHERE i.id = %s AND i.batch_id = %s""", (iid, bid)).fetchone()
    if row is None:
        raise CheckError("no such item in this check")
    kind, a_first, labeller = row
    if labeller == "claude":
        raise CheckError("Claude labels this check, so its answers can't be given here")
    if kind == "pairs":
        shown = form.get("pick")
        if shown not in ("first", "second", "same"):
            raise CheckError("pick Version A, Version B or About the same")
        pick = pick_for(shown, a_first)
        value: dict = {"pick": pick}
    elif kind == "sentiment":
        if form.get("label") not in dict(SENTIMENT_LABELS):
            raise CheckError("pick one of the labels")
        value = {"label": form["label"]}
    elif kind == "short_sessions":
        value = {key: form.get(key) == "yes" for key, _label in SHORT_FIELDS}
    else:
        value = {}
        for key, _label in SESSION_FIELDS:
            raw = str(form.get(key, "0") or "0").strip()
            if not raw.isdigit() or int(raw) > 99:
                raise CheckError("each count is a whole number from 0 to 99")
            value[key] = int(raw)
        value["disagreement"] = form.get("disagreement") == "yes"
    note = (form.get("note") or "").strip()[:500] or None
    conn.execute("""UPDATE check_items SET answer = %s, note = %s, answered_at = now(), labelled_by = 'you'
                    WHERE id = %s""", (Jsonb(value), note, iid))
    finish_if_done(conn, bid)


def record_claude(conn, bid: int, iid: int, value: dict, model: str, prompt_version: str,
                  token_id: int | None) -> None:
    """Store Claude's answer to one item of a Claude batch, with the model (as the MCP client reported it), the
    prompt version and the MCP token it came through."""
    conn.execute(
        """UPDATE check_items SET answer = %s, answered_at = now(), labelled_by = 'claude', label_model = %s,
                  prompt_version = %s, label_token_id = %s
           WHERE id = %s AND batch_id = %s AND answered_at IS NULL""",
        (Jsonb(value), model, prompt_version, token_id, iid, bid))
    finish_if_done(conn, bid)


def finish_if_done(conn, bid: int) -> None:
    """Mark a batch finished once every item is answered. A batch Claude finished may change how far the metrics
    have been checked (#36), so the statuses are worked out again."""
    done = conn.execute(
        """UPDATE check_batches SET finished_at = now() WHERE id = %s AND finished_at IS NULL
             AND EXISTS (SELECT 1 FROM check_items WHERE batch_id = %s)
             AND NOT EXISTS (SELECT 1 FROM check_items WHERE batch_id = %s AND answered_at IS NULL)
           RETURNING labeller""", (bid, bid, bid)).fetchone()
    if done and done[0] == "claude":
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
    """The models that gave Claude's answers in a batch."""
    return [r[0] for r in conn.execute(
        """SELECT DISTINCT label_model FROM check_items WHERE batch_id = %s AND labelled_by = 'claude'
             AND label_model IS NOT NULL ORDER BY 1""", (bid,)).fetchall()]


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
    """What the labels say so far: labels by language for messages, averages for conversations. Agreement with the
    models is worked out where it's used (#82, #86)."""
    if batch["kind"] == "sentiment":
        rows = conn.execute(
            """SELECT language, answer->>'label', count(*) FROM check_items
               WHERE batch_id = %s AND answered_at IS NOT NULL GROUP BY 1, 2""", (batch["id"],)).fetchall()
        table: dict[str, dict[str, int]] = {lang: {} for lang in LANGUAGES}
        for lang, label, n in rows:
            table.setdefault(lang or "english", {})[label] = n
        return {"by_language": table}
    if batch["kind"] == "traits":
        return trait_agreement(conn, batch["id"])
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
        ("judged" if batch["kind"] == "pairs" else "rated" if batch["kind"] == "traits" else "labelled")


def started_label_batches(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT kind FROM check_batches WHERE purpose = 'labels'").fetchall()}


def summary_text(payload: dict) -> str:
    """A session summary as one paragraph to judge: the summary, then its mood and topics."""
    text = str(payload.get("summary", "")).strip()
    extra = []
    if payload.get("mood"):
        extra.append(f"Mood: {payload['mood']}.")
    if payload.get("topics"):
        extra.append("Topics: " + ", ".join(str(t) for t in payload["topics"]) + ".")
    return " ".join([text] + extra).strip()
