"""Per-message sentiment and, when analysis.classifier.emotion_model is set, emotion scores; when
analysis.classifier.formality_model is set, formality on English messages (#18).

Backends:
- transformers: the multilingual XLM-T sentiment model on the GPU (default; worker-gpu image).
- lexicon: a small English/Singlish/Chinese word list. Only for testing on a machine without the model;
  its scores are stored under their own model name so they never mix with the real classifier's.
"""
from __future__ import annotations

import logging
import re

from psycopg.types.json import Jsonb  # noqa: F401

from .. import config as cfg

log = logging.getLogger(__name__)

CJK_RE = re.compile(r"[\u3400-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")


def detect_language(text: str) -> str:
    cjk = len(CJK_RE.findall(text))
    latin = len(LATIN_RE.findall(text))
    if cjk and cjk >= latin / 3:
        return "zh"
    return "en" if latin else "und"


POS = {"good", "great", "love", "happy", "thanks", "thank", "nice", "awesome", "fun", "glad", "yay", "best",
       "cool", "shiok", "steady", "haha", "hahaha", "lol", "congrats", "excited", "enjoy", "enjoyed",
       "yes", "sweet", "wonderful", "amazing", "lovely", "好", "开心", "谢谢", "喜欢", "棒", "哈哈"}
NEG = {"bad", "sad", "angry", "hate", "sorry", "tired", "annoyed", "upset", "worst", "sian", "jialat",
       "terrible", "awful", "sick", "stress", "stressed", "late", "cancel", "cancelled", "ugh", "wtf",
       "damn", "lousy", "boring", "miss", "不好", "难过", "生气", "累", "烦", "讨厌"}


class LexiconClassifier:
    name = "lexicon"
    version = "1"

    def score(self, texts: list[str]) -> list[dict]:
        out = []
        for t in texts:
            words = re.findall(r"\w+", t.lower())
            chars = set(CJK_RE.findall(t))
            p = sum(w in POS for w in words) + sum(1 for w in POS if CJK_RE.match(w) and w in t)
            n = sum(w in NEG for w in words) + sum(1 for w in NEG if CJK_RE.match(w) and w in t)
            _ = chars
            s = 0.0 if p + n == 0 else (p - n) / (p + n)
            label = "positive" if s > 0.2 else "negative" if s < -0.2 else "neutral"
            out.append({"sentiment": s, "sentiment_label": label, "emotion": None, "formality": None,
                        "language": detect_language(t)})
        return out


EMOTION_MIN = 0.5  # the model's own threshold for a label (tabularisai/multilingual-emotion-classification)


# s-nlp/mdistilbert-base-formality-ranker names its labels LABEL_0 (formal) and LABEL_1 (informal); its config
# gives no names, so this was found by scoring plainly formal and informal sentences. A model naming them
# "formal" and "informal" is read by name.
FORMAL_LABELS = ("formal", "label_0")


def formal_probability(scores) -> float:
    """The probability a message is formal, from a formality model's scores for every label."""
    probs = {d["label"].lower(): d["score"] for d in (scores if isinstance(scores, list) else [scores])}
    return float(next(probs[k] for k in FORMAL_LABELS if k in probs))


def strongest_emotion(scores) -> str:
    """The one emotion a message is counted under (#19): the label with the highest probability, when that reaches
    EMOTION_MIN; otherwise neutral. A message holding two emotions counts under the stronger one only."""
    scores = scores if isinstance(scores, list) else [scores]
    best = max(scores, key=lambda d: d["score"])
    return best["label"].lower() if best["score"] >= EMOTION_MIN else "neutral"


class CannotUse(ValueError):
    """A model or device that is set and can't be used (#458). Said before anything is scored, as the scores would be wrong."""

    def __init__(self, why: str, key: str):
        super().__init__(f"{why} Change {cfg.env_name('analysis.classifier.' + key)} in .env.")


def set_device(c) -> str:
    value = c.get("analysis.classifier.device")
    return "auto" if value in (None, "") else str(value)  # 0 is the first graphics card


def _device(torch, device: str) -> int:
    """The number of the graphics card, or -1 for the processor."""
    asked = device.strip().lower()
    if asked == "auto":
        return 0 if torch.cuda.is_available() else -1
    if asked in ("cpu", "-1"):
        return -1
    m = re.fullmatch(r"(?:cuda(?::(?=\d))?)?([0-9]*)", asked)
    if not m or not asked:
        raise CannotUse(f"The mood model's device is {device[:40]!r}, and it can be auto, cpu, cuda or cuda with a number, such as cuda:0.", "device")
    number, there = int(m[1] or 0), torch.cuda.device_count() if torch.cuda.is_available() else 0
    if number >= there:
        raise CannotUse(f"The mood model's device is {device[:40]!r}, and the worker sees {f'only {there}' if there else 'no'} NVIDIA graphics "
                        f"card{'s' if there > 1 else ''}.", "device")
    return number


