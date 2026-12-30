"""Unit tests for recording which model server and models an LLM run used. No server or database needed:
httpx.get is replaced with a stand-in that answers like Ollama, llama-server or LiteLLM would.

Run from app/:  python -m pytest tests
"""
import pytest

pytest.importorskip("psycopg")

import httpx  # noqa: E402

from tealeaves import config as cfg  # noqa: E402
from tealeaves import runs  # noqa: E402
from tealeaves.config import DEFAULTS, Config, _deep_merge  # noqa: E402


def conf(llm: dict) -> Config:
    return Config(_deep_merge(DEFAULTS, {"llm": llm}))


class FakeResponse:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=None, response=None)


class Seen(list):
    """Every GET made, as (url, headers); answers come from .routes (url -> body)."""


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    return tmp_path


def make_calls(monkeypatch) -> Seen:
    seen = Seen()
    seen.routes = {}

    def fake_get(url, headers=None, timeout=None, **way):
        seen.append((url, headers or {}))
        if url not in seen.routes:
            raise httpx.ConnectError("unreachable")
        return FakeResponse(seen.routes[url])

    monkeypatch.setattr(httpx, "get", fake_get)
    return seen


ROUTER_PRESET = """[local-reader]
hf-repo = bartowski/Qwen2.5-14B-Instruct-GGUF
hf-file = Qwen2.5-14B-Instruct-Q4_K_M.gguf
ctx-size = 16384
api-key = should-never-be-recorded
n-gpu-layers = 99
"""


def test_default_is_the_bundled_ollama_with_digests(monkeypatch, secrets):
    seen = make_calls(monkeypatch)
    seen.routes["http://ollama:11434/api/tags"] = {"models": [{"name": "qwen2.5:14b", "digest": "7cdf5a0187d5abcdef"}]}
    out = runs.model_server_models(Config(DEFAULTS))
    assert out == {"kind": "ollama", "models": {"qwen2.5:14b": "7cdf5a0187d5"}}


def test_older_ollama_url_setting_still_works(monkeypatch, secrets):
    from tealeaves.config import upgrade_old_names
    seen = make_calls(monkeypatch)
    seen.routes["http://gpu-box:11434/api/tags"] = {"models": []}
    data = {"llm": {"ollama_url": "http://gpu-box:11434/"}}
    upgrade_old_names(data)  # retired in 0.12.0 (#162): read as llm.model_server.url
    out = runs.model_server_models(conf(data["llm"]))
    assert out == {"kind": "ollama", "models": {}}


def test_openai_server_keeps_identifying_fields_and_only_safe_preset_keys(monkeypatch, secrets):
    seen = make_calls(monkeypatch)
    seen.routes["http://llama:8080/v1/models"] = {"data": [
        {"id": "local-reader", "object": "model", "owned_by": "llamacpp", "created": 1766000000,
         "context_length": 32768, "status": {"value": "unloaded", "args": ["--api-key", "x"], "preset": ROUTER_PRESET}},
        {"id": "local-embed", "meta": {"n_params": 567754752, "size": 635000000, "ftype": "Q8_0"}},
        {"object": "model"},  # no id: skipped
    ]}
    out = runs.model_server_models(conf({"model_server": {"kind": "openai", "url": "http://llama:8080"}}))
    assert out == {"kind": "openai", "models": {
        "local-reader": {"context_length": 32768, "preset": {
            "hf-repo": "bartowski/Qwen2.5-14B-Instruct-GGUF", "hf-file": "Qwen2.5-14B-Instruct-Q4_K_M.gguf",
            "ctx-size": "16384"}},
        "local-embed": {"meta": {"n_params": 567754752, "size": 635000000, "ftype": "Q8_0"}},
    }}
    assert "should-never-be-recorded" not in repr(out)


def test_openai_url_with_v1_is_not_doubled_and_key_is_sent(monkeypatch, secrets):
    (secrets / "model_server_api_key").write_text("s3cret\n")
    seen = make_calls(monkeypatch)
    seen.routes["http://llama:8080/v1/models"] = {"data": []}
    runs.model_server_models(conf({"model_server": {"kind": "openai", "url": "http://llama:8080/v1/"}}))
    assert seen == [("http://llama:8080/v1/models", {"Authorization": "Bearer s3cret"})]


