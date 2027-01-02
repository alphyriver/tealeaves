"""The gate before free text leaves this server (tealeaves.privacy.gate, #3), against a real Postgres.

Covers where local-reader runs (loopback, private and link-local addresses are on this network; anything else is
outside), what an outside reader changes (stand-ins only, no extra check), each check and its reasons, Claude's
label tasks waiting while the gate is shut, the extra check reading long texts in overlapping pieces, the test-set
check that a re-cased or half-replaced name isn't caught, and the Privacy and Settings pages. All names invented.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import hashlib
import html
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from tealeaves import config as cfg
from tealeaves.privacy import anonymiser, gate, names, names_train

pytestmark = [pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)"), pytest.mark.real_reader_place]


def _cfg(**anon):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": anon}))


def _routes(monkeypatch, routes, key=True):
    """LiteLLM's routes as this process would read them; key: whether it holds the gateway's key, as the worker
    does and the web app and MCP server don't."""
    from tealeaves import runs
    calls = []
    monkeypatch.setattr(runs, "read_routes", lambda c, **_kw: calls.append(1) or routes)
    real = cfg.read_secret.__wrapped__ if hasattr(cfg.read_secret, "__wrapped__") else cfg.read_secret

    def read_secret(name, required=True):
        if name == "litellm_master_key":
            return "sk-test" if key else None
        return real(name, required)

    read_secret.__wrapped__ = real
    monkeypatch.setattr(cfg, "read_secret", read_secret)
    look_up = gate.socket.getaddrinfo
    monkeypatch.setattr(gate.socket, "getaddrinfo", lambda host, *a, **kw: [(2, 1, 6, "", ("172.18.0.2", 0))]
                        if host == "litellm" else look_up(host, *a, **kw))  # the stack's own gateway
    return calls


# ---------- where your own model runs ----------

@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", "lan"), ("192.168.1.20", "lan"), ("10.0.0.5", "lan"), ("172.18.0.4", "lan"), ("::1", "lan"),
    ("169.254.1.1", "lan"), ("8.8.8.8", "outside"), ("2606:4700::1111", "outside"),
    ("172.31.255.1", "lan"), ("fd12:3456::1", "lan"), ("fe80::1", "lan"), ("::ffff:192.168.1.20", "lan"), ("0.0.0.0", "lan"),
    # private to Python, and what a proxy tool answers for any public server (#467)
    ("198.18.0.7", "outside"), ("198.19.255.1", "outside"), ("fc00::7", "outside"), ("192.0.2.1", "outside"),
    ("fdfe:dcba:9876::5", "outside"), ("fd7a:115c:a1e0::1234", "outside"),
    ("203.0.113.9", "outside"), ("240.0.0.1", "outside"), ("100.64.0.1", "outside"), ("172.32.0.1", "outside"),
    ("::ffff:8.8.8.8", "outside"), ("64:ff9b::808:808", "outside"), ("2001:db8::1", "outside"),
    (None, "unknown"), ("", "unknown"),
])
def test_an_address_is_on_this_network_only_when_a_home_network_uses_it(host, expected):
    assert gate._host_place(host) == expected


def test_a_hostname_goes_by_every_address_it_has(monkeypatch):
    import socket
    answers = {"ollama": ["172.18.0.3"], "mixed.example": ["10.0.0.1", "1.1.1.1"], "fe80.example": ["fe80::1%eth0"],
               "odd.example": ["not-an-address"]}

    def getaddrinfo(host, port):
        if host not in answers:
            raise socket.gaierror("no such host")
        return [(None, None, None, None, (a, 0)) for a in answers[host]]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    assert gate._host_place("ollama") == "lan"
    assert gate._host_place("mixed.example") == "outside"
    assert gate._host_place("fe80.example") == "lan"
    assert gate._host_place("nowhere.invalid") == "unknown"
    assert gate._host_place("odd.example") == "unknown"


def test_a_route_without_an_address_is_local_only_for_ollama():
    assert gate.route_place(None) == "unknown"
    assert gate.route_place({"model": "ollama/qwen3:14b"}) == "lan"
    assert gate.route_place({"model": "ollama_chat/qwen3:14b"}) == "lan"
    assert gate.route_place({"model": "openai/gpt-x"}) == "outside"
    for tag in ("gpt-oss:120b-cloud", "glm-4.6:cloud", "x:Cloud"):  # Ollama passes these on to its own servers (#467)
        assert gate.route_place({"model": f"ollama_chat/{tag}"}) == "outside"
        assert gate.route_place({"model": f"openai/{tag}", "api_base": "http://192.168.1.20:11434/v1"}) == "outside"
        assert gate.route_place({"model": tag, "provider": "ollama"}) == "outside"
    for name in ("cloud", "x-cloud:8b", "my-cloud", "x:cloudy", "x:8b"):
        assert gate.route_place({"model": f"ollama/{name}"}) == "lan"
    # a provider set apart from the name goes before it in LiteLLM (#467)
    assert gate.route_place({"model": "ollama/x", "provider": "openai"}) == "outside"
    assert gate.route_place({"model": "ollama/x", "provider": "litellm_proxy"}) == "outside"
    assert gate.route_place({"model": "x", "provider": "ollama"}) == "lan"
    assert gate.route_place({"model": "openai/x", "api_base": "http://192.168.1.20:8080/v1"}) == "lan"
    assert gate.route_place({"model": "openai/x", "api_base": "10.1.2.3:8080/v1"}) == "lan"
    assert gate.route_place({"model": "openai/x", "api_base": "https://8.8.8.8/v1"}) == "outside"


def test_a_route_with_a_stored_credential_doesnt_say_where_it_goes():
    """The credential can hold an address, which LiteLLM can use before the route's own (#467)."""
    home, away = "http://192.168.1.20:11434", "https://8.8.8.8"
    assert gate.route_place({"model": "ollama/qwen3:14b", "credential": True}) == "unlisted"
    assert gate.route_place({"model": "openai/x", "credential": True}) == "unlisted"
    assert gate.route_place({"model": "ollama/x", "credential": True, "api_base": home}) == "unlisted"
    assert gate.route_place({"model": "ollama/x", "credential": True, "api_base": away}) == "outside"