def _labels(pipe) -> set[str]:
    return {str(label).lower() for label in pipe.model.config.id2label.values()}


def _numbered(n: int) -> set[str]:
    return {f"label_{i}" for i in range(n)}


def _check_labels(pipe, what: str, model: str, key: str, fits, reads: str) -> None:
    """fits: whether what the app makes of these labels is right."""
    labels = _labels(pipe)
    if not fits(labels):
        shown = ", ".join(sorted(labels)[:6])[:80] + (", and more" if len(labels) > 6 else "")
        raise CannotUse(f"The {what} {model[:80]} can't be used, as its labels are {shown}. It needs {reads}.", key)


class TransformersClassifier:
    """The XLM-T sentiment model through a transformers pipeline. Texts are scored shortest first, so each batch
    pads to similar lengths (#88); half=True loads the model in half precision on the GPU (ignored on the CPU)."""

    def __init__(self, model_name: str, emotion_model: str | None, device: str = "auto", batch_size: int = 64,
                 half: bool = False, formality_model: str | None = None):
        import torch
        from transformers import pipeline

        dev = _device(torch, device)
        self.name = model_name
        self.version = "1"
        self.batch_size = batch_size
        self.half = bool(half and dev >= 0)
        extra = {"torch_dtype": torch.float16} if self.half else {}
        self.pipe = pipeline("text-classification", model=model_name, tokenizer=model_name, device=dev,
                             top_k=None, truncation=True, max_length=256, **extra)
        _check_labels(self.pipe, "mood model", model_name, "sentiment_model",
                      lambda has: has == _numbered(3) or {"positive", "negative"} <= has <= {"positive", "negative", "neutral"},
                      "positive, negative and neutral, or LABEL_0 to LABEL_2")
        self.emo = None
        if emotion_model:
            # every label's own probability (a multi-label model scores each with a sigmoid), so the strongest
            # can be held to EMOTION_MIN (#19)
            self.emo = pipeline("text-classification", model=emotion_model, device=dev, top_k=None,
                                truncation=True, max_length=256, **extra)
            _check_labels(self.emo, "emotion model", emotion_model, "emotion_model", lambda has: not any(re.fullmatch(r"(label_)?\d+", label) for label in has),
                          "the names of emotions, such as joy")
        self.formal = None
        if formality_model:  # #18: trained on English, French, Italian and Portuguese, so read on English only
            self.formal = pipeline("text-classification", model=formality_model, device=dev, top_k=None,
                                   truncation=True, max_length=256, **extra)
            _check_labels(self.formal, "formality model", formality_model, "formality_model",
                          lambda has: has == _numbered(2) or "formal" in has, "formal among them, or LABEL_0 and LABEL_1")
        log.info("classifier %s loaded on %s%s", model_name, "cuda" if dev >= 0 else "cpu",
                 " in half precision" if self.half else "")

    def score(self, texts: list[str]) -> list[dict]:
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        ordered = [texts[i] for i in order]
        res = self.pipe(ordered, batch_size=self.batch_size)
        emos = self.emo(ordered, batch_size=self.batch_size) if self.emo else [None] * len(texts)
        formal: list = [None] * len(texts)
        if self.formal:
            english = [j for j, t in enumerate(ordered) if detect_language(t) == "en"]
            for j, r in zip(english, self.formal([ordered[j] for j in english], batch_size=self.batch_size)
                            if english else []):
                formal[j] = formal_probability(r)
        out: list[dict] = [{}] * len(texts)
        for i, t, r, e, fm in zip(order, ordered, res, emos, formal):
            probs = {d["label"].lower(): d["score"] for d in r}
            pos = probs.get("positive", probs.get("label_2", 0.0))
            neg = probs.get("negative", probs.get("label_0", 0.0))
            label = max(probs, key=probs.get)
            label = {"label_0": "negative", "label_1": "neutral", "label_2": "positive"}.get(label, label)
            emotion = strongest_emotion(e) if e else None
            out[i] = {"sentiment": float(pos - neg), "sentiment_label": label, "emotion": emotion,
                      "formality": fm, "language": detect_language(t)}
        return out


_cached = None