def test_openai_without_a_key_sends_no_authorization(monkeypatch, secrets):
    seen = make_calls(monkeypatch)
    seen.routes["http://llama:8080/v1/models"] = {"data": []}
    runs.model_server_models(conf({"model_server": {"kind": "openai", "url": "http://llama:8080"}}))
    assert seen[0][1] == {}


def test_openai_kind_does_not_fall_back_to_the_ollama_url(monkeypatch, secrets):
    seen = make_calls(monkeypatch)
    assert runs.model_server_models(conf({"model_server": {"kind": "openai"}})) is None
    assert seen == []


def test_the_server_follows_the_readers_address_unless_it_is_set(monkeypatch, secrets):
    """#397: docker-compose.yml passes on where it sends the reader, and what it runs there."""
    monkeypatch.setenv("READER_API_BASE", "http://gpu:8080/v1/")
    monkeypatch.setenv("READER_MODEL", "openai/some-model")
    assert runs.model_server(conf({})) == ("openai", "http://gpu:8080/v1")
    assert runs.model_server(conf({"model_server": {"url": "http://mine:1"}})) == ("ollama", "http://mine:1")
    assert runs.model_server(conf({"model_server": {"kind": "none"}}))[0] == "none"
    monkeypatch.setenv("READER_MODEL", "ollama_chat/some-model")
    assert runs.model_server(conf({}))[0] == "ollama"
    monkeypatch.setenv("READER_API_BASE", "")
    assert runs.model_server(conf({})) == ("ollama", runs.BUNDLED_OLLAMA)


def test_each_server_gets_only_the_key_that_is_for_it(monkeypatch, secrets):
    reader, other = "http://gpu:8080/v1", "http://gpu:8081"
    assert cfg.server_key(reader) is None
    (secrets / "model_server_api_key").write_text("shared")
    assert cfg.server_key(reader) == "shared"
    monkeypatch.setenv("READER_API_BASE", reader)
    assert cfg.server_key("http://gpu:8080") == "shared"
    monkeypatch.setenv("READER_OWN_SERVER", "yes")
    assert cfg.server_key(reader) is None and cfg.server_key(other) == "shared"
    (secrets / "llm_reader_api_key").write_text("own")
    assert cfg.server_key(reader) == "own" and cfg.server_key(other) == "shared"
    assert cfg.server_key("https://gpu:8080") == cfg.server_key("http://[::1") == "shared"


