"""SQL-and-Python stats written to metric_rollups after each import.

Scopes:
- person: one direct chat, keyed by the other person (the relationship). Direction sent = you, received = them.
- all: every allowed chat, direct and group, as one line.
- self: your sent side across every allowed chat (quarterly, for "change over time").
- self_by_person: how your own style with each contact differs from your average (the Self dashboard).

Metric names carry the direction as a suffix: messages.sent, messages.received.
The rollups are worked out in full on each run, which takes seconds to a few minutes for years of history,
but only the rows whose value changed are written (#103). Each row carries the run_id of the analysis_runs row
that last wrote it; a row a rebuild changes or removes is copied to metric_rollups_history first, with the run that
replaced it, while a kept run needs it (see tealeaves.runs).
"""
from __future__ import annotations

import logging
import math
import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from .. import config as cfg
from .. import eligible, logs
from . import classifier, empath, wording
from .text import Tokenizer, language

log = logging.getLogger(__name__)

EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF]", re.UNICODE)
QUESTION_RE = re.compile(r"[?？]|\b(ah\?|meh|issit|izit)\b|吗|呢|吧\?", re.IGNORECASE)

# LIWC-style function word categories used for style matching (Ireland and Pennebaker's nine).
FUNCTION_WORDS = {
    "ppron": {"i", "me", "my", "mine", "we", "us", "our", "you", "your", "yours", "u", "ur", "he", "him", "his",
              "she", "her", "they", "them", "their", "我", "你", "他", "她", "我们", "你们", "他们"},
    "ipron": {"it", "its", "this", "that", "these", "those", "something", "anything", "everything", "这", "那"},
    "article": {"a", "an", "the"},
    "prep": {"in", "on", "at", "to", "for", "with", "from", "of", "about", "into", "over", "after", "before",
             "by", "during", "until", "在", "跟", "从"},
    "auxverb": {"am", "is", "are", "was", "were", "be", "been", "have", "has", "had", "do", "does", "did",
                "will", "would", "can", "could", "should", "shall", "may", "might", "must", "gonna", "wanna"},
    "adverb": {"very", "really", "so", "just", "also", "too", "quite", "already", "still", "even", "only",
               "maybe", "abit", "很", "也", "都", "还"},
    "conj": {"and", "but", "or", "because", "so", "if", "then", "though", "although", "while", "cos", "coz",
             "和", "但是", "因为", "所以"},
    "negate": {"no", "not", "never", "don't", "dont", "can't", "cant", "won't", "isn't", "didn't", "nope",
               "不", "没", "没有", "别"},
    "quant": {"some", "many", "much", "few", "all", "every", "each", "more", "most", "less", "lot", "lots",
              "several", "一些", "很多"},
}
# Singlish discourse particles (#93): matched as their own category and reported apart from the composite, since no
# study of style matching covers them.
PARTICLES = {"lah", "leh", "lor", "meh", "sia", "liao", "hor", "mah", "ah"}
INFORMAL = {"lol", "haha", "hahaha", "lah", "leh", "lor", "sia", "liao", "meh", "u", "ur", "ya", "yah", "ok",
            "okok", "k", "omg", "btw", "idk", "tmr", "tml", "can", "nvm", "bro", "wah", "eh", "abit", "gonna"}
FORMAL = {"please", "kindly", "regards", "thank", "would", "could", "appreciate", "sincerely", "dear",
          "apologies", "regarding", "therefore", "however", "furthermore", "您", "请"}

# Bump when a metric's definition changes, so runs before and after can be told apart (analysis_runs.versions), and the
# worker counts everything again after the update (#614).
# 2: Chinese multi-character function words (我们, 但是, 没有...) are matched as one word.
# 3: share of your messaging per person and in your top 5, 15 and 50 (#91). 4: tie strength per person (#92).
# 5: style matching turn by turn (#93). 6: politeness and values (#94). 7: emotions per quarter and all time (#19).
# 8: Empath word categories in English messages, per quarter and all time (#19).
# 9: formality from the classifier model on English messages, beside the word list (#18).
# 10: tie strength counts the days since the first message to the newest one in the archive, not to that person's (#555).
STATS_VERSION = "10"

TOKENIZER = Tokenizer([w for vocab in FUNCTION_WORDS.values() for w in vocab] + sorted(INFORMAL | FORMAL | PARTICLES))


def features(body: str | None) -> dict:
    text = body or ""
    lower = text.lower()
    words = TOKENIZER.tokens(lower)
    fw = defaultdict(int)
    for w in words:
        for cat, vocab in FUNCTION_WORDS.items():
            if w in vocab:
                fw[cat] += 1
    return {
        "words": len(words),
        "emoji": len(EMOJI_RE.findall(text)),
        "question": bool(QUESTION_RE.search(text)),
        "informal": sum(w in INFORMAL for w in words) + (1 if "!!" in text else 0),
        "formal": sum(w in FORMAL for w in words),
        "particles": sum(w in PARTICLES for w in words),
        "fw": fw,
    }


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def month_start(d: date) -> date:
    return d.replace(day=1)


def quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def lsm(a: dict, aw: int, b: dict, bw: int) -> float | None:
    if aw < 5 or bw < 5:
        return None
    vals = []
    for cat in FUNCTION_WORDS:
        pa, pb = a.get(cat, 0) / aw, b.get(cat, 0) / bw
        vals.append(1 - abs(pa - pb) / (pa + pb + 0.0001))
    return sum(vals) / len(vals)


def rlsm(prev: dict, prev_words: int, reply: dict, reply_words: int, cats=None) -> float | None:
    """Turn-by-turn style matching (rLSM, Müller-Frommeyer et al. 2019): how closely a reply's function words
    match the turn it answers, Ireland and Pennebaker's formula per category on the two turns' rates. A category
    neither turn used is left out rather than counted as a perfect match; None when either turn has no words or
    neither used any category."""
    if prev_words < 1 or reply_words < 1:
        return None
    vals = []
    for cat in cats or FUNCTION_WORDS:
        pa, pb = prev.get(cat, 0) / prev_words, reply.get(cat, 0) / reply_words
        if pa == 0 and pb == 0:
            continue
        vals.append(1 - abs(pa - pb) / (pa + pb + 0.0001))
    return sum(vals) / len(vals) if vals else None


TURN_CHECK_PEOPLE = 5   # people with enough turn pairs before the two checks are written
TURN_CHECK_PAIRS = 10   # scored turn pairs per person (per half, for the halves check)


