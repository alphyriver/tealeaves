"""Client for the LiteLLM proxy. The worker never calls a model directly: it names an alias
(local-reader, local-embed, claude-reader) and LiteLLM routes it.

The Claude alias can only be called with the gate object held by tealeaves.privacy.outbound, which
only hands it out for a CleanPayload that has been previewed or approved and logged.
"""
from __future__ import annotations

import json
import logging
import os
import re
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


DEFAULT_CONTEXT_TOKENS = 16_384
CLAUDE_CONTEXT_TOKENS = 200_000
_CJK = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0002ffff]")


def estimate_tokens(text: str) -> int:
    """A conservative token count without a tokenizer: one per Chinese, Japanese or Korean character, one per
    three other characters, and one per line for the chat format. Real tokenizers give fewer for both."""
    cjk = len(_CJK.findall(text))
    return cjk + -(-(len(text) - cjk) // 3) + text.count("\n")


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
        # sampling and server settings (#82); see llm in config.DEFAULTS
        self.temperature = _number(c.get("llm.temperature"), 0.2)
        self.rating_temperature = _number(c.get("llm.rating_temperature"), 0.0)
        self.json_schema = bool(c.get("llm.json_schema"))
        self.cache_prompt = bool(c.get("llm.cache_prompt"))
        self.thinking_off = str(c.get("llm.thinking") or "").lower() in ("off", "false", "no")
        self._context: int | None = None
        self._tokenize: bool | None = None  # None: not tried yet; False: the server has no /tokenize

    # ---------------------------------------------------------------- context size and token counts (#81)

    def _server_root(self) -> str | None:
        """The OpenAI-compatible model server's address without /v1 (llama-server), or None for Ollama or none."""
        from .runs import model_server
        try:
            kind, url = model_server(self.c)
        except ValueError:
            return None
        if kind != "openai" or not url:
            return None
        return url[: -len("/v1")] if url.endswith("/v1") else url

    def _server_get(self, path: str):
        from . import config as cfg_mod
        root = self._server_root()
        if not root:
            return None
        key = cfg_mod.read_secret("model_server_api_key", required=False)
        try:
            r = httpx.get(root + path, timeout=5, headers={"Authorization": f"Bearer {key}"} if key else {})
            r.raise_for_status()
            return r.json()
        except Exception:
            return None

    def loaded_models(self) -> list[str]:
        """Models llama-server in router mode has in memory now (loaded or loading); a sleeping one has freed it."""
        models = self._server_get("/v1/models")
        data = models.get("data", []) if isinstance(models, dict) else []
        return [m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("status"), dict)
                and m["status"].get("value") in ("loaded", "loading") and m.get("id")]

    def unload_models(self, wait: float = 120.0) -> list[str]:
        """Ask llama-server in router mode to unload every model it has in memory and wait until they're gone, so
        the next model has the GPU to itself (#175). Returns the models asked to unload. Best-effort: Ollama, other
        servers and a server that refuses are left alone."""
        from . import config as cfg_mod
        root = self._server_root()
        names = self.loaded_models() if root else []
        if not names:
            return []
        key = cfg_mod.read_secret("model_server_api_key", required=False)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        for name in names:
            try:
                httpx.post(root + "/models/unload", json={"model": name}, timeout=30, headers=headers).raise_for_status()
            except Exception:
                log.warning("the model server didn't unload %s", name)
        deadline = time.monotonic() + wait
        while self.loaded_models() and time.monotonic() < deadline:
            time.sleep(1)
        return names

    def context_tokens(self, route: str = "local") -> int:
        """Tokens one request may use on a route: Claude's window, or for your own model what the server reports
        per slot (llama-server /props, else ctx-size or context_length from /v1/models), else
        analysis.context_tokens, else 16,384."""
        if route == "claude":
            return CLAUDE_CONTEXT_TOKENS
        if self._context is None:
            found = None
            props = self._server_get("/props")
            if isinstance(props, dict):
                n = (props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx")
                found = int(n) if isinstance(n, (int, float)) and n > 0 else None
            if found is None:
                models = self._server_get("/v1/models")
                sizes = []
                for m in (models or {}).get("data", []) if isinstance(models, dict) else []:
                    preset = (m.get("status") or {}).get("preset") if isinstance(m.get("status"), dict) else None
                    keys = {}
                    for line in preset.splitlines() if isinstance(preset, str) else []:
                        k, _, v = line.partition("=")
                        if v.strip().isdigit():
                            keys[k.strip()] = int(v.strip())
                    if keys.get("ctx-size"):
                        # the KV cache is split between parallel slots (#90)
                        sizes.append(keys["ctx-size"] // max(1, keys.get("parallel") or keys.get("np") or 1))
                    if isinstance(m.get("context_length"), int):
                        sizes.append(m["context_length"])
                found = min(sizes) if sizes else None
            self._context = found or int(self.c.get("analysis.context_tokens") or DEFAULT_CONTEXT_TOKENS)
        return self._context

    def count_tokens(self, text: str, route: str = "local") -> int:
        """Tokens in text: the model server's own tokenizer where it has one (llama-server /tokenize), else a
        conservative estimate. Claude is always estimated."""
        if route == "local" and self._tokenize is not False:
            root = self._server_root()
            if root:
                from . import config as cfg_mod
                key = cfg_mod.read_secret("model_server_api_key", required=False)
                try:
                    r = httpx.post(root + "/tokenize", json={"content": text}, timeout=10,
                                   headers={"Authorization": f"Bearer {key}"} if key else {})
                    r.raise_for_status()
                    self._tokenize = True
                    return len(r.json()["tokens"])
                except Exception:
                    self._tokenize = False  # not this server: estimate from here on
        return estimate_tokens(text)

    def _usage(self, route, model, job_type, usage, valid: bool | None = None, seconds: float | None = None):
        if self.conn is None or not usage:
            return
        self.conn.execute(
            """INSERT INTO llm_usage (route, model, job_type, prompt_tokens, completion_tokens, run_id, valid, seconds)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (route, model, job_type, usage.get("prompt_tokens"), usage.get("completion_tokens"), self.run_id, valid,
             round(seconds, 3) if seconds is not None else None),
        )

    def chat(self, alias: str, messages: list[dict], json_mode: bool = True, temperature: float | None = None,
             schema: dict | None = None) -> tuple[str, dict]:
        """One chat call. temperature defaults to llm.temperature. On the local route, schema goes into
        response_format when llm.json_schema is on, and llm.cache_prompt and llm.thinking are passed on."""
        local = alias != self.claude_alias
        body: dict = {"model": alias, "messages": messages,
                      "temperature": self.temperature if temperature is None else temperature}
        if json_mode:
            if local and schema is not None and self.json_schema:
                body["response_format"] = {"type": "json_schema",
                                           "json_schema": {"name": "answer", "schema": schema}}
            else:
                body["response_format"] = {"type": "json_object"}
        if local and self.cache_prompt:
            body["cache_prompt"] = True
        if local and self.thinking_off:
            body["chat_template_kwargs"] = {"enable_thinking": False}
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
            text, usage = self.chat(alias, msgs, schema=schema,
                                    temperature=self.rating_temperature if job_type in RATING_JOBS else None)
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


RATING_JOBS = ("person_labels", "self_profile")  # scores on a scale: run at llm.rating_temperature (#82)


def _number(v, default: float) -> float:
    try:
        return default if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return default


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
