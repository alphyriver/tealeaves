"""Client for the LiteLLM proxy. The worker never calls a model directly: it names an alias
(local-reader, local-embed, claude-reader) and LiteLLM routes it.

The Claude alias can only be called with the gate object held by tealeaves.privacy.outbound, which
only hands it out for a CleanPayload that has been previewed or approved and logged.
"""
from __future__ import annotations

import json
import logging
import os
import time

import httpx
import jsonschema

from . import config as cfg

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class ModelServerDown(LLMError):
    """The model gateway, or the model server behind it, isn't answering. The job waits; it hasn't failed."""


# How LiteLLM words a model server it can't reach, in the body of its 500.
_UNREACHABLE = ("APIConnectionError", "Connection refused", "ConnectError", "connect error", "Cannot connect",
                "Name or service not known", "timed out", "Timeout")


def _unreachable(status: int, text: str) -> bool:
    return status in (502, 503, 504) or (status == 500 and any(w.lower() in text.lower() for w in _UNREACHABLE))


class LLM:
    def __init__(self, c: cfg.Config, conn=None):
        self.c = c
        self.conn = conn
        self.base = os.environ.get("LLM_BASE_URL") or c.get("llm.base_url")
        key = cfg.read_secret("litellm_master_key", required=False) or "sk-local"
        self.http = httpx.Client(base_url=self.base, timeout=float(c.get("llm.timeout_seconds") or 600),
                                 headers={"Authorization": f"Bearer {key}"})
        self.local_alias = c.get("analysis.models.local") or "local-reader"
        self.claude_alias = c.get("analysis.models.claude") or "claude-reader"
        self.embed_alias = c.get("analysis.models.embed") or "local-embed"
        self.run_id: int | None = None  # the analysis run the calls belong to; the worker sets it (#86)

    def _usage(self, route, model, job_type, usage, valid: bool | None = None, seconds: float | None = None):
        if self.conn is None or not usage:
            return
        self.conn.execute(
            """INSERT INTO llm_usage (route, model, job_type, prompt_tokens, completion_tokens, run_id, valid, seconds)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (route, model, job_type, usage.get("prompt_tokens"), usage.get("completion_tokens"), self.run_id, valid,
             round(seconds, 3) if seconds is not None else None),
        )

    def chat(self, alias: str, messages: list[dict], json_mode: bool = True, temperature: float = 0.2) -> tuple[str, dict]:
        body = {"model": alias, "messages": messages, "temperature": temperature}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        local = alias != self.claude_alias
        for attempt in range(3):
            try:
                r = self.http.post("/chat/completions", json=body)
            except httpx.HTTPError as e:
                if attempt == 2:
                    raise ModelServerDown(f"the model gateway isn't answering: {type(e).__name__}") from e
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code >= 500 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code != 200:
                if local and _unreachable(r.status_code, r.text):
                    raise ModelServerDown(f"the model server isn't answering (gateway said {r.status_code})")
                raise LLMError(f"LiteLLM {r.status_code}: {r.text[:500]}")
            data = r.json()
            return data["choices"][0]["message"]["content"] or "", data.get("usage") or {}
        raise LLMError("LiteLLM failed after retries")

    def complete_json(self, job_type: str, messages: list[dict], schema: dict, route: str = "local",
                      gate: object | None = None) -> dict:
        from .privacy import outbound

        if route == "claude":
            if gate is not outbound.GATE:
                raise PermissionError("the Claude route can only be called from the anonymising module")
            alias = self.claude_alias
        else:
            alias = self.local_alias
        msgs = list(messages)
        last_err = None
        for attempt in range(2):  # validate, retry once with the error
            t0 = time.monotonic()
            text, usage = self.chat(alias, msgs)
            seconds = time.monotonic() - t0
            try:
                data = json.loads(_strip_fences(text))
                jsonschema.validate(data, schema)
                self._usage(route, alias, job_type, usage, True, seconds)
                return data
            except (json.JSONDecodeError, jsonschema.ValidationError) as e:
                self._usage(route, alias, job_type, usage, False, seconds)
                last_err = e
                msgs = msgs + [{"role": "assistant", "content": text},
                               {"role": "user", "content": f"That did not match the JSON schema ({str(e)[:300]}). "
                                                           "Reply with only the corrected JSON."}]
        raise LLMError(f"{job_type}: output did not match schema after retry: {last_err}")

    def embed(self, texts: list[str]) -> list[list[float]]:
        t0 = time.monotonic()
        try:
            r = self.http.post("/embeddings", json={"model": self.embed_alias, "input": texts})
        except httpx.HTTPError as e:
            raise ModelServerDown(f"the model gateway isn't answering: {type(e).__name__}") from e
        if r.status_code != 200 and _unreachable(r.status_code, r.text):
            raise ModelServerDown(f"the model server isn't answering (gateway said {r.status_code})")
        if r.status_code != 200:
            raise LLMError(f"embeddings {r.status_code}: {r.text[:300]}")
        data = r.json()
        self._usage("local", self.embed_alias, "embed", data.get("usage"), None, time.monotonic() - t0)
        return [d["embedding"] for d in sorted(data["data"], key=lambda d: d["index"])]


def _strip_fences(text: str) -> str:
    t = text.strip()
    # Reasoning models may prefix a <think> block.
    if "</think>" in t:
        t = t.split("</think>", 1)[1].strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    # Some local models wrap JSON in prose: take the outermost object.
    t = t.strip()
    if not t.startswith("{"):
        s, e = t.find("{"), t.rfind("}")
        if s != -1 and e > s:
            t = t[s:e + 1]
    return t
