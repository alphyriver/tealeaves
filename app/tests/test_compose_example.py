"""The production compose file at the repository root (#271): released images, hardened like app/docker-compose.yml
(#209), each service mounting only its own secret files (#208), here one at a time from the keys volume that the
one-off keys service fills, and an .env whose lines reach the app without clashing with what the app reads."""
import json
import re
from pathlib import Path

import yaml
from test_compose_secrets import EXPECTED, NEVER_FOR_MCP

from tealeaves import config as cfg
from tealeaves import keys

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
COMPOSE = ROOT / "compose.example.yaml"
ENV = ROOT / ".env.example"
TARGET = "/run/secrets/tealeaves/"
POSTGRES_CAPS = {"CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE"}
READ_ONLY = {"api", "mcp", "importer"}
# .env lines the app is meant to read, beside TEALEAVES__*: the sign-in proxy and MCP host checks
PASSED_ON = {"API_TRUSTED_PROXIES", "API_AUTH_HEADER", "MCP_ALLOWED_HOSTS", "MCP_TRUSTED_PROXIES"}


def _doc() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def _services() -> dict:
    return _doc()["services"]


def _secrets(service: dict) -> set[str]:
    out = set()
    for v in service.get("volumes") or []:
        target = v.get("target", "") if isinstance(v, dict) else (str(v).split(":") + [""])[1]
        assert target.rstrip("/") != TARGET.rstrip("/"), "a service mounts the whole secrets folder"
        if target.startswith(TARGET):
            name = target[len(TARGET):]
            assert v.get("type") == "volume" and v.get("source") == "keys" and v.get("read_only") is True, v
            assert v.get("volume", {}).get("subpath") == name, v   # the one file, not the folder
            out.add(name)
    return out


def test_every_service_drops_all_capabilities_and_only_postgres_adds_any():
    for name, s in _services().items():
        assert s.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in (s.get("security_opt") or []), name
        assert set(s.get("cap_add") or []) == (POSTGRES_CAPS if name == "postgres" else set()), name
        assert not s.get("privileged"), name


def test_the_web_app_mcp_server_and_importer_run_read_only():
    for name in READ_ONLY:
        s = _services()[name]
        assert s.get("read_only") is True and s.get("tmpfs") == ["/tmp"], name


def test_each_service_mounts_exactly_its_secrets_from_the_keys_volume():
    services = _services()
    assert set(services) == (set(EXPECTED) - {"grafana"}) | {"keys"}
    for name, service in services.items():
        if name != "keys":
            assert _secrets(service) == EXPECTED[name], name
    assert not _secrets(services["mcp"]) & NEVER_FOR_MCP


def test_the_keys_service_is_root_only_to_own_its_files_and_reaches_nothing():
    k = _services()["keys"]
    assert k["user"] == "0:0" and k["group_add"] == ["10001"] and k["network_mode"] == "none"
    assert k["restart"] == "no" and not k.get("cap_add") and not k.get("ports")
    assert k["command"][:3] == ["python", "-m", "tealeaves"] and "keys" in k["command"]
    assert k["command"][k["command"].index("--group") + 1] == "10001"
    mounts = {v["target"] if isinstance(v, dict) else v.split(":")[1]: v for v in k["volumes"]}
    assert mounts["/keys"] == "keys:/keys"
    supplied = mounts["/supplied"]
    assert supplied["source"] == "./secrets" and supplied["read_only"] is True  # read, never written
    # nothing else reads ./secrets: each service gets its files from the volume
    for name, s in _services().items():
        for v in s.get("volumes") or []:
            src = v.get("source", "") if isinstance(v, dict) else str(v).split(":")[0]
            assert name == "keys" or "secrets" not in str(src), (name, v)


def test_every_service_with_a_secret_waits_for_the_keys():
    for name, s in _services().items():
        if _secrets(s):
            dep = (s.get("depends_on") or {}).get("keys")
            assert dep == {"condition": "service_completed_successfully"}, name


