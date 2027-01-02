"""The model client (tealeaves.llm) against a fake gateway, with no network.

Covers retries and how a down model server is told apart from a real error (ModelServerDown makes the job
wait; LLMError fails it), timeouts, the Claude route's gate, JSON clean-up (code fences, <think> blocks, prose
around the object), the schema retry, embeddings, and usage rows.
"""
import json

import httpx
import pytest

from tealeaves import config as cfg
from tealeaves import llm as llm_mod
from tealeaves import model_errors
from tealeaves.privacy import gate, outbound

SCHEMA = {"type": "object", "properties": {"mood": {"type": "string"}}, "required": ["mood"]}


class Gateway:
    """Answers each request with the next of the given responses (or raises it, for an exception)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def _reply(content, usage=None, status=200):
    return httpx.Response(status, json={"choices": [{"message": {"content": content}}], "usage": usage})


class Conn:
    def __init__(self):
        self.rows = []

    def execute(self, sql, params):
        self.rows.append(params)


@pytest.fixture()
def make(monkeypatch, tmp_path):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    sleeps = []
    monkeypatch.setattr(llm_mod.time, "sleep", sleeps.append)
    # Every model is on your network; what is asked before each request is in test_models_on_your_network.py (#480)
    monkeypatch.setattr(gate, "network_place", lambda *_a: "lan")
    real_client = httpx.Client

    def build(gateway, conn=None, **cfg_over):
        monkeypatch.setattr(httpx, "Client",
                            lambda *a, **kw: real_client(*a, transport=httpx.MockTransport(gateway), **kw))
        c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, cfg_over))
        client = llm_mod.LLM(c, conn)
        client.sleeps = sleeps
        return client

    return build


# ---------- chat ----------

def test_chat_sends_json_mode_and_returns_text_and_usage(make):
    gw = Gateway(_reply('{"mood": "warm"}', {"prompt_tokens": 10, "completion_tokens": 3}))
    client = make(gw)
    text, usage = client.chat("local-reader", [{"role": "user", "content": "hi"}])
    assert text == '{"mood": "warm"}' and usage == {"prompt_tokens": 10, "completion_tokens": 3}
    body = gw.bodies()[0]
    assert body["model"] == "local-reader" and body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0.2
    assert gw.requests[0].url.path.endswith("/chat/completions")
    assert gw.requests[0].headers["authorization"] == "Bearer sk-local"


def test_chat_without_json_mode_and_an_empty_answer(make):
    gw = Gateway(_reply(None))
    text, usage = make(gw).chat("local-reader", [], json_mode=False, temperature=0.7)
    assert text == "" and usage == {}
    assert "response_format" not in gw.bodies()[0] and gw.bodies()[0]["temperature"] == 0.7


def test_gateway_address_and_key_come_from_the_environment_and_secrets(make, monkeypatch, tmp_path):
    (tmp_path / "litellm_master_key").write_text("sk-real\n")
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.test/v9")
    gw = Gateway(_reply("{}"))
    make(gw).chat("x", [])
    assert str(gw.requests[0].url) == "http://gateway.test/v9/chat/completions"
    assert gw.requests[0].headers["authorization"] == "Bearer sk-real"


def test_aliases_and_timeout_come_from_settings(make):
    client = make(Gateway(), analysis={"models": {"local": "my-local", "outside": "my-outside", "embed": "my-embed"}},
                  llm={"timeout_seconds": 42})
    assert (client.local_alias, client.outside_alias, client.embed_alias) == ("my-local", "my-outside", "my-embed")
    assert client.http.timeout.read == 42


def test_a_gateway_that_drops_once_is_retried(make):
    gw = Gateway(httpx.ConnectError("refused"), _reply("ok"))
    client = make(gw)
    assert client.chat("local-reader", [])[0] == "ok"
    assert client.sleeps == [5] and len(gw.requests) == 2


def test_a_gateway_that_never_answers_is_a_down_server(make):
    gw = Gateway(*[httpx.ConnectError("refused")] * 3)
    client = make(gw)
    with pytest.raises(llm_mod.ModelServerDown, match="ConnectError"):
        client.chat("local-reader", [])
    assert client.sleeps == [5, 10]


def test_a_timeout_while_the_model_server_does_not_answer_either_is_a_down_server(make, monkeypatch):
    monkeypatch.setattr("tealeaves.runs.model_server_models", lambda c: None)
    gw = Gateway(httpx.ReadTimeout("slow"))
    with pytest.raises(llm_mod.ModelServerDown, match="ReadTimeout"):
        make(gw).chat("local-reader", [])
    assert len(gw.requests) == 1


def test_a_server_error_is_retried_then_answered(make):
    gw = Gateway(httpx.Response(500, text="boom"), httpx.Response(503, text="busy"), _reply("fine"))
    client = make(gw)
    assert client.chat("local-reader", [])[0] == "fine"
    assert client.sleeps == [5, 10]


@pytest.mark.parametrize("status,text", [(503, "Service Unavailable"), (502, "bad gateway"), (504, "x"),
                                         (500, "litellm.APIConnectionError: Connection refused"),
                                         (500, "Request timed out")])
def test_local_model_unreachable_is_a_down_server(make, status, text):
    client = make(Gateway(*[httpx.Response(status, text=text)] * 3))
    with pytest.raises(llm_mod.ModelServerDown, match=str(status)):
        client.chat("local-reader", [])


def test_a_real_server_error_is_an_error_not_a_wait(make):
    client = make(Gateway(*[httpx.Response(500, text="KeyError: choices")] * 3))
    with pytest.raises(llm_mod.LLMError) as e:
        client.chat("local-reader", [])
    assert not isinstance(e.value, llm_mod.ModelServerDown) and "had an error" in str(e.value)


def test_outside_unreachable_is_an_error_not_a_wait(make):
    client = make(Gateway(*[httpx.Response(503, text="down")] * 3))
    with pytest.raises(llm_mod.LLMError) as e:
        client.chat("outside-reader", [], gate=outbound.GATE)
    assert not isinstance(e.value, llm_mod.ModelServerDown)


def test_a_bad_request_fails_at_once(make):
    gw = Gateway(httpx.Response(400, text="unknown field"))
    with pytest.raises(llm_mod.LLMError) as e:
        make(gw).chat("local-reader", [])
    assert str(e.value) == "the model's server refused the request, and its own log says why (gateway said 400)"
    assert len(gw.requests) == 1
    assert not isinstance(e.value, llm_mod.PromptTooLong)


@pytest.mark.parametrize("status, said, sizes", [
    (400, '{"error":{"code":400,"message":"the request exceeds the available context size, try increasing it",'
          '"type":"exceed_context_size_error","n_prompt_tokens":74183,"n_ctx":65536}}', " (74,183 tokens for a window of 65,536)"),
    (400, "litellm.ContextWindowExceededError: This model's maximum context length is 65536 tokens. Dinner with Ana", ""),
    (413, "prompt is too long", ""), (500, "litellm.ContextWindowExceededError", ""),
    (500, '{"message":"exceeds the context size","n_prompt_tokens":70000,"n_ctx":65536}', " (70,000 tokens for a window of 65,536)")])
def test_a_prompt_the_server_refuses_as_too_long_says_so(make, status, said, sizes):
    """Once, as it wouldn't fit the second time, and without the answer's own words, which can quote the prompt (#485)."""
    gw = Gateway(*[httpx.Response(status, text=said)] * 3)
    with pytest.raises(llm_mod.PromptTooLong) as e:
        make(gw).chat("local-reader", [])
    assert str(e.value) == f"the prompt is longer than the model's window{sizes}, so the model server refused it"
    assert len(gw.requests) == 1 and e.value.status == status


def test_a_server_that_ran_out_of_room_while_answering_is_asked_again(make, monkeypatch):
    """Its 500 names the context size as well, though the prompt fitted: other answers shared the room."""
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    gw = Gateway(httpx.Response(500, text="Context size has been exceeded."),
                 httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}))
    assert make(gw).chat("local-reader", [])[0] == "{}" and len(gw.requests) == 2