def test_an_address_set_for_an_earlier_version_never_gets_the_readers_key(monkeypatch, secrets):
    """#397: TEALEAVES__LLM__MODEL_SERVER__URL still wins as the address, and names the old server once the reader has moved."""
    from tealeaves import llm as llm_mod
    (secrets / "model_server_api_key").write_text("shared")
    (secrets / "llm_reader_api_key").write_text("own")
    monkeypatch.setenv("READER_API_BASE", "http://new:8080/v1")
    monkeypatch.setenv("READER_MODEL", "openai/r")
    monkeypatch.setenv("READER_OWN_SERVER", "yes")
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway:4000/v1")
    asked = []

    def answer(url, **kw):
        asked.append((url, (kw.get("headers") or {}).get("Authorization")))
        said = {"data": [{"model_name": "local-reader", "litellm_params": {"model": "openai/r", "api_base": "http://new:8080/v1"}}]} \
            if "gateway" in url else {"n_ctx": 4096, "tokens": [1]}
        return httpx.Response(200, json=said, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", answer)
    monkeypatch.setattr(httpx, "post", answer)
    monkeypatch.setattr("tealeaves.privacy.gate.address_place", lambda url: "lan")
    c = conf({"model_server": {"kind": "openai", "url": "http://old:8080"}})
    runs.model_server_models(c)
    client = llm_mod.LLM(c)
    client.loaded_models()
    assert {k for u, k in asked if "old" in u} == {"Bearer shared"}
    asked.clear()
    assert client.context_tokens() == 16_384 and client.count_tokens("some text") == llm_mod.estimate_tokens("some text")
    assert not [u for u, _ in asked if "old" in u]   # nor is it asked about a model that runs elsewhere
    client = llm_mod.LLM(conf({}))
    assert client.context_tokens() == 4096 and client.count_tokens("some text") == 1
    assert {k for u, k in asked if "new" in u} == {"Bearer own"}


ROUTES = [{"alias": "local-reader", "model": "openai/r", "api_base": "http://gpu:8080/v1"},
          {"alias": "local-reader-alt", "model": "openai/s", "api_base": "http://second:8080/v1"},
          {"alias": "local-embed", "model": "ollama/e", "api_base": runs.BUNDLED_OLLAMA}]


def test_a_model_on_another_server_isnt_taken_for_one_on_the_readers(monkeypatch, secrets):
    from tealeaves import llm as llm_mod
    monkeypatch.setenv("READER_API_BASE", "http://gpu:8080/v1")
    monkeypatch.setenv("READER_MODEL", "openai/r")
    monkeypatch.setattr(runs, "read_routes", lambda c, timeout=3: ROUTES)
    monkeypatch.setattr(runs, "read_model_server", lambda c: {"kind": "openai", "models": {"r": {}, "e": {"meta": {"size": 1}}}})
    monkeypatch.setattr(runs, "bundled_models", lambda: {"e:latest": "abc"})
    c = conf({})
    assert [runs.serves(c, a, ROUTES) for a in ("local-reader", "local-reader-alt", "local-embed", "unlisted")] == [
        True, False, False, True]
    client = llm_mod.LLM(c)
    monkeypatch.setattr(client, "reported_context", lambda alias: 65_536)
    assert client.context_tokens() == 65_536 and client.context_tokens(model="local-reader-alt") == 16_384
    assert client.embed_identity() == ("ollama/e", "abc")   # the bundled Ollama's version of the weights
    assert runs.models_behind(c, "local-reader-alt", ROUTES) is None

    def down():
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(runs, "bundled_models", down)
    assert client.embed_identity() == ("ollama/e", None)
    # An older install can name the reader's server otherwise than the gateway does, and so for a model beside it.
    monkeypatch.delenv("READER_API_BASE")
    older = conf({"model_server": {"kind": "openai", "url": "http://192.168.1.20:8080"}})
    assert runs.serves(older, "local-reader", ROUTES) and not runs.serves(older, "local-reader-alt", ROUTES)


@pytest.mark.parametrize("status, down", [(200, False), (401, False), (404, False), (502, True), (None, True)])
def test_a_model_that_hangs_waits_only_when_its_own_server_is_down(monkeypatch, secrets, status, down):
    from tealeaves import llm as llm_mod
    monkeypatch.setenv("READER_API_BASE", "http://gpu:8080/v1")
    monkeypatch.setenv("READER_MODEL", "openai/r")
    monkeypatch.setattr(runs, "litellm_routes", lambda c: ROUTES)
    monkeypatch.setattr(runs, "model_server_models", lambda c: {"kind": "openai", "models": {}})
    asked = []

    def answer(url, **kw):
        asked.append((url, kw.get("headers")))
        if status is None:
            raise httpx.ReadTimeout("hangs")
        return httpx.Response(status, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", answer)
    client = llm_mod.LLM(conf({}))
    said = client._no_answer(httpx.ReadTimeout("slow"), "local-reader-alt")
    assert isinstance(said, llm_mod.ModelServerDown if down else llm_mod.ModelTooSlow)
    assert asked == [("http://second:8080/v1", None)]   # asked without a key, as only the gateway has it
    assert isinstance(client._no_answer(httpx.ReadTimeout("slow"), "local-reader"), llm_mod.ModelTooSlow)


def test_settings_name_a_kind_it_does_not_know():
    from tealeaves.api.settings_page import _now
    assert "must be one of" in _now(conf({"model_server": {"kind": "vllm"}}), "llm.model_server.kind")


def test_settings_show_the_readers_address_without_a_password_in_it(monkeypatch):
    from tealeaves.api.settings_page import _now
    monkeypatch.setenv("READER_API_BASE", "http://me:s3cret@192.168.1.21:8080/v1")
    monkeypatch.setenv("READER_MODEL", "openai/reader")
    c = conf({})
    assert _now(c, "llm.model_server.kind") == "openai" and _now(c, "llm.model_server.url") == "http://192.168.1.21:8080/v1"


def test_settings_say_where_an_unset_model_server_comes_from(monkeypatch):
    """#395: not "the default" beside a value that isn't the default."""
    from tealeaves.api.settings_page import others

    def said(c):
        rows = {r["key"]: r for r in dict(others(c, set()))["Models"]}
        return [(rows[f"llm.model_server.{k}"]["now"], rows[f"llm.model_server.{k}"]["source"]) for k in ("kind", "url")]

    monkeypatch.delenv("READER_API_BASE", raising=False)
    assert said(conf({})) == [("ollama", "the default"), ("http://ollama:11434", "the bundled Ollama")]
    monkeypatch.setenv("READER_API_BASE", "http://192.168.1.21:8080/v1")
    monkeypatch.setenv("READER_MODEL", "openai/reader")
    lines = "the reading model's lines in .env"
    assert said(conf({})) == [("openai", lines), ("http://192.168.1.21:8080/v1", lines)]


def test_none_kind_and_unreachable_server_record_nothing(monkeypatch, secrets):
    seen = make_calls(monkeypatch)
    assert runs.model_server_models(conf({"model_server": {"kind": "none", "url": "http://x"}})) is None
    assert seen == []
    assert runs.model_server_models(conf({"model_server": {"kind": "openai", "url": "http://down:1"}})) is None


def test_unknown_kind_is_an_error(secrets):
    c = conf({"model_server": {"kind": "vllm"}})
    with pytest.raises(ValueError, match="llm.model_server.kind"):
        runs.model_server(c)


def test_litellm_routes_keep_alias_model_and_base_only(monkeypatch, secrets):
    (secrets / "litellm_master_key").write_text("sk-master")
    seen = make_calls(monkeypatch)
    seen.routes["http://litellm:4000/model/info"] = {"data": [
        {"model_name": "local-reader", "litellm_params": {"model": "openai/local-reader",
                                                          "api_base": "http://llama:8080/v1",
                                                          "base_url": "http://llama:8080", "api_key": "sk-leak"}},
        {"model_name": "outside-reader", "litellm_params": {"model": "anthropic/claude-sonnet-5-5",
                                                            "litellm_credential_name": "my-account"}},
        {"model_name": "renamed", "litellm_params": {"model": "ollama/x", "custom_llm_provider": "openai"}},
        {"model_name": "sent-on", "litellm_params": {"model": "ollama/x", "use_litellm_proxy": True}},
        {"model_name": "with-a-spare", "litellm_params": {
            "model": "ollama/x", "fallbacks": [{"model": "openai/y", "api_base": "https://spare.example"}]}},
        {"model_name": "with-an-echo", "litellm_params": {"model": "ollama/x", "silent_model": "outside-reader"}},
        {"model_name": "with-none", "litellm_params": {"model": "ollama/x", "fallbacks": [], "fallback_on_x": True}},
    ]}
    out = runs.litellm_routes(Config(DEFAULTS))
    assert out == [
        {"alias": "local-reader", "model": "openai/local-reader", "api_base": "http://llama:8080/v1",
         "base_url": "http://llama:8080"},
        {"alias": "outside-reader", "model": "anthropic/claude-sonnet-5-5", "credential": True},
        {"alias": "renamed", "model": "ollama/x", "provider": "openai"},
        {"alias": "sent-on", "model": "ollama/x", "provider": "litellm_proxy"},
        {"alias": "with-a-spare", "model": "ollama/x", "also": True},
        {"alias": "with-an-echo", "model": "ollama/x", "also": True},
        {"alias": "with-none", "model": "ollama/x"},
    ]
    assert "my-account" not in repr(out)
    assert seen[0][1] == {"Authorization": "Bearer sk-master"}
    assert "sk-leak" not in repr(out)


def test_litellm_down_records_nothing(monkeypatch, secrets):
    make_calls(monkeypatch)
    assert runs.litellm_routes(Config(DEFAULTS)) is None


def test_secret_with_a_dot_is_also_found_with_underscores(secrets):
    from tealeaves.config import read_secret

    (secrets / "pseudonym_key").write_text("underscored\n")
    assert read_secret("pseudonym.key") == "underscored"
    (secrets / "pseudonym.key").write_text("dotted")
    assert read_secret("pseudonym.key") == "dotted"           # the name as given wins
    with pytest.raises(RuntimeError, match="session.key"):
        read_secret("session.key")                             # neither exists: the error names the original
    assert read_secret("session.key", required=False) is None
