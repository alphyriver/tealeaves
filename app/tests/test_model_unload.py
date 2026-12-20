"""#175: before each model in the bake-off, llama-server in router mode is asked to unload what it has in memory, so
a GPU that holds one model at a time can run both, and each model's time leaves out its load."""

import httpx


def _server(monkeypatch, tmp_path, statuses, refuse=(), kind="openai"):
    """A stand-in llama-server router: unloading a model marks it unloaded."""
    from tealeaves import config as cfg
    from tealeaves import llm as llm_mod
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    (tmp_path / "model_server_api_key").write_text("k")
    calls = []

    def get(address, **kw):
        calls.append(("GET", address.rsplit("/", 1)[-1], kw["headers"].get("Authorization")))
        data = [{"id": m, "status": {"value": v}} for m, v in statuses.items()] + [{"id": "odd"}, "odd"]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("GET", address))

    def post(address, json=None, **kw):
        calls.append(("POST", json["model"], kw["headers"].get("Authorization")))
        if json["model"] in refuse:
            return httpx.Response(500, json={}, request=httpx.Request("POST", address))
        statuses[json["model"]] = "unloaded"
        return httpx.Response(200, json={"success": True}, request=httpx.Request("POST", address))

    monkeypatch.setattr(llm_mod.httpx, "get", get)
    monkeypatch.setattr(llm_mod.httpx, "post", post)
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": {"model_server": {"kind": kind, "url": "http://gpu:8080/v1"}}}))
    return llm_mod.LLM(c), calls


def test_unloads_only_what_is_in_memory_and_waits_for_it(monkeypatch, tmp_path):
    statuses = {"reader": "loaded", "alt": "loading", "embed": "sleeping", "other": "unloaded"}
    llm, calls = _server(monkeypatch, tmp_path, statuses)
    assert llm.loaded_models() == ["reader", "alt"]
    assert llm.unload_models() == ["reader", "alt"]
    assert [c for c in calls if c[0] == "POST"] == [("POST", "reader", "Bearer k"), ("POST", "alt", "Bearer k")]
    assert statuses == {"reader": "unloaded", "alt": "unloaded", "embed": "sleeping", "other": "unloaded"}
    assert llm.unload_models() == []  # nothing left in memory: nothing asked


def test_a_refused_unload_is_waited_on_then_left(monkeypatch, tmp_path):
    import tealeaves.llm as llm_mod
    llm, calls = _server(monkeypatch, tmp_path, {"reader": "loaded"}, refuse={"reader"})
    clock = iter(range(0, 1000, 50))
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    assert llm.unload_models(wait=120) == ["reader"]
    assert sum(c[0] == "POST" for c in calls) == 1


def test_other_model_servers_are_left_alone(monkeypatch, tmp_path):
    llm, calls = _server(monkeypatch, tmp_path, {"reader": "loaded"}, kind="ollama")
    assert llm.unload_models() == [] and calls == []