def turn_checks(pairs: dict[int, list[tuple]], sessions: dict[int, float]) -> dict[str, float]:
    """The two checks #93 asks of the turn-by-turn score, across people (Spearman): does it rank people like the
    per-session score (expected positive, not identical, since rLSM and LSM are related but distinct), and does
    it rank them the same in the earlier and later halves of each person's history. pairs: {person: [(when,
    score)]}, both directions; sessions: {person: mean per-session score}. Each check needs TURN_CHECK_PEOPLE."""
    from ..agreement import spearman
    out: dict[str, float] = {}
    whole = {pid: statistics.fmean(v for _w, v in ps) for pid, ps in pairs.items() if len(ps) >= TURN_CHECK_PAIRS}
    both = sorted(pid for pid in whole if pid in sessions)
    if len(both) >= TURN_CHECK_PEOPLE:
        rho = spearman([whole[p] for p in both], [sessions[p] for p in both])
        if rho is not None:
            out["style_matching_turn_vs_session"] = rho
            out["style_matching_turn_vs_session_people"] = len(both)
    halves = {}
    for pid, ps in pairs.items():
        ps = sorted(ps)
        first, second = ps[:len(ps) // 2], ps[len(ps) // 2:]
        if len(first) >= TURN_CHECK_PAIRS and len(second) >= TURN_CHECK_PAIRS:
            halves[pid] = (statistics.fmean(v for _w, v in first), statistics.fmean(v for _w, v in second))
    if len(halves) >= TURN_CHECK_PEOPLE:
        rho = spearman([a for a, _b in halves.values()], [b for _a, b in halves.values()])
        if rho is not None:
            out["style_matching_turn_halves"] = rho
            out["style_matching_turn_halves_people"] = len(halves)
    return out


class Acc:
    """Accumulates values per (scope, person, period, period_start, metric)."""

    def __init__(self):
        self.sums: dict[tuple, float] = defaultdict(float)
        self.lists: dict[tuple, list] = defaultdict(list)

    def add(self, key: tuple, v: float = 1.0):
        self.sums[key] += v

    def push(self, key: tuple, v: float):
        self.lists[key].append(v)


SHARE_TOPS = (5, 15, 50)
EPOCH = date(1970, 1, 1)  # period_start of the 'all' period
WORDING_PERIODS = ("month", "quarter", "all")
# Emotions (#19) are counted per quarter and over all time only: eleven labels a side would make the monthly rows
# many times larger, and the pages read the totals.
EMOTION_PERIODS = ("quarter", "all")

# Tie strength (#92): the cues Gilbert and Karahalios 2009 found mattered most, standardised across everyone you
# talk to one to one and averaged with equal weights (Dawes 1979). The score is descriptive: it ranks people, and
# its rank agreement with the local model's closeness reading is shown beside it once enough people are read.
TIE_FEATURES = ("days_since_last", "days_known", "words_90d", "words_all", "disclosure_share", "started_by_me")
TIE_WINDOW_DAYS = 90
TIE_MIN_PEOPLE = 3        # fewer and a standardised score says nothing
TIE_MIN_SUMMARIES = 3     # summarised conversations before the share with something personal counts
TIE_MIN_SESSIONS = 4      # conversations before who starts them counts


def tie_features(sums: dict, spans: dict, disclosure: dict, tz) -> dict[int, dict]:
    """The raw cues per person, from the summed counts (words per month and day, sessions and who started them),
    each person's first and last one-to-one message, and {person: (summarised conversations, ones where either
    of you shared something personal)}. Days are counted to the newest message in the archive, not to today, so
    the same messages give the same score whenever the rollups are rebuilt."""
    if not spans:
        return {}
    as_of = max(last for _first, last in spans.values())
    cutoff = as_of.astimezone(tz).date() - timedelta(days=TIE_WINDOW_DAYS)
    acc: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for (scope, pid, per, start, metric), v in sums.items():
        if scope != "person" or pid not in spans:
            continue
        if per == "month" and metric in ("words.sent", "words.received"):
            acc[pid]["words_all"] += v
        elif per == "day" and start > cutoff and metric in ("words.sent", "words.received"):
            acc[pid]["words_90d"] += v
        elif per == "month" and metric in ("sessions", "sessions_started_by_me"):
            acc[pid][metric] += v
    out = {}
    for pid, (first, last) in spans.items():
        a = acc[pid]
        f = {"days_since_last": (as_of - last).total_seconds() / 86400,
             "days_known": (as_of - first).total_seconds() / 86400,
             "words_90d": a["words_90d"], "words_all": a["words_all"]}
        summarised, personal = disclosure.get(pid, (0, 0))
        if summarised >= TIE_MIN_SUMMARIES:
            f["disclosure_share"] = personal / summarised
        if a["sessions"] >= TIE_MIN_SESSIONS:
            f["started_by_me"] = a["sessions_started_by_me"] / a["sessions"]
        out[pid] = f
    return out


def _tie_scale(feature: str, v: float) -> float:
    """Each cue on the scale it is standardised on: counts and days on a log scale, since a few people take most
    of the words; recency turned round, so more recent is higher; who starts as how even it is (1 when you take
    turns, 0 when one side always starts)."""
    if feature == "days_since_last":
        return -math.log1p(max(v, 0.0))
    if feature in ("days_known", "words_90d", "words_all"):
        return math.log1p(max(v, 0.0))
    if feature == "started_by_me":
        return 1 - 2 * abs(v - 0.5)
    return v


def tie_scores(features: dict[int, dict]) -> dict[int, float]:
    """Each person's tie strength: the mean of their standardised cues (z-scores across everyone). A cue someone
    lacks (no summaries yet, too few conversations) is left out of their mean, not counted as average. A cue
    everyone shares the same value of says nothing and is left out for all."""
    if len(features) < TIE_MIN_PEOPLE:
        return {}
    z: dict[int, list[float]] = defaultdict(list)
    for feat in TIE_FEATURES:
        vals = {pid: _tie_scale(feat, f[feat]) for pid, f in features.items() if feat in f}
        if len(vals) < 2:
            continue
        mean = statistics.fmean(vals.values())
        sd = statistics.pstdev(vals.values())
        if sd == 0:
            continue
        for pid, v in vals.items():
            z[pid].append((v - mean) / sd)
    return {pid: statistics.fmean(zs) for pid, zs in z.items() if zs}


def tie_rollups(conn, sums: dict, tz) -> list[tuple]:
    """Tie strength and its cues per person, period 'all' (#92), for the people you talk to one to one."""
    spans = {pid: (first, last) for pid, first, last in conn.execute(
        f"""SELECT ch.counterpart_person_id, min(m.sent_at), max(m.sent_at)
           FROM chats ch JOIN messages m ON m.chat_id = ch.id JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE ch.kind = 'direct' AND {eligible.CONVERSATION} AND coalesce(m.media_type, '') <> 'service'
           GROUP BY ch.counterpart_person_id""").fetchall()}
    disclosure = {pid: (n, personal) for pid, n, personal in conn.execute(
        f"""SELECT ch.counterpart_person_id, count(*),
                  count(*) FILTER (WHERE coalesce((f.payload->'counts'->>'self_disclosure_me')::int, 0)
                                       + coalesce((f.payload->'counts'->>'self_disclosure_them')::int, 0) > 0)
           FROM findings f JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
             LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND ch.kind = 'direct' AND {eligible.CONVERSATION}
             AND f.payload->'counts' IS NOT NULL
           GROUP BY ch.counterpart_person_id""").fetchall()}
    feats = tie_features(sums, spans, disclosure, tz)
    scores = tie_scores(feats)
    out = []
    for pid, score in scores.items():
        out.append(("person", pid, "all", EPOCH, "tie_strength", score))
        for feat, v in feats[pid].items():
            out.append(("person", pid, "all", EPOCH, f"tie_{feat}", v))
    return out


def share_rollups(sums: dict, me_pid: int) -> list[tuple]:
    """How your messaging is spread across people (#91), per month and quarter, from the summed counts.

    - person: share_of_my_words and share_of_my_messages, that person's share of everything you sent in direct
      chats in the period;
    - self: top5_share, top15_share and top50_share, the share of your direct-chat words that went to the 5, 15
      and 50 people you wrote most to that period (all of it when there are fewer), and group_share, the share of
      all the words you sent that went to group chats, counted apart from the direct ones.
    Dunbar 2020 finds the closest 5 get about 40% of social effort and the closest 15 about 60%.
    """
    direct: dict[tuple, dict[int, list[float]]] = defaultdict(dict)
    for (scope, pid, per, start, metric), v in sums.items():
        if scope == "person" and per in ("month", "quarter") and metric in ("words.sent", "messages.sent"):
            direct[(per, start)].setdefault(pid, [0.0, 0.0])[0 if metric == "words.sent" else 1] += v
    periods = set(direct) | {(per, start) for (scope, _p, per, start, metric) in sums
                             if scope == "self" and per in ("month", "quarter") and metric == "words.sent"}
    out = []
    for per, start in sorted(periods):
        people = direct.get((per, start), {})
        words = sum(w for w, _ in people.values())
        msgs = sum(m for _, m in people.values())
        for pid, (w, m) in sorted(people.items()):
            if words:
                out.append(("person", pid, per, start, "share_of_my_words", w / words))
            if msgs:
                out.append(("person", pid, per, start, "share_of_my_messages", m / msgs))
        if words:
            ranked = sorted((w for w, _ in people.values()), reverse=True)
            for n in SHARE_TOPS:
                out.append(("self", me_pid, per, start, f"top{n}_share", sum(ranked[:n]) / words))
        mine = sums.get(("self", me_pid, per, start, "words.sent"), 0.0)
        if mine:
            out.append(("self", me_pid, per, start, "group_share", max(0.0, mine - words) / mine))
    return out


def _values_dictionary(conn, c):
    """The values dictionary named in analysis.values_dictionary, or None. One that can't be read leaves values
    uncounted and the reason in app_state for the person page, rather than stopping every other count."""
    from .. import config as cfg
    try:
        values = wording.load_values(c.get("analysis.values_dictionary"))
    except wording.DictionaryError as e:
        log.warning("values aren't counted: %s", logs.what(e))
        cfg.set_state(conn, "values_dictionary_error", str(e))
        return None
    cfg.set_state(conn, "values_dictionary_error", None)
    return values


def rebuild_rollups(conn, c, me_pid: int, run_id: int | None = None) -> dict:
    tz = cfg.tz(c)
    model = classifier.active_model(conn, c)
    values = _values_dictionary(conn, c)
    chats = conn.execute(
        """SELECT id, kind, counterpart_person_id FROM chats
           WHERE skipped_reason IS NULL AND NOT excluded AND kind IN ('direct', 'group')"""
    ).fetchall()
    excluded_people = {r[0] for r in conn.execute("SELECT id FROM persons WHERE excluded")}

    sums: dict[tuple, float] = defaultdict(float)      # (scope, pid, period, start, metric) -> value
    lists: dict[tuple, list] = defaultdict(list)       # for medians and means
    my_total = {"words": 0, "msgs": 0, "emoji": 0, "formal": 0, "informal": 0, "fm_n": 0, "fm_sum": 0.0}
    my_by_person: dict[int, dict] = defaultdict(lambda: {"words": 0, "msgs": 0, "emoji": 0, "formal": 0,
                                                         "informal": 0, "fm_n": 0, "fm_sum": 0.0, "lsm": []})
    active_days: dict[tuple, set] = defaultdict(set)
    active_contacts: dict[tuple, set] = defaultdict(set)
    turn_pairs: dict[int, list[tuple]] = defaultdict(list)  # person -> [(when, turn score)], both directions

    for chat_id, kind, counterpart in chats:
        if counterpart in excluded_people:
            continue
        rows = conn.execute(
            """SELECT m.id, m.sent_at, m.is_me, m.sender_person_id, m.body, ms.sentiment, ms.sentiment_label,
                      ms.emotion, ms.formality
               FROM messages m
               LEFT JOIN message_scores ms ON ms.message_id = m.id AND ms.model = %s AND ms.model_version = %s
               WHERE m.chat_id = %s AND coalesce(m.media_type, '') <> 'service'
               ORDER BY m.sent_at, m.id""",
            (model[0] if model else "", model[1] if model else "", chat_id),
        ).fetchall()
        if not rows:
            continue
        sess = conn.execute(
            "SELECT started_at, ended_at, initiator_is_me FROM sessions WHERE chat_id = %s ORDER BY started_at",
            (chat_id,),
        ).fetchall()
        is_direct = kind == "direct" and counterpart is not None
        scopes = [("all", None)]
        if is_direct:
            scopes.append(("person", counterpart))

        # Per-message day metrics.
        for mid, sent_at, is_me, sender, body, sentiment, slabel, emotion, formality in rows:
            if sender in excluded_people:
                continue
            d = sent_at.astimezone(tz).date()
            f = features(body)
            direction = "sent" if is_me else "received"
            these = list(scopes) + ([("self", me_pid)] if is_me else [])
            for scope, pid in these:
                for per, start in (("day", d), ("week", week_start(d)), ("month", month_start(d)),
                                   ("quarter", quarter_start(d))):
                    if scope == "self" and per == "day":
                        continue
                    k = (scope, pid, per, start)
                    sums[k + (f"messages.{direction}",)] += 1
                    sums[k + (f"words.{direction}",)] += f["words"]
                    sums[k + (f"emoji.{direction}",)] += f["emoji"]
                    sums[k + (f"questions.{direction}",)] += 1 if f["question"] else 0
                    sums[k + (f"formal.{direction}",)] += f["formal"]
                    sums[k + (f"informal.{direction}",)] += f["informal"]
                    if sentiment is not None:
                        lists[k + (f"sentiment.{direction}",)].append(sentiment)
                        sums[k + (f"scored.{direction}",)] += 1
                        if slabel == "negative":
                            sums[k + (f"negative.{direction}",)] += 1
                if scope != "self":
                    active_days[(scope, pid, "month", month_start(d))].add(d)
                    if scope == "all" and is_direct:
                        for per, start in (("day", d), ("week", week_start(d)), ("month", month_start(d))):
                            active_contacts[(per, start)].add(counterpart)
            # Emotions (#19): how many messages were scored, and how many came out under each emotion.
            if emotion is not None:
                for scope, pid in these:
                    for per, start in zip(EMOTION_PERIODS, (quarter_start(d), EPOCH)):
                        sums[(scope, pid, per, start, f"emotion_scored.{direction}")] += 1
                        sums[(scope, pid, per, start, f"emotion_{emotion}_count.{direction}")] += 1
            # Formality from the classifier model (#18), set on English messages only: quarter and all time.
            if formality is not None:
                for scope, pid in these:
                    for per, start in zip(EMOTION_PERIODS, (quarter_start(d), EPOCH)):
                        sums[(scope, pid, per, start, f"formality_model_scored.{direction}")] += 1
                        sums[(scope, pid, per, start, f"formality_model_points.{direction}")] += formality
            # Politeness in English messages and values words (#94): month, quarter and all time.
            english = bool(body) and language(body) == "english"
            found = wording.strategies(body) if english else set()
            # the dictionary is English, so values are counted per 1,000 words of English messages, as politeness is
            tokens = TOKENIZER.tokens(body.lower()) if english else []
            hits = values.count(tokens) if values is not None and english else None
            # Word categories from Empath (#19), in English messages: quarter and all time, per 1,000 words.
            if english:
                found_cats = empath.count(tokens)
                for scope, pid in these:
                    for per, start in zip(EMOTION_PERIODS, (quarter_start(d), EPOCH)):
                        sums[(scope, pid, per, start, f"empath_words.{direction}")] += f["words"]
                        for cat, n in found_cats.items():
                            sums[(scope, pid, per, start, f"empath_{cat}_count.{direction}")] += n
            for scope, pid in these:
                for per, start in zip(WORDING_PERIODS, (month_start(d), quarter_start(d), EPOCH)):
                    k = (scope, pid, per, start)
                    if english:
                        sums[k + (f"politeness_messages.{direction}",)] += 1
                        sums[k + (f"politeness_points.{direction}",)] += wording.politeness(found)
                        if per == "all":
                            for strategy in found:
                                sums[k + (f"politeness_{strategy}.{direction}",)] += 1
                    if hits is not None:
                        sums[k + (f"values_words.{direction}",)] += f["words"]
                        for value, n in hits.items():
                            sums[k + (f"values_{value}_count.{direction}",)] += n
            if is_me and is_direct:
                mb = my_by_person[counterpart]
                mb["msgs"] += 1
                mb["words"] += f["words"]
                mb["emoji"] += f["emoji"]
                mb["formal"] += f["formal"]
                mb["informal"] += f["informal"]
                if formality is not None:
                    mb["fm_n"] += 1
                    mb["fm_sum"] += formality
            if is_me:
                my_total["msgs"] += 1
                my_total["words"] += f["words"]
                my_total["emoji"] += f["emoji"]
                my_total["formal"] += f["formal"]
                my_total["informal"] += f["informal"]
                if formality is not None:
                    my_total["fm_n"] += 1
                    my_total["fm_sum"] += formality

        # Sessions: initiation, length, latency, unanswered turns, style matching.
        si = 0
        for started, ended, init_me in sess:
            d = started.astimezone(tz).date()
            msgs = []
            while si < len(rows) and rows[si][1] < started:
                si += 1
            j = si
            while j < len(rows) and rows[j][1] <= ended:
                msgs.append(rows[j])
                j += 1
            if not msgs:
                continue
            for scope, pid in scopes:
                for per, start in (("day", d), ("week", week_start(d)), ("month", month_start(d)),
                                   ("quarter", quarter_start(d))):
                    k = (scope, pid, per, start)
                    sums[k + ("sessions",)] += 1
                    sums[k + ("sessions_started_by_me",)] += 1 if init_me else 0
                    lists[k + ("session_length",)].append(len(msgs))
            if not is_direct:
                continue
            # Turns: runs of messages from one side.
            turns: list[list] = []
            for r in msgs:
                if turns and turns[-1][0][2] == r[2]:
                    turns[-1].append(r)
                else:
                    turns.append([r])
            for t_prev, t_next in zip(turns, turns[1:]):
                latency = (t_next[0][1] - t_prev[-1][1]).total_seconds()
                direction = "sent" if t_next[0][2] else "received"
                for scope, pid in scopes:
                    for per, start in (("week", week_start(d)), ("month", month_start(d)),
                                       ("quarter", quarter_start(d))):
                        lists[(scope, pid, per, start, f"reply_latency.{direction}")].append(latency)
                if t_next[0][2]:
                    lists[("self_by_person", counterpart, "quarter", quarter_start(d), "reply_latency")].append(latency)
                    lists[("self_by_person", counterpart, "all", date(1970, 1, 1), "reply_latency")].append(latency)
                    for per, start in (("week", week_start(d)), ("month", month_start(d))):
                        lists[("self", me_pid, per, start, "reply_latency.sent")].append(latency)
            for t in turns:
                direction = "sent" if t[0][2] else "received"
                for scope, pid in scopes:
                    for per, start in (("week", week_start(d)), ("month", month_start(d))):
                        sums[(scope, pid, per, start, f"turns.{direction}")] += 1
            last_dir = "sent" if turns[-1][0][2] else "received"
            for scope, pid in scopes:
                for per, start in (("week", week_start(d)), ("month", month_start(d))):
                    sums[(scope, pid, per, start, f"unanswered.{last_dir}")] += 1
            # Style matching for the session, and turn by turn (#93).
            a_fw, b_fw, aw, bw = defaultdict(int), defaultdict(int), 0, 0
            by_turn = []
            for t in turns:
                t_fw, t_words, t_particles = defaultdict(int), 0, 0
                for r in t:
                    f = features(r[4])
                    tgt = a_fw if r[2] else b_fw
                    for cat, n in f["fw"].items():
                        tgt[cat] += n
                        t_fw[cat] += n
                    t_words += f["words"]
                    t_particles += f["particles"]
                    if r[2]:
                        aw += f["words"]
                    else:
                        bw += f["words"]
                by_turn.append((t_fw, t_words, {"particles": t_particles}))
            for (p_fw, p_words, p_part), (r_fw, r_words, r_part), t_next in zip(by_turn, by_turn[1:], turns[1:]):
                direction = "sent" if t_next[0][2] else "received"  # sent: your reply matching their turn
                v = rlsm(p_fw, p_words, r_fw, r_words)
                vp = rlsm(p_part, p_words, r_part, r_words, ("particles",))
                for scope, pid in scopes:
                    for per, start in (("week", week_start(d)), ("month", month_start(d)),
                                       ("quarter", quarter_start(d)), ("all", EPOCH)):
                        if v is not None:
                            lists[(scope, pid, per, start, f"style_matching_turn.{direction}")].append(v)
                        if vp is not None:
                            lists[(scope, pid, per, start, f"style_matching_particles.{direction}")].append(vp)
                if v is not None:
                    turn_pairs[counterpart].append((t_next[0][1], v))
            v = lsm(a_fw, aw, b_fw, bw)
            if v is not None:
                for scope, pid in scopes:
                    for per, start in (("week", week_start(d)), ("month", month_start(d)),
                                       ("quarter", quarter_start(d))):
                        lists[(scope, pid, per, start, "style_matching")].append(v)
                my_by_person[counterpart]["lsm"].append(v)

    out_rows: list[tuple] = []

    def emit(scope, pid, per, start, metric, value):
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return
        out_rows.append((scope, pid, per, start, metric, float(value)))

    for (scope, pid, per, start, metric), v in sums.items():
        emit(scope, pid, per, start, metric, v)
    for (scope, pid, per, start, metric), vals in lists.items():
        if not vals:
            continue
        if metric.startswith("sentiment"):
            emit(scope, pid, per, start, metric.replace("sentiment", "sentiment_mean"), statistics.fmean(vals))
            if len(vals) >= 4 and per != "day":
                q = statistics.quantiles(vals, n=4)
                emit(scope, pid, per, start, metric.replace("sentiment", "sentiment_p25"), q[0])
                emit(scope, pid, per, start, metric.replace("sentiment", "sentiment_p75"), q[2])
        elif metric.startswith("reply_latency"):
            emit(scope, pid, per, start, metric.replace("reply_latency", "reply_latency_median"),
                 statistics.median(vals))
        elif metric == "session_length":
            emit(scope, pid, per, start, "session_length_median", statistics.median(vals))
        elif metric == "style_matching" or metric.startswith(("style_matching_turn.", "style_matching_particles.")):
            emit(scope, pid, per, start, metric, statistics.fmean(vals))

    # Derived ratios from the summed counts.
    keys = {(s, p, per, st) for (s, p, per, st, _m) in sums}
    for k in keys:
        g = lambda m: sums.get(k + (m,), 0.0)  # noqa: E731
        for dirn in ("sent", "received"):
            msgs, words = g(f"messages.{dirn}"), g(f"words.{dirn}")
            if words:
                emit(*k, f"emoji_rate.{dirn}", 100.0 * g(f"emoji.{dirn}") / words)
            if msgs:
                emit(*k, f"question_ratio.{dirn}", g(f"questions.{dirn}") / msgs)
            fi = g(f"formal.{dirn}") + g(f"informal.{dirn}")
            if fi:
                emit(*k, f"formality.{dirn}", g(f"formal.{dirn}") / fi)
            if g(f"formality_model_scored.{dirn}"):  # the model's mean on English messages (#18)
                emit(*k, f"formality_model.{dirn}",
                     g(f"formality_model_points.{dirn}") / g(f"formality_model_scored.{dirn}"))
            if g(f"scored.{dirn}"):
                emit(*k, f"sentiment_negative_share.{dirn}", g(f"negative.{dirn}") / g(f"scored.{dirn}"))
            if g(f"turns.{dirn}"):
                emit(*k, f"left_unanswered_rate.{dirn}", g(f"unanswered.{dirn}") / g(f"turns.{dirn}"))
            if g(f"politeness_messages.{dirn}"):
                emit(*k, f"politeness.{dirn}", g(f"politeness_points.{dirn}") / g(f"politeness_messages.{dirn}"))
            if g(f"values_words.{dirn}"):
                for value in wording.VALUES:
                    emit(*k, f"values_{value}.{dirn}",
                         1000.0 * g(f"values_{value}_count.{dirn}") / g(f"values_words.{dirn}"))
        if g("sessions"):
            emit(*k, "initiation_ratio", g("sessions_started_by_me") / g("sessions"))
        total_words = g("words.sent") + g("words.received")
        if total_words:
            emit(*k, "word_share", g("words.sent") / total_words)
    for row in share_rollups(sums, me_pid):
        emit(*row)
    for k, days in active_days.items():
        emit(*k, "active_days", len(days))
    for (per, start), people in active_contacts.items():
        emit("all", None, per, start, "active_contacts", len(people))

    # Self: style shift by contact against your own average.
    if my_total["msgs"]:
        avg_len = my_total["words"] / my_total["msgs"]
        avg_emoji = 100.0 * my_total["emoji"] / max(my_total["words"], 1)
        fi = my_total["formal"] + my_total["informal"]
        avg_formal = my_total["formal"] / fi if fi else None
        avg_fm = my_total["fm_sum"] / my_total["fm_n"] if my_total["fm_n"] else None
        all_lsm = [v for mb in my_by_person.values() for v in mb["lsm"]]
        avg_lsm = statistics.fmean(all_lsm) if all_lsm else None
        base = date(1970, 1, 1)
        for pid, mb in my_by_person.items():
            if mb["msgs"] < 5:
                continue
            ln = mb["words"] / mb["msgs"]
            em = 100.0 * mb["emoji"] / max(mb["words"], 1)
            emit("self_by_person", pid, "all", base, "msg_length", ln)
            emit("self_by_person", pid, "all", base, "msg_length_diff", ln - avg_len)
            emit("self_by_person", pid, "all", base, "emoji_rate", em)
            emit("self_by_person", pid, "all", base, "emoji_rate_diff", em - avg_emoji)
            pfi = mb["formal"] + mb["informal"]
            if pfi and avg_formal is not None:
                emit("self_by_person", pid, "all", base, "formality", mb["formal"] / pfi)
                emit("self_by_person", pid, "all", base, "formality_diff", mb["formal"] / pfi - avg_formal)
            if mb["fm_n"] and avg_fm is not None:
                emit("self_by_person", pid, "all", base, "formality_model", mb["fm_sum"] / mb["fm_n"])
                emit("self_by_person", pid, "all", base, "formality_model_diff", mb["fm_sum"] / mb["fm_n"] - avg_fm)
            if mb["lsm"] and avg_lsm is not None:
                emit("self_by_person", pid, "all", base, "style_matching", statistics.fmean(mb["lsm"]))
                emit("self_by_person", pid, "all", base, "style_matching_diff", statistics.fmean(mb["lsm"]) - avg_lsm)
            emit("self_by_person", pid, "all", base, "messages_sent", mb["msgs"])

    out_rows += _disclosure_rollups(conn, me_pid, tz)
    out_rows += tie_rollups(conn, sums, tz)
    session_lsm = {pid: statistics.fmean(mb["lsm"]) for pid, mb in my_by_person.items() if mb["lsm"]}
    for metric, value in turn_checks(turn_pairs, session_lsm).items():
        emit("self", me_pid, "all", EPOCH, metric, value)

    written = write_rollups(conn, c, out_rows, run_id)
    return {"rows": len(out_rows), "chats": len(chats), **written, "stats_version": STATS_VERSION}


ROLLUP_SCOPES = ["person", "all", "self", "self_by_person"]
_KEY_WHERE = """scope = %s AND coalesce(person_id, 0) = coalesce(%s, 0) AND coalesce(chat_id, 0) = coalesce(%s, 0)
                AND period = %s AND period_start = %s AND metric = %s"""


def _same(a, b) -> bool:
    """Equal figures, as Postgres compares them: NULL is NULL, and NaN is NaN."""
    if a is None or b is None:
        return a is b
    return a == b or (isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b))