def test_a_retry_that_no_longer_fits_reports_the_wrong_answer(make):
    gw = Gateway(httpx.Response(200, json={"choices": [{"message": {"content": "not JSON"}, "finish_reason": "stop"}]}),
                 httpx.Response(400, text="maximum context length"))
    with pytest.raises(llm_mod.LLMError, match="did not match schema") as e:
        make(gw).complete_json("topics", [{"role": "user", "content": "x"}], {"type": "object"})
    assert not isinstance(e.value, llm_mod.PromptTooLong) and len(gw.requests) == 2


# ---------- complete_json ----------

def test_complete_json_validates_and_records_usage(make):
    conn = Conn()
    gw = Gateway(_reply('{"mood": "warm"}', {"prompt_tokens": 12, "completion_tokens": 4}))
    client = make(gw, conn)
    assert client.complete_json("session_summary", [{"role": "user", "content": "hi"}], SCHEMA) == {"mood": "warm"}
    (row,) = conn.rows
    assert row[:7] == ("local", "local-reader", "session_summary", 12, 4, None, True) and row[7] >= 0


def test_each_call_names_its_run_and_whether_the_reply_was_valid(make):
    """#86: a call that didn't match the schema is recorded as not valid, the retry as valid, both with the run."""
    conn = Conn()
    gw = Gateway(_reply('not json', {"prompt_tokens": 5, "completion_tokens": 1}),
                 _reply('{"mood": "ok"}', {"prompt_tokens": 9, "completion_tokens": 2}))
    client = make(gw, conn)
    client.run_id = 42
    assert client.complete_json("topics", [], SCHEMA) == {"mood": "ok"}
    assert [r[:7] for r in conn.rows] == [("local", "local-reader", "topics", 5, 1, 42, False),
                                          ("local", "local-reader", "topics", 9, 2, 42, True)]
    assert all(isinstance(r[7], float) for r in conn.rows)