def test_a_route_with_fallbacks_of_its_own_doesnt_say_where_it_goes():
    """LiteLLM follows them for chat although every request says disable_fallbacks (#467)."""
    assert gate.route_place({"model": "openai/x", "api_base": "http://192.168.1.20:8080", "also": True}) == "unlisted"


def test_a_routes_base_url_only_makes_it_stricter():
    home, away = "http://192.168.1.20:11434", "https://8.8.8.8"
    assert gate.route_place({"model": "ollama/x", "base_url": away}) == "outside"
    assert gate.route_place({"model": "ollama/x", "base_url": home}) == "lan"
    assert gate.route_place({"model": "openai/x", "base_url": home}) == "outside"  # LiteLLM embeds at OpenAI all the same
    assert gate.route_place({"model": "ollama/x", "api_base": home, "base_url": away}) == "outside"
    assert gate.route_place({"model": "ollama/x", "api_base": away, "base_url": home}) == "outside"
    assert gate.route_place({"model": "ollama/x", "api_base": home, "base_url": "http://[::1"}) == "unlisted"


def test_your_own_model_with_a_stored_credential_reads_no_name(conn, monkeypatch):
    """The gateway doesn't show where it runs, so it is treated as outside: stand-ins only, no extra check (#467)."""
    c = _cfg()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama_chat/x", "credential": True}])
    assert gate.reader_place(c) == "outside" and gate.reader_outside(c)
    assert gate.record_place(conn, c) == "outside"  # what the web app and the MCP server go by


def test_reader_place_reads_the_gateway_once_a_minute(monkeypatch):
    c = _cfg()
    monkeypatch.setattr(gate, "_recorded_place", lambda c: ("unknown", False))  # not what another test's worker recorded
    calls = _routes(monkeypatch, [{"alias": "local-reader", "model": "openai/x", "api_base": "http://127.0.0.1:1"},
                                  {"alias": "local-embed", "model": "openai/e", "api_base": "https://8.8.8.8"}])
    assert gate.reader_place(c) == "lan" and gate.reader_place(c) == "lan" and len(calls) == 1
    monkeypatch.setattr(gate, "PLACE_SECONDS", 0)
    _routes(monkeypatch, [{"alias": "local-reader", "model": "openai/x", "api_base": "http://127.0.0.1:1"},
                          {"alias": "local-reader", "model": "anthropic/claude"}])
    assert gate.reader_place(c) == "outside" and gate.reader_outside(c)  # any outside route makes it outside
    _routes(monkeypatch, [{"alias": "local-embed", "model": "ollama/bge-m3"}])
    assert gate.reader_place(c) == "outside"  # no route for it (#467)
    _routes(monkeypatch, None)
    assert gate.reader_place(c) == "unknown" and not gate.reader_outside(c)  # the gateway didn't answer


def test_an_outside_reader_reads_stand_ins_and_gets_no_extra_check(conn, monkeypatch):
    from types import SimpleNamespace

    from cryptography.fernet import Fernet

    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import anonymiser as an
    _routes(monkeypatch, [{"alias": "local-reader", "model": "anthropic/claude-x"}])
    c = _cfg(presidio=False)
    ctx = SimpleNamespace(c=c)
    assert llm_jobs.Ctx.stand_ins.fget(ctx) is True

    class Sweep:
        calls = 0

        def complete_json(self, *a, **k):
            Sweep.calls += 1
            return {"items": [{"text": "quintessa", "kind": "person"}]}

    a = an.Anonymiser(conn, c, keyring=an.Keyring(Fernet.generate_key().decode()), llm=Sweep(), name_detector=None)
    assert a.clean_text("ask quintessa", True)[0] == "ask quintessa" and Sweep.calls == 0
    gate._forget_place()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen3:14b"}])
    assert llm_jobs.Ctx.stand_ins.fget(ctx) is False
    assert a.clean_text("ask quintessa", True)[0] == "ask Person_001" and Sweep.calls == 1


def test_the_extra_check_doesnt_run_while_the_place_isnt_known(conn, monkeypatch):
    """It would show your own model what the other checks missed, wherever that is (#464)."""
    from cryptography.fernet import Fernet

    from tealeaves.privacy import anonymiser as an
    _routes(monkeypatch, None)
    c, asked = _cfg(presidio=False), []

    class Sweep:
        def complete_json(self, *a, **k):
            asked.append(a)
            return {"items": []}
    a = an.Anonymiser(conn, c, keyring=an.Keyring(Fernet.generate_key().decode()), llm=Sweep(), name_detector=None)
    assert gate.reader_place(c) == "unknown" and a.clean_text("ask quintessa", True)[0] == "ask quintessa"
    a.name_detector = type("Finds", (), {"find": lambda self, texts: [[] for _ in texts]})()
    with pytest.raises(an.ExtraCheckUnavailable):
        a.pseudonymise("ask quintessa", "mcp:summaries", every_check=True)
    assert not asked and not a.swept


# ---------- the checks ----------

TRAINED = {"kind": "trained", "model": "v1", "threshold": 0.5, "trained_at": "2026-12-20T00:00:00+00:00", "seed": 7,
           "test_share": 0.2, "archive_id": "archive-a"}
GLINER = {"kind": "gliner", "model": "urchade/gliner_multi-v2.1", "threshold": 0.5}


KEY = b"a synthetic key"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(names_train, "forgotten_key", lambda: KEY)


WHERE = hashlib.sha256(json.dumps([["", "", ""]]).encode()).hexdigest()[:12]   # a route with no address of its own
MADE_WITH = {"reader": {"model": "ollama/qwen3:14b", "route": WHERE, "revision": None},
             "parts": anonymiser.detector_versions()}


def _measured(conn, **over):
    r = {"mentions": 400, "capitalised": 100, "missed_with_model_caps": 8, "missed_with_model_caps_lower": 6,
         "held_out_mentions": 120, "held_out_missed": 2, "sweep": True, "model": TRAINED, "at": time.time(),
         "passes": gate.passes(_cfg(name_model={"enabled": True})), "made_with": MADE_WITH, **over}
    cfg.set_state(conn, "anonymiser_archive_recall", r)
    cfg.set_state(conn, "archive_id", "archive-a")  # the archive TRAINED was trained on
    names_train.keep_unseen(conn, KEY, TRAINED["trained_at"], {"espie"})