def kept_runs(conn, c) -> list[int]:
    """The rollups runs whose figures the history keeps: the last analysis.rollup_history_runs finished ones
    (0 for none) and every pinned one (#55)."""
    keep = max(int(c.get("analysis.rollup_history_runs") or 0), 0)
    return [r[0] for r in conn.execute(
        """(SELECT id FROM analysis_runs WHERE kind = 'rollups' AND status = 'done' ORDER BY id DESC LIMIT %s)
           UNION SELECT id FROM analysis_runs WHERE kind = 'rollups' AND pinned""", (keep,))]


def prune_history(conn, c) -> int:
    """Drop the history rows no kept run needs. A row with replaced_by holds a figure from run_id up to,
    not including, replaced_by, so it stays while a kept run falls in that span; an older full copy (no
    replaced_by) stays while its own run is kept."""
    kept = kept_runs(conn, c)
    return conn.execute(
        """DELETE FROM metric_rollups_history h
           WHERE CASE WHEN h.replaced_by IS NULL THEN NOT (h.run_id = ANY(%(kept)s))
                      ELSE NOT EXISTS (SELECT 1 FROM unnest(%(kept)s::bigint[]) k
                                       WHERE h.run_id <= k AND k < h.replaced_by) END""",
        {"kept": kept}).rowcount