def test_no_usage_or_no_connection_records_nothing(make):
    conn = Conn()
    make(Gateway(_reply('{"mood": "a"}')), conn).complete_json("t", [], SCHEMA)
    assert conn.rows == []
    assert make(Gateway(_reply('{"mood": "a"}', {"prompt_tokens": 1}))).complete_json("t", [], SCHEMA) == {"mood": "a"}


@pytest.mark.parametrize("raw", [
    '```json\n{"mood": "calm"}\n```',
    '```{"mood": "calm"}```',
    '<think>they seem relaxed {not json}</think>\n{"mood": "calm"}',
    'Sure! Here is the JSON: {"mood": "calm"} Hope that helps.',
])
def test_complete_json_cleans_up_what_local_models_wrap_around_json(make, raw):
    gw = Gateway(_reply(raw))
    assert make(gw).complete_json("t", [], SCHEMA) == {"mood": "calm"}
    assert len(gw.requests) == 1  # understood first time, no retry


def test_fence_and_prose_cleanup_directly():
    strip = llm_mod._strip_fences
    assert strip('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert strip('<think>x</think>{"a": 1}') == '{"a": 1}'
    assert strip('answer: {"a": {"b": 2}} done') == '{"a": {"b": 2}}'
    assert strip("no json here") == "no json here"
    assert strip("```") == ""


def test_complete_json_asks_once_more_with_the_schema_error(make):
    gw = Gateway(_reply('{"feeling": "warm"}'), _reply('{"mood": "warm"}'))
    msgs = [{"role": "user", "content": "how did it go"}]
    assert make(gw).complete_json("t", msgs, SCHEMA) == {"mood": "warm"}
    second = gw.bodies()[1]["messages"]
    assert second[:1] == msgs and second[1] == {"role": "assistant", "content": '{"feeling": "warm"}'}
    assert "did not match the JSON schema" in second[2]["content"] and "'mood' is a required property" in second[2]["content"]
    assert msgs == [{"role": "user", "content": "how did it go"}]  # the caller's list isn't changed


def test_complete_json_gives_up_after_the_retry(make):
    gw = Gateway(_reply("not json at all"), _reply('{"mood": 3}'))
    with pytest.raises(llm_mod.LLMError, match="session_summary: output did not match schema after retry"):
        make(gw).complete_json("session_summary", [], SCHEMA)
    assert len(gw.requests) == 2


@pytest.mark.parametrize("bad, kind", [
    ('{"mood": ["Wilhelmina Quaresma said so"]}', "failed 'type' at mood"),
    ('{"feeling": "Wilhelmina Quaresma"}', "failed 'required' at the top"),
    ('Wilhelmina Quaresma said so', "not valid JSON (Expecting value at character 0)"),
])
def test_a_failed_answer_s_error_names_the_rule_and_counts_but_quotes_nothing(make, bad, kind):
    """#63: jsonschema's message quotes the rejected answer, which is made from the chats; the error keeps only
    the rule, the place and counts."""
    gw = Gateway(_reply(bad, {"completion_tokens": 12}), _reply(bad, {"completion_tokens": 12}))
    with pytest.raises(llm_mod.LLMError) as e:
        make(gw).complete_json("session_summary", [], SCHEMA)
    assert str(e.value).startswith(f"session_summary: output did not match schema after retry: {kind}")
    assert str(e.value).endswith("(answer 12 tokens)")
    assert "Wilhelmina" not in str(e.value) and "Quaresma" not in str(e.value)


def test_failure_names_any_other_error_by_its_kind():
    assert llm_mod._failure(ValueError("Wilhelmina")) == "ValueError"
    assert llm_mod._counts(None, None) == ""


def test_the_outside_route_needs_the_outbound_gate(make):
    gw = Gateway(_reply('{"mood": "ok"}', {"prompt_tokens": 1, "completion_tokens": 1}))
    conn = Conn()
    client = make(gw, conn)
    with pytest.raises(PermissionError):
        client.complete_json("t", [], SCHEMA, route="outside")
    with pytest.raises(PermissionError):
        client.complete_json("t", [], SCHEMA, route="outside", gate=object())
    assert gw.requests == []  # nothing was sent
    assert client.complete_json("t", [], SCHEMA, route="outside", gate=outbound.GATE) == {"mood": "ok"}

    assert gw.bodies()[0]["model"] == "outside-reader" and conn.rows[0][:2] == ("outside", "outside-reader")


@pytest.mark.parametrize("first", [_reply("not an answer"), _reply("", status=503)])
def test_a_further_try_outside_is_asked_about_first(make, first):
    """The level can go back to Careful while the gateway is busy, or while an answer that can't be read is asked for again (#595)."""
    class Shut(Exception):
        pass

    def still():
        raise Shut()
    gw = Gateway(first, _reply('{"mood": "ok"}'))
    with pytest.raises(Shut):
        make(gw).complete_json("t", [], SCHEMA, route="outside", gate=outbound.Gate(still))
    assert len(gw.requests) == 1


# ---------- embeddings ----------

@pytest.mark.usefixtures("models_here")
def test_embeddings_come_back_in_input_order_and_are_recorded(make):
    conn = Conn()
    gw = Gateway(httpx.Response(200, json={
        "data": [{"index": 1, "embedding": [0.2]}, {"index": 0, "embedding": [0.1]}],
        "usage": {"prompt_tokens": 7}}))
    assert make(gw, conn).embed(["a", "b"]) == [[0.1], [0.2]]
    assert gw.bodies()[0] == {"model": "local-embed", "input": ["a", "b"], "disable_fallbacks": True}
    assert conn.rows[0][:7] == ("local", "local-embed", "embed", 7, None, None, None) and conn.rows[0][7] >= 0


@pytest.mark.usefixtures("models_here")
def test_embeddings_when_the_gateway_is_down_or_refuses(make):
    with pytest.raises(llm_mod.ModelServerDown):
        make(Gateway(httpx.ConnectError("no"))).embed(["a"])
    with pytest.raises(llm_mod.ModelServerDown, match="502"):
        make(Gateway(httpx.Response(502, text="bad gateway"))).embed(["a"])
    with pytest.raises(llm_mod.LLMError, match="^the search model's server refused the request") as e:
        make(Gateway(httpx.Response(400, text="wrong model"))).embed(["a"])
    assert not isinstance(e.value, llm_mod.ModelServerDown) and e.value.status == 400  # the status on its own (#69)
    assert llm_mod.LLMError("no status").status is None


def test_unreachable_wording_check():
    assert model_errors.unreachable(503, "")
    assert model_errors.unreachable(500, "httpx.CONNECTERROR")
    assert not model_errors.unreachable(500, "ValueError")
    assert not model_errors.unreachable(429, "rate limited")


# ---------- settings that come with the model switch (#82) ----------

def test_ratings_run_at_their_own_temperature(make):
    gw = Gateway(*[_reply('{"mood": "warm"}') for _ in range(3)])
    client = make(gw)
    client.complete_json("person_labels", [], SCHEMA)
    client.complete_json("self_profile", [], SCHEMA)
    client.complete_json("session_summary", [], SCHEMA)
    assert [b["temperature"] for b in gw.bodies()] == [0.0, 0.0, 0.2]
    assert all(b["response_format"] == {"type": "json_object"} for b in gw.bodies())
    assert not any("cache_prompt" in b or "chat_template_kwargs" in b for b in gw.bodies())


def test_schema_prompt_cache_and_thinking_go_to_the_local_model_only(make):
    gw = Gateway(*[_reply('{"mood": "warm"}') for _ in range(3)])
    client = make(gw, llm={"json_schema": True, "cache_prompt": True, "thinking": "off", "temperature": 0,
                           "rating_temperature": "0.1"})
    client.complete_json("session_summary", [], SCHEMA)
    local = gw.bodies()[0]
    assert local["response_format"] == {"type": "json_schema", "json_schema": {"name": "answer", "schema": SCHEMA}}
    assert local["cache_prompt"] is True and local["chat_template_kwargs"] == {"enable_thinking": False}
    assert local["temperature"] == 0
    client.complete_json("person_labels", [], SCHEMA, route="outside", gate=outbound.GATE)
    outside = gw.bodies()[1]
    assert outside["response_format"] == {"type": "json_object"} and outside["temperature"] == 0.1
    assert "cache_prompt" not in outside and "chat_template_kwargs" not in outside
    client.chat("local-reader", [], json_mode=False)
    assert "response_format" not in gw.bodies()[2]


def test_bad_temperature_settings_fall_back():
    assert llm_mod._number(None, 0.2) == 0.2 and llm_mod._number(True, 0.2) == 0.2
    assert llm_mod._number("x", 0.0) == 0.0 and llm_mod._number("0.5", 0.0) == 0.5


# ---------- answer cap and cut-off answers (#200) ----------

def _cut(content, usage=None):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "length"}],
                                     "usage": usage})


