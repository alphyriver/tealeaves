"""Token budget (#81): counting tokens, the context size a server reports, the budget of a call, the packing helpers,
and every LLM job staying inside its budget: session summaries, open loops with Chinese text, and profiles with
200 long summaries in a 16k and a 64k window. A prompt over budget is never sent.

The job tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from test_cov_llm_jobs import FakeLLM, LUNCH, SmallLLM, _cfg, _ctx, _seed, _summarise

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
CHINESE = "我们星期六去市场然后一起吃午饭好吗那里真的很不错吃完还可以沿着河边散步" * 3


# ---------------------------------------------------------------- counting and the window

@pytest.mark.parametrize("sample", json.loads((Path(__file__).parent / "token_samples.json").read_text())["samples"],
                         ids=lambda s: s["name"])
def test_the_estimate_is_never_below_the_real_number_and_not_far_above(sample):
    """The samples are transcripts as a model reads them, with their numbers of tokens by two real tokenizers, which can
    differ a lot themselves: never below the first, and at most a budget's margin below the second (#485)."""
    from tealeaves.analysis.budget import MARGIN
    from tealeaves.llm import estimate_tokens
    n, (first, second) = estimate_tokens("\n".join(sample["lines"])), sample["tokens"]
    assert first <= n <= 1.3 * first and n >= (1 - MARGIN) * second


def test_the_samples_are_written_as_transcripts_are():
    from datetime import datetime, timezone
    from tealeaves.analysis import llm_jobs
    from tealeaves.config import DEFAULTS, Config
    at = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    ctx = SimpleNamespace(me_name="Alex", tz=timezone.utc, c=Config(DEFAULTS | {"anonymiser": {"dates": "absolute"}}))
    line = llm_jobs.transcript(ctx, [(1, at, 1, False, "I got the keys today!! It's really ours now", "Mei Ling Tan", None)], at)
    samples = {s["name"]: s["lines"] for s in json.loads((Path(__file__).parent / "token_samples.json").read_text())["samples"]}
    assert samples["English, with dates"][0] == f"#1 {line}"


def test_estimate_counts_digits_signs_and_chinese_each_and_letters_by_three():
    from tealeaves.llm import estimate_tokens
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcdef") == 2 and estimate_tokens("abcdefg") == 3
    assert estimate_tokens("wrk tmr") == 4 and estimate_tokens("你 好 吗") == 5 and estimate_tokens("მე") == 4
    assert estimate_tokens("你好吗") == 3 and estimate_tokens("한국어") == 3
    assert estimate_tokens("a\nb") == 3  # the line's end is one too
    assert estimate_tokens("#12 [Day 14 Tue 10:00] ") == 16 and estimate_tokens("Ana: ok") == 3
    assert estimate_tokens(CHINESE) == len(CHINESE)


def _llm(monkeypatch, tmp_path, server="openai", url="http://gpu:8080/v1", routes=None, **analysis):
    from tealeaves import config as cfg
    from tealeaves import llm as llm_mod
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    calls = []

    def answer(method):
        def call(address, **kw):
            calls.append((method, address, kw.get("json")))
            for path, reply in (routes or {}).items():
                if address.endswith(path):
                    if isinstance(reply, Exception):
                        raise reply
                    return httpx.Response(200, json=reply, request=httpx.Request(method, address))
            return httpx.Response(404, json={}, request=httpx.Request(method, address))
        return call
    monkeypatch.setattr(llm_mod.httpx, "get", answer("GET"))
    monkeypatch.setattr(llm_mod.httpx, "post", answer("POST"))
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": {"model_server": {"kind": server, "url": url}},
                                                  "analysis": analysis}))
    client = llm_mod.LLM(c)
    client.server_calls = calls
    return client