def write_rollups(conn, c, out_rows: list[tuple], run_id: int | None) -> dict:
    """Make metric_rollups hold out_rows, writing only what changed (#103): rows whose value is the same stay as
    they are, with the run that wrote them; changed values are updated, new rows added and rows no longer worked
    out removed. A changed or removed row is first copied to the history, with this run as replaced_by, when a
    kept run needs it. The comparison is made here, from one read of the current rows, so no temp table is
    written to disk (#121)."""
    new = {(scope, pid, None, per, start): {} for scope, pid, per, start, _m, _v in out_rows}
    for scope, pid, per, start, metric, value in out_rows:
        new[(scope, pid, None, per, start)][metric] = value
    old = {}
    for scope, pid, chat, per, start, metric, value, rid, created in conn.execute(
            """SELECT scope, person_id, chat_id, period, period_start, metric, value, run_id, created_at
               FROM metric_rollups WHERE scope = ANY(%s)""", (ROLLUP_SCOPES,)):
        old[(scope, pid, chat, per, start, metric)] = (value, rid, created)
    changed, removed = [], []
    for key, (value, rid, created) in old.items():
        metrics = new.get(key[:5])
        if metrics is None or key[5] not in metrics:
            removed.append(key)
        elif not _same(metrics[key[5]], value):
            changed.append(key)
    added = [(scope, pid, per, start, metric, value) for (scope, pid, _c, per, start), metrics in new.items()
             for metric, value in metrics.items() if (scope, pid, None, per, start, metric) not in old]
    archived = 0
    kept = kept_runs(conn, c) if run_id is not None else []
    if kept:  # a figure is needed while a kept run falls between the run that wrote it and this one
        newest = max(kept)
        keep = [(old[k][1], k[1], k[2], k[0], k[3], k[4], k[5], old[k][0], old[k][2], run_id)
                for k in changed + removed if old[k][1] is not None and old[k][1] <= newest]
        with conn.cursor() as cur, cur.copy(
                """COPY metric_rollups_history (run_id, person_id, chat_id, scope, period, period_start, metric,
                                                value, created_at, replaced_by) FROM STDIN""") as copy:
            for row in keep:
                copy.write_row(row)
        archived = len(keep)
    with conn.cursor() as cur:
        if removed:
            cur.executemany(f"DELETE FROM metric_rollups WHERE {_KEY_WHERE}", removed)
        if changed:
            cur.executemany(f"UPDATE metric_rollups SET value = %s, run_id = %s, created_at = now() WHERE {_KEY_WHERE}",
                            [(new[k[:5]][k[5]], run_id) + k for k in changed])
        if added:
            with cur.copy("COPY metric_rollups (scope, person_id, period, period_start, metric, value, run_id) "
                          "FROM STDIN") as copy:
                for row in added:
                    copy.write_row(row + (run_id,))
    pruned = prune_history(conn, c) if run_id is not None else 0
    return {"added": len(added), "updated": len(changed), "removed": len(removed), "archived": archived,
            "pruned": pruned}


