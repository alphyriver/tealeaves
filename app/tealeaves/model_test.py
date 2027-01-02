"""Test a model before relying on it (#392): the button on the Models page and `python -m tealeaves test-model`.

A test sends invented text only, one step after the other, and stops where the next step couldn't work. Each step says
what was found and, when it failed, what to change. That the server answers and that the model did the job are two
results: a model can answer every request and still write nothing a summary can be made of.

Tests run in the worker, which holds the model gateway's key, as a job on the GPU queue, one at a time. With
analysis.model_slots above 1, jobs that chat with a model can run beside one. The worker also tests the reading and the
search model by itself when it first sees them or they have changed, and only at an address on your own network, which it
checks again when the test runs: nothing goes to an outside model unless you ask for its test.
"""
from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass
from urllib.parse import urlparse

import httpx

from . import config as cfg, health, jobs, logs, model_download, models, outside_key, rebuild, runs
from .llm import DEFAULT_CONTEXT_TOKENS, LLM, LLMError, ModelMissing, ModelServerDown, ModelTooSlow, OddAnswer, PromptTooLong, ServiceFailed
from .privacy import gate, names, outbound

KEY = "model_tests"        # in app state: {role: the last result}
JOB = "model_test"
PRIORITY = 26              # after a question (25), before background work
DIMENSIONS = 1024          # what the search index holds (embeddings.vector)
FULL = 0.85                # how much of the context the full-size request fills
LEAST_CONTEXT = 8_192      # what the jobs need at least: with half of it, topics and profiles have no room for their answer
READ = 0.9                 # of the full-size request the server must say it read
PROBE_SECONDS = 5
RETRY_SECONDS = 600        # how long after a test that got no answer at the address the worker tries it again

# The roles that can be tested, by the id the Models page uses, with their name on the command line.
ROLES = {"reader": "reading", "embeddings": "search", "comparison": "second", "outside": "outside",
         "sentiment": "mood", "names": "names"}
AUTO = ("reader", "embeddings")  # tested without being asked
CHAT = """[Sat 10:02] Person A: Are you free next Saturday? I found a trail with a view over the lake.
[Sat 10:05] Person B: Yes, from ten. How long is the walk?
[Sat 10:06] Person A: About two hours. I can bring lunch if you bring something to drink.
[Sat 10:09] Person B: Deal. I'll bring tea and check the bus times tonight."""
SAID = "Person A and Person B will walk by the lake on Saturday."


@dataclass
class Step:
    """One thing that was tried. ok: True, False, or None when it couldn't be told."""
    key: str
    ok: bool | None
    text: str


SERVER_STEPS = ("address", "key", "model", "place", "answers")  # what shows that the server answers; the rest, the job


class _Stop(Exception):
    """A step failed, so the ones after it can't work."""


class NotNow(Exception):
    """A test that nobody asked for may not run now, so nothing was sent to the model."""


class Test:
    """The steps of one test, in the order they ran."""

    def __init__(self):
        self.steps: list[Step] = []
        self.routes: dict[str, dict] = {}  # the gateway's, as models.by_name has them
        self.missing: ModelMissing | None = None  # the server said that it doesn't have the model (#428)
        self.there = False                 # whether the server has the model, though it gave no answer to use
        self.unlisted = False              # whether the model server lists no such model, and may answer to it all the same

    def add(self, key: str, ok: bool | None, text: str) -> None:
        self.steps.append(Step(key, ok, text))
        if ok is False:
            raise _Stop

    def result(self, of: str) -> dict:
        bad = {s.key for s in self.steps if s.ok is False}
        server = not bad & set(SERVER_STEPS)
        return {"at": time.time(), "of": of, "ok": not bad, "server": server, "job": server and not bad,
                "steps": [asdict(s) for s in self.steps]}


# ---------------------------------------------------------------- the steps

