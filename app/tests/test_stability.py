"""What 1.x keeps stable (#162, docs/reference/stability.md): the config keys, the released migrations and the MCP
tools. Each test fails when the code and the page disagree, so a change to what is promised is always made on purpose,
on both."""
import asyncio
import hashlib
import json
import logging
import os
import re
from pathlib import Path

import pytest

import tealeaves.config as cfg
from conftest import checks_that_run
from test_check_jobs import keys  # noqa: F401 - a config and the pseudonym key, as a fixture
from test_cov_mcp_server import archive  # noqa: F401 - made-up people, rollups and findings, as a fixture

APP = Path(__file__).resolve().parents[1]
DOC = (APP.parent / "docs" / "reference" / "stability.md").read_text(encoding="utf-8")
MIGRATIONS = APP / "tealeaves" / "migrations"
MANIFEST = Path(__file__).parent / "stability" / "migrations.txt"
ANSWERS = Path(__file__).parent / "stability" / "mcp_answers.json"
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
DESTRUCTIVE = re.compile(r"\b(DROP\s+TABLE|DROP\s+COLUMN|DELETE\s+FROM|TRUNCATE)\b", re.IGNORECASE)


def _section(title: str) -> str:
    """The text of one '## title' section of the page, up to the next heading of the same level."""
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", DOC, re.MULTILINE | re.DOTALL)
    assert m, f"docs/reference/stability.md has no '## {title}' section"
    return m.group(1)


def _rows(text: str) -> list[list[str]]:
    """The cells of each table row in text, header and divider left out."""
    rows = [[c.strip() for c in line.strip().strip("|").split("|")]
            for line in text.splitlines() if line.startswith("| ")]
    return [r for r in rows[1:] if not set("".join(r)) <= set("- ")]


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in text.split("-")[0].split("."))


# ---------- config keys ----------

def test_the_page_lists_every_public_config_key_and_nothing_else():
    keys_part = _section("Config keys").split("### Retired config keys")[0]
    listed = set(re.findall(r"^- \w+: (.*)$", keys_part, re.MULTILINE))
    listed = {k for line in listed for k in re.findall(r"`([^`]+)`", line)}
    public = cfg.public_keys()
    assert not public - listed, \
        f"add to docs/reference/stability.md (a new key is free, see the rule): {sorted(public - listed)}"
    assert not listed - public, f"a key left the code without being retired: {sorted(listed - public)}"


def test_the_page_lists_every_retired_key_with_its_new_name_and_release():
    rows = _rows(_section("Config keys").split("### Retired config keys")[1])
    on_page = {r[0].strip("`"): (r[1].strip("`"), r[2]) for r in rows}
    assert on_page == cfg.RETIRED_KEYS
    for old, (new, _release) in cfg.RETIRED_KEYS.items():
        public = cfg.public_keys()
        assert old not in public and (new in public or any(k.startswith(f"{new}.") for k in public))  # a key or section


def test_the_retired_ollama_url_is_read_as_the_model_server_url():
    data = {"llm": {"ollama_url": "http://gpu-box:11434"}}
    assert cfg.upgrade_old_names(data) == ["llm.ollama_url"]
    assert data == {"llm": {"model_server": {"url": "http://gpu-box:11434"}}}
    # the new key beside it wins, and another kind's server never took the old one
    data = {"llm": {"ollama_url": "http://old:11434", "model_server": {"url": "http://new:11434"}}}
    cfg.upgrade_old_names(data)
    assert data["llm"] == {"model_server": {"url": "http://new:11434"}}
    data = {"llm": {"ollama_url": "http://old:11434", "model_server": {"kind": "openai"}}}
    cfg.upgrade_old_names(data)
    assert data["llm"] == {"model_server": {"kind": "openai"}}


def test_keys_tealeaves_doesnt_read_are_found_but_open_maps_and_lists_are_not_checked():
    data = {"timezone": "UTC", "anonymiser": {"presidio": True, "places_level": "town",
                                              "name_model": {"enabled": True, "thresold": 0.4}},
            "llm": {"model_server": {"ids": {"local-reader": "my-model"}}},
            "filters": {"exclude": {"chats": [1], "people": [2]}}, "me": {"names": ["Ann Example"]},
            "analysis": {"routes": {"check_labels": "mcp", "topics": "local"}}, "nonsense": 1}
    assert cfg.unknown_keys(data) == ["anonymiser.name_model.thresold", "anonymiser.places_level", "nonsense"]
    assert cfg.unknown_keys({}) == [] and cfg.unknown_keys(None) == []


def test_the_example_config_uses_only_keys_tealeaves_reads():
    import yaml
    data = yaml.safe_load((APP / "config" / "config.example.yaml").read_text(encoding="utf-8"))
    assert cfg.upgrade_old_names(data) == [] and cfg.unknown_keys(data) == []