def get_classifier(c):
    global _cached
    if _cached is not None:
        return _cached
    backend = c.get("analysis.classifier.backend")
    if backend == "transformers":
        try:
            _cached = TransformersClassifier(
                c.get("analysis.classifier.sentiment_model"), c.get("analysis.classifier.emotion_model"),
                set_device(c), int(c.get("analysis.classifier.batch_size") or 64),
                bool(c.get("analysis.classifier.half_precision")), c.get("analysis.classifier.formality_model"))
            return _cached
        except ImportError:
            log.warning("transformers/torch not installed in this image; falling back to the lexicon classifier")
    _cached = LexiconClassifier()
    return _cached


def classify_pending(conn, c, limit: int = 5000) -> int:
    """Score the next messages waiting in message_rescore (#106) and take them off it. A score that comes out the
    same as the one saved is left as it was, so a rescore with the same model writes only what changed."""
    clf = get_classifier(c)
    rows = conn.execute(
        """SELECT m.id, m.body FROM message_rescore q
           JOIN messages m ON m.id = q.message_id
           JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
           WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'
           ORDER BY q.message_id LIMIT %s""",
        (limit,),
    ).fetchall()
    if not rows:
        return 0
    ids = [r[0] for r in rows]
    scores = clf.score([r[1][:2000] for r in rows])
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, emotion,
                                           formality, language)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (message_id, model, model_version) DO UPDATE SET
                 sentiment = EXCLUDED.sentiment, sentiment_label = EXCLUDED.sentiment_label,
                 emotion = EXCLUDED.emotion, formality = EXCLUDED.formality, language = EXCLUDED.language,
                 created_at = now()
               WHERE (message_scores.sentiment, message_scores.sentiment_label, message_scores.emotion,
                      message_scores.formality, message_scores.language) IS DISTINCT FROM
                     (EXCLUDED.sentiment, EXCLUDED.sentiment_label, EXCLUDED.emotion, EXCLUDED.formality,
                      EXCLUDED.language)""",
            [(i, clf.name, clf.version, s["sentiment"], s["sentiment_label"], s["emotion"], s.get("formality"),
              s["language"]) for i, s in zip(ids, scores)],
        )
    conn.execute("DELETE FROM message_rescore WHERE message_id = ANY(%s)", (ids,))
    return len(ids)


def queue_unscored(conn) -> bool:
    """Queue the messages that count on Status and have no score, though nothing would score them: up to 0.13.0 an edit that
    left the text as it was took the score away for good (#599). Returns whether any message waits for a score."""
    conn.execute(
        """INSERT INTO message_rescore (message_id)
           SELECT m.id FROM messages m JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
           WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'
             AND NOT EXISTS (SELECT 1 FROM message_scores s WHERE s.message_id = m.id)
           ON CONFLICT DO NOTHING""")
    return waiting(conn)


def waiting(conn, chat_id: int | None = None) -> bool:
    """Whether a message, of this chat or of any, waits for a score that classify_pending would give it. One whose text was
    taken out before it was scored stays queued, and gets none."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM message_rescore q JOIN messages m ON m.id = q.message_id
                          JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
                          WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'
                            AND (%(chat)s::bigint IS NULL OR m.chat_id = %(chat)s))""", {"chat": chat_id}).fetchone()[0]


def set_model(c) -> str:
    """The name under which new scores are stored, by the settings. A worker without PyTorch uses the word list all the same."""
    return c.get("analysis.classifier.sentiment_model") if c.get("analysis.classifier.backend") == "transformers" else LexiconClassifier.name


CAUGHT_UP = 0.99  # of the messages that another one has scored: a few can be left over, as from a copy of a chat


def active_model(conn, c) -> tuple[str, str] | None:
    """The classifier whose scores the figures use (#458): the one that is set, once it has scored what any other has scored.
    Until then the one that has scored the most, so that a history isn't without a mood while a new one catches up. Only
    messages that would be scored now are looked at, as a chat that is kept out isn't scored again."""
    return conn.execute(
        """WITH scored AS MATERIALIZED (
               SELECT s.message_id, s.model, s.model_version, s.created_at FROM message_scores s JOIN messages m ON m.id = s.message_id
               JOIN chats ch ON ch.id = m.chat_id AND ch.skipped_reason IS NULL AND NOT ch.excluded
               WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service'),
           caught_up AS (
               SELECT count(*) FILTER (WHERE own) >= %(enough)s * count(*) AS yes FROM (
                   SELECT bool_or(model = %(set)s) AS own FROM scored GROUP BY message_id HAVING bool_or(model <> %(set)s)) t)
           SELECT model, model_version FROM scored GROUP BY 1, 2
           ORDER BY (model = %(set)s AND (SELECT yes FROM caught_up)) DESC, count(*) DESC, model = %(set)s, max(created_at) DESC LIMIT 1""",
        {"set": set_model(c), "enough": CAUGHT_UP}).fetchone()