def test_context_from_the_servers_props(monkeypatch, tmp_path):
    llm = _llm(monkeypatch, tmp_path, routes={"/props": {"default_generation_settings": {"n_ctx": 65536}}})
    assert llm.context_tokens() == 65536 and llm.context_tokens() == 65536
    assert [c[1] for c in llm.server_calls if "gpu" in c[1]] == ["http://gpu:8080/props"]  # asked once, then kept
    assert llm.context_tokens("outside") == 200_000
    llm = _llm(monkeypatch, tmp_path, url="http://gpu:8080", routes={"/props": {"n_ctx": 32768}})
    assert llm.context_tokens() == 32768


def test_context_from_the_model_list_then_the_setting(monkeypatch, tmp_path):
    models = {"data": [{"id": "local-reader", "status": {"preset": "model = a.gguf\nctx-size = 40960\nnope"}},
                       {"id": "b", "context_length": 24576}, {"id": "c", "status": "loaded"}]}
    llm = _llm(monkeypatch, tmp_path, routes={"/props": {"n_ctx": "lots"}, "/v1/models": models})
    assert llm.context_tokens() == 40960  # the reader's own entry, not the smallest (#187)
    assert llm.context_tokens(model="b") == 24576 and llm.context_tokens(model="c") == 16384
    assert llm.context_tokens(model="nobody") == 16384  # not listed: the setting or 16,384, never another model's
    assert _llm(monkeypatch, tmp_path, routes={"/v1/models": {"data": []}}, context_tokens=8192).context_tokens() == 8192
    # two parallel slots share the KV cache, so each request gets half (#90)
    split = {"data": [{"id": "a", "status": {"preset": "ctx-size = 131072\nparallel = 2"}}]}
    assert _llm(monkeypatch, tmp_path, routes={"/v1/models": split}).context_tokens() == 65536
    split = {"data": [{"id": "a", "status": {"preset": "ctx-size = 65536\nnp = 4"}}]}
    assert _llm(monkeypatch, tmp_path, routes={"/v1/models": split}).context_tokens() == 16384
    assert _llm(monkeypatch, tmp_path).context_tokens() == 16384
    assert _llm(monkeypatch, tmp_path, routes={"/v1/models": ["odd"]}).context_tokens() == 16384
    ollama = _llm(monkeypatch, tmp_path, server="ollama", url="http://ollama:11434", context_tokens=4096)
    assert ollama.context_tokens() == 4096 and ollama.server_calls == []
    broken = _llm(monkeypatch, tmp_path, server="weird")
    assert broken.context_tokens() == 16384 and broken.count_tokens("abc") == 1


def test_context_on_a_shared_router_is_the_jobs_own_model(monkeypatch, tmp_path):
    """#187: a llama-server router (role router, n_ctx 0) lists other apps' presets too, such as a 2,048 embedder.
    Each alias gets the window of the preset LiteLLM routes it to."""
    router = {"/props": {"role": "router", "default_generation_settings": {"n_ctx": 0}},
              "/v1/models": {"data": [
                  {"id": "other-app-embed", "status": {"preset": "ctx-size = 2048"}},
                  {"id": "other-app-chat", "status": {"preset": "ctx-size = 8192"}},
                  {"id": "tealeaves-reader", "status": {"value": "loaded", "preset": "ctx-size = 16384"}},
                  {"id": "tealeaves-reader-alt", "status": {"preset": "ctx-size = 131072\nparallel = 2"}}]},
              "/model/info": {"data": [
                  {"model_name": "local-reader", "litellm_params": {"model": "openai/tealeaves-reader"}},
                  {"model_name": "local-reader-alt", "litellm_params": {"model": "openai/tealeaves-reader-alt"}},
                  {"model_name": "outside-reader", "litellm_params": {"model": "anthropic/claude"}}]}}
    llm = _llm(monkeypatch, tmp_path, routes=router)
    assert llm.server_id("local-reader") == "tealeaves-reader"
    assert llm.context_tokens() == 16384 and llm.context_tokens(model="local-reader-alt") == 65536
    assert llm.context_tokens() == 16384  # kept per model
    assert sum(1 for c in llm.server_calls if c[1].endswith("/model/info")) == 1  # LiteLLM asked once
    # an alias LiteLLM doesn't know, on a router of many: the setting, not another app's preset
    assert _llm(monkeypatch, tmp_path, routes={k: v for k, v in router.items() if k != "/model/info"},
                context_tokens=12000).context_tokens() == 12000
    # the setting names the server's id when LiteLLM can't
    from tealeaves import config as cfg
    named = _llm(monkeypatch, tmp_path, routes={k: v for k, v in router.items() if k != "/model/info"})
    named.c = cfg.Config(cfg._deep_merge(named.c.data, {"llm": {"model_server": {
        "ids": {"local-reader": "tealeaves-reader-alt"}}}}))
    assert named.server_id("local-reader") == "tealeaves-reader-alt" and named.context_tokens() == 65536
    # one model on a plain server, listed under another name: that model's window
    one = {"/v1/models": {"data": [{"id": "qwen.gguf", "context_length": 32768}]}}
    assert _llm(monkeypatch, tmp_path, routes=one).context_tokens() == 32768