def test_loading_warns_once_about_retired_and_unknown_keys(tmp_path, monkeypatch, caplog):
    p = tmp_path / "config.yaml"
    p.write_text("llm:\n  ollama_url: http://gpu-box:11434\nanonymiser:\n  places_level: town\n")
    monkeypatch.setattr(cfg, "config_path", lambda: p)
    monkeypatch.setattr(cfg, "_warned_old_names", False)
    monkeypatch.setattr(cfg, "_warned_unknown", False)
    with caplog.at_level(logging.WARNING, logger="tealeaves.config"):
        c = cfg.Config(cfg.load_yaml())
        cfg.load_yaml()
    assert c.get("llm.model_server.url") == "http://gpu-box:11434" and c.get("llm.ollama_url") is None
    assert caplog.text.count("retired names") == 1 and "llm.ollama_url (now llm.model_server.url)" in caplog.text
    assert caplog.text.count("doesn't read") == 1 and "anonymiser.places_level" in caplog.text


# ---------- migrations ----------

def _manifest() -> dict[str, str]:
    return dict(line.split() for line in MANIFEST.read_text().splitlines() if line.strip())


def test_released_migrations_never_change():
    for name, digest in _manifest().items():
        f = MIGRATIONS / name
        assert f.exists(), f"{name} was released and must stay"
        assert hashlib.sha256(f.read_bytes()).hexdigest() == digest, f"{name} was released and must not change"


def test_a_new_migration_is_recorded_and_sorts_after_every_released_one():
    released = _manifest()
    files = sorted(p.name for p in MIGRATIONS.glob("*.sql"))
    assert files == sorted(released), f"add to tests/stability/migrations.txt: {sorted(set(files) - set(released))}"
    assert list(released) == sorted(released), "migrations.txt is in name order"


def test_every_migration_that_deletes_data_is_on_the_page():
    listed = {r[0].strip("`") for r in _rows(_section("Database migrations"))}
    deleting = {f.name for f in MIGRATIONS.glob("*.sql")
                if DESTRUCTIVE.search("\n".join(line.split("--")[0] for line in f.read_text().splitlines()))}
    assert deleting == listed


# ---------- MCP tools ----------

def _tools() -> dict[str, str]:
    from tealeaves.mcp_server import server as s

    tools = asyncio.run(super(s.ScopedServer, s.server).list_tools())
    out = {}
    for t in tools:
        sch = t.input_schema or {}
        req = set(sch.get("required", []))
        out[t.name] = ", ".join(f"`{p}`" + ("" if p in req else "?") for p in sch.get("properties", {})) or "none"
    return out


def test_the_page_lists_every_mcp_tool_with_its_parameters():
    from tealeaves.mcp_server import tokens
    current, removed = _section("MCP tools").split("### Removed MCP tools")
    on_page = {r[0].strip("`"): r[1] for r in _rows(current)}
    assert on_page == _tools()
    assert {r[0].strip("`"): r[1].strip("`") for r in _rows(removed)} == tokens.REMOVED_TOOLS


def test_every_tool_on_the_page_is_one_a_token_can_be_given():
    from tealeaves.mcp_server import tokens
    assert set(_tools()) == {*tokens.TOOLS, tokens.MESSAGES_TOOL}
    assert set(tokens.REMOVED_TOOLS.values()) <= set(tokens.TOOLS) and not set(tokens.REMOVED_TOOLS) & set(tokens.TOOLS)


def _too_early(retired: str, removed: str) -> bool:
    """Whether the deprecation rule keeps a name retired in one release past the release said to remove it (#284)."""
    old, new = _version(retired), _version(removed)
    if old[0] == new[0]:  # the same major release: only before 1.0.0, and not before the next minor release
        return old[0] > 0 or new[1:] < (old[1] + 1, 0)
    return new[1:] != (0, 0)  # removed in a major release itself, never in the middle of one


def test_the_rule_keeps_a_retired_name_until_the_next_major_release():
    assert _too_early("1.3.0", "1.4.0") and _too_early("1.3.0", "1.9.0") and _too_early("1.3.0", "2.1.0")
    assert not _too_early("1.3.0", "2.0.0") and not _too_early("2.1.0", "3.0.0")
    assert _too_early("0.12.0", "0.12.1") and not _too_early("0.12.0", "0.13.0")
    assert not _too_early("0.12.0", "1.0.0") and _too_early("0.12.0", "1.1.0") and not _too_early("0.12.0", "2.0.0")