def run(conn, c, role: str, job_id: int = 0, auto: bool = False) -> dict:
    """Test one role and return its result. It raises nothing for what is wrong with a model. auto: nobody asked for
    it, so it raises NotNow unless the model is surely on your own network."""
    t = Test()
    of = about_key(conn, c) if role == "outside" else ""  # before it, so that the result isn't taken for a key that comes meanwhile
    try:
        if role == "names":
            _names(t, c)
        elif role == "sentiment":
            _mood(t, c)
        elif role == "outside" and outside_key.target(conn, c).kind not in ("env", "none"):
            _added_key(t, conn, c, job_id)
        else:
            _gateway_model(t, conn, c, role, job_id, auto)
    except _Stop:
        pass
    if t.missing and role in AUTO and not t.missing.comes:  # its jobs wait for it, and Status says so (#428)
        health.mark_missing(conn, alias(c, role), t.missing.model)
    return t.result(of or about(c, role, t.routes))


def alias(c, role: str) -> str:
    """The model gateway's name for a role."""
    return {"reader": c.get("analysis.models.local") or "local-reader", "comparison": models.COMPARISON,
            "embeddings": c.get("analysis.models.embed") or "local-embed",
            "outside": c.get("analysis.models.outside") or "outside-reader"}[role]


def about(c, role: str, routes: dict[str, dict]) -> str:
    """The model a test is about and where it runs, so that a result for another one isn't taken for this one's. routes:
    the gateway's, as models.by_name has them. "" when the gateway has no such name."""
    if role == "names":
        return " ".join(str(c.get(f"anonymiser.name_model.{k}") or "") for k in ("kind", "gliner_model"))\
            + f" {logs.plain_address(str(c.get('anonymiser.name_model.url') or ''))}"
    if role == "sentiment":
        return " ".join(str(c.get(f"analysis.classifier.{k}") or "") for k in (
            "backend", "sentiment_model", "emotion_model", "formality_model")) + (
            f" on {device}" if (device := str(c.get("analysis.classifier.device") or "auto")) != "auto" else "")
    route = routes.get(alias(c, role))
    return f"{route.get('model')} {route.get('server')}" if route else ""


def about_key(conn, c) -> str:
    """about, for an outside model whose key was added in Settings (#8): another key is another one to test. "" for any other."""
    to, key = outside_key.target(conn, c), outside_key.kept(conn)
    return f"{to.mark} {to.model} {key['added'].isoformat()}" if key and to.kind != "env" else ""


def _not_sent(t: Test, e: Exception) -> None:
    """The door refused it."""
    said = str(e)
    t.add("answers", False, f"{said[:1].upper()}{said[1:]}." if isinstance(e, outbound.NotAllowed) else f"Nothing was sent: it {said}.")


def _added_key(t: Test, conn, c, job_id: int) -> None:
    """The steps for a key that was added in Settings: one invented sentence, sent once, and what came back."""
    to = outside_key.target(conn, c)
    llm, started = LLM(c, conn), time.monotonic()
    asked = [{"role": "user", "content": f'Answer with {{"ok": true}} as JSON. An invented sentence: {SAID}'}]
    try:
        outbound.send_test(conn, c, llm, job_id, asked, {"type": "object"}, made=to.mark)
    except (outbound.OverBudget, outbound.GateShut, outbound.NotAllowed) as e:
        _not_sent(t, e)
    except OddAnswer:
        t.add("answers", False, f"Something answered, but not as {to.name} does.")
    except ModelTooSlow:
        t.add("answers", False, f"{to.name} didn't answer in time.")
    except ModelServerDown:
        t.add("address", False, "The model gateway isn't answering. Check that its container runs: docker compose ps litellm")
    except LLMError as e:
        if e.status in (401, 403):
            t.add("key", False, f"{to.name} refused the key ({e.status}). Replace it, or check there what it may do.")
        if e.status == 429:
            t.add("answers", False, f"{to.name} refused the request because of a limit (429). Check the credit and the limits of the "
                                    "account there, or try again later.")
        if e.status in (400, 404):
            t.add("model", False, f"{to.name} refused the request for {to.model} ({e.status}). Check the name of the model.")
        if e.status is not None:
            t.add("answers", False, f"{to.name} had an error ({e.status}). Try again later.")
        if isinstance(e, ServiceFailed):  # a name stays as it is written
            t.add("address", False, f"{e}." if str(e).startswith(to.name) else f"{str(e)[:1].upper()}{str(e)[1:]}.")
        t.add("answers", True, f"{to.name} accepted the key and answered.")
        t.add("job", False, "The answer wasn't in the form that was asked for. Another model may do better.")
    finally:
        llm.http.close()
    t.add("answers", True, f"{to.name} accepted the key, and {to.model} answered in {_seconds(time.monotonic() - started)}.")