def test_budget_over_two_models_is_the_smaller_window(monkeypatch, tmp_path):
    from tealeaves.analysis import budget as tb
    models = {"/v1/models": {"data": [{"id": "local-reader", "context_length": 32768},
                                      {"id": "local-reader-alt", "context_length": 8192}]}}
    llm = _llm(monkeypatch, tmp_path, routes=models)
    assert tb.Budget(llm, "local", "session_summary", "s", models=("local-reader", "local-reader-alt")).context == 8192
    assert tb.Budget(llm, "local", "session_summary", "s").context == 32768


@pytest.mark.usefixtures("server_here")
def test_tokens_from_the_servers_tokenizer_else_the_estimate(monkeypatch, tmp_path):
    llm = _llm(monkeypatch, tmp_path, routes={"/tokenize": {"tokens": [1, 2, 3, 4, 5]}})
    assert llm.count_tokens("hello there") == 5
    assert llm.server_calls[-1] == ("POST", "http://gpu:8080/tokenize",
                                    {"content": "hello there", "model": "local-reader"})
    assert llm.count_tokens("a" * 300, "outside") == 100  # the outside model: estimated
    down = _llm(monkeypatch, tmp_path, routes={"/tokenize": httpx.ConnectError("no")})
    assert down.count_tokens("abcdef") == 2 and down.count_tokens("abcdef") == 2
    assert len([c for c in down.server_calls if c[1].endswith("/tokenize")]) == 1  # then estimated for a while
    missing = _llm(monkeypatch, tmp_path)  # every path 404s: no /tokenize on this server
    assert missing.count_tokens("abcdef") == 2 and missing._tokenize is False
    assert _llm(monkeypatch, tmp_path, server="none", url="").count_tokens("abc") == 1