def test_no_tool_was_removed_earlier_than_the_rule_allows():
    for old, _new, retired, removed in _rows(_section("MCP tools").split("### Removed MCP tools")[1]):
        assert not _too_early(retired, removed), f"{old} had to keep working longer (the deprecation rule)"


# ---------- what the MCP tools answer ----------
# stability/mcp_answers.json holds, for each tool, the fields of its answer on made-up data and the type of each. A
# name in brackets says which of a tool's answers it is, and "*" stands for a key that is data (a stand-in, a metric,
# a job type). "map" is a map checked no further: ratings follow the prompt version given beside them, and
# answer_schema describes itself. "list" is a list that is often empty.

TYPES = {"text": str, "number": (int, float), "yes or no": bool, "map": dict, "list": list, "null": type(None)}


def _changes(shape, value, at: str) -> list[str]:
    """How value differs from the recorded shape: fields gone, fields not recorded yet and types that changed."""
    if isinstance(shape, str):
        ok = any(isinstance(value, TYPES[t]) and (t == "yes or no" or not isinstance(value, bool))
                 for t in shape.split(" | "))
        return [] if ok else [f"{at} was {shape} and is now {type(value).__name__}"]
    if not isinstance(value, type(shape)):
        return [f"{at} was a {type(shape).__name__} and is now {type(value).__name__}"]
    if not value:
        return [f"{at} is empty, so its fields aren't checked"]
    if isinstance(shape, list):
        return [c for item in value for c in _changes(shape[0], item, f"{at}[]")]
    if set(shape) == {"*"}:
        return [c for item in value.values() for c in _changes(shape["*"], item, f"{at}.*")]
    return ([f"{at}.{k} was removed or renamed" for k in shape if k not in value]
            + [f"{at}.{k} is new: add it to mcp_answers.json" for k in value if k not in shape]
            + [c for k in shape if k in value for c in _changes(shape[k], value[k], f"{at}.{k}")])


def _check_answers(got: dict[str, dict]) -> None:
    recorded = json.loads(ANSWERS.read_text(encoding="utf-8"))
    assert [c for name, answer in got.items() for c in _changes(recorded[name], answer, name)] == []


def test_a_change_to_an_answer_is_noticed():
    shape = {"people": [{"person": "text", "last": "number | null"}], "jobs": {"*": "number"}, "on": "yes or no"}
    same = {"people": [{"person": "Person_001", "last": None}, {"person": "Person_002", "last": 2.5}],
            "jobs": {"summaries": 1}, "on": True}
    assert _changes(shape, same, "tool") == []
    other = {"people": [{"name": "Person_001", "last": "2"}], "jobs": {}, "on": 1}
    assert _changes(shape, other, "tool") == [
        "tool.people[].person was removed or renamed", "tool.people[].name is new: add it to mcp_answers.json",
        "tool.people[].last was number | null and is now str", "tool.jobs is empty, so its fields aren't checked",
        "tool.on was yes or no and is now int"]
    assert _changes({"people": ["text"]}, {"people": "none"}, "tool") == ["tool.people was a list and is now str"]
    assert _changes("number", True, "n") == ["n was number and is now bool"]


def test_every_tool_has_a_recorded_answer():
    from tealeaves.mcp_server import tokens
    recorded = json.loads(ANSWERS.read_text(encoding="utf-8"))
    assert {name.split(" (")[0] for name in recorded} == {*tokens.TOOLS, tokens.MESSAGES_TOOL}