def _all_good(monkeypatch, serving=TRAINED):
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen3:14b"}])
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": True, **serving})
    return _cfg(name_model={"enabled": True})


def _by_key(st):
    return {ch["key"]: ch for ch in st["checks"]}


def test_the_gate_opens_when_every_check_passes(conn, monkeypatch):
    c = _all_good(monkeypatch)
    _measured(conn)
    st = gate.status(conn, c)
    assert st["open"] and gate.reasons(st) == []
    rec = _by_key(st)["recall"]
    # a trained model: only the people it held out of training count, as it learned the others' names
    assert rec["recall"] == pytest.approx(1 - 2 / 120) and rec["mentions"] == 120 and rec["held_out"]
    assert rec["lower_recall"] is None and rec["measured"] == "trained, v1"
    assert _by_key(st)["name_model"]["model"] == "trained, v1"


def test_a_gliner_measurement_counts_every_name(conn, monkeypatch):
    """GLiNER learned none of these names, so all of them count."""
    c = _all_good(monkeypatch, GLINER)
    _measured(conn, model=GLINER, held_out_mentions=0)
    st = gate.status(conn, c)
    rec = _by_key(st)["recall"]
    assert st["open"] and rec["recall"] == pytest.approx(0.98) and rec["mentions"] == 400 and not rec["held_out"]
    assert rec["lower_recall"] == pytest.approx(0.98)


def test_both_thresholds_of_gliner_2_tell_one_model_from_another(conn, monkeypatch):
    """One for text with spaces and one for text without (#8): a measurement counts only with the two that are served."""
    model = {"kind": "gliner2", "model": "fastino/gliner2-multi-v1", "threshold": 0.35, "threshold_unspaced": 0.2}
    for serving, state in ((model, "ok"), ({**model, "threshold_unspaced": 0.35}, "other_model"), ({**model, "threshold": 0.2}, "other_model")):
        c = _all_good(monkeypatch, serving)
        _measured(conn, model=model)
        assert _by_key(gate.status(conn, c))["recall"]["state"] == state


def test_a_trained_models_names_it_learned_dont_open_the_gate(conn, monkeypatch):
    """98% over every name, but only 90% on the people it never saw: shut."""
    c = _all_good(monkeypatch)
    _measured(conn, held_out_missed=12)
    st = gate.status(conn, c)
    assert not st["open"] and _by_key(st)["recall"]["state"] == "low"


@pytest.mark.parametrize("serving", [
    GLINER,                                                     # measured the trained model, GLiNER serves
    {**TRAINED, "trained_at": "2026-12-21T00:00:00+00:00"},     # trained again since
    {**TRAINED, "threshold": 0.4},                              # threshold changed since
])
def test_a_measurement_of_another_model_doesnt_count(conn, monkeypatch, serving):
    c = _all_good(monkeypatch, serving)
    _measured(conn)
    names_train.keep_unseen(conn, KEY, "2026-12-21T00:00:00+00:00", {"espie"})
    st = gate.status(conn, c)
    assert not st["open"] and _by_key(st)["recall"]["state"] == "other_model"
    assert gate.reasons(st) == ["names caught on your own chats were measured with another name model than the one "
                                "running now"]


@pytest.mark.parametrize("over,state,reason", [
    ({"sweep": False}, "not_measured", "haven't been measured"),
    ({"model": None}, "not_measured", "haven't been measured"),
    ({"model": "trained v1"}, "not_measured", "haven't been measured"),  # from before the model was recorded
    ({"held_out_mentions": 50, "held_out_missed": 0}, "too_few", "read too few names"),
    ({"at": time.time() - 40 * 86400}, "old", "out of date"),
    ({"held_out_missed": 20}, "low", "too few names were caught"),
    ({"held_out_mentions": 0}, "too_few", "read too few names"),
])
def test_the_recall_check(conn, monkeypatch, over, state, reason):
    c = _all_good(monkeypatch)
    _measured(conn, **over)
    st = gate.status(conn, c)
    assert not st["open"] and _by_key(st)["recall"]["state"] == state and reason in gate.reasons(st)[0]


@pytest.mark.parametrize("trained_on,state,reason", [
    ({"archive_id": "archive-b"}, "other_archive", "the name model was trained on another archive"),
    ({"archive_id": None}, "unknown_archive", "it isn't known which archive the name model was trained on"),
    ({}, "unknown_archive", "it isn't known which archive the name model was trained on"),  # no such key at all
])
def test_weights_of_another_archive_keep_the_gate_shut(conn, monkeypatch, trained_on, state, reason):
    """#231: the people a model held out are picked by their ids, so weights trained before a wipe are measured
    against the wrong people. However many names were read and caught, the gate stays shut with its own reason and
    no recall figure."""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    serving = {k: v for k, v in TRAINED.items() if k != "archive_id"} | trained_on
    c = _all_good(monkeypatch, serving)
    _measured(conn, model=serving, held_out_mentions=5000, held_out_missed=0)
    st = gate.status(conn, c)
    rec = _by_key(st)["recall"]
    assert not st["open"] and rec["state"] == state and "recall" not in rec and "mentions" not in rec
    assert [r.split(",")[0] for r in gate.reasons(st)] == [reason]
    assert _by_key(st)["name_model"]["ok"]  # it still answers, and still replaces the names it finds
    detail = _gate_rows(st, ZoneInfo("UTC"))[0]["detail"]
    assert "%" not in detail and "names-train --replace" in detail and "NAME_MODEL__KIND=gliner2 in .env" in detail
    assert "restart the names service" in detail and "anonymiser-eval --archive" in detail
    # the same before anything is measured, and from the last measurement while the service doesn't answer
    cfg.clear_state(conn, "anonymiser_archive_recall")
    assert _by_key(gate.status(conn, c))["recall"]["state"] == state
    _measured(conn, model=serving)
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": False})
    assert _by_key(gate.status(conn, c))["recall"]["state"] == state