def test_the_keys_volume_holds_every_file_the_services_mount():
    made = set(keys.GENERATED) | set(keys.OUTSIDE)
    for name, s in _services().items():
        assert _secrets(s) <= made, (name, _secrets(s) - made)


def test_the_images_are_the_released_ones_at_the_current_release():
    text = COMPOSE.read_text()
    version = re.search(r'^__version__ = "([^"]+)"', (APP / "tealeaves" / "__init__.py").read_text(), re.M)[1]
    for line in text.splitlines():
        if "ghcr.io/alphyriver/tealeaves/" in line and "image:" in line:
            assert f"${{TEALEAVES_TAG:-{version}}}" in line and "# x-release-please-version" in line, line
    for name, s in _services().items():
        assert "build" not in s, name
    files = {f["path"] for f in json.loads((ROOT / "release-please-config.json").read_text())
             ["packages"]["."]["extra-files"]}
    assert {"compose.example.yaml", ".env.example"} <= files


def _app_reads() -> set[str]:
    """The environment variables the app's code reads."""
    names = set()
    for p in (APP / "tealeaves").rglob("*.py"):
        names |= set(re.findall(r'(?:environ(?:\.get)?\(?\[?|getenv\()"([A-Z][A-Z0-9_]+)"', p.read_text()))
    return names


def test_the_stacks_own_env_lines_never_reach_the_app_as_something_else():
    # Every line of .env reaches the app through env_file, so a knob meant for compose must not share a name with
    # something the app reads (API_PORT, POSTGRES_PORT...), and those the stack sets are fixed in its environment.
    reads = _app_reads()
    assert {"API_PORT", "POSTGRES_PORT", "SECRETS_DIR"} <= reads  # the scan finds them
    text = COMPOSE.read_text()
    knobs = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", text))
    assert not (knobs & reads) - PASSED_ON, (knobs & reads) - PASSED_ON
    appenv = _services()["api"]["environment"]
    for name in ("SECRETS_DIR", "POSTGRES_HOST", "POSTGRES_PORT", "API_PORT", "MCP_PORT", "NAMES_PORT"):
        assert name in appenv, name
    for name in ("api", "mcp", "importer", "worker", "names", "names-job"):
        assert _services()[name]["env_file"] == [{"path": ".env", "required": False}], name
    env_names = set(re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", ENV.read_text(), re.M))
    stray = {n for n in env_names - knobs - PASSED_ON
             if not n.startswith(("TEALEAVES__", "TEALEAVES_OIDC_"))}
    assert not stray, f".env.example names that nothing reads: {sorted(stray)}"
    assert not (env_names & reads) - PASSED_ON - {"TEALEAVES_OIDC_ISSUER"}


def test_ollama_and_the_worker_can_run_without_an_nvidia_gpu():
    # WORKER_RUNTIME alone left the bundled Ollama asking for the nvidia runtime, so it couldn't start (#331).
    runtimes = {name: s["runtime"] for name, s in _services().items() if "runtime" in s}
    assert runtimes == {"worker": "${WORKER_RUNTIME:-nvidia}", "names-job": "${WORKER_RUNTIME:-nvidia}",
                        "ollama": "${OLLAMA_RUNTIME:-nvidia}"}
    own = yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]
    assert own["ollama"]["runtime"] == "${OLLAMA_RUNTIME:-nvidia}"
    guide = (ROOT / "docs" / "install" / "local-models.md").read_text()
    assert "## Without an NVIDIA GPU" in guide
    assert "(local-models.md)" in (ROOT / "docs" / "install" / "install.md").read_text()
    for name in ("WORKER_RUNTIME", "OLLAMA_RUNTIME"):
        assert f"`{name}=runc`" in guide and re.search(rf"^# {name}=nvidia ", ENV.read_text(), re.M), name