def test_chat_sends_max_tokens_only_when_given_and_keeps_the_finish_reason(make):
    gw = Gateway(_reply('{"mood": "a"}'), _cut('{"mood": '))
    client = make(gw)
    client.chat("local-reader", [])
    assert "max_tokens" not in gw.bodies()[0] and client.last_finish_reason is None
    client.chat("local-reader", [], max_tokens=512)
    assert gw.bodies()[1]["max_tokens"] == 512 and client.last_finish_reason == "length"
    assert client.last_text == '{"mood": ' and client.last_usage == {}  # kept for counts in a job's error (#59)


def test_local_answers_are_capped_at_the_jobs_answer_room(make):
    from tealeaves.analysis.budget import ANSWER_TOKENS, DEFAULT_ANSWER
    gw = Gateway(_reply('{"mood": "a"}'), _reply('{"mood": "a"}'), _reply('{"mood": "a"}'))
    client = make(gw)
    client.complete_json("topics", [], SCHEMA)
    client.complete_json("not_a_known_job", [], SCHEMA)
    client.complete_json("topics", [], SCHEMA, max_tokens=300)
    assert [b["max_tokens"] for b in gw.bodies()] == [ANSWER_TOKENS["topics"], DEFAULT_ANSWER, 300]


def test_outside_answers_are_capped_only_when_asked(make):
    gw = Gateway(_reply('{"mood": "a"}'))
    make(gw).complete_json("topics", [], SCHEMA, route="outside", gate=outbound.GATE)
    assert "max_tokens" not in gw.bodies()[0]