def test_a_database_without_an_archive_id_matches_no_trained_weights(conn, monkeypatch):
    c = _all_good(monkeypatch)
    _measured(conn)
    cfg.clear_state(conn, "archive_id")
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "other_archive"
    assert cfg.get_state(conn, "archive_id") is None  # checking the gate makes none


def test_only_gliner_needs_no_archive(conn):
    cfg.set_state(conn, "archive_id", "archive-a")
    assert gate.archive_problem(conn, GLINER) is None and gate.archive_problem(conn, GLINER | {"kind": "gliner2"}) is None and gate.archive_problem(conn, TRAINED) is None
    assert gate.archive_problem(conn, {"model": "v1"}) == "unknown_archive"  # a service that doesn't say its kind


def test_a_measurement_that_didnt_know_the_archive_doesnt_count_for_the_same_weights(conn, monkeypatch):
    """A names service from before #231 doesn't say the archive; once it does, the measurement is made again."""
    c = _all_good(monkeypatch)
    _measured(conn, model={k: v for k, v in TRAINED.items() if k != "archive_id"})
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "other_model"


GROUPED = {**TRAINED, "test_share": 0.0, "groups": 5}


def _in_groups(conn, c, **over):
    _measured(conn, model=GROUPED, held_out_mentions=None, held_out_missed=None)  # anonymiser-eval on those weights
    cfg.set_state(conn, gate.GROUPS_KEY, {
        "held_out_mentions": 120, "held_out_missed": 2, "sweep": True, "model": GROUPED, "at": time.time(),
        "passes": gate.passes(c), "made_with": MADE_WITH, **over})


def test_weights_measured_in_groups_go_by_the_figure_from_their_training(conn, monkeypatch):
    """#316"""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch, GROUPED)
    _in_groups(conn, c)
    st = gate.status(conn, c)
    rec = _by_key(st)["recall"]
    assert st["open"] and rec["mentions"] == 120 and rec["recall"] == pytest.approx(1 - 2 / 120)
    detail = _gate_rows(st, ZoneInfo("UTC"))[0]["detail"]
    assert detail.startswith("98.3% of 120 names of people left out of training in turn, in 5 groups, measured ")
    assert detail.endswith("This measures the way the model is trained, not these exact weights.")
    # and a model with a held-out share goes on by anonymiser-eval, whatever a run in groups kept
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": True, **TRAINED})
    _measured(conn, held_out_missed=12)
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "low"


@pytest.mark.parametrize("over,serving,state,says", [
    ({"held_out_mentions": 99, "held_out_missed": 0}, {}, "too_few", "at least 100 names"),
    ({"held_out_missed": 12}, {}, "low", "Needs 95%"),
    ({"at": time.time() - 40 * 86400}, {}, "old", "older than 30 days"),
    ({"sweep": False}, {}, "not_measured", "isn't in this database"),
    ({"model": None}, {}, "not_measured", "isn't in this database"),
    ({"passes": {"presidio": False, "regions": []}}, {}, "other_settings", "makes the extra check, has changed"),
    ({"passes": None}, {}, "other_settings", "makes the extra check, has changed"),
    ({}, {"trained_at": "2026-12-21T00:00:00+00:00"}, "other_model", "restart the names service"),
    ({}, {"threshold": 0.4}, "other_model", "restart the names service"),
    ({"model": TRAINED}, {}, "other_model", "restart the names service"),
    ({}, {"archive_id": "archive-b"}, "other_archive", "another archive"),
])
def test_a_figure_in_groups_that_doesnt_count_keeps_the_gate_shut(conn, monkeypatch, over, serving, state, says):
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch, {**GROUPED, **serving})
    _in_groups(conn, c, **over)
    st = gate.status(conn, c)
    assert not st["open"] and _by_key(st)["recall"]["state"] == state and len(gate.reasons(st)) == 1
    assert says in _gate_rows(st, ZoneInfo("UTC"))[0]["detail"]


def test_a_changed_setting_of_the_other_passes_ends_a_figure_in_groups(conn, monkeypatch):
    c = _all_good(monkeypatch, GROUPED)
    _in_groups(conn, c)
    for changed in ({"regions": ["sg"]}, {"presidio": False}):
        other = _cfg(name_model={"enabled": True}, **changed)
        assert _by_key(gate.status(conn, other))["recall"]["state"] == "other_settings"
    with monkeypatch.context() as m:
        m.setenv("LLM_BASE_URL", "http://another-gateway/v1")
        assert gate._recall_check(conn, c, GROUPED)["state"] == "other_settings"
    c.data["analysis"]["models"]["local"] = "another-reader"  # it now answers the extra check
    assert gate._recall_check(conn, c, GROUPED)["state"] == "other_settings"


@pytest.mark.parametrize("model", [TRAINED, GLINER])
def test_a_changed_setting_of_the_other_passes_ends_any_measurement(conn, monkeypatch, model):
    """#337: a figure measured with Presidio on said nothing about the anonymiser once it was off."""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch, model)
    _measured(conn, model=model)
    assert gate.status(conn, c)["open"]
    other = _cfg(name_model={"enabled": True}, presidio=False)
    st = gate.status(conn, other)
    assert _by_key(st)["recall"]["state"] == "other_settings" and not st["open"]
    assert "run anonymiser-eval --archive again" in _gate_rows(st, ZoneInfo("UTC"))[0]["detail"]
    _measured(conn, model=model, passes=None)  # measured before the passes were kept
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "other_settings"


def test_a_trained_model_measured_without_knowing_its_unseen_names_keeps_the_gate_shut(conn, monkeypatch):
    """#337"""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch)
    _measured(conn)
    assert gate.status(conn, c)["open"]
    _measured(conn, held_out_mentions=None, held_out_missed=None)
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "unknown_names"
    _measured(conn, passes=None)  # said at once, not after a measurement that can't help
    cfg.clear_state(conn, names_train.UNSEEN_KEY)
    st = gate.status(conn, c)
    assert _by_key(st)["recall"]["state"] == "unknown_names" and not st["open"] and len(gate.reasons(st)) == 1
    detail = _gate_rows(st, ZoneInfo("UTC"))[0]["detail"]
    assert detail.startswith("It isn't known which names the name model never saw") and "--replace" in detail


