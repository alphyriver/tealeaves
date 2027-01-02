"""Client for the LiteLLM proxy. The worker never calls a model directly: it names an alias
(local-reader, local-embed, outside-reader) and LiteLLM routes it.

The outside model alias can only be called with the gate object held by tealeaves.privacy.outbound, which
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
from . import model_errors

log = logging.getLogger(__name__)
TOKENIZE_RETRY_SECONDS = 60  # after a failed /tokenize, estimate this long before asking again (#186)
TOKENIZE_SECONDS = 10       # how long a count may take
TOKENIZE_WAKE_SECONDS = 120  # and a first one: a server that is up may have to load its idle model again (#485)
TOKENIZE_AGAIN_SECONDS = 2  # between tries while the server says that it is still loading
_NEVER_WOKE: set[str] = set()  # model servers a count waited for in vain: until one counts again, no job waits as long
ROUTES_TIMEOUT = 15        # for the gateway's list of models, which can be slow while it embeds or starts (#390)
ROUTES_AGAIN_TIMEOUT = 3   # and once it was slower than that: the same client doesn't wait as long again


LOADING_RE = re.compile(r"^\W*(still )?loading model\b|\bmodel\b.*\bis (still |currently )?loading\b", re.I | re.S)


def _loads(r: httpx.Response) -> bool:
    """Whether a model server says that it is still loading, as llama-server does with a 503 and the error "Loading model". A
    proxy in front of one that is stopped answers 503 too, in words of its own, and waiting for that is in vain (#511)."""
    if r.status_code != 503:
        return False
    try:
        error = r.json()["error"]
    except (ValueError, KeyError, TypeError):
        return False
    return bool(LOADING_RE.search(str(error.get("message") if isinstance(error, dict) else error)))


class LLMError(RuntimeError):
    """A model call that failed. status is the gateway's HTTP status when it answered with one, so a caller can say
    what happened without quoting the gateway's reply (#64). The message is kept and logged, so it is always in the app's
    own words and never quotes the gateway, the model server or the answer (model_errors, #568)."""

    def __init__(self, *args, status: int | None = None):
        super().__init__(*args)
        self.status = status


class ModelServerDown(LLMError):
    """The model gateway, or the model server behind it, isn't answering. The job waits; it hasn't failed. gateway: it
    was the gateway itself, so its next answer to anything shows that it is back. alias: the gateway's name for the model
    that was asked, whose server it is (#533)."""

    def __init__(self, *args, gateway: bool = False, alias: str | None = None):
        super().__init__(*args)
        self.gateway, self.alias = gateway, alias


class ModelMissing(ModelServerDown):
    """The model server is up and doesn't have this model (#428). The job waits; others go on. comes: it is the bundled
    Ollama, for which the worker downloads the model by itself (#369)."""

    def __init__(self, *args, alias: str | None = None, model: str = "", comes: bool = False):
        super().__init__(*args, alias=alias)
        self.model, self.comes = model, comes


class PromptTooLong(LLMError):
    """A prompt that doesn't fit the model's window: never sent, as the budget found (analysis/budget.py), or refused by
    the model server, when the count was an estimate."""


class PlaceUnknown(ModelServerDown):
    """Text with names in it was not sent, because the address of the model that would read it can't be looked up right
    now, as while its container is being replaced (#408). The job waits, though nothing is known to be down."""


class PlaceUnsaid(ModelServerDown):
    """Text with names in it was not sent, because the model gateway answers too slowly, or with an error, when it is
    asked where the model runs (#480). It is there, so only this job waits, and nothing is shown as down. Only for the
    calls of a job: a command, or a connected app's call, has nothing that could wait."""


class ModelChanged(LLMError):
    """The embedding model was replaced while it was asked, so its vectors can't be compared. Asking again is enough."""


class NamesUnchecked(PlaceUnknown):
    """Text for your own model was not sent, because that model is outside your network and the names service can't
    read text for names now (#467). The job waits until it can."""


class OddAnswer(LLMError):
    """Something answered with a 200, but not in the shape of a chat or an embedding answer."""


class ModelTooSlow(LLMError):
    """The model didn't answer in time, though its server is up as far as is known. The try counts, so a job that is
    always too slow fails instead of being asked for ever (#334). server_up: the server answered when asked."""

    def __init__(self, *args, server_up: bool = False):
        super().__init__(*args)
        self.server_up = server_up


class ServiceFailed(LLMError):
    """Another service that an admin added (#8) gave no answer to use. The message says why in the app's own words, and can be shown. status:
    where it answered with an error."""


class NotOnYourNetwork(LLMError):
    """Text with names in it was not sent, because the model that would read it runs at an address outside your network,
    or the gateway doesn't say where it runs (#408). Asking again changes nothing until the address does."""


def _names_as_missing(text: str, model: str) -> bool:
    """Whether the answer says it of this very model. An account that may not use a model is told so in one breath with
    that it may not exist, which says nothing."""
    return bool(model) and re.search(rf"model\W{{1,6}}{re.escape(model)}(:latest)?\W{{1,6}}(was )?(not found|does not exist)(?! or )",
                                     text, re.I) is not None


ODD = (KeyError, IndexError, TypeError, ValueError, AttributeError, RecursionError)  # what reading an answer of another shape raises
SLOW_SECONDS = 10  # a gateway that reports a timeout sooner than this didn't wait for a slow model


def _only_slow(e: ModelServerDown) -> bool:
    """Whether the gateway took the question where a model runs and gave no list in time, or an error, as while it is busy.
    One that takes no connection, or a proxy that can't reach it, says that it is down."""
    why = e.__cause__
    return isinstance(why, httpx.ReadTimeout) or (
        isinstance(why, httpx.HTTPStatusError) and why.response.status_code not in (502, 503, 504))


def _too_long(status: int, text: str) -> str | None:
    """What to say when the answer is that the prompt doesn't fit, else None. Only numbers are taken from the answer."""
    if status not in (400, 413, 500) or not any(w in text.lower() for w in model_errors.TOO_LONG):
        return None
    prompt, window = (re.search(rf"{name}\W+(\d+)", text) for name in ("n_prompt_tokens", "n_ctx"))
    if status == 500 and not (prompt and window and int(prompt[1]) >= int(window[1])) \
            and "contextwindowexceeded" not in text.lower():
        return None  # it may have run out of room while it answered, as with several answers at once: worth another try
    sizes = f" ({int(prompt[1]):,} tokens for a window of {int(window[1]):,})" if prompt and window else ""
    return f"the prompt is longer than the model's window{sizes}, so the model server refused it"


DEFAULT_CONTEXT_TOKENS = 16_384
OUTSIDE_CONTEXT_TOKENS = 200_000
# Pieces that are a token each in the estimate: up to three small letters, a capital with up to two after it at the start of
# a word, any other capital, two letters of an alphabet such as Cyrillic, Arabic or Vietnamese and the first one of a word,
# any other character (a digit, a sign, a Chinese or Greek one), a line's end, the space before a digit or a Chinese
# character, and a run of spaces.
_TWO = r"\u0080-\u036f\u0400-\u052f\u0590-\u07ff\u1e00-\u1eff"
_PIECES = re.compile(rf"(?<![A-Za-z0-9])[A-Z][a-z]{{0,2}}|[a-z]{{1,3}}|[A-Z]|(?<![{_TWO}])[{_TWO}]|[{_TWO}]{{1,2}}"
                     rf"|[^\sA-Za-z{_TWO}]|\n| (?=[0-9\u2e80-\u9fff])|[^\S\n]{{2,}}")
# And what is often more than one: letters of India's scripts and of others that few texts are in, emoji, rare Chinese
# characters, and small letters without a vowel, as in "tmr", "wrk" or a link.
_MORE_PIECES = re.compile(r"[\u0900-\u0dff]{1,3}|[\u0e80-\u10ff\u1200-\u139f\u1780-\u17ff\u2300-\u2bff\ufe00-\ufe0f\u200d"
                          r"\u3400-\u4dbf\U00010000-\U0010ffff]|(?<![A-Za-z])[b-df-hj-np-tv-xz]{2,3}(?![A-Za-z])"
                          r"|[b-df-hj-np-tv-xz]{4}")
def embed_alias(c: cfg.Config) -> str:
    """The LiteLLM alias of the embedding model (analysis.models.embed). The embeddings are stored under it, with the
    model behind it (embedding.py), and every reader of the embeddings table asks for both."""
    return c.get("analysis.models.embed") or "local-embed"


def estimate_tokens(text: str) -> int:
    """A token count without a tokenizer, made not to be too low for what is sent: chats, with a time and often a number at
    the start of each line, where nearly every digit and sign is a token. On made-up chats in English, Chinese, a mix and
    other scripts it is 0 to 30% above the number of a real tokenizer (tests/token_samples.json, #485); prose comes out
    higher."""
    return len(_PIECES.findall(text)) + len(_MORE_PIECES.findall(text))


def busy(requests: list[tuple[float, float]]) -> float:
    """The seconds in which at least one of these requests ran: what a model took, without the waits before its requests."""
    took, until = 0.0, float("-inf")
    for began, ended in sorted(requests):
        took += max(0.0, ended - max(began, until))
        until = max(until, ended)
    return took


class LLM:
    def __init__(self, c: cfg.Config, conn=None):
        self.c = c
        self.conn = conn
        self.base = os.environ.get("LLM_BASE_URL") or c.get("llm.base_url")
        key = cfg.read_secret("litellm_master_key", required=False) or "sk-local"
        self.timeout = float(c.get("llm.timeout_seconds") or 600)
        self._key = key
        self._direct = self._straight()
        self.http = self._gateway(self._direct)
        self._other: httpx.Client | None = None  # the other way, once a call needs it
        self.local_alias = c.get("analysis.models.local") or "local-reader"
        self.outside_alias = c.get("analysis.models.outside") or "outside-reader"
        self.embed_alias = embed_alias(c)
        self.answered: set[str] = set()  # the gateway's names for the models that gave an answer, or whose server did
        self.requests: list[tuple[float, float]] = []  # when each chat request began and ended (busy)
        self.run_id: int | None = None  # the analysis run the calls belong to; the worker sets it (#86)
        # sampling and server settings (#82); see llm in config.DEFAULTS
        self.temperature = _number(c.get("llm.temperature"), 0.2)
        self.rating_temperature = _number(c.get("llm.rating_temperature"), 0.0)
        self.json_schema = bool(c.get("llm.json_schema"))
        self.cache_prompt = bool(c.get("llm.cache_prompt"))
        self.thinking_off = str(c.get("llm.thinking") or "").lower() in ("off", "false", "no")
        self._contexts: dict[str, int] = {}   # window per model alias (#187)
        self._server_ids: dict[str, str | None] = {}
        self._litellm: list | None = None
        self._routes_timeout = ROUTES_TIMEOUT
        self._tokenize: bool | None = None  # None: not tried yet; False: the server has no /tokenize
        self._tokenize_after = 0.0          # after a failed count, estimate until then (#186)

    # ---------------------------------------------------------------- the way to the gateway

    def _straight(self) -> bool:
        """Whether a request goes past any proxy that the environment names, as gate.way_to says it: the text may hold
        names, and the request holds the gateway's key."""
        from .privacy import gate
        return gate.gateway_place(self.c) != "outside"

    def _gateway(self, direct: bool) -> httpx.Client:
        from .privacy import gate
        return httpx.Client(base_url=self.base, timeout=self.timeout, headers={"Authorization": f"Bearer {self._key}"},
                            **(gate.straight() if direct else {}))

    def _post(self, path: str, body: dict, direct: bool) -> httpx.Response:
        """direct: past any proxy that HTTP_PROXY or ALL_PROXY names (gate.straight). It can change while this runs, as when
        a name can't be looked up at first, and slots-check sends from several threads: so both ways stay open."""
        if direct == self._direct:
            return self.http.post(path, json=body)
        self._other = self._other or self._gateway(direct)
        return self._other.post(path, json=body)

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
        from .privacy import gate
        root = self._server_root()
        if not root:
            return None
        key = cfg_mod.server_key(root)
        try:
            r = httpx.get(root + path, timeout=5, **gate.way_to(root), headers={"Authorization": f"Bearer {key}"} if key else {})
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
        from .privacy import gate
        root = self._server_root()
        names = self.loaded_models() if root else []
        if not names:
            return []
        key = cfg_mod.server_key(root)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        for name in names:
            try:
                httpx.post(root + "/models/unload", json={"model": name}, timeout=30, headers=headers,
                           **gate.way_to(root)).raise_for_status()
            except Exception:
                log.warning("the model server didn't unload %s", name)
        deadline = time.monotonic() + wait
        while self.loaded_models() and time.monotonic() < deadline:
            time.sleep(1)
        return names

    def _routes(self) -> list[dict]:
        if self._litellm is None:
            from .runs import litellm_routes
            self._litellm = litellm_routes(self.c) or []
        return self._litellm

    def _serves(self, alias: str) -> bool:
        """Whether the model server that is asked for sizes and counts is the one this model runs on (#397)."""
        from .runs import serves
        return self._server_root() is not None and serves(self.c, alias, self._routes())

    def server_id(self, alias: str) -> str | None:
        """The model server's own id for a LiteLLM alias (local-reader -> tealeaves-reader, #187): the setting
        llm.model_server.ids.<alias>, else the model LiteLLM routes the alias to (its provider prefix dropped), else
        the alias itself. None when nothing names one."""
        if alias not in self._server_ids:
            given = (self.c.get("llm.model_server.ids") or {}).get(alias)
            found = str(given) if given else None
            if found is None:
                for route in self._routes():
                    if route.get("alias") == alias and route.get("model"):
                        found = str(route["model"]).split("/", 1)[-1]
                        break
            self._server_ids[alias] = found or alias
        return self._server_ids[alias]

    @staticmethod
    def _window(m: dict) -> int | None:
        """Tokens per request one /v1/models entry allows: its preset's ctx-size split between its parallel slots
        (#90), else its context_length."""
        preset = (m.get("status") or {}).get("preset") if isinstance(m.get("status"), dict) else None
        keys = {}
        for line in preset.splitlines() if isinstance(preset, str) else []:
            k, _, v = line.partition("=")
            if v.strip().isdigit():
                keys[k.strip()] = int(v.strip())
        if keys.get("ctx-size"):
            return keys["ctx-size"] // max(1, keys.get("parallel") or keys.get("np") or 1)
        if isinstance(m.get("context_length"), int) and m["context_length"] > 0:
            return m["context_length"]
        return None

    def context_tokens(self, route: str = "local", model: str | None = None) -> int:
        """Tokens one request may use on a route: an outside model's window, or for one of your models (an alias; the reader by
        default) what the server reports for that model: llama-server /props on a single-model server, else that
        model's own entry in /v1/models, matched by server_id (#187). A shared router lists other apps' models too,
        so an entry that isn't this model's is never used, and a model on another server isn't asked about (#397). Else
        analysis.context_tokens, else 16,384."""
        if route == "outside":
            return OUTSIDE_CONTEXT_TOKENS
        alias = model or self.local_alias
        if alias not in self._contexts:
            self._contexts[alias] = (self._serves(alias) and self.reported_context(alias)
                                     or int(self.c.get("analysis.context_tokens") or DEFAULT_CONTEXT_TOKENS))
        return self._contexts[alias]

    def reported_context(self, alias: str) -> int | None:
        """Tokens per request the model server says one of your models takes, or None when it doesn't say."""
        found = None
        props = self._server_get("/props")
        if isinstance(props, dict) and props.get("role") != "router":  # a router's /props speaks for no model
            n = (props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx")
            found = int(n) if isinstance(n, (int, float)) and n > 0 else None
        if found is None:
            models = self._server_get("/v1/models")
            data = [m for m in (models or {}).get("data", []) if isinstance(m, dict)] \
                if isinstance(models, dict) else []
            wanted = self.server_id(alias) if data else None
            mine = [m for m in data if m.get("id") == wanted]
            if not mine and len(data) == 1 and not (isinstance(props, dict) and props.get("role") == "router"):
                mine = data  # a server with one model, under another name
            found = self._window(mine[0]) if mine else None
        return found

    def count_tokens(self, text: str, route: str = "local", model: str | None = None) -> int:
        """Tokens in text: the model server's own tokenizer where it has one (llama-server /tokenize) and is on your
        network, asked before each count, since it is counted before any name is replaced (#408, #480), else a
        conservative estimate. The reviewing model is always estimated. The count is the model's own (an alias; the
        reader by default): its server id goes with the request, which a router-mode llama-server needs to pick the
        tokenizer (#186). A server without /tokenize (404) is estimated from then on; any other failure is estimated for
        a minute, then asked again, so one bad answer doesn't turn exact counts off for good. A server that answers but
        has to load its model first gets TOKENIZE_WAKE_SECONDS for it, or TOKENIZE_SECONDS while the last wait was in
        vain (#485)."""
        if route == "local" and self._tokenize is not False and time.monotonic() >= self._tokenize_after:
            root = self._server_root()
            if root and self._counts_on_your_network(root) and self._serves(model or self.local_alias):
                from . import config as cfg_mod
                key = cfg_mod.server_key(root)
                body = {"content": text}
                server_model = self.server_id(model or self.local_alias)
                if server_model:
                    body["model"] = server_model
                try:
                    r = self._ask_tokenize(root, body, {"Authorization": f"Bearer {key}"} if key else {})
                    if r is None:  # it isn't on your network any more
                        return estimate_tokens(text)
                    if r.status_code == 404:
                        self._tokenize = False  # not this server: estimate from here on
                        return estimate_tokens(text)
                    r.raise_for_status()
                    n = len(r.json()["tokens"])
                    self._tokenize = True
                    _NEVER_WOKE.discard(root)
                    return n
                except Exception as e:
                    self._tokenize_after = time.monotonic() + TOKENIZE_RETRY_SECONDS
                    log.info("the model server didn't count tokens (%s); estimating for %d s",
                             type(e).__name__, TOKENIZE_RETRY_SECONDS)
        return estimate_tokens(text)

    def _ask_tokenize(self, root: str, body: dict, headers: dict) -> httpx.Response | None:
        """The model server's answer to a count, or None when it left your network while it was waited for. One that is
        down is noticed at once, as it takes no connection, or as a proxy before it says so; one that took it, or says that it
        is loading the model, is waited for."""
        from .privacy import gate

        until = time.monotonic() + (TOKENIZE_SECONDS if root in _NEVER_WOKE else TOKENIZE_WAKE_SECONDS)
        while True:
            left = max(until - time.monotonic(), 1.0)
            try:
                r = httpx.post(root + "/tokenize", json=body, headers=headers, **gate.straight(),
                               timeout=httpx.Timeout(left, connect=min(left, TOKENIZE_SECONDS)))
            except httpx.ReadTimeout:
                _NEVER_WOKE.add(root)
                raise
            if not _loads(r):
                return r
            if time.monotonic() + TOKENIZE_AGAIN_SECONDS >= until:
                _NEVER_WOKE.add(root)
                return r
            time.sleep(TOKENIZE_AGAIN_SECONDS)
            if not self._counts_on_your_network(root):
                return None

    def _counts_on_your_network(self, root: str) -> bool:
        """Whether the model server may be sent text to count: only at an address on your network, looked up now and never
        remembered (#480). One that can't be looked up is asked about again after a minute, and estimated meanwhile."""
        from .privacy import gate
        place = gate.address_place(root)
        if place == "unknown":
            self._tokenize_after = time.monotonic() + TOKENIZE_RETRY_SECONDS
        return place == "lan"

    def _usage(self, route, model, job_type, usage, valid: bool | None = None, seconds: float | None = None):
        if self.conn is None or not usage:
            return
        self.conn.execute(
            """INSERT INTO llm_usage (route, model, job_type, prompt_tokens, completion_tokens, run_id, valid, seconds)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (route, model, job_type, usage.get("prompt_tokens"), usage.get("completion_tokens"), self.run_id, valid,
             round(seconds, 3) if seconds is not None else None),
        )

    # ---------------------------------------------------------------- slow, or down (#334)

    def _server_up(self, alias: str) -> bool | None:
        """Whether the server of one of your models lists its models now, which it does while it works on an answer, or
        answers at all if it isn't the one asked about the reader (#397). None when no server is set to ask
        (llm.model_server.kind none)."""
        from . import runs
        try:
            kind, url = runs.model_server(self.c)
        except ValueError:
            return None
        if kind == "none" or not url:
            return None
        if runs.serves(self.c, alias, self._routes()):
            return runs.model_server_models(self.c) is not None
        return all(runs.answers(str(r.get("api_base") or "")) for r in self._routes() if r.get("alias") == alias)

    def _no_answer(self, e: httpx.ReadTimeout, alias: str, local: bool = True) -> LLMError:
        """What a request that was sent and not answered in time means: a slow model, unless its server is down."""
        up = self._server_up(alias) if local else None
        if up is False:
            return ModelServerDown(f"the model server isn't answering: {type(e).__name__}", alias=alias)
        if up:
            self.answered.add(alias)
        return ModelTooSlow(f"the model took longer than {self.timeout:g} seconds to answer (Model timeout in Settings)",
                            server_up=bool(up))

    def _missing(self, alias: str, status: int, text: str) -> ModelMissing | None:
        """What to raise when the answer says that the server doesn't have the model, so the job waits for it (#428), else
        None. Error texts differ, so the server's own list of models has to agree. Where that can't be asked, as only the
        gateway has the server's key, or says nothing, the answer has to name this very model. Anything less sure is an
        error like any other, whose job fails after its tries."""
        from . import model_download, models
        if status not in (400, 404, 500) or not model_errors.NO_MODEL.search(text):
            return None
        if alias in model_download.in_use(self.c) and (gone := model_download.missing(self.c, [alias])):
            return ModelMissing("the model server doesn't have this model yet", alias=alias, model=next(iter(gone)), comes=True)
        routes = [r for r in self._routes() if r.get("alias") == alias]
        name = " and ".join(sorted({models.short(str(r.get("model") or "")) for r in routes}))
        has = models.listed(self.c, routes)
        if has is False or (has is None and _names_as_missing(text, name)):
            return ModelMissing(f"the model server doesn't have the model {name}", alias=alias, model=name)
        return None

    def _check_gave_up(self, r: httpx.Response, seconds: float, alias: str) -> None:
        """Raise ModelTooSlow when the gateway stopped waiting for a model server that is up."""
        if seconds >= SLOW_SECONDS and model_errors.gave_up(r.status_code, r.text) and self._server_up(alias):
            self.answered.add(alias)
            raise ModelTooSlow(f"the model gateway stopped waiting for the model after {seconds:.0f} seconds "
                               "(request_timeout in its config)", server_up=True)

    def _may_read_names(self, alias: str) -> None:
        """_on_your_network, for a prompt (#480)."""
        from .privacy import gate
        try:
            self._on_your_network(alias)
        except (NotOnYourNetwork, PlaceUnknown):
            gate._forget_place()  # what was remembered said otherwise
            raise

    def _on_your_network(self, alias: str, tries: int = 3) -> None:
        """Return only while the model runs on your network, asked now (gate.require_on_network). A gateway that misses an
        answer is asked again, which takes none of the request's own tries. PlaceUnsaid when it stays too slow for a job."""
        from .privacy import gate
        for attempt in range(tries):
            try:
                return gate.require_on_network(self.c, alias, timeout=ROUTES_TIMEOUT)
            except (NotOnYourNetwork, PlaceUnknown):
                raise
            except ModelServerDown as e:
                if attempt == tries - 1:
                    if self.run_id is None or not _only_slow(e):
                        raise
                    raise PlaceUnsaid("nothing was sent, because the model gateway is too slow, or fails, to say where "
                                      f"the model {alias} runs", alias=alias) from e
            time.sleep(5 * (attempt + 1))

    def chat(self, alias: str, messages: list[dict], json_mode: bool = True, temperature: float | None = None,
             schema: dict | None = None, max_tokens: int | None = None, with_names: bool = True, gate=None) -> tuple[str, dict]:
        """One chat call. temperature defaults to llm.temperature. On the local route, schema goes into
        response_format when llm.json_schema is on, and llm.cache_prompt and llm.thinking are passed on.
        max_tokens caps the answer (#200); why the answer stopped is kept in last_finish_reason ("length" when
        the cap or the context cut it off), and the answer and its usage in last_text and last_usage, so a job
        can say in counts why an answer failed (#59).
        with_names: the messages may hold names, so where the model runs is asked right before each request, and they go
        only to one on your network (#480). NotOnYourNetwork or PlaceUnknown at once otherwise. Only for text that was
        cleaned for a model outside, or that the app made up, may a caller say False.
        gate: outbound.Gate, without which no outside model is asked. It says before each further try whether the messages may
        still go, and which model and key they go with (#8). With an address they go there, past the gateway (_ask_service)."""
        from . import outside_key
        from .privacy import outbound

        if not isinstance(gate, outbound.Gate) and (alias == self.outside_alias or alias.strip().lower().startswith("outside-")):
            raise outbound.NotAllowed("an outside model can only be called from the anonymising module")
        local = gate is None
        # disable_fallbacks: LiteLLM would pass the text on to another model, maybe outside, when this one is down (#408)
        body: dict = {"model": alias, "messages": messages, "disable_fallbacks": True,
                      "temperature": self.temperature if temperature is None else temperature}
        if max_tokens:
            body["max_tokens"] = int(max_tokens)
        self.last_finish_reason = self.last_text = self.last_usage = None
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
        tries = 1 if gate and gate.once else 3
        if gate:  # no second try by the gateway: the door is asked before each one, and it counts them
            body["num_retries"] = 0
        for attempt in range(tries):
            if with_names:
                self._may_read_names(alias)
            if gate:
                if attempt:
                    gate.still()
                if gate.address:
                    return self._ask_service(gate, body)
                if gate.key:
                    body |= {"model": gate.alias, "api_key": gate.key}
            t0 = time.monotonic()
            try:
                try:
                    r = self._post("/chat/completions", body, direct=with_names or self._straight())
                finally:
                    self.requests.append((t0, time.monotonic()))
            except httpx.ReadTimeout as e:  # asked once: another wait as long would hold up the jobs behind this one
                raise self._no_answer(e, alias, local) from e
            except httpx.HTTPError as e:
                if attempt == tries - 1:
                    raise ModelServerDown(f"the model gateway isn't answering: {type(e).__name__}", gateway=True) from e
                time.sleep(5 * (attempt + 1))
                continue
            said = outside_key.without(r.text, gate.key) if gate else r.text
            if why := _too_long(r.status_code, said):
                raise PromptTooLong(why, status=r.status_code)
            if local:
                self._check_gave_up(r, time.monotonic() - t0, alias)
                if gone := self._missing(alias, r.status_code, r.text):  # LiteLLM can word it as a lost connection
                    raise gone
            if r.status_code >= 500 and attempt < tries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code != 200:
                if local and model_errors.unreachable(r.status_code, r.text):
                    raise ModelServerDown(model_errors.words(r.status_code, r.text), alias=alias)
                raise LLMError(model_errors.words(r.status_code, said), status=r.status_code)
            return self._read_answer(said, alias)
        raise LLMError("LiteLLM failed after retries")

    def _read_answer(self, said: str, alias: str, least: dict[str, int] | None = None) -> tuple[str, dict]:
        """The text and the tokens of an answer. least: what to count where the answer doesn't say."""
        self.last_usage = least
        try:
            data = json.loads(said)
            counted = {k: n for k, n in _tokens(data).items() if n or not least}
            usage = self.last_usage = {**(least or {}), **counted}  # an answer of another shape can have cost some too
            choice = data["choices"][0]
            text, finish = choice["message"]["content"] or "", choice.get("finish_reason")
            if not isinstance(text, str):
                raise TypeError
        except ODD:
            raise OddAnswer(model_errors.MODEL + model_errors.ODD_ANSWER) from None
        self.answered.add(alias)
        self.last_finish_reason, self.last_text = finish, text
        return text, usage

    def _ask_service(self, gate, asked: dict) -> tuple[str, dict]:
        """One try at another service's own address, with what the door gave for it. Of an error only its kind and status are kept."""
        from . import outside_key, outside_service

        body = {k: asked[k] for k in ("messages", "temperature", "max_tokens", "response_format") if k in asked}
        t0 = time.monotonic()
        try:
            r = outside_service.ask(gate.address, gate.key, {"model": gate.alias.removeprefix(outside_key.DIRECT), **body}, self.timeout)
        except outside_service.Failed as e:
            raise (ModelTooSlow if e.slow else ServiceFailed)(str(e)) from e
        finally:
            self.requests.append((t0, time.monotonic()))
        if r.status != 200:
            if _too_long(r.status, r.text):
                raise PromptTooLong("the prompt is longer than the model's window, so the service refused it", status=r.status)
            raise ServiceFailed(model_errors.words(r.status, r.text).replace("gateway", "service"), status=r.status)
        said = outside_key.without(r.text, gate.key)
        # Not every service counts, and the month's budget has to hold all the same
        return self._read_answer(said, gate.alias, least={"prompt_tokens": len(json.dumps(body["messages"])) // 3, "completion_tokens": len(said) // 3})

    def complete_json(self, job_type: str, messages: list[dict], schema: dict, route: str = "local",
                      gate: object | None = None, max_tokens: int | None = None, with_names: bool = True) -> dict:
        """One call whose answer must be JSON matching schema, retried once. On the local route the answer is
        capped at the room the token budget keeps for this job (#200), so a model that keeps going can't fill
        the context. A wrong answer is retried with the error; one that was cut off isn't sent back, since it
        and the prompt may not fit together: the prompt is asked again with a note to answer briefly.
        with_names: as for chat(). The outside route has its own guard, the gate object."""
        from .analysis.budget import ANSWER_TOKENS, DEFAULT_ANSWER
        from .privacy import outbound

        if route == "outside":
            if not isinstance(gate, outbound.Gate):
                raise outbound.NotAllowed("the outside model route can only be called from the anonymising module")
            alias, with_names = gate.alias or self.outside_alias, False
            cap = max_tokens
        else:
            alias = self.local_alias
            cap = max_tokens or ANSWER_TOKENS.get(job_type, DEFAULT_ANSWER)
        msgs = list(messages)
        last_err = None
        for attempt in range(1 if route == "outside" and gate.once else 2):  # validate, retry once with the error
            before = len(self.requests)
            if attempt and route == "outside":
                gate.still()
                alias = gate.alias or self.outside_alias
            try:
                text, usage = self.chat(alias, msgs, schema=schema, max_tokens=cap, with_names=with_names, gate=gate if route == "outside" else None,
                                        temperature=self.rating_temperature if job_type in RATING_JOBS else None)
            except PromptTooLong:
                if attempt:  # the prompt fitted: only with the wrong answer added is it too long
                    break
                raise
            except OddAnswer:
                self._usage(route, alias, job_type, self.last_usage, False, busy(self.requests[before:]))
                raise
            seconds = busy(self.requests[before:])
            cut_off = getattr(self, "last_finish_reason", None) == "length"
            try:
                data = json.loads(_strip_fences(text))
                jsonschema.validate(data, schema)
                self._usage(route, alias, job_type, usage, True, seconds)
                return data
            except (ValueError, RecursionError, jsonschema.ValidationError) as e:  # ValueError: also a number that is too long
                self._usage(route, alias, job_type, usage, False, seconds)
                last_err = _failure(e) + _counts(usage, getattr(self, "last_finish_reason", None))
                if cut_off:
                    room = f"{cap:,} tokens" if cap else "the room left for it"
                    last_err = f"the answer ran past {room} and was cut off" + _counts(
                        usage, getattr(self, "last_finish_reason", None))
                    msgs = _with_note(messages, f"Your last answer ran past {room} and was cut off. "
                                                "Answer again, briefly, with only the JSON.")
                else:
                    msgs = msgs + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": f"That did not match the JSON schema ({str(e)[:300]}). "
                                                               "Reply with only the corrected JSON."}]
        raise LLMError(f"{job_type}: output did not match schema after retry: {last_err}")

    def embed_identity(self) -> tuple[str | None, str | None]:
        """(model, revision) behind the embedding alias now (runs.model_behind). (None, None) when the gateway answers
        but doesn't name it: another gateway, a key that may not ask, an error, a list without the alias (as while it
        starts), or one that takes too long. The embedding call itself then shows whether it is down. One that can't be
        reached raises ModelServerDown."""
        from . import runs
        try:
            routes = runs.read_routes(self.c, timeout=self._routes_timeout)
        except httpx.TimeoutException:
            self._routes_timeout = ROUTES_AGAIN_TIMEOUT
            return None, None
        except (httpx.HTTPStatusError, ValueError):
            return None, None
        except httpx.HTTPError as e:
            raise ModelServerDown(f"the model gateway isn't answering: {type(e).__name__}", gateway=True) from e
        try:
            served = runs.models_behind(self.c, self.embed_alias, routes)
        except ValueError:  # a kind of server it doesn't know
            served = None
        return runs.model_behind(routes, served, self.embed_alias, runs.server_id(self.c, self.embed_alias))

    def embed_on_your_network(self) -> None:
        """Return only while the embedding model runs on your network, asked now (#408), as for a prompt (#565). Asked
        once outside a job, such as for a connected app's search: someone waits for that, and it can't be put off."""
        self._on_your_network(self.embed_alias, tries=1 if self.run_id is None else 3)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """A vector for each text. The texts are summaries, questions and topic names, with names in them, so they go
        only to an embedding model on your network: where it runs is asked before every call (#408)."""
        self.embed_on_your_network()
        t0 = time.monotonic()
        try:
            r = self._post("/embeddings", {"model": self.embed_alias, "input": texts, "disable_fallbacks": True},
                           direct=True)
        except httpx.ReadTimeout as e:
            raise self._no_answer(e, self.embed_alias) from e
        except httpx.HTTPError as e:
            raise ModelServerDown(f"the model gateway isn't answering: {type(e).__name__}", gateway=True) from e
        self._check_gave_up(r, time.monotonic() - t0, self.embed_alias)
        if gone := self._missing(self.embed_alias, r.status_code, r.text):
            raise gone
        if r.status_code != 200 and model_errors.unreachable(r.status_code, r.text):
            raise ModelServerDown(model_errors.words(r.status_code, r.text, model_errors.SEARCH_MODEL), alias=self.embed_alias)
        if r.status_code != 200:
            raise LLMError(model_errors.words(r.status_code, r.text, model_errors.SEARCH_MODEL), status=r.status_code)
        usage: dict = {}
        try:
            data = r.json()
            usage = _tokens(data)
            made = [d["embedding"] for d in sorted(data["data"], key=lambda d: d["index"])]
            if len(made) != len(texts):  # which vector is whose can't be told
                raise ValueError
        except ODD:
            self._usage("local", self.embed_alias, "embed", usage, False, time.monotonic() - t0)
            raise OddAnswer(model_errors.SEARCH_MODEL + model_errors.ODD_ANSWER) from None
        self.answered.add(self.embed_alias)
        self._usage("local", self.embed_alias, "embed", usage, None, time.monotonic() - t0)
        return made


def _failure(e: Exception) -> str:
    """What was wrong with an answer, with nothing of the answer in it (#63): jsonschema's own message quotes the
    instance it rejected, which can be the whole answer, made from the chats, so only its rule and place are kept."""
    if isinstance(e, jsonschema.ValidationError):
        where = "/".join(str(p) for p in e.absolute_path) or "the top"
        return f"failed '{e.validator}' at {where}"
    if isinstance(e, json.JSONDecodeError):
        return f"not valid JSON ({e.msg} at character {e.pos:,})"
    return type(e).__name__


def _tokens(data) -> dict[str, int]:
    """The counts in an answer's usage that are counts, as some servers write them as text."""
    usage = data.get("usage") if isinstance(data, dict) else None
    out = {}
    for k in ("prompt_tokens", "completion_tokens") if isinstance(usage, dict) else ():
        n = usage.get(k)
        if isinstance(n, (int, float, str)) and not isinstance(n, bool) and re.fullmatch(r"\d{1,9}(\.0)?", str(n), re.A):
            out[k] = int(float(n))
    return out


FINISHES = ("stop", "length", "content_filter", "tool_calls", "function_call")  # the others are the server's own words


def _counts(usage: dict | None, finish: str | None) -> str:
    """The answer's size and why it stopped, as counts."""
    parts = []
    if (usage or {}).get("completion_tokens") is not None:
        parts.append(f"answer {usage['completion_tokens']:,} tokens")
    if finish:
        parts.append(f"finish {finish if finish in FINISHES else 'other'}")
    return f" ({', '.join(parts)})" if parts else ""


def _with_note(messages: list[dict], note: str) -> list[dict]:
    """The messages with a note added to the last user message (a new one if the last isn't the user's)."""
    out = [dict(m) for m in messages]
    if out and out[-1].get("role") == "user":
        out[-1]["content"] = f"{out[-1]['content']}\n\n{note}"
    else:
        out.append({"role": "user", "content": note})
    return out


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