def _gateway_model(t: Test, conn, c, role: str, job_id: int, auto: bool) -> None:
    """The steps for a model behind the gateway."""
    name = alias(c, role)
    if auto and gate.gateway_place(c) != "lan":
        raise NotNow
    routes = _gateway(t, c)
    where = models.model_place(name)
    mine = [r for r in routes if r.get("alias") == name]
    if not mine:
        t.add("model", False, f"The model gateway has no model named {name}. Set one with {where}.")
    if auto and t.routes[name]["place"] != "lan":  # before its server is asked anything
        raise NotNow
    model = models.short(str(mine[0].get("model") or ""))
    if len(mine) > 1:
        t.add("model", None, f"The model gateway shares {name} between {len(mine)} models, and this tests only the one that "
                             "it picks.")
    else:
        _server(t, c, mine[0], model, where)
    _place(t, c, role, t.routes[name]["place"], _host(mine[0]))
    llm = LLM(c, conn if role == "outside" else None)  # only an outside model's tokens count towards anything
    try:
        if role == "embeddings":
            _embed(t, llm, model, where)
        else:
            llm.local_alias = name if role != "outside" else llm.local_alias
            _summary(t, conn, c, llm, role, model, where, job_id)
            if role != "outside":
                if auto and not _on_your_network(c, name):  # the summary can take minutes, and the route may have moved
                    t.add("context", None, "The model gateway no longer says that the model is on your own network, so "
                                           "this wasn't checked.")
                    return
                _context(t, c, llm, name, model, where, role, mine)
    finally:
        if role in AUTO and (t.there or name in llm.answered):
            health.found(conn, name)
        llm.http.close()


def _on_your_network(c, name: str) -> bool:
    """Whether the model gateway says now that a model is on your own network. False when that can't be told."""
    try:
        route = models.by_name(models.described(c, runs.read_routes(c, timeout=PROBE_SECONDS) or [])).get(name)
    except (httpx.HTTPError, ValueError):
        return False
    return bool(route) and route["place"] == "lan"


def _place(t: Test, c, role: str, place: str, host: str) -> None:
    """Whether the app treats the model as one on your network. place: as models.described has it."""
    if role == "outside":
        t.add("place", True, "It is treated as outside, so it only ever gets stand-ins.")
    elif place == "lan":
        t.add("place", True, "It runs on your own network.")
    elif place == "unknown":
        at, line = ((host, models.gateway_address(alias(c, role))) if gate.gateway_place(c) == "lan" else
                    ("the model gateway's address", models.setting_place("llm.base_url")))
        t.add("place", False, f"The app can't look up {at}, so it can't tell whether the model is on your network. "
                              + ("It reads stand-ins only until that is known. " if role == "reader" else "") + f"Check {line}.")
    else:
        why = models.REFUSED["gateway" if gate.gateway_outside(c) else place]
        t.add("place", role == "reader", f"{why}, so " + {
            "reader": "the model is treated as an outside one and reads stand-ins only.",
            "embeddings": "nothing is sent to the model, and questions and search by meaning are off.",
            "comparison": "no comparison uses the model."}[role])