def _router(monkeypatch, tmp_path, answers):
    """A router-mode llama-server (#186): /tokenize answers 400 without a model and counts with the named model's
    tokenizer, here one token per character for the reader and one per two for the alt model."""
    from tealeaves import llm as llm_mod
    llm = _llm(monkeypatch, tmp_path, routes={"/model/info": {"data": [
        {"model_name": "local-reader", "litellm_params": {"model": "openai/tealeaves-reader"}},
        {"model_name": "local-reader-alt", "litellm_params": {"model": "openai/tealeaves-reader-alt"}}]}})
    asked = []

    def post(address, json=None, **kw):
        asked.append(json)
        req = httpx.Request("POST", address)
        if answers:
            return answers.pop(0)
        if "model" not in json:
            return httpx.Response(400, json={"error": {"code": 400, "message": "model name is missing from the request"}},
                                  request=req)
        per = {"tealeaves-reader": 1, "tealeaves-reader-alt": 2}[json["model"]]
        return httpx.Response(200, json={"tokens": list(range(len(json["content"]) // per))}, request=req)
    monkeypatch.setattr(llm_mod.httpx, "post", post)
    return llm, asked


@pytest.mark.usefixtures("server_here")
def test_a_router_counts_with_the_jobs_own_model(monkeypatch, tmp_path):
    llm, asked = _router(monkeypatch, tmp_path, [])
    assert llm.count_tokens("a" * 30) == 30  # the reader's tokenizer, not the estimate of 10
    assert llm.count_tokens("a" * 30, model="local-reader-alt") == 15
    assert [a["model"] for a in asked] == ["tealeaves-reader", "tealeaves-reader-alt"]
    from tealeaves.analysis import budget as tb
    both = tb.Budget(llm, "local", "session_summary", "s" * 40, models=("local-reader-alt", "local-reader"))
    assert both.system == 20 and asked[-1]["model"] == "tealeaves-reader-alt"  # the first model counts


@pytest.mark.usefixtures("server_here")
def test_a_failed_count_is_estimated_for_a_while_then_asked_again(monkeypatch, tmp_path):
    from tealeaves import llm as llm_mod
    now = [1000.0]
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: now[0])
    bad = httpx.Response(500, json={}, request=httpx.Request("POST", "http://gpu:8080/tokenize"))
    llm, asked = _router(monkeypatch, tmp_path, [bad])
    assert llm.count_tokens("a" * 30) == 10 and len(asked) == 1  # the server failed: the estimate
    assert llm.count_tokens("a" * 30) == 10 and len(asked) == 1  # still estimating, not asked again
    now[0] += llm_mod.TOKENIZE_RETRY_SECONDS
    assert llm.count_tokens("a" * 30) == 30 and len(asked) == 2  # a minute on: exact again
    assert llm._tokenize is True


def _sleeping(monkeypatch, tmp_path, wakes, says=None):
    """A model server on a clock of its own whose model is loaded again after `wakes` seconds. Until then a count waits, or
    is answered at once with what it says. Returns the client, the clock, and how long each count was given."""
    from tealeaves import llm as llm_mod
    llm, _ = _router(monkeypatch, tmp_path, [])
    monkeypatch.setattr(llm_mod, "_NEVER_WOKE", set())
    now, given = [1000.0], []
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    ready = now[0] + wakes

    def post(address, json=None, timeout=None, **kw):
        given.append((timeout.connect, timeout.read))
        req = httpx.Request("POST", address)
        if now[0] < ready and says:
            return httpx.Response(says, json={"error": {"message": "Loading model"}}, request=req)
        if now[0] + timeout.read < ready:
            now[0] += timeout.read
            raise httpx.ReadTimeout("slow", request=req)
        now[0] = max(now[0], ready)
        return httpx.Response(200, json={"tokens": list(range(len(json["content"])))}, request=req)
    monkeypatch.setattr(llm_mod.httpx, "post", post)
    return llm, now, given


@pytest.mark.usefixtures("server_here")
@pytest.mark.parametrize("says", [None, 503])
def test_a_server_that_wakes_its_model_gets_the_time_for_it(monkeypatch, tmp_path, says):
    llm, now, given = _sleeping(monkeypatch, tmp_path, 23, says)
    assert llm.count_tokens("a" * 30) == 30 and 1023 <= now[0] < 1026   # counted, not estimated at 10
    assert given[0] == (10, 120)   # a server that is down takes no connection, and is noticed as soon as before


@pytest.mark.usefixtures("server_here")
def test_a_server_that_was_down_still_gets_the_time_to_load(monkeypatch, tmp_path):
    from tealeaves import llm as llm_mod
    llm, now, given = _sleeping(monkeypatch, tmp_path, 83)
    slow = llm_mod.httpx.post

    def down(address, **kw):
        raise httpx.ConnectError("refused", request=httpx.Request("POST", address))
    monkeypatch.setattr(llm_mod.httpx, "post", down)
    assert llm.count_tokens("a" * 30) == 10 and now[0] == 1000
    monkeypatch.setattr(llm_mod.httpx, "post", slow)
    now[0] += llm_mod.TOKENIZE_RETRY_SECONDS
    assert llm.count_tokens("a" * 30) == 30 and now[0] == 1083 and given == [(10, 120)]


@pytest.mark.usefixtures("server_here")
@pytest.mark.parametrize("says", [None, 503])
def test_a_server_that_doesnt_wake_is_waited_for_only_once(monkeypatch, tmp_path, says):
    from tealeaves import llm as llm_mod
    llm, now, given = _sleeping(monkeypatch, tmp_path, 300, says)
    assert llm.count_tokens("a" * 30) == 10 and 1115 <= now[0] <= 1121
    given.clear()
    other = llm_mod.LLM(llm.c)   # the next job's own client doesn't wait as long either
    assert other.count_tokens("a" * 30) == 10 and given[0] == (10, 10)
    given.clear()
    now[0] += llm_mod.TOKENIZE_RETRY_SECONDS
    before = now[0]
    assert llm.count_tokens("a" * 30) == 10 and now[0] <= before + 10 and given[0] == (10, 10)
    now[0] = 1400.0
    assert llm.count_tokens("a" * 30) == 30 and llm.count_tokens("a" * 40) == 40   # awake
    assert given[-1] == (10, 120)   # and the next time it falls asleep, it is waited for again


@pytest.mark.usefixtures("server_here")
@pytest.mark.parametrize("says", [{"text": "<h1>503 Service Temporarily Unavailable</h1>"}, {"json": {"message": "no server is available"}},
                                  {"json": {"error": "upstream downloading maintenance page"}}, {"json": {"error": {"message": "error loading model: no such file"}}}])
def test_a_proxy_without_its_model_server_isnt_waited_for(monkeypatch, tmp_path, says):
    """Its 503 isn't the model server's own, which says that it is loading (#511)."""
    from tealeaves import llm as llm_mod
    llm, now, _ = _sleeping(monkeypatch, tmp_path, 0)
    asked = []
    monkeypatch.setattr(llm_mod.httpx, "post", lambda address, **kw: asked.append(address) or httpx.Response(
        503, request=httpx.Request("POST", address), **says))
    assert llm.count_tokens("a" * 30) == 10 and now[0] == 1000 and len(asked) == 1
    assert llm_mod._NEVER_WOKE == set()   # and it gets its time to load once it is back


# ---------------------------------------------------------------- the budget and packing

class CharLLM:
    """One token per character, with a set window."""

    def __init__(self, context):
        self.context = context

    def context_tokens(self, route="local"):
        return self.context

    def count_tokens(self, text, route="local"):
        return len(text)


def test_budget_leaves_room_for_the_system_prompt_answer_and_margin():
    from tealeaves.analysis import budget
    b = budget.Budget(CharLLM(10_000), "local", "open_loops", "s" * 500)
    assert b.tokens == 10_000 - 500 - 2048 - 1000 - 64
    assert b.check("x" * b.tokens) == b.tokens
    with pytest.raises(budget.PromptTooLong, match="it was not sent"):
        b.check("x" * (b.tokens + 1))
    tiny = budget.Budget(CharLLM(1000), "local", "person_labels", "")
    with pytest.raises(budget.PromptTooLong, match="only 0 fit"):
        tiny.check("")
    assert budget.Budget(CharLLM(5000), "local", "something_else", "").answer == budget.DEFAULT_ANSWER
    plain = budget.Budget(object(), "outside", "open_loops", "abc")  # a client that can't count: the defaults
    assert plain.context == 200_000 and plain.system == 1


def test_keep_ends_newest_pack_and_shorten():
    from tealeaves.analysis import budget
    b = budget.Budget(CharLLM(3200), "local", "open_loops", "")  # 3200 - 2048 - 320 - 64 = 768
    items = [f"{i:03d}" + "x" * 46 for i in range(40)]      # 50 characters each
    join = "\n".join
    kept, text = budget.keep_ends(items, join, b)
    assert len(text) <= 768 and kept[0] is items[0] and kept[-1] is items[-1] and len(kept) == 14
    assert budget.keep_ends(items[:3], join, b) == (items[:3], join(items[:3]))
    huge = ["y" * 1000] * 5
    assert budget.keep_ends(huge, join, b)[0] == [huge[0], huge[-1]]  # nothing fits: the two ends, to shorten
    new, text = budget.keep_newest(items, join, b, floor=5)
    assert new == items[-15:] and len(text) <= 768
    assert budget.keep_newest(items, join, b, floor=20) is None
    assert budget.keep_newest(items[:2], join, b) == (items[:2], join(items[:2]))
    assert budget.keep_newest(huge, join, b) == ([], "")
    chunks = budget.pack(items, b, sep="\n")
    assert [i for c in chunks for i in c] == list(range(40)) and all(len(join(items[i] for i in c)) <= 768 for c in chunks)
    assert budget.pack(["z" * 900, "a"], b) == [[0], [1]]  # too long alone: its own chunk, to shorten
    cut = budget.shorten("w" * 2000, b)
    assert len(cut) == 768 and cut.endswith(" […]") and budget.shorten("ok", b) == "ok"


# ---------------------------------------------------------------- the jobs

def _within(ctx, job, calls, kind=None):
    from tealeaves.analysis import budget
    for call in calls:
        room = budget.Budget(ctx.llm, "local", kind or job, call["messages"][0]["content"]).tokens
        assert budget.estimate_tokens(call["messages"][1]["content"]) <= room


@needs_db
def test_a_long_conversation_keeps_its_ends_and_says_so(conn):
    chat_id, pid = _seed(conn, sessions=1, body_me=LUNCH * 6, body_them=CHINESE)
    ctx, res = _summarise(conn, chat_id, llm=SmallLLM(2300))
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'summary'").fetchone()[0]
    assert ref["read"] == {"original": 4, "selected": 4, "sent": len(ref["message_ids"])} and len(ref["message_ids"]) < 4
    assert res["fit"] == "1 of 1 conversations read in part"
    _within(ctx, "session_summary", ctx.llm.calls)


@needs_db
def test_open_loops_chunks_fit_with_chinese_text(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=6, body_me=CHINESE, body_them=CHINESE)
    _summarise(conn, chat_id)
    ctx = _ctx(conn, llm=SmallLLM(4200))
    res = llm_jobs.job_open_loops(ctx, {"person_id": pid})
    calls = [c for c in ctx.llm.calls if c["job_type"] == "open_loops"]
    assert len(calls) >= 2 and res["fit"].startswith(f"{len(calls)} calls")
    _within(ctx, "open_loops", calls)
    seen = set().union(*(set(re.findall(r"=== (S\d+)", c["messages"][1]["content"])) for c in calls))
    assert seen == {f"S{i}" for i in range(1, 7)}  # every conversation read
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'open_loop' LIMIT 1").fetchone()[0]
    assert ref["fit"]["chunks"] == len(calls)
    tight = _ctx(conn, llm=SmallLLM(3000))  # a conversation too long for one call keeps its ends
    assert "read in part" in llm_jobs.job_open_loops(tight, {"person_id": pid})["fit"]
    _within(tight, "open_loops", [c for c in tight.llm.calls if c["job_type"] == "open_loops"])


class NotesLLM(SmallLLM):
    """Writes period notes when asked for them, citing the first session reference it was given."""

    def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
        if "notes" in schema.get("required", []):
            self.calls.append({"job_type": "period_notes", "route": route, "messages": messages})
            refs = re.findall(r"\bS\d+\b", messages[1]["content"])
            return {"notes": [{"text": "They plan weekends together.", "refs": refs[:2]},
                              {"text": "  ", "refs": []}, {"text": "Short replies.", "refs": []}]}
        return super().complete_json(job_type, messages, schema, route, gate)


def _long_history(conn, sessions=200):
    long_summary = {"session_summary": lambda user: {
        "summary": "They talked about plans: " + LUNCH * 3, "topics": ["plans"], "mood": "warm"}}
    chat_id, pid = _seed(conn, sessions=sessions)
    _summarise(conn, chat_id, llm=FakeLLM(long_summary))
    return pid


@needs_db
def test_a_profile_of_200_long_summaries_fits_16k_and_64k(conn):
    from tealeaves.analysis import llm_jobs
    pid = _long_history(conn)
    c = _cfg(analysis__label_window_days=1000)
    small, big = _ctx(conn, llm=NotesLLM(16_384), c=c), _ctx(conn, llm=NotesLLM(65_536), c=c)
    res_small = llm_jobs.job_person_labels(small, {"person_id": pid})
    res_big = llm_jobs.job_person_labels(big, {"person_id": pid})
    for ctx in (small, big):
        _within(ctx, "person_labels", [x for x in ctx.llm.calls if x["job_type"] == "person_labels"])
        _within(ctx, "person_labels", [x for x in ctx.llm.calls if x["job_type"] == "period_notes"], "period_notes")
    fits = [r[0]["fit"] for r in conn.execute(
        "SELECT input_ref FROM findings WHERE kind = 'label' ORDER BY id").fetchall()]
    assert fits[-1]["summaries"] == [200, 200] and fits[-1]["period_notes"] == 0  # 64k: every summary
    assert res_big["fit"].startswith("200 of 200 summaries")
    assert res_small["fit"].startswith(("1", "2", "3", "4", "5", "6", "7", "8", "9"))
    notes = [x for x in small.llm.calls if x["job_type"] == "period_notes"]
    assert notes and "notes made from 200 summaries" in res_small["fit"]  # 16k: read as period notes
    profile = [x for x in small.llm.calls if x["job_type"] == "person_labels"][-1]["messages"][1]["content"]
    assert "Notes on the conversations" in profile and "- They plan weekends together. (S" in profile
    assert "- Short replies." in profile and "-   " not in profile


@needs_db
def test_a_profile_drops_samples_then_old_summaries_before_notes(conn):
    from tealeaves.analysis import llm_jobs
    pid = _long_history(conn, sessions=60)
    c = _cfg(analysis__label_window_days=1000)
    sizes = {}
    for window in (13_000, 19_000, 30_000):
        ctx = _ctx(conn, llm=NotesLLM(window), c=c)
        llm_jobs.job_person_labels(ctx, {"person_id": pid})
        fit = conn.execute("SELECT input_ref FROM findings WHERE kind = 'label' ORDER BY id DESC").fetchone()[0]["fit"]
        sizes[window] = fit
        assert not [x for x in ctx.llm.calls if x["job_type"] == "period_notes"]
        _within(ctx, "person_labels", [x for x in ctx.llm.calls if x["job_type"] == "person_labels"])
    assert sizes[30_000]["summaries"] == [60, 60] and sizes[30_000]["samples"][0] == sizes[30_000]["samples"][1]
    assert sizes[19_000]["summaries"] == [60, 60] and 40 <= sizes[19_000]["samples"][0] < sizes[19_000]["samples"][1]
    assert 30 <= sizes[13_000]["summaries"][0] < 60 and sizes[13_000]["samples"][0] == 40


@needs_db
def test_the_self_profile_fits_too(conn):
    from tealeaves.analysis import llm_jobs
    _long_history(conn, sessions=120)
    ctx = _ctx(conn, llm=NotesLLM(16_384), c=_cfg(analysis__label_window_days=1000))
    res = llm_jobs.job_self_profile(ctx, {})
    assert "summaries" in res["fit"] and "sample messages" in res["fit"]
    _within(ctx, "self_profile", [x for x in ctx.llm.calls if x["job_type"] == "self_profile"])


@needs_db
def test_a_prompt_over_budget_is_never_sent(conn):
    from tealeaves.analysis import budget
    _seed(conn, sessions=1)
    ctx = _ctx(conn, llm=SmallLLM(8000))
    with pytest.raises(budget.PromptTooLong, match="was not sent"):
        ctx.run("topics", "system", "x" * 30_000, [])
    assert ctx.llm.calls == []


@needs_db
@pytest.mark.parametrize("job, window", [("open_loops", 4200), ("topics", 8000), ("person_labels", 16_384), ("self_profile", 16_384)])
def test_a_prompt_keeps_the_count_it_was_packed_with(conn, job, window):
    """The model server stops counting in the middle of a job, as once it is outside your network, and the estimate is
    higher: what was packed is still sent, and what is packed after that is cut smaller (#480)."""
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import estimate_tokens
    pid = _long_history(conn, sessions=60 if job != "open_loops" else 12)

    class StopsCounting(NotesLLM):
        def count_tokens(self, text, route="local"):
            return estimate_tokens(text) * (3 if self.calls else 1)
    ctx = _ctx(conn, llm=StopsCounting(window), c=_cfg(analysis__label_window_days=1000, analysis__open_loops_window_days=1000))
    out = getattr(llm_jobs, f"job_{job}")(ctx, {"person_id": pid})
    assert "errors" not in out and "skipped" not in out and len(ctx.llm.calls) >= (2 if job in ("open_loops", "topics") else 1)


@needs_db
def test_one_conversation_the_server_refuses_doesnt_stop_the_others(conn):
    from tealeaves.llm import PromptTooLong
    chat_id, _pid = _seed(conn, sessions=2)
    llm = FakeLLM()
    ask, asked = llm.complete_json, []

    def refuse_first(*args, **kwargs):
        asked.append(1)
        if len(asked) == 1:
            raise PromptTooLong("the prompt is longer than the model's window, so the model server refused it")
        return ask(*args, **kwargs)
    llm.complete_json = refuse_first
    _ctx_, res = _summarise(conn, chat_id, llm=llm)
    assert (res["summarised"], res["not_summarised"]) == (1, 1) and "longer than the model's window" in str(res["errors"])


def test_fit_words():
    from tealeaves.analysis import llm_jobs
    assert llm_jobs._fit_words({"summaries": [150, 200], "samples": [60, 150], "period_notes": 0}) == \
        "150 of 200 summaries, 60 of 150 sample messages"
    assert llm_jobs._fit_words({"summaries": [200, 200], "samples": [0, 150], "period_notes": 9, "notes_kept": 7}) == \
        "7 notes made from 200 summaries, 0 of 150 sample messages"


@pytest.mark.parametrize("llm, indent", [(CharLLM(16_384), None), (object(), 2)])
def test_the_largest_topics_answer_fits_the_answer_room(llm, indent):
    """A full batch of summaries, the most and longest topic names the schema allows, and every summary listed
    under the most topics it allows, with the longest positions: the largest valid answer fits the room the budget
    keeps, compact or pretty-printed, and validates against the batch's schema (#48, #59)."""
    import json
    import jsonschema
    from tealeaves.analysis import budget, llm_jobs
    b = budget.Budget(llm, "local", "topics", "system prompt")
    texts = [f"S{i} (2026-12): A summary of about this length, with a few words about the plans. [topics: plans]"
             for i in range(1, 2001)]
    batches = budget.pack(texts, b, sep="\n", max_blocks=llm_jobs.topics_per_call(b, "S2000"))
    assert len(batches) > 1 and sum(map(len, batches)) == 2000
    names = ["x" * llm_jobs.TOPIC_NAME_CHARS] * llm_jobs.MAX_TOPICS
    for idx in batches:
        top = [llm_jobs.MAX_TOPICS - 1] * llm_jobs.TOPICS_PER_SESSION
        answer = {"topics": names, "sessions": [{"ref": f"S{i + 1}", "topics": top} for i in idx]}
        jsonschema.validate(answer, llm_jobs.topics_schema(len(idx)))
        assert b.count(json.dumps(answer, indent=indent)) <= b.answer
        assert b.fits("\n".join(texts[i] for i in idx))


def test_pack_keeps_to_at_most_max_blocks_a_chunk():
    from tealeaves.analysis import budget
    b = budget.Budget(CharLLM(100_000), "local", "open_loops", "")
    assert budget.pack(["ab"] * 7, b, sep="\n", max_blocks=3) == [[0, 1, 2], [3, 4, 5], [6]]
    assert budget.pack(["ab"] * 7, b, sep="\n") == [list(range(7))]