def test_weights_measured_in_groups_without_a_figure_are_shut(conn, monkeypatch):
    c = _all_good(monkeypatch, GROUPED)
    _measured(conn, model=GROUPED, held_out_mentions=5000, held_out_missed=0)  # everyone was learned from
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "not_measured"


def test_never_measured_is_shut(conn, monkeypatch):
    cfg.set_state(conn, "archive_id", "archive-a")
    names_train.keep_unseen(conn, KEY, TRAINED["trained_at"], {"espie"})
    st = gate.status(conn, _all_good(monkeypatch))
    assert _by_key(st)["recall"]["state"] == "not_measured" and not st["open"]


def test_the_name_model_extra_check_and_reader_checks(conn, monkeypatch):
    from tealeaves import health
    _measured(conn)
    c = _all_good(monkeypatch)
    st = gate.status(conn, _cfg())
    assert _by_key(st)["name_model"]["state"] == "off" and gate.reasons(st) == ["the name model is off"]
    monkeypatch.setattr(names.RemoteDetector, "health", lambda self: {"ok": False})
    assert _by_key(gate.status(conn, c))["name_model"]["state"] == "down"
    _all_good(monkeypatch)
    off = _cfg(name_model={"enabled": True}, llm_sweep=False)
    assert gate.reasons(gate.status(conn, off)) == ["the extra check is off"]
    health.mark_down(conn, "connection refused")
    assert gate.reasons(gate.status(conn, c)) == ["your model isn't answering, so the extra check can't run"]
    health.mark_ok(conn)
    gate._forget_place()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "anthropic/claude-x"}])
    assert gate.reasons(gate.status(conn, c)) == [
        "your own model is at an outside address, or its address isn't known, so the extra check doesn't run",
        "your own model is at an outside address, or the model gateway doesn't list it or doesn't show its address"]
    gate._forget_place()
    _routes(monkeypatch, None)
    assert gate.reasons(gate.status(conn, c)) == [
        "your own model is at an outside address, or its address isn't known, so the extra check doesn't run",
        "where your own model runs couldn't be checked"]


def test_remote_detector_health(monkeypatch):
    import httpx

    class R:
        def __init__(self, payload, status=200):
            self.payload, self.status = payload, status

        def raise_for_status(self):
            if self.status >= 400:
                raise RuntimeError("bad")

        def json(self):
            return self.payload

    det = names.RemoteDetector("http://names:8082", timeout=60)
    seen = []
    monkeypatch.setattr(httpx, "get", lambda url, timeout, **way: seen.append((url, timeout)) or R({"ok": True}))
    assert det.health() == {"ok": True} and seen == [("http://names:8082/health", 3.0)]
    monkeypatch.setattr(httpx, "get", lambda url, timeout, **way: R(["not", "a", "dict"]))
    assert det.health() == {"ok": False}
    monkeypatch.setattr(httpx, "get", lambda url, timeout, **way: R({}, 503))
    assert det.health() == {"ok": False}


# ---------- Claude's label tasks wait while it is shut ----------

def test_label_tasks_wait_while_the_gate_is_shut_and_nothing_goes_out(conn):
    from types import SimpleNamespace

    from tealeaves import check_jobs
    ctx = SimpleNamespace(conn=conn, c=_cfg())
    out = check_jobs.next_tasks(ctx)
    assert out["tasks"] == []
    assert out["notes"][0].startswith("Label tasks wait until the privacy checks in tealeaves pass: ")
    assert "the name model is off" in out["notes"][0] and out["notes"][0].endswith("The Requests page in tealeaves lists them.")
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0


# ---------- the extra check reads all of a long text ----------

def test_the_extra_check_reads_a_long_text_in_overlapping_pieces(monkeypatch):
    from tealeaves.privacy import anonymiser as an
    an._sweep_cache_clear()
    monkeypatch.setattr(an, "SWEEP_CHARS", 100)
    monkeypatch.setattr(an, "SWEEP_OVERLAP", 20)
    read = []

    class Model:
        def complete_json(self, job, messages, schema, route, with_names=True):
            text = messages[1]["content"]
            read.append(text)
            items = [{"text": "Quintessa", "kind": "person"}] if "Quintessa" in text else []
            return {"items": items + ([{"text": "mirelda", "kind": "person"}] if "mirelda" in text else [])}

    text = ("filler words here " * 20) + "ask mirelda lah"
    finds = an._sweep_cached(Model(), text)
    assert len(read) > 2 and all(len(t) <= 100 for t in read)
    assert finds == [{"text": "mirelda", "kind": "person"}]  # found past the first piece
    text = ("filler words, Quintessa here " * 12)
    assert an._sweep_cached(Model(), text) == [{"text": "Quintessa", "kind": "person"}]  # once, not once a piece
    assert an._sweep_cached(Model(), "short") == [] and read[-1] == "short"
    an._sweep_cache_clear()


# ---------- the test set doesn't count a re-cased or half-replaced name as caught ----------

def test_a_name_left_in_another_case_or_by_half_is_a_miss():
    from tealeaves.__main__ import _left
    assert _left("Zed Quint", "said zed quint") and _left("Zed Quint", "said Person_001 quint")
    assert _left("Zorblax", "ZORBLAX came")
    assert not _left("Zed Quint", "said Person_001 later") and not _left("Zorblax", "zorblaxes came")
    assert not _left("Jo Lee", "Person_001 said")  # parts shorter than three characters don't count alone


# ---------- the pages ----------

def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _flat(page):
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