def _gateway(t: Test, c) -> list[dict]:
    """The model gateway's address and key; its routes."""
    base = os.environ.get("LLM_BASE_URL") or str(c.get("llm.base_url") or "")
    routes, said = None, 200
    try:
        routes = runs.read_routes(c, timeout=PROBE_SECONDS)
    except httpx.HTTPStatusError as e:
        said = e.response.status_code
    except httpx.HTTPError:
        said = None
    except ValueError:  # an answer that isn't a list of models
        pass
    if said is None or said >= 500:
        t.add("address", False, f"The model gateway at {_host({'api_base': base})} isn't answering. Check that its "
                                "container runs: docker compose ps litellm")
    if said in (401, 403):
        t.add("key", False, "The model gateway refused its own key. Start it again, so it reads the current one: "
                            "docker compose restart litellm")
    if routes is None:
        t.add("address", False, f"The model gateway answered, but without its list of models ({said}). Its log says what "
                                "kind of error it was: docker compose logs litellm")
    t.routes = models.by_name(models.described(c, routes))
    return routes


def _server(t: Test, c, route: dict, model: str, where: str) -> None:
    """The model server behind a route, asked itself where it is the one the app knows or the bundled Ollama: its address,
    its key and whether it has the model. For another server these come out of the first request."""
    try:
        kind, url = runs.model_server(c)
    except ValueError as e:
        t.add("address", False, f"A setting is wrong: {e}.")
    own = models.on_bundled(route) and not models.same_server(url, route)  # the reader runs elsewhere (#397)
    if own:
        kind, url = "ollama", runs.BUNDLED_OLLAMA
    if kind == "none" or not url or not models.same_server(url, route):
        t.add("address", True, "The model gateway answers. It asks the model's own server.")
        return
    host, served, said = _host(route), None, 200
    try:
        served = {"kind": kind, "models": runs.bundled_models()} if own else runs.read_model_server(c)
    except httpx.HTTPStatusError as e:
        said = e.response.status_code
    except httpx.ReadTimeout:
        t.add("address", None, f"The model server at {host} is there, but took too long to say which models it has.")
        return
    except httpx.HTTPError:
        said = None
    except Exception:  # an answer that isn't a list of models
        pass
    if said is None or said >= 500:
        t.add("address", False, f"The model server at {host} isn't answering. Check that it runs, and "
                                f"{models.gateway_address(route['alias'])}.")
    t.add("address", True, f"The model server at {host} answers.")
    if said in (401, 403):
        t.add("key", False, "The model server refused the key. Put the one it expects in "
                            f"{models.key_place('model_server_api_key', route['alias'])}.")
    if served is None:
        t.add("model", None, "The model server doesn't say which models it has.")
        return
    keyed = kind != "ollama" and cfg.server_key(url)
    t.add("key", True, "It accepts the key." if keyed else "It asks for no key.")
    has = models._has(served, url, route, None if own else (c.get("llm.model_server.ids") or {}).get(route["alias"]))
    if has:
        t.add("model", True, f"It has {model}.")
    elif kind == "ollama":
        if url == runs.BUNDLED_OLLAMA and route["alias"] in model_download.in_use(c):
            t.add("model", False, f"It doesn't have {model} yet. The worker downloads it by itself, and the Status page shows how "
                                  "far it is. Test it again once it is there.")
        t.missing = ModelMissing(alias=route["alias"], model=model)
        t.add("model", False, f"It doesn't have {model}. " + models.get_it(
            models.BUNDLED if url == runs.BUNDLED_OLLAMA else kind, model))
    else:
        t.unlisted = True
        t.add("model", None, f"It doesn't list {model}, though a server may answer to other names than it lists.")


def _host(route: dict) -> str:
    """The host and port of a route's address, without a name and password in it, as this is kept and shown."""
    try:
        return urlparse(logs.plain_address(str(route.get("api_base") or ""))).netloc or "the address it is given"
    except ValueError:  # such as an IPv6 address with a bracket missing
        return "the address it is given"