@needs_db
def test_the_read_tools_answer_with_the_recorded_fields(archive, keys, conn, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from test_cov_mcp_server import _fake_embedder, _token
    from tealeaves import app_index, llm
    from tealeaves.analysis import llm_jobs
    from tealeaves.mcp_server import server as s, tokens
    from tealeaves.privacy import gate
    now = datetime.now(timezone.utc)
    for source, status, hours in (("desktop_json", "done", 30), ("api", "done", 5), ("api", "running", 0)):
        conn.execute("""INSERT INTO imports (platform, source, status, started_at, finished_at)
                        VALUES ('telegram', %s, %s, %s, %s)""",
                     (source, status, now, None if status == "running" else now - timedelta(hours=hours)))
    for status in ("pending", "running", "awaiting_approval", "waiting_budget", "waiting_gate", "failed"):
        conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, finished_at) VALUES ('gpu', 'topics', %s, %s, %s)""",
                     (status, status, now if status == "failed" else None))
    for person in (archive["ana"], None):
        conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (%s, %s, 'life_event', 'moved house')",
                     (now, person))
    conn.execute("""INSERT INTO handles (platform, platform_user_id, person_id)
                    SELECT 'telegram', 'u' || id, id FROM persons""")
    cfg.set_state(conn, "telegram_signed_out", "ended")
    ana = _token(conn, archive["ana"])
    _fake_embedder(monkeypatch)
    c = cfg.Config.load(conn)
    llm_jobs.job_embed_sessions(llm_jobs.Ctx(conn, c, llm.LLM(c), job_id=None), {})
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": True, "checks": []})
    checks_that_run(monkeypatch)
    tokens.create(conn, "app", ["search"])
    assert app_index.prepare(conn, c, llm.LLM(c))[0]   # and search the vectors of their text with stand-ins
    got = {"list_people": s.list_people(), "person_profile": s.person_profile(ana), "self_profile": s.self_profile(),
           "get_metrics": s.get_metrics(["messages"], ana), "open_loops": s.open_loops(),
           "import_status": s.import_status(), "summaries": s.summaries(), "topics": s.topics(),
           "life_events": s.life_events(), "search": s.search("dinner"),
           "person_profile (unknown person)": s.person_profile("Person_404")}
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": False, "checks": [
        {"key": "extra_check", "ok": False, "state": "off"}]})
    got |= {"person_profile (privacy checks not passing)": s.person_profile(ana),
            "self_profile (privacy checks not passing)": s.self_profile(),
            "open_loops (privacy checks not passing)": s.open_loops()}
    _check_answers(got)


@needs_db
def test_the_check_tools_answer_with_the_recorded_fields(conn, keys, gate_open):
    from test_check_jobs import _archive, _as, _caller, _cfg, _model_pairs, _reply
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server as s
    arch = _archive(conn)
    check_jobs.start(conn, _cfg())
    _model_pairs(conn, arch)
    caller = _caller(conn)
    got = {"check_list": _as(caller, s.check_list)}
    for kind in ("conversation labels", "short conversation", "summary pair"):
        got[f"check_next ({kind})"] = _as(caller, s.check_next, kind=kind)
    got["check_next (nothing waiting)"] = _as(caller, s.check_next, batch=404)
    task = got["check_next (conversation labels)"]["tasks"][0]
    got["check_submit"] = _as(caller, s.check_submit, task["task"], _reply(task), "a model")
    _check_answers(got)


@needs_db
def test_the_search_of_messages_answers_with_the_recorded_fields(conn, keys, gate_open, no_presidio):
    from test_app_messages import Apps
    apps = Apps(conn)
    apps.never_ask()
    apps.talk(apps.with_ada, "a dinner")
    apps.talk(apps.group, (apps.ada, "dinner for all"))
    apps.ready()
    got = {"search_messages": apps.ask("dinner")}
    apps.level("as_written")
    apps.ready()
    got["search_messages (as written)"] = apps.ask("dinner")
    _check_answers(got)


@pytest.mark.parametrize("kind", ["ollama", None])
def test_the_bundled_ollama_is_the_url_when_none_is_set(kind):
    from tealeaves import runs
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": {"model_server": {"kind": kind}}}))
    assert runs.model_server(c) == ("ollama", runs.BUNDLED_OLLAMA)


def test_every_documented_key_has_a_working_environment_name():
    # docs/reference/stability.md: the environment name follows the key, TEALEAVES__ and the path with __ for
    # each dot (#271)
    keys_part = _section("Config keys").split("### Retired config keys")[0]
    assert "TEALEAVES__STORAGE__PHOTOS" in keys_part
    listed = {k for line in re.findall(r"^- \w+: (.*)$", keys_part, re.MULTILINE) for k in re.findall(r"`([^`]+)`", line)}
    sample = {bool: "true", int: "3", float: "0.5", list: "[a]", dict: "{a: b}", str: "text"}
    for key in sorted(listed):
        default = cfg.get_path(cfg.DEFAULTS, key, None)
        name = cfg.env_name(key)
        assert name == "TEALEAVES__" + key.upper().replace(".", "__")
        env = cfg.from_env({name: "true" if key in cfg.CAREFUL and default is None else sample.get(type(default), "null")})
        assert env.names == {key: name} and not (env.unknown or env.retired or env.problems), key


def test_a_retired_key_keeps_its_environment_name():
    for old, (new, _) in cfg.RETIRED_KEYS.items():
        under = cfg.get_path(cfg.DEFAULTS, new, None)
        if isinstance(under, dict):  # a retired section: the keys inside it keep their names under the old one
            leaf = next(iter(under))
            old, new = f"{old}.{leaf}", f"{new}.{leaf}"
        default = cfg.get_path(cfg.DEFAULTS, new, None)
        sample = {bool: "true", int: "3"}.get(type(default), "example")
        env = cfg.from_env({cfg.env_name(old): sample})
        assert new in env.values and env.retired == [f"{cfg.env_name(old)} (now {cfg.env_name(new)})"], old