def test_privacy_lists_each_check_in_words(conn, secrets, monkeypatch):
    _routes(monkeypatch, None)
    conn.commit()
    page = _flat(_client().get("/requests/checks").text)
    assert "Before free text goes out" in page and "they wait and nothing of them is sent" in page
    assert "Names caught on your own chats Not yet. Not measured yet" in page
    assert "Name model Not yet. Off. Train it, set TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED=true in .env and run docker compose --profile names up -d." in page
    assert "Your own model Not yet. The app can't tell where it runs" in page
    assert "Until it can, your own model reads stand-ins only. What it reads gets the check for capitalised words, but not the extra check. List it in the model gateway" in page
    _all_good(monkeypatch)
    gate._forget_place()
    monkeypatch.setattr("tealeaves.api.pages.requests.gate.status", lambda conn, c: {"open": True, "checks": [
        {"key": "recall", "ok": True, "state": "ok", "recall": 0.981, "mentions": 412, "need": 0.95,
         "lower_recall": 0.975, "at": datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc),
         "measured": "gliner, urchade/gliner_multi-v2.1"},
        {"key": "name_model", "ok": True, "state": "ok", "model": "trained, v1"},
        {"key": "extra_check", "ok": True, "state": "ok"}, {"key": "reader", "ok": True, "state": "lan"}]})
    page = _flat(_client().get("/requests/checks").text)
    assert "They all pass." in page
    assert ("Names caught on your own chats Passes. 98.1% of 412 names, 97.5% of those written in lower case, "
            "measured 20 Dec with gliner, urchade/gliner_multi-v2.1. Needs 95%.") in page
    assert "Name model Passes. On and answering (trained, v1)." in page
    assert "Extra check Passes. On: your own model reads each payload" in page
    assert "Your own model Passes. On this network." in page


def test_gate_rows_say_each_state():
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    at = datetime.now(timezone.utc) - timedelta(days=1)
    base = {"recall": 0.9, "mentions": 80, "need": 0.95, "lower_recall": None, "at": at, "measured": "trained, v1",
            "held_out": True}
    rows = _gate_rows({"checks": [
        {"key": "recall", "ok": False, "state": "other_model", **base},
        {"key": "recall", "ok": False, "state": "too_few", "least": 100, **base},
        {"key": "recall", "ok": False, "state": "old", "days": 30, **base},
        {"key": "recall", "ok": False, "state": "low", **base},
        {"key": "name_model", "ok": False, "state": "down"},
        {"key": "extra_check", "ok": False, "state": "off"},
        {"key": "extra_check", "ok": False, "state": "outside"},
        {"key": "extra_check", "ok": False, "state": "down"},
        {"key": "reader", "ok": False, "state": "outside"},
        {"key": "name_model", "ok": False, "state": "outside"},
        {"key": "recall", "ok": False, "state": "other_archive"},
        {"key": "recall", "ok": False, "state": "too_few", "least": 100, "groups": 3, **base}]}, ZoneInfo("Asia/Singapore"))
    details = [r["detail"] for r in rows]
    assert details.pop(0).endswith("The names service runs another model, version, threshold or training now; run "
                                   "anonymiser-eval --archive again.")
    assert details[0].startswith("90.0% of 80 names of people the name model never saw in training, measured ")
    assert "with trained, v1" in details[0] and "at least 100 names" in details[0]
    assert "older than 30 days" in details[1] and details[2].endswith("Needs 95%.")
    assert details[3] == "On, but the names service isn't answering."
    assert details[4] == "Off in Settings, under Privacy checks."
    assert details[5].startswith("Off: your own model is at an outside address")
    assert details[6] == "Off: your model isn't answering."
    assert details[7].startswith("At an outside address, or the model gateway doesn't list it or doesn't show its address, so it is treated")
    # what is to be set is a line in .env: a new install has no config.yaml (#587)
    assert details[8].endswith("Set TEALEAVES__ANONYMISER__NAME_MODEL__URL in .env to one on your network and run docker compose up -d.")
    for detail in details[9:]:
        assert "or set TEALEAVES__ANONYMISER__NAME_MODEL__KIND=gliner2 in .env and run docker compose --profile names up -d." in detail
        assert "config.yaml" not in detail   # nor a restart alone, which keeps the settings the service had


@pytest.mark.parametrize("groups", [False, True])
def test_gate_rows_say_which_model_changed(groups):
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    ch = {"key": "recall", "ok": False, "recall": 0.96, "mentions": 200, "need": 0.95, "lower_recall": None,
          "at": datetime.now(timezone.utc) - timedelta(days=1), "measured": "trained, v1", "held_out": True,
          **({"groups": 5} if groups else {})}
    told = {state: _gate_rows({"checks": [{**ch, "state": state}]}, ZoneInfo("Asia/Singapore"))[0]["detail"]
            for state in ("unknown_models", "unknown_reader", "other_reader", "other_versions")}
    assert "isn't known which models it was measured with" in told["unknown_models"]
    assert "Your own model, which makes the extra check, is another one now." in told["other_reader"]
    assert "is another version now" in told["other_versions"] and "couldn't be checked" in told["unknown_reader"]
    for state, detail in told.items():
        again = "names-train" if groups else "anonymiser-eval --archive again"
        assert (again in detail) == (state != "unknown_reader"), state


def test_settings_say_why_an_outside_reader_reads_stand_ins(conn, monkeypatch):
    from tealeaves import models
    _routes(monkeypatch, [{"alias": "local-reader", "model": "anthropic/claude-x"}])
    models.record(conn, _cfg())
    assert "It is at an address outside your network. It reads stand-ins only" in models.roles(conn, _cfg())[0].note
    gate._forget_place()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/q"}])
    assert "outside" not in models.roles(conn, _cfg())[0].note


# ---------- the worker's record of where your own model runs (#102) ----------

def test_the_worker_records_the_place_only_when_it_changes_or_is_old(conn, monkeypatch):
    c = _cfg()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen"}])
    writes = []
    real_set = cfg.set_state
    monkeypatch.setattr(cfg, "set_state", lambda cn, k, v: writes.append(k) or real_set(cn, k, v))
    assert gate.record_place(conn, c) == "lan"
    rec = cfg.get_state(conn, gate.PLACE_KEY)
    assert rec["place"] == "lan" and rec["alias"] == "local-reader" and rec["base_url"] == c.get("llm.base_url")
    assert gate.record_place(conn, c) == "lan" and len(writes) == 1   # unchanged: nothing written
    _routes(monkeypatch, [{"alias": "local-reader", "model": "openai/x", "api_base": "https://8.8.8.8/v1"}])
    assert gate.record_place(conn, c) == "outside"
    assert writes == [gate.PLACE_KEY, gate.WAS_OUTSIDE_KEY, gate.PLACE_KEY]   # changed: written at once, and kept that it was
    cfg.set_state(conn, gate.PLACE_KEY, {**cfg.get_state(conn, gate.PLACE_KEY),
                                         "at": time.time() - gate.RECORD_REFRESH_SECONDS})
    writes.clear()
    assert gate.record_place(conn, c) == "outside" and len(writes) == 1   # old: rewritten so readers see it's current
    _routes(monkeypatch, None)
    assert gate.record_place(conn, c) is None and len(writes) == 1   # the gateway didn't answer: left to age out
    cfg.set_state(conn, gate.PLACE_KEY, {**cfg.get_state(conn, gate.PLACE_KEY), "place": "lan"})
    _routes(monkeypatch, [{"alias": "*", "model": "ollama/*"}])
    assert gate.record_place(conn, c) == "outside"   # it answered, and doesn't list the model (#467)