def _refused(t: Test, e: LLMError, model: str, where: str, role: str, name: str) -> None:
    """A request that got no answer to use: which step that is, and what to change."""
    # Too slow, or out of memory: it has the model. A refused key or a limit says nothing of that.
    t.there = not (isinstance(e, ModelServerDown) or e.status in (401, 403, 404, 429) or (t.unlisted and e.status == 400))
    if isinstance(e, ModelTooSlow):
        t.add("answers", False, f"{str(e)[:1].upper()}{str(e)[1:]}. A smaller model answers sooner, or allow more time.")
    if isinstance(e, ModelMissing):
        t.missing = e
        t.add("model", False, f"{models.NOT_THERE} {models.get_it(models._kind(t.routes[name], ''), model)}")
    if isinstance(e, ModelServerDown):
        t.add("address", False, "The model gateway couldn't reach the model's server. Check that it runs, and "
                                f"{models.gateway_address(name)}.")
    if e.status in (401, 403):
        secret = "outside_model_api_key" if role == "outside" else "model_server_api_key"
        t.add("key", False, f"The key was refused. Put the right one in {models.key_place(secret, name)}.")
    if isinstance(e, PromptTooLong):
        t.add("context", False, "Even a short conversation didn't fit the context of the model on its server. Give it more.")
    if e.status == 404 or (t.unlisted and e.status == 400):
        t.add("answers", False, f"The server has no model named {model}. Check the name in {where}.")
    if e.status == 429:
        t.add("answers", False, "The server refused the request because of a limit (429). Try again later, or check the "
                                "limits of the account there.")
    t.add("answers", False, f"The server refused the request ({e.status}). Its own log says why.")


def _odd(t: Test) -> None:
    t.add("answers", False, "Something answers at the address, but not as a model server does. Check the address.")


def _summary(t: Test, conn, c, llm, role: str, model: str, where: str, job_id: int) -> None:
    """A small request like the real job's: a summary of an invented conversation, checked against the same schema."""
    from .analysis.llm_jobs import fill, load_prompt, SCHEMAS
    _version, template = load_prompt("session_summary")
    asked = [{"role": "system", "content": fill(template, owner="Person A")}, {"role": "user", "content": CHAT}]
    started = time.monotonic()
    try:
        if role == "outside":
            got = outbound.send_test(conn, c, llm, job_id, asked, SCHEMAS["session_summary"])
        else:
            got = llm.complete_json(JOB, asked, SCHEMAS["session_summary"], with_names=False)  # an invented chat
    except (outbound.OverBudget, outbound.GateShut, outbound.NotAllowed) as e:
        _not_sent(t, e)
    except OddAnswer:
        _odd(t)
    except LLMError as e:
        if e.status is not None or isinstance(e, (ModelServerDown, ModelTooSlow)):
            _refused(t, e, model, where, role, alias(c, role))
        t.add("answers", True, "It answers.")
        t.add("job", False, "It answered twice, but not in the form a summary needs. " + (
            "Another model may do better." if llm.json_schema or role == "outside" else
            f"Set {models.setting_place('llm.json_schema')} to true if the server supports structured output, or try "
            "another model."))
    t.add("answers", True, f"It answered in {_seconds(time.monotonic() - started)}.")
    if not str(got.get("summary") or "").strip():
        t.add("job", False, "It answered in the right form, but with an empty summary. Another model may do better.")
    t.add("job", True, "It wrote a summary of an invented conversation" + (
        ", with structured output." if llm.json_schema and role != "outside" else "."))


def _embed(t: Test, llm, model: str, where: str) -> None:
    """An invented sentence as numbers, as many as the search index holds."""
    started = time.monotonic()
    try:
        got = llm.embed([SAID])
    except OddAnswer:
        _odd(t)
    except LLMError as e:
        _refused(t, e, model, where, "embeddings", llm.embed_alias)
    t.add("answers", True, f"It answered in {_seconds(time.monotonic() - started)}.")
    size = len(got[0]) if got else 0
    if size != DIMENSIONS:
        t.add("job", False, f"Its answer has {size:,} dimensions, and the search index needs {DIMENSIONS:,}. Name another "
                            f"embedding model with {where}.")
    if not any(got[0]):
        t.add("job", False, "Its answer is all zeros, so it can't tell one text from another. Try another embedding model.")
    t.add("job", True, f"Its answer has the {DIMENSIONS:,} dimensions the search index needs.")