def _disclosure_rollups(conn, me_pid: int, tz: ZoneInfo) -> list[tuple]:
    """Self-disclosure and follow-up questions, from the per-session counts the summary job records, in the chats
    that count (#309)."""
    rows = conn.execute(
        f"""SELECT ch.counterpart_person_id, s.started_at,
                  (f.payload->'counts'->>'self_disclosure_me')::int, (f.payload->'counts'->>'self_disclosure_them')::int,
                  (f.payload->'counts'->>'follow_up_questions_me')::int, (f.payload->'counts'->>'follow_up_questions_them')::int,
                  (SELECT count(*) FROM messages m WHERE m.chat_id = s.chat_id AND m.is_me
                     AND m.sent_at BETWEEN s.started_at AND s.ended_at),
                  (SELECT count(*) FROM messages m WHERE m.chat_id = s.chat_id AND NOT m.is_me
                     AND m.sent_at BETWEEN s.started_at AND s.ended_at)
           FROM findings f JOIN sessions s ON s.id = f.session_id JOIN chats ch ON ch.id = s.chat_id
             LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND ch.kind = 'direct' AND {eligible.CONVERSATION}"""
    ).fetchall()
    acc: dict[tuple, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    for pid, started, dm, dt, fm, ft, nm, nt in rows:
        d = started.astimezone(tz).date()
        for key in ((pid, "month", month_start(d)), (pid, "quarter", quarter_start(d)), (pid, "all", date(1970, 1, 1))):
            a = acc[key]
            a[0] += dm or 0
            a[1] += dt or 0
            a[2] += fm or 0
            a[3] += ft or 0
            a[4] += nm
            a[5] += nt
    out = []
    for (pid, per, start), a in acc.items():
        if a[4]:
            out.append(("person", pid, per, start, "self_disclosure_rate.sent", a[0] / a[4]))
            out.append(("self_by_person", pid, per, start, "self_disclosure_rate", a[0] / a[4]))
            out.append(("person", pid, per, start, "follow_up_rate.sent", a[2] / a[4]))
        if a[5]:
            out.append(("person", pid, per, start, "self_disclosure_rate.received", a[1] / a[5]))
            out.append(("person", pid, per, start, "follow_up_rate.received", a[3] / a[5]))
    return out