def _served(monkeypatch, *digests):
    from tealeaves import runs
    left = list(digests)
    monkeypatch.setattr(runs, "model_server_models", lambda c: None if left[0] is None else {
        "kind": "ollama", "models": {"qwen3:14b": left[0]}})


def test_another_model_behind_the_same_name_shuts_the_gate_until_measured_again(conn, monkeypatch):
    """#457: the name and the settings stay, but what reads isn't what was measured."""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch)
    _served(monkeypatch, "aaa")

    def measure():
        _measured(conn, made_with=gate.made_with(c, fresh=True))
        conn.commit()

    def state():
        gate._forget_place()
        return _by_key(gate.status(conn, c))["recall"].get("state")

    measure()
    assert gate.reasons(gate.status(conn, c)) == []
    _served(monkeypatch, "bbb")   # pulled again: the same name with other weights
    st = (gate._forget_place(), gate.status(conn, c))[1]
    assert gate.reasons(st) == ["names caught on your own chats were measured while your own model was another one"]
    detail = _gate_rows(st, ZoneInfo("Asia/Singapore"))[0]["detail"]
    assert detail.endswith("Your own model, which makes the extra check, is another one now. On the server, run "
                           "anonymiser-eval --archive again.")
    measure()
    assert gate.reasons(gate.status(conn, c)) == []
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/other"}])   # the name is routed elsewhere
    assert state() == "other_reader"
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen3:14b", "api_base": "http://10.0.0.9:11434"}])
    assert state() == "other_reader"   # the same name at another address
    measure()
    real = anonymiser.detector_versions()
    monkeypatch.setattr(anonymiser, "detector_versions", lambda: {**real, "spacy": "0.0.1"})
    assert state() == "other_versions"
    monkeypatch.setattr(anonymiser, "detector_versions", lambda: real)
    assert state() == "ok"
    monkeypatch.undo()


@pytest.mark.parametrize("without", [False, True])
def test_a_measurement_counts_only_while_the_same_models_read_the_same_texts(monkeypatch, without):
    """Also with the same packages installed."""
    parts = anonymiser.detector_versions()
    reader = None if without else {"model": "m", "revision": "r"}

    def counts(measured):
        return gate._made_with_others({"reader": reader, "parts": measured}, {"reader": reader, "parts": anonymiser.detector_versions()},
                                      "lan", without)
    assert counts(parts) is None and counts(anonymiser._installed()) == "other_versions"
    monkeypatch.setattr(anonymiser, "_WHO_READS", {"text with Chinese": "another way"})
    assert counts(parts) == "other_versions"


def test_a_model_server_that_doesnt_say_which_weights_it_has(conn, monkeypatch):
    """#457: a measurement made then counts while that stays so, and the page says what isn't noticed."""
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch)
    _served(monkeypatch, None)
    _measured(conn)
    st = gate.status(conn, c)
    assert gate.reasons(st) == []
    assert "doesn't say which weights it runs" in _gate_rows(st, ZoneInfo("Asia/Singapore"))[0]["detail"]
    gate._forget_place()
    _served(monkeypatch, "aaa")   # now it says, but nobody knows what it had then
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "unknown_models"
    _measured(conn, made_with=gate.made_with(c, fresh=True))
    st = gate.status(conn, c)
    assert gate.reasons(st) == [] and "which weights" not in _gate_rows(st, ZoneInfo("Asia/Singapore"))[0]["detail"]
    gate._forget_place()
    _served(monkeypatch, None)   # it stopped saying, and nothing recorded what it had
    assert _by_key(gate.status(conn, c))["recall"]["state"] == "unknown_reader"
    c.data["llm"] = {**c.data["llm"], "model_server": {"kind": "other"}}
    from tealeaves import runs
    monkeypatch.undo()
    monkeypatch.setattr(runs, "litellm_routes", lambda c: [{"alias": "local-reader", "model": "openai/x"}])
    assert gate.record_reader(conn, c)["revision"] is None   # a kind it doesn't know doesn't stop the worker


def test_only_a_new_look_renews_what_the_mcp_server_goes_by(conn, monkeypatch):
    """The MCP server has the gateway's key and not the model server's, so it goes by the worker's record of the weights (#511)."""
    from tealeaves import worker
    c = _cfg()
    monkeypatch.setattr(cfg.Config, "load", staticmethod(lambda conn=None: c))
    now = [time.time()]
    monkeypatch.setattr(gate.time, "time", lambda: now[0])
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen3:14b", "api_base": "http://192.168.1.9:11434"}])

    def look(served):
        """The worker looks once, and then the MCP server, which the model server tells nothing."""
        _served(monkeypatch, served)
        stop = threading.Event()
        monkeypatch.setattr(stop, "wait", lambda s: stop.set())
        worker.watch_reader(stop)
        gate._forget_place()
        _served(monkeypatch, None)
        return (gate.reader_model(c) or {}).get("revision")
    assert look("aaa") == "aaa"
    for _ in range(5):   # as long as a long import takes
        now[0] += gate.RECORD_REFRESH_SECONDS + 1
        assert look("aaa") == "aaa"
    at = cfg.get_state(conn, gate.READER_KEY)["at"]
    conn.commit()
    assert at == now[0]
    now[0] += gate.RECORD_REFRESH_SECONDS + 1
    assert look(None) == "aaa" and cfg.get_state(conn, gate.READER_KEY)["at"] == at   # a look that failed renews nothing
    conn.commit()
    now[0] = at + gate.RECORD_MAX_SECONDS + 1
    assert look(None) is None   # so it ends, as before
    assert look("aaa") == "aaa" and look("bbb") == "bbb"   # and another answer holds at once