def _context(t: Test, c, llm, name: str, model: str, where: str, role: str, mine: list[dict]) -> None:
    """Whether a request as long as the app may send fits. A server that says how much it takes is believed, and the
    jobs then send no more than that, so it only has to be enough for them. Another, such as Ollama, cuts a longer
    request without a word, so it gets one that long and says how much it read. mine: the model's routes; only the server
    the app knows (llm.model_server) is asked how much it takes, and only about a model of its own."""
    needed = int(c.get("analysis.context_tokens") or 0) or DEFAULT_CONTEXT_TOKENS
    fix = (f"Give the model a context of {needed:,} tokens on its server, or set "
           f"{models.setting_place('analysis.context_tokens')} to what it has, so that the app sends less.")
    _kind, url = runs.model_server(c)
    if all(models.same_server(url, r) for r in mine) and (has := llm.reported_context(name)) is not None:
        if has < LEAST_CONTEXT:
            t.add("context", False, f"It takes {has:,} tokens at once, and the jobs need at least {LEAST_CONTEXT:,}. Give the "
                                    "model a larger context on its server.")
        t.add("context", True, f"It takes {has:,} tokens at once, which is enough, and the app sends no more than that.")
        return
    words = int(needed * FULL)
    started = time.monotonic()  # the first words differ each time, so nothing is answered from the server's cache
    try:
        _text, usage = llm.chat(name, [{"role": "user", "content": f"{time.time_ns()}" + " the" * words}],
                                json_mode=False, max_tokens=4, with_names=False)
    except ModelTooSlow as e:
        t.add("context", False, f"A request of {words:,} words was too slow: {e}. A smaller model reads faster, or allow "
                                "more time.")
    except ModelServerDown as e:
        _refused(t, e, model, where, role, name)
    except OddAnswer:
        usage = None
    except LLMError as e:
        t.add("context", False, f"It couldn't read a request of {words:,} words{f' ({e.status})' if e.status else ''}. {fix}")
    read = int((usage or {}).get("prompt_tokens") or 0)
    if not read:
        t.add("context", None, "The server doesn't say how much of a long request it read, so this couldn't be checked.")
        return
    if read < words * READ:
        t.add("context", False, f"It read only {read:,} tokens of a request of {words:,}, so long conversations would be "
                                f"cut without a word. {fix}")
    t.add("context", True, f"It read a request of {read:,} tokens in {_seconds(time.monotonic() - started)}.")


def _names(t: Test, c) -> None:
    """The name model's service, asked for the names in an invented sentence."""
    detector = names.for_anonymiser(c)
    if detector is None:
        t.add("address", False, "No name model is set up.")
    said = detector.health()
    if not said.get("ok"):
        t.add("address", False, "Its service isn't answering, or has no model loaded yet. Check it with "
                                "docker compose --profile names logs names")
    t.add("address", True, "Its service answers, with a model loaded.")
    if (place := gate.address_place(detector.url)) != "lan":
        t.add("place", False, "Its address is outside your network, so no text is sent to it. Run it on your own network."
              if place == "outside" else "Its address can't be looked up now, so no text is sent to it. Try again in a while.")
    t.add("place", True, "It runs on your own network.")
    text = "Maria Lopez and Daniel Weber are coming to dinner on Friday."
    try:
        found = detector.find([text])[0]
    except names.NameModelUnavailable:
        t.add("answers", False, "Its service answered, but the model didn't. Its log says why: docker compose --profile "
                                "names logs names")
    t.add("answers", True, "The model answers.")
    got = [any(s < text.index(n) + len(n) and e > text.index(n) for s, e, _p in found) for n in ("Maria", "Daniel")]
    if not all(got):
        t.add("job", False, f"It found {sum(got)} of 2 invented names. Train it again, or measure it on your own chats "
                            "before you rely on it.")
    t.add("job", True, "It found both invented names. Only the measurement on your own chats says how many it misses.")


