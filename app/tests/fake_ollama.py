"""A stand-in for Ollama, for testing the pipeline without a GPU. Answers /api/chat with valid JSON for each
prompt type and /api/embed with fixed vectors. Every request to the model named "fake-outside" is appended to
RECORD_FILE, so a test can check that nothing identifying reached the Claude route.

    uvicorn tests.fake_ollama:app --port 11434
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

from fastapi import FastAPI, Request

app = FastAPI()
RECORD = os.environ.get("RECORD_FILE", "/tmp/fake_outside_requests.jsonl")


def _refs(text: str) -> list[str]:
    return sorted(set(re.findall(r"\bS\d+\b", text)))[:3] or ["S1"]


def _answer(system: str, user: str) -> dict:
    s = system.lower()
    refs = _refs(user)
    r = lambda v: {"score": v, "confidence": 0.6, "evidence": refs[:2], "quote": "sounds good"}  # noqa: E731
    if "privacy filter" in s:
        return {"items": []}
    if "open loop" in s or "who owes it" in s:
        return {"loops": [{"text": "send the photos from dinner", "owner": "me", "kind": "promise",
                           "session_ref": refs[0], "status": "open"},
                          {"text": "confirm Saturday plan", "owner": "them", "kind": "plan",
                           "session_ref": refs[-1], "status": "open"}]}
    if "topic" in s and '"sessions"' in s:
        return {"topics": ["weekend plans", "food"],
                "sessions": [{"ref": ref, "topics": [0, 1] if i == 0 else [0]} for i, ref in enumerate(refs)]}
    if "topic" in s and '"name"' in s:
        return {"name": "plans and food"}
    if "big_five" in s:
        out = {"big_five": {k: r(v) for k, v in zip(
            ["openness", "conscientiousness", "extraversion", "agreeableness", "emotional_stability"],
            [3.5, 3.0, 4.0, 4.2, 3.4])},
            "communication_style": {"directness": r(3), "warmth": r(4), "formality": r(2), "verbosity": r(3),
                                    "humour_frequency": r(3.5), "question_asking": r(3)},
            "responsiveness": r(4), "politeness": r(4), "self_disclosure": r(3),
            "values": [{"value": "benevolence", "confidence": 0.5, "evidence": refs[:1]}],
            "humour_styles": {"affiliative": 0.6, "self_enhancing": 0.1, "teasing": 0.2, "self_deprecating": 0.1,
                              "evidence": refs[:1]},
            "conflict_handling": None, "interests": ["food", "badminton"]}
        return out
    # default: a session summary
    first = user.splitlines()[0] if user else ""
    return {"summary": f"They chatted briefly and made plans. ({len(user.splitlines())} lines; starts: {first[:60]})",
            "topics": ["plans", "food"], "mood": "friendly", "disagreement": False,
            "counts": {"questions": user.count("?")}}


@app.post("/api/chat")
async def chat(req: Request):
    body = await req.json()
    msgs = body.get("messages", [])
    system = next((m["content"] for m in msgs if m["role"] == "system"), "")
    user = "\n".join(m["content"] for m in msgs if m["role"] == "user")
    if "fake-outside" in body.get("model", ""):
        with open(RECORD, "a", encoding="utf-8") as f:
            f.write(json.dumps({"model": body["model"], "messages": msgs}, ensure_ascii=False) + "\n")
    content = json.dumps(_answer(system, user))
    now = datetime.now(timezone.utc).isoformat()
    return {"model": body.get("model"), "created_at": now, "message": {"role": "assistant", "content": content},
            "done": True, "done_reason": "stop", "prompt_eval_count": len(user) // 4, "eval_count": len(content) // 4}


def _vec(text: str) -> list[float]:
    h = hashlib.sha256(text.encode()).digest()
    return [((h[i % 32] / 255.0) - 0.5) for i in range(1024)]


@app.post("/api/embed")
async def embed(req: Request):
    body = await req.json()
    inp = body.get("input")
    inp = [inp] if isinstance(inp, str) else inp
    return {"model": body.get("model"), "embeddings": [_vec(t) for t in inp], "prompt_eval_count": 1}


@app.post("/api/embeddings")
async def embeddings(req: Request):
    body = await req.json()
    return {"embedding": _vec(body.get("prompt", ""))}


@app.get("/api/tags")
async def tags():
    return {"models": [{"name": n} for n in ("qwen2.5:14b", "qwen3:14b", "bge-m3", "fake-outside")]}


@app.post("/api/show")
async def show(req: Request):
    return {"modelfile": "", "parameters": "", "template": "", "details": {}, "model_info": {}}
