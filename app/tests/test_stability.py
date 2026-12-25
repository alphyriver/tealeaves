"""What 1.x keeps stable (#162, docs/stability.md): the config keys, the released migrations and the MCP tools. Each test
fails when the code and the page disagree, so a change to what is promised is always made on purpose, on both."""
import asyncio
import hashlib
import logging
import re
from pathlib import Path

import pytest

import tealeaves.config as cfg

APP = Path(__file__).resolve().parents[1]
DOC = (APP.parent / "docs" / "stability.md").read_text(encoding="utf-8")
MIGRATIONS = APP / "tealeaves" / "migrations"
MANIFEST = Path(__file__).parent / "stability" / "migrations.txt"
DESTRUCTIVE = re.compile(r"\b(DROP\s+TABLE|DROP\s+COLUMN|DELETE\s+FROM|TRUNCATE)\b", re.IGNORECASE)


def _section(title: str) -> str:
    """The text of one '## title' section of the page, up to the next heading of the same level."""
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", DOC, re.MULTILINE | re.DOTALL)
    assert m, f"docs/stability.md has no '## {title}' section"
    return m.group(1)


def _rows(text: str) -> list[list[str]]:
    """The cells of each table row in text, header and divider left out."""
    rows = [[c.strip() for c in line.strip().strip("|").split("|")]
            for line in text.splitlines() if line.startswith("| ")]
    return [r for r in rows[1:] if not set("".join(r)) <= set("- ")]


# ---------- config keys ----------

def test_the_page_lists_every_public_config_key_and_nothing_else():
    keys_part = _section("Config keys").split("### Retired config keys")[0]
    listed = set(re.findall(r"^- \w+: (.*)$", keys_part, re.MULTILINE))
    listed = {k for line in listed for k in re.findall(r"`([^`]+)`", line)}
    public = cfg.public_keys()
    assert not public - listed, f"add to docs/stability.md (a new key is free, see the rule): {sorted(public - listed)}"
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
    current, retired = _section("MCP tools").split("### Retired MCP tools")
    on_page = {r[0].strip("`"): r[1] for r in _rows(current)}
    assert on_page == {name: params for name, params in _tools().items() if name not in tokens.RETIRED_TOOLS}
    assert {r[0].strip("`"): r[1].strip("`") for r in _rows(retired)} == tokens.RETIRED_TOOLS


def test_every_tool_on_the_page_is_one_a_token_can_be_given():
    from tealeaves.mcp_server import tokens
    assert set(_tools()) == set(tokens.TOOLS) | set(tokens.RETIRED_TOOLS)
    assert set(tokens.RETIRED_TOOLS.values()) <= set(tokens.TOOLS)


def test_a_retired_tool_takes_the_same_parameters_as_its_new_name():
    from tealeaves.mcp_server import tokens
    tools = _tools()
    for old, new in tokens.RETIRED_TOOLS.items():
        assert tools[old] == tools[new], old


@pytest.mark.parametrize("kind", ["ollama", None])
def test_the_bundled_ollama_is_the_url_when_none_is_set(kind):
    from tealeaves import runs
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"llm": {"model_server": {"kind": kind}}}))
    assert runs.model_server(c) == ("ollama", runs.BUNDLED_OLLAMA)


def test_every_documented_key_has_a_working_environment_name():
    # docs/stability.md: the environment name follows the key, TEALEAVES__ and the path with __ for each dot (#271)
    keys_part = _section("Config keys").split("### Retired config keys")[0]
    assert "TEALEAVES__STORAGE__PHOTOS" in keys_part
    listed = {k for line in re.findall(r"^- \w+: (.*)$", keys_part, re.MULTILINE) for k in re.findall(r"`([^`]+)`", line)}
    sample = {bool: "true", int: "3", float: "0.5", list: "[a]", dict: "{a: b}", str: "text"}
    for key in sorted(listed):
        default = cfg.get_path(cfg.DEFAULTS, key, None)
        name = cfg.env_name(key)
        assert name == "TEALEAVES__" + key.upper().replace(".", "__")
        env = cfg.from_env({name: sample.get(type(default), "null")})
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