def test_a_cut_off_answer_is_asked_again_without_sending_it_back(make):
    """#200: a cut-off answer plus the prompt may overflow the context, so the retry is the prompt again with a
    note to answer briefly, and the cut-off text is not appended."""
    conn = Conn()
    gw = Gateway(_cut('{"mood": "a long and winding', {"prompt_tokens": 9, "completion_tokens": 2048}),
                 _reply('{"mood": "brief"}', {"prompt_tokens": 9, "completion_tokens": 5}))
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "the transcript"}]
    assert make(gw, conn).complete_json("open_loops", msgs, SCHEMA) == {"mood": "brief"}
    second = gw.bodies()[1]["messages"]
    assert len(second) == 2 and all(m["role"] != "assistant" for m in second)
    assert second[1]["content"].startswith("the transcript\n\nYour last answer ran past 2,048 tokens")
    assert "briefly" in second[1]["content"]
    assert msgs[1]["content"] == "the transcript"  # the caller's messages aren't changed
    assert [r[6] for r in conn.rows] == [False, True]


def test_a_note_is_added_as_its_own_message_when_the_last_is_not_the_users():
    out = llm_mod._with_note([{"role": "system", "content": "s"}], "be brief")
    assert out == [{"role": "system", "content": "s"}, {"role": "user", "content": "be brief"}]
    assert llm_mod._with_note([], "be brief") == [{"role": "user", "content": "be brief"}]