def test_the_example_env_sets_only_settings_tealeaves_reads_and_no_secret():
    lines = dict(re.findall(r"^# (TEALEAVES__[A-Z0-9_]+)=(\S.*?)(?:[ \t]+#.*)?$", ENV.read_text(), re.M))
    for must in ("TEALEAVES__STORAGE__PHOTOS", "TEALEAVES__STORAGE__S3__ENDPOINT", "TEALEAVES__STORAGE__S3__BUCKET",
                 "TEALEAVES__STORAGE__S3__PREFIX", "TEALEAVES__STORAGE__S3__REGION"):
        assert must in lines, must
    env = cfg.from_env(lines)
    assert not env.unknown and not env.problems and not env.retired
    assert not re.search(r"^#? ?\w*(PASSWORD|SECRET|TOKEN|API_KEY|ACCESS_KEY)\w*=", ENV.read_text(), re.M)


def test_every_setting_of_the_stack_is_in_the_install_guide_and_the_example_env():
    """#323: each ${NAME:-default} in the compose file has a row in the guide's table, with that default, and a line in
    .env.example."""
    knobs = dict(re.findall(r"\$\{([A-Z][A-Z0-9_]*):-([^}]*)\}", COMPOSE.read_text()))
    guide = (ROOT / "docs" / "install" / "install.md").read_text().split("### The stack's own settings")[1].split("\n## ")[0]
    rows = {name: default.strip("`") for name, default in re.findall(r"^\| `([A-Z0-9_]+)` \| ([^|]+) \|", guide, re.M)}
    assert set(rows) == set(knobs)
    for name, default in knobs.items():
        if name != "TEALEAVES_TAG":  # its default is each release's own
            assert rows[name] == (default or "empty"), name
    assert not set(knobs) - set(re.findall(r"^# ([A-Z0-9_]+)=", ENV.read_text(), re.M))


def test_the_gateway_config_offers_the_aliases_the_app_asks_for():
    content = _doc()["configs"]["litellm"]["content"]
    filled = re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", content)  # each knob's default, as compose would fill it in
    inline = yaml.safe_load(filled)
    bundled = yaml.safe_load((APP / "litellm" / "config.yaml").read_text())
    assert [m["model_name"] for m in inline["model_list"]] == [m["model_name"] for m in bundled["model_list"]]
    assert {m["litellm_params"]["model"] for m in inline["model_list"]} == \
        {m["litellm_params"]["model"] for m in bundled["model_list"]}
    assert inline["general_settings"] == bundled["general_settings"]
    assert inline["litellm_settings"] == bundled["litellm_settings"]


def test_the_install_guide_downloads_what_each_release_carries():
    """#329: from main, the files can be ahead of the released images and not start with them."""
    guide = (ROOT / "docs" / "install" / "install.md").read_text()
    files = set(re.findall(r"curl \S+ \S+ (\S+)", guide))
    latest = "https://github.com/alphyriver/tealeaves/releases/latest/download/"
    assert files == {latest + "compose.yaml", latest + "example.env"}
    steps = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]["publish"]["steps"]
    upload, publish = (next(i for i, s in enumerate(steps) if what in s["run"])
                       for what in ("gh release upload", "draft=false"))
    assert upload < publish  # a published release can't change
    run = steps[upload]["run"]
    assert "file compose.example.yaml > compose.yaml" in run and "file .env.example > example.env" in run
    assert 'gh release upload "$TAG" compose.yaml example.env' in run


def test_images_from_elsewhere_are_the_same_in_both_compose_files():
    """An update of one file only would leave every installed copy on the older image."""
    def images(path: Path) -> dict[str, str]:
        found = {s["image"] for s in yaml.safe_load(path.read_text())["services"].values() if "image" in s}
        return dict(i.rsplit(":", 1) for i in found if "TEALEAVES" not in i)
    released, developed = images(COMPOSE), images(APP / "docker-compose.yml")
    assert released and released == {name: developed[name] for name in released}
