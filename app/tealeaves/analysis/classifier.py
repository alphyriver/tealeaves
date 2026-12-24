"""Per-message sentiment and, when analysis.classifier.emotion_model is set, emotion scores.

Backends:
- transformers: the multilingual XLM-T sentiment model on the GPU (default; worker-gpu image).
- lexicon: a small English/Singlish/Chinese word list. Only for testing on a machine without the model;
  its scores are stored under their own model name so they never mix with the real classifier's.
"""
from __future__ import annotations

import logging
import re

from psycopg.types.json import Jsonb  # noqa: F401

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
            out.append({"sentiment": s, "sentiment_label": label, "emotion": None, "language": detect_language(t)})
        return out


EMOTION_MIN = 0.5  # the model's own threshold for a label (tabularisai/multilingual-emotion-classification)


def strongest_emotion(scores) -> str:
    """The one emotion a message is counted under (#19): the label with the highest probability, when that reaches
    EMOTION_MIN; otherwise neutral. A message holding two emotions counts under the stronger one only."""
    scores = scores if isinstance(scores, list) else [scores]
    best = max(scores, key=lambda d: d["score"])
    return best["label"].lower() if best["score"] >= EMOTION_MIN else "neutral"


class TransformersClassifier:
    """The XLM-T sentiment model through a transformers pipeline. Texts are scored shortest first, so each batch
    pads to similar lengths (#88); half=True loads the model in half precision on the GPU (ignored on the CPU)."""

    def __init__(self, model_name: str, emotion_model: str | None, device: str = "auto", batch_size: int = 64,
                 half: bool = False):
        import torch
        from transformers import pipeline

        if device == "auto":
            dev = 0 if torch.cuda.is_available() else -1
        else:
            dev = int(device) if device.isdigit() else -1
        self.name = model_name
        self.version = "1"
        self.batch_size = batch_size
        self.half = bool(half and dev >= 0)
        extra = {"torch_dtype": torch.float16} if self.half else {}
        self.pipe = pipeline("text-classification", model=model_name, tokenizer=model_name, device=dev,
                             top_k=None, truncation=True, max_length=256, **extra)
        self.emo = None
        if emotion_model:
            # every label's own probability (a multi-label model scores each with a sigmoid), so the strongest
            # can be held to EMOTION_MIN (#19)
            self.emo = pipeline("text-classification", model=emotion_model, device=dev, top_k=None,
                                truncation=True, max_length=256, **extra)
        log.info("classifier %s loaded on %s%s", model_name, "cuda" if dev >= 0 else "cpu",
                 " in half precision" if self.half else "")

    def score(self, texts: list[str]) -> list[dict]:
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        ordered = [texts[i] for i in order]
        res = self.pipe(ordered, batch_size=self.batch_size)
        emos = self.emo(ordered, batch_size=self.batch_size) if self.emo else [None] * len(texts)
        out: list[dict] = [{}] * len(texts)
        for i, t, r, e in zip(order, ordered, res, emos):
            probs = {d["label"].lower(): d["score"] for d in r}
            pos = probs.get("positive", probs.get("label_2", 0.0))
            neg = probs.get("negative", probs.get("label_0", 0.0))
            label = max(probs, key=probs.get)
            label = {"label_0": "negative", "label_1": "neutral", "label_2": "positive"}.get(label, label)
            emotion = strongest_emotion(e) if e else None
            out[i] = {"sentiment": float(pos - neg), "sentiment_label": label, "emotion": emotion,
                      "language": detect_language(t)}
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
                str(c.get("analysis.classifier.device") or "auto"), int(c.get("analysis.classifier.batch_size") or 64),
                bool(c.get("analysis.classifier.half_precision")))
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
            """INSERT INTO message_scores (message_id, model, model_version, sentiment, sentiment_label, emotion, language)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (message_id, model, model_version) DO UPDATE SET
                 sentiment = EXCLUDED.sentiment, sentiment_label = EXCLUDED.sentiment_label,
                 emotion = EXCLUDED.emotion, language = EXCLUDED.language, created_at = now()
               WHERE (message_scores.sentiment, message_scores.sentiment_label, message_scores.emotion,
                      message_scores.language) IS DISTINCT FROM
                     (EXCLUDED.sentiment, EXCLUDED.sentiment_label, EXCLUDED.emotion, EXCLUDED.language)""",
            [(i, clf.name, clf.version, s["sentiment"], s["sentiment_label"], s["emotion"], s["language"])
             for i, s in zip(ids, scores)],
        )
    conn.execute("DELETE FROM message_rescore WHERE message_id = ANY(%s)", (ids,))
    return len(ids)


def active_model(conn) -> tuple[str, str] | None:
    """The classifier whose scores the metrics use: the one with the most scored messages."""
    return conn.execute(
        "SELECT model, model_version FROM message_scores GROUP BY 1, 2 ORDER BY count(*) DESC LIMIT 1"
    ).fetchone()