def test_two_cut_off_answers_fail_with_a_clear_error(make):
    gw = Gateway(_cut('{"mood": "on and'), _cut('{"mood": "on and on'))
    with pytest.raises(llm_mod.LLMError, match="open_loops: .*the answer ran past 2,048 tokens and was cut off"):
        make(gw).complete_json("open_loops", [{"role": "user", "content": "x"}], SCHEMA)
    assert len(gw.requests) == 2


def test_a_cut_off_outside_answer_names_no_number(make):
    gw = Gateway(_cut('{"mood"'), _cut('{"mood"'))
    with pytest.raises(llm_mod.LLMError, match="ran past the room left for it"):
        make(gw).complete_json("t", [], SCHEMA, route="outside", gate=outbound.GATE)
    assert "the room left for it" in gw.bodies()[1]["messages"][0]["content"]


def test_a_cut_off_answer_that_still_parses_is_kept(make):
    gw = Gateway(_cut('{"mood": "done"}'))
    assert make(gw).complete_json("t", [], SCHEMA) == {"mood": "done"}
    assert len(gw.requests) == 1


def test_the_topics_schema_bounds_topics_positions_and_sessions():
    """At most 15 topics, at most 3 positions (0 to 14) a session, and at most the batch's sessions (#59)."""
    import jsonschema

    from tealeaves.analysis.llm_jobs import SCHEMAS, topics_schema
    ok = {"topics": [f"topic {i}" for i in range(15)], "sessions": [{"ref": "S1", "topics": [0, 7, 14]}]}
    jsonschema.validate(ok, SCHEMAS["topics"])
    jsonschema.validate(ok, topics_schema(1))
    bad = [{**ok, "topics": ok["topics"] + ["one more"]},
           {**ok, "sessions": [{"ref": "S1", "topics": [0, 1, 2, 3]}]},
           {**ok, "sessions": [{"ref": "S1", "topics": [15]}]},
           {**ok, "topics": ["x" * 41]},
           {"topics": ok["topics"]}]
    for answer in bad:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(answer, SCHEMAS["topics"])
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**ok, "sessions": ok["sessions"] * 2}, topics_schema(1))
    assert "maxItems" not in SCHEMAS["topics"]["properties"]["sessions"]  # topics_schema copies, never changes it