def test_the_worker_records_which_model_is_behind_the_name(conn, monkeypatch):
    c = _cfg()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen3:14b"}])
    _served(monkeypatch, "aaa")
    first = {"model": "ollama/qwen3:14b", "route": WHERE, "revision": "aaa"}
    assert gate.record_reader(conn, c) == first
    writes = []
    real_set = cfg.set_state
    monkeypatch.setattr(cfg, "set_state", lambda cn, k, v: writes.append(k) or real_set(cn, k, v))
    assert gate.record_reader(conn, c) == first and writes == []
    _served(monkeypatch, None)   # the model server is busy: still the weights it had
    assert gate.record_reader(conn, c) == first and writes == []
    old = cfg.get_state(conn, gate.READER_KEY)   # but not for good: they could be others by now
    real_set(conn, gate.READER_KEY, {**old, "seen": time.time() - gate.RECORD_MAX_SECONDS - 5})
    assert gate.record_reader(conn, c) == {**first, "revision": None} and writes == [gate.READER_KEY]
    assert gate.record_reader(conn, c) == {**first, "revision": None}
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/other"}])
    assert gate.record_reader(conn, c)["model"] == "ollama/other" and writes == [gate.READER_KEY] * 2
    _routes(monkeypatch, None)
    assert gate.record_reader(conn, c) is None and len(writes) == 2
    conn.commit()

    def read(**rec):   # as the web app, which holds no key for the gateway
        cfg.set_state(conn, gate.READER_KEY, {"model": "m", "route": "w", "revision": "1", "base_url": c.get("llm.base_url"),
                                              "alias": "local-reader", "at": time.time(), **rec})
        conn.commit()
        gate._forget_place()
        return gate.reader_model(c)

    assert read() == {"model": "m", "route": "w", "revision": "1"}
    assert read(at=time.time() - gate.RECORD_MAX_SECONDS - 5) is None
    assert read(alias="another") is None and read(base_url="http://other") is None
    from tealeaves import db
    monkeypatch.setattr(db, "tx", lambda: 1 / 0)
    gate._forget_place()
    assert gate.reader_model(c) is None


def test_without_the_gateways_key_the_place_comes_from_the_workers_record(conn, monkeypatch):
    c = _cfg()
    _routes(monkeypatch, None)   # as in the web app and MCP server, which hold no key for the gateway
    base = c.get("llm.base_url")
    conn.commit()

    def recorded(**rec):
        gate._forget_place()
        cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": base, "alias": "local-reader", "rules": gate.PLACE_RULES,
                                             "at": time.time(), **rec})
        conn.commit()
        return gate.reader_place(c)

    assert gate.reader_place(c) == "unknown"   # no record yet
    assert recorded() == "lan"
    assert recorded(place="outside") == "outside"
    assert recorded(at=time.time() - gate.RECORD_MAX_SECONDS - 5) == "unknown"   # the worker stopped recording
    assert recorded(at=time.time() + 3600) == "unknown"                          # a time in the future isn't current
    assert recorded(alias="other-reader") == "unknown"                           # about another model
    assert recorded(base_url="http://elsewhere:4000/v1") == "unknown"            # about another gateway
    assert recorded(place="somewhere") == "unknown"


def test_a_database_error_reads_as_unknown(monkeypatch):
    from tealeaves import db
    _routes(monkeypatch, None)

    def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(db, "tx", broken)
    assert gate.reader_place(_cfg()) == "unknown"



def test_without_the_gateways_key_the_gateway_isnt_asked(conn, monkeypatch):
    """#102 follow-up: the web app and MCP server hold no key for the gateway, so asking it only put a 401 in its
    log every minute. They read the worker's record instead."""
    calls = _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen"}], key=False)
    c = _cfg()
    cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": c.get("llm.base_url"), "alias": "local-reader",
                                         "at": time.time(), "rules": gate.PLACE_RULES})
    conn.commit()
    assert gate.reader_place(c) == "lan" and calls == []
    gate._forget_place()
    _routes(monkeypatch, [{"alias": "local-reader", "model": "ollama/qwen"}], key=True)
    assert gate.reader_place(c) == "lan"   # with the key, as in the worker, it asks the gateway


def test_a_trained_model_from_before_someone_was_forgotten_asks_to_be_trained_again(conn, monkeypatch):
    from zoneinfo import ZoneInfo

    from tealeaves.api.pages.requests import _gate_rows
    c = _all_good(monkeypatch)
    _measured(conn)
    trained = datetime.fromisoformat(TRAINED["trained_at"])
    conn.execute("INSERT INTO persons (display_name, forgotten_at) VALUES ('Forgotten person', %s), "
                 "('Forgotten person', %s), ('Ann Example', NULL)",
                 (trained - timedelta(days=1), trained + timedelta(days=1)))
    st = gate.status(conn, c)
    check = _by_key(st)["name_model"]
    assert st["open"] and check["ok"] and check["forgotten_since"] == 1  # only the one forgotten after training
    row = next(r for r in _gate_rows(st, ZoneInfo("UTC")) if r["what"] == "Name model")
    assert row["detail"] == ("On and answering (trained, v1). It was trained before 1 person was forgotten, so it "
                             "still holds what it learned from their names. Train it again on the server: "
                             "names-train --replace.")
    # GLiNER learned nothing from the archive; a model without a training time can't be compared
    assert gate.forgotten_since(conn, GLINER) == 0
    assert gate.forgotten_since(conn, {**TRAINED, "trained_at": None}) == 0
    assert gate.forgotten_since(conn, {**TRAINED, "trained_at": "not a time"}) == 0
    assert gate.forgotten_since(conn, {**TRAINED, "trained_at": "2026-12-01T00:00:00"}) == 2  # no zone: UTC
    assert gate.forgotten_since(conn, None) == 0