def _mood(t: Test, c) -> None:
    """The small models that score messages, on two invented ones."""
    from .analysis import classifier
    try:
        scorer = classifier.get_classifier(c)
        good, bad = scorer.score(["What a lovely day, thank you so much!", "That was awful, I am really upset."])
    except classifier.CannotUse as e:
        t.add("answers", False, str(e))
    except Exception as e:
        t.add("answers", False, f"The models couldn't be loaded or used ({type(e).__name__}). The worker's log says more: "
                                "docker compose logs worker")
    if c.get("analysis.classifier.backend") == "transformers" and isinstance(scorer, classifier.LexiconClassifier):
        t.add("job", False, "The worker's image has no PyTorch or transformers, so it scores with a short word list instead of "
                            "the model. Use the GPU image for the worker, or set "
                            f"{models.setting_place('analysis.classifier.backend')} to lexicon if you want the word list.")
    t.add("answers", True, "The models are loaded, and answer.")
    if not good["sentiment"] > bad["sentiment"]:
        t.add("job", False, "It didn't score a glad message above an upset one. Try another mood model.")
    t.add("job", True, "It scored a glad message above an upset one.")


def _seconds(s: float) -> str:
    return "under a second" if s < 1 else f"{s:,.0f} second{'s' if round(s) != 1 else ''}"


# ---------------------------------------------------------------- asking for a test, and its result

def ask(conn, role: str, auto: bool = False) -> int:
    """Queue a test of one role; the job's id. auto: the worker queues it by itself."""
    return jobs.enqueue(conn, JOB, {"role": role, **({"auto": True} if auto else {})}, priority=PRIORITY)


def handle(conn, c, job_id: int, scope: dict) -> dict:
    """The worker's part: run the test and keep its result. One that nobody asked for may have waited since after_change
    queued it, so the hours and the model's place are checked again. When it may not run it ends without a result, and
    after_change queues it again once it may."""
    role, auto = scope["role"], bool(scope.get("auto"))
    try:
        if auto and not rebuild.in_llm_hours(c):
            raise NotNow
        got = run(conn, c, role, job_id, auto)
    except NotNow:
        return {"role": role, "skipped": "an automatic test may not run now"}
    cfg.set_state(conn, KEY, {**results(conn), role: got})
    return {"role": role, "ok": got["ok"], "steps": len(got["steps"])}


def results(conn) -> dict[str, dict]:
    return cfg.get_state(conn, KEY) or {}


def running(conn) -> set[str]:
    """The roles whose test waits or runs now."""
    return {r[0] for r in conn.execute(
        "SELECT scope->>'role' FROM jobs WHERE type = %s AND status IN ('pending', 'running')", (JOB,)).fetchall()}


def after_change(conn, c) -> None:
    """The worker's part, once a minute, after models.record: test the reading and the search model by itself when it
    hasn't yet, when the model or its address changed, once more when one that was missing has been added, and every
    RETRY_SECONDS while nothing answered at its address or a server without a list doesn't have the model, as when the model server starts later than the worker, or the
    gateway didn't say which model it is. Never at an address outside your network, and not outside the hours model jobs
    may run; handle checks both again. Nor while the bundled Ollama hasn't downloaded the model yet: the worker does that by
    itself (model_download), and Status says so."""
    if not rebuild.in_llm_hours(c):
        return
    done, routes = results(conn), models.recorded(conn)
    wanted = []
    for role in AUTO:
        if role == "embeddings" and not c.get("analysis.embeddings", True):
            continue
        route = routes.get(alias(c, role)) or {}
        if route.get("place") != "lan" or route.get("bundled") and route.get("has") is False:
            continue
        last = done.get(role) or {}
        wrong = next((s["key"] for s in last.get("steps") or [] if s["ok"] is False), "")
        late = time.time() - last.get("at", 0) > RETRY_SECONDS
        # No list says when it is there, and the jobs that would find out may all wait for the extra check, which needs it
        unseen = route.get("has") is not False and (wrong == "model" or health.missing(conn, alias(c, role)) is not None)
        if late if not last.get("of") else (last["of"] != about(c, role, routes) or (wrong == "address" and late)
                                            or (wrong == "model" and route.get("has") is True) or (unseen and late)):
            wanted.append(role)
    busy = running(conn) if wanted else set()
    for role in wanted:
        if role not in busy:
            ask(conn, role, auto=True)


def failure(result: dict | None) -> str:
    """What the step that failed said, or ""."""
    return next((s["text"] for s in (result or {}).get("steps") or [] if s["ok"] is False), "")
