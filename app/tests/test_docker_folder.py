"""The docker folder (#369). docker-compose.yml is what an install runs (#271): released images, hardened like
app/docker-compose.yml (#209), each service mounting only its own secret files (#208), here one at a time from the
keys volume that the one-off keys service fills, and an .env whose lines reach the app without clashing with what the
app reads. docker-compose.build.yml builds the same services from the checkout, and docker-compose.demo.yml is the demo."""
import json
import re
import subprocess
from pathlib import Path

import yaml
from test_compose_secrets import EXPECTED, NEVER_FOR_MCP

from tealeaves import auth, keys, models
from tealeaves import config as cfg
from tealeaves import settings_list

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
DOCKER = ROOT / "docker"
COMPOSE = DOCKER / "docker-compose.yml"
ENV = DOCKER / "example.env"
TARGET = "/run/secrets/tealeaves/"
POSTGRES_CAPS = {"CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE"}
READ_ONLY = {"api", "mcp", "importer"}
# .env lines the app is meant to read, beside TEALEAVES__*: the sign-in proxy and MCP host checks
KEYS = {keys.env_name(n) for n in (*keys.GENERATED, *keys.OUTSIDE)}  # the keys' names in .env (#369)
MODEL_KEYS = {"llm_reader_api_key", "llm_reader_alt_api_key", "llm_embed_api_key"}   # each model's own key (#397)
SECRETS = {name: secrets | ({"llm_reader_api_key"} if "model_server_api_key" in secrets else set())
           for name, secrets in EXPECTED.items()} | {"litellm": EXPECTED["litellm"] | MODEL_KEYS}
PASSED_ON = {"API_TRUSTED_PROXIES", "API_AUTH_HEADER", "MCP_ALLOWED_HOSTS", "MCP_TRUSTED_PROXIES",
             "MCP_PUBLISH_PORT", "COMPOSE_PROFILES",   # the address on the Apps page, and whether the bundled Ollama runs (#586)
             "LLM_READER", "LLM_READER_ALT", "LLM_READER_ALT_API_BASE", "LLM_EMBED", "LLM_EMBED_API_BASE", "LLM_OUTSIDE"}  # the Models page shows the gateway's own lines, with the same meaning (#391)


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
            assert _secrets(service) == SECRETS[name], name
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
        if "ghcr.io/kissahq/tealeaves/" in line and "image:" in line:
            assert f"${{TEALEAVES_TAG:-{version}}}" in line and "# x-release-please-version" in line, line
    for name, s in _services().items():
        assert "build" not in s, name
    files = {f["path"] for f in json.loads((ROOT / "release-please-config.json").read_text())
             ["packages"]["."]["extra-files"]}
    assert {"docker/docker-compose.yml", "docker/example.env"} <= files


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
    assert not (knobs & reads) - PASSED_ON - KEYS, (knobs & reads) - PASSED_ON - KEYS
    appenv = _services()["api"]["environment"]
    for name in ("SECRETS_DIR", "POSTGRES_HOST", "POSTGRES_PORT", "API_PORT", "MCP_PORT", "NAMES_PORT"):
        assert name in appenv, name
    for name in ("api", "mcp", "importer", "worker", "names", "names-job"):
        assert _services()[name]["env_file"] == [{"path": ".env", "required": False}], name
    env_names = set(re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", ENV.read_text(), re.M))
    stray = {n for n in env_names - knobs - PASSED_ON - KEYS - {"COMPOSE_PROFILES"}   # Compose's own
             if not n.startswith(("TEALEAVES__", "TEALEAVES_OIDC_"))}
    assert not stray, f"example.env names that nothing reads: {sorted(stray)}"
    assert not (env_names & reads) - PASSED_ON - KEYS - set(auth.DEPLOY_KEYS.values())


def test_ollama_and_the_worker_can_run_without_an_nvidia_gpu():
    # WORKER_RUNTIME alone left the bundled Ollama asking for the nvidia runtime, so it couldn't start (#331).
    # GPU (#369): empty in example.env, so a new install starts on any machine. Missing in an .env from before 0.13.0,
    # which then keeps the card it has.
    runtimes = {name: s["runtime"] for name, s in _services().items() if "runtime" in s}
    assert runtimes == {"worker": "${WORKER_RUNTIME:-${GPU-nvidia}}", "names-job": "${WORKER_RUNTIME:-${GPU-nvidia}}",
                        "ollama": "${OLLAMA_RUNTIME:-${GPU-nvidia}}"}
    assert re.search(r"^GPU=$", ENV.read_text(), re.M)
    assert {s["environment"]["TEALEAVES_GPU"] for s in _services().values() if s.get("env_file")} == {"${GPU-nvidia}"}
    own = yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]
    assert own["ollama"]["runtime"] == "${OLLAMA_RUNTIME:-nvidia}"
    guide = (ROOT / "docs" / "install" / "local-models.md").read_text()
    assert "## Without an NVIDIA GPU" in guide
    assert "(setups.md)" in (ROOT / "docs" / "install" / "requirements.md").read_text()
    for name in ("WORKER_RUNTIME", "OLLAMA_RUNTIME"):
        assert f"`{name}=runc`" in guide and re.search(rf"^# {name}=runc\b", ENV.read_text(), re.M), name
    assert "`GPU=nvidia`" in guide
    # The word list is only chosen by an empty GPU, so the worker alone on the processor needs the line that names it
    line = "TEALEAVES__ANALYSIS__CLASSIFIER__BACKEND=lexicon"
    settings = (ROOT / "docs" / "reference" / "settings.md").read_text()
    assert line in guide and line in ENV.read_text() and line in re.search(r"^\| `WORKER_RUNTIME`.*$", settings, re.M)[0]


def test_only_the_keys_service_gets_the_keys_from_env():
    """#369: .env holds the keys, and every app service reads all of .env, so each key's name is emptied for them. Only
    the one-off keys service gets the values, and writes each to the file that the services needing it mount (#208).
    A new key without its empty line here would reach every service."""
    for name, s in _services().items():
        env = s.get("environment") or {}
        if name == "keys":
            # names only: ${NAME:-} would pass one that is set nowhere as empty, which removes the key
            assert env == dict.fromkeys(KEYS) and "--env" in s["command"]
        elif s.get("env_file"):
            assert {k: env.get(k) for k in KEYS} == dict.fromkeys(KEYS, ""), name
        else:
            assert not KEYS & set(env), name
        filled_in = {k for k in KEYS if re.search(rf"(?<!\$)\$\{{?{k}\b", json.dumps(s))}  # $$NAME is the container's own
        assert not filled_in, name


def test_no_page_sends_you_to_a_secrets_folder():
    """#369: a new install has none. A key is a line in .env, and only the folded parts for
    app/docker-compose.yml, on Import and beside the admin password, name files, by their paths. Status and Settings say
    on such an install where its files are (config.older_install)."""
    pages = [*(APP / "tealeaves" / "api").rglob("*.html"), *(APP / "tealeaves" / "api").rglob("*.py"), APP / "tealeaves" / "photos.py"]
    assert len(pages) > 40
    assert not [p.name for p in pages if "secrets folder" in p.read_text() or "secret file s3" in p.read_text()]
    older = re.compile(r"(\{% if older_install\(\) %\}).*?(?=\{% else %\})", re.S)
    named = {p.name for p in pages if p.suffix == ".html" and re.search(r"(?<!run/)secrets/", older.sub("", p.read_text()))}
    assert named == {"import.html", "_password_elsewhere.html", "_notice.html"}   # for the older install, folded


def test_every_setting_can_come_from_the_environment_that_runs_compose():
    """#369: env_file passes on .env only, and a deploy tool may use the environment instead. So one variable holds a line
    for each setting. A name listed without a value would hide the one in .env when Compose gets another --env-file. A
    new config key needs its line here."""
    elsewhere = {"grafana_admin_password", "outside_model_api_key", "backup_age_recipient",   # read by other services
                 "llm_reader_alt_api_key", "llm_embed_api_key"}
    files = {cfg.secret_env_name(k) for k in {*keys.GENERATED, *keys.OUTSIDE} - elsewhere}
    want = {cfg.env_name(k) for k in cfg.public_keys()} | set(auth.DEPLOY_KEYS.values()) | files
    want |= {line for line, _model in models.LINES.values()} | {models.TIMEOUT_LINE}  # what the Models page shows (#391)
    want |= {"LLM_API_BASE"} | {f"{models.LINES[a][0]}_API_BASE" for a in models.LINES if a != "outside-reader"}  # and tests (#397)
    for name in ("api", "mcp", "importer", "worker", "names", "names-job"):
        env = _services()[name]["environment"]
        assert not [k for k, v in env.items() if v is None], name
        lines = env[cfg.COMPOSE_SETTINGS].splitlines()
        assert len(lines) == len(want) and set(lines) == {f"${{{k}+{k}=}}${{{k}-}}" for k in want}, name  # no line when unset


def test_a_setting_from_the_environment_wins_and_an_unset_one_leaves_env_alone():
    env = {"TEALEAVES__TIMEZONE": "Europe/Berlin", "TEALEAVES__ME__DISPLAY_NAME": "Me", "TEALEAVES_OIDC_ADMIN_GROUPS": "staff", cfg.COMPOSE_SETTINGS:
           "\nTEALEAVES__ME__DISPLAY_NAME=Sam\n\n\nTEALEAVES_OIDC_ADMIN_GROUPS=\nTEALEAVES__FILTERS__EXCLUDE=[a,\n b=c]\nPOSTGRES_HOST=x\n"
           "TEALEAVES_OIDC_ISSUER=https://sign-in.example.net/?a=b\nLLM_READER=openai/reader\n"}
    cfg.take_compose_settings(env)
    assert env.pop(cfg.COMPOSE_SETTINGS) and env == {
        "TEALEAVES__TIMEZONE": "Europe/Berlin", "TEALEAVES__ME__DISPLAY_NAME": "Sam", "TEALEAVES_OIDC_ADMIN_GROUPS": "",
        "TEALEAVES__FILTERS__EXCLUDE": "[a,\n b=c]\nPOSTGRES_HOST=x", "TEALEAVES_OIDC_ISSUER": "https://sign-in.example.net/?a=b",
        "LLM_READER": "openai/reader"}
    env = {"TEALEAVES__TIMEZONE": "UTC"}  # the older install has no such variable
    cfg.take_compose_settings(env)
    assert env == {"TEALEAVES__TIMEZONE": "UTC"}


def test_every_command_takes_the_settings_from_compose(monkeypatch, tmp_path, capsys):
    from tealeaves.__main__ import main
    monkeypatch.setenv(cfg.COMPOSE_SETTINGS, "TEALEAVES__ME__DISPLAY_NAME=Sam\n")
    monkeypatch.setenv("TEALEAVES__ME__DISPLAY_NAME", "Me")   # .env's
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "none.yaml"))
    monkeypatch.setattr("tealeaves.db.tx", lambda: (_ for _ in ()).throw(OSError("no database here")))
    main(["config", "env"])
    assert "TEALEAVES__ME__DISPLAY_NAME=Sam" in capsys.readouterr().out


def test_no_line_of_the_example_env_turns_its_note_into_a_value():
    """Compose reads what follows an = and spaces as the value, a # included, so a key's note there became the key."""
    switched_on = re.findall(r"^#? ?([A-Z][A-Za-z0-9_]*)=(.*)$", ENV.read_text(), re.M)
    assert len(switched_on) > 50
    for name, value in switched_on:
        assert not value.strip().startswith("#"), name


def test_the_example_env_has_each_key_empty_and_marked_and_the_admin_password_near_the_top():
    text = ENV.read_text()
    top, rest = text.split("You don't need to change anything below.")
    lines = dict(re.findall(r"^#? ?([A-Z][A-Z0-9_]*)=(.*)$", text, re.M))
    note = ""
    for line in text.splitlines():
        if not (m := re.match(r"#? ?([A-Z][A-Z0-9_]*)=", line)):
            note = line if not note.startswith("# KEY") or line.startswith("# KEY") or not line.startswith("# ") else note
        elif m[1] in KEYS - {"BACKUP_AGE_RECIPIENT"}:   # a public key
            assert lines[m[1]] == "" and note.startswith("# KEY"), m[1]
        else:
            assert not note.startswith("# KEY"), m[1]
    assert re.findall(r"^[A-Z].*", text, re.M) == ["ADMIN_PASSWORD=", "GPU="]   # never a default password
    assert "ADMIN_PASSWORD=" in top and "TEALEAVES_TAG" in rest


def test_the_gateway_starts_again_with_a_changed_key_or_model():
    """#374, #375: it reads both once, at its start."""
    s = _services()["litellm"]
    label = " ".join(s["labels"].values())
    assert {k for k in re.findall(r"\$\{(LLM_[A-Z_]+)", _doc()["configs"]["litellm"]["content"])} == set(re.findall(r"\{(LLM_[A-Z_]+)", label))
    watched = re.search(r"for f in ([\w ]+); do", s["command"][0])[1].split()
    assert set(watched) == _secrets(s) and "kill 1" in s["command"][0]


def test_the_shared_key_goes_to_no_model_with_an_address_of_its_own(tmp_path):
    """#397: the gateway picks each model's key as it starts, by the script in its command."""
    command = _services()["litellm"]["command"][0]
    pick = command[command.index("export MODEL_SERVER_API_KEY"):command.index("keys()")]
    pick = pick.replace("/run/secrets/tealeaves", str(tmp_path)).replace("$$", "$")
    (tmp_path / "model_server_api_key").write_text("shared")
    for name in MODEL_KEYS:
        (tmp_path / name).write_text("")
    (tmp_path / "llm_reader_api_key").write_text("own")

    def given(*own_address: str) -> list[str]:
        script = re.sub(r"\$\{(\w+):\+own\}", lambda m: "own" if m[1] in own_address else "", pick)
        return subprocess.run(["sh", "-c", script + ' echo "$LLM_READER_API_KEY $LLM_READER_ALT_API_KEY $LLM_EMBED_API_KEY $MODEL_SERVER_API_KEY"'],
                              capture_output=True, text=True, check=True).stdout.split()

    assert given() == ["own", "shared", "shared", "shared"]   # the last is for a gateway configuration of one's own
    assert given("LLM_READER_API_BASE", "LLM_EMBED_API_BASE") == ["own", "shared", "no-key", "shared"]
    (tmp_path / "model_server_api_key").write_text("")
    assert given() == ["own", "no-key", "no-key", "no-key"]


def test_the_example_env_sets_only_settings_tealeaves_reads():
    lines = dict(re.findall(r"^# (TEALEAVES__[A-Z0-9_]+)=(\S.*?)(?:[ \t]+#.*)?$", ENV.read_text(), re.M))
    for must in ("TEALEAVES__STORAGE__PHOTOS", "TEALEAVES__STORAGE__S3__ENDPOINT", "TEALEAVES__STORAGE__S3__BUCKET",
                 "TEALEAVES__STORAGE__S3__PREFIX", "TEALEAVES__STORAGE__S3__REGION"):
        assert must in lines, must
    env = cfg.from_env(lines)
    assert not env.unknown and not env.problems and not env.retired


def test_every_setting_of_the_stack_is_in_the_list_and_the_example_env():
    """#323, #395: each ${NAME:-default} in the compose file is in the list of settings, with that default, and has a line
    in example.env."""
    knobs = {}
    for name, default in re.findall(r"(?=\$\{([A-Z][A-Z0-9_]*):-((?:\$\{[^}]*\}|[^}$])*)\})", COMPOSE.read_text()):
        default = default.replace("${MCP_PUBLISH_PORT:-8081}", "8081")   # the hosts have that port in them (#586)
        knobs[name] = "LLM_API_BASE" if "${LLM_API_BASE" in default else default or knobs.get(name, "")
    knobs = {k: "as GPU" if v == "${GPU-nvidia}" else v for k, v in knobs.items() if k not in KEYS}
    knobs |= {"GPU": "", "COMPOSE_PROFILES": ""}   # in example.env, GPU is empty; the second is Compose's own
    assert set(settings_list.STACK) == set(knobs)
    for name, default in knobs.items():
        if name != "TEALEAVES_TAG":  # its default is each release's own
            assert settings_list.STACK[name] == (default or "empty"), name
    lines = dict(re.findall(r"^(?:# )?([A-Z0-9_]+)=([^ \n]*)", ENV.read_text(), re.M))
    assert not set(knobs) - set(lines)
    # In "The stack", each line shows the default, but for the two that turn the graphics card off and the one that
    # turns Ollama's cloud models on.
    stack = re.findall(r"^# ([A-Z0-9_]+)=", ENV.read_text().split("# --- The stack")[1].split("\n# --- ")[0], re.M)
    for name in [n for n in stack if n in knobs]:   # a note beside one of them can name a setting of the app
        if knobs[name] not in ("", "as GPU", "localhost:8081,127.0.0.1:8081") and name not in ("TEALEAVES_TAG", "OLLAMA_NO_CLOUD"):
            assert lines[name] == knobs[name], name


def test_another_port_for_the_mcp_server_is_all_it_takes():
    """#586: with only MCP_PUBLISH_PORT set, the Apps page showed 8081 and the MCP server refused the new address."""
    def filled(value: str, env: dict) -> str:   # as Compose does it, the inner ones first
        while (new := re.sub(r"\$\{([A-Z_]+):-([^${}]*)\}", lambda m: env.get(m[1]) or m[2], value)) != value:
            value = new
        return value

    services = _services()
    hosts, port = services["mcp"]["environment"]["MCP_ALLOWED_HOSTS"], services["mcp"]["ports"][0]
    shown = services["api"]["environment"]["MCP_PUBLISH_PORT"]
    for env, number in (({}, "8081"), ({"MCP_PUBLISH_PORT": ""}, "8081"), ({"MCP_PUBLISH_PORT": "18082"}, "18082")):
        assert filled(hosts, env) == f"localhost:{number},127.0.0.1:{number}"   # this machine, and nothing else
        assert filled(port, env) == f"127.0.0.1:{number}:8081" and filled(shown, env) == number
    assert filled(hosts, {"MCP_PUBLISH_PORT": "18082", "MCP_ALLOWED_HOSTS": "mcp.example.com"}) == "mcp.example.com"
    own = yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]["mcp"]   # it has no such line to change
    assert own["ports"] == ["${MCP_BIND:-127.0.0.1}:8081:8081"] and "localhost:8081," in own["environment"]["MCP_ALLOWED_HOSTS"]


def test_the_gateway_config_offers_the_aliases_the_app_asks_for():
    content = _doc()["configs"]["litellm"]["content"]
    filled = content
    for _ in range(2):  # each knob's default, as compose would fill it in; one can hold another
        filled = re.sub(r"\$\{[A-Z_]+:-([^${}]*)\}", r"\1", filled)
    inline = yaml.safe_load(filled)
    bundled = yaml.safe_load((APP / "litellm" / "config.yaml").read_text())
    assert [m["model_name"] for m in inline["model_list"]] == [m["model_name"] for m in bundled["model_list"]]
    assert {m["litellm_params"]["model"] for m in inline["model_list"]} == \
        {m["litellm_params"]["model"] for m in bundled["model_list"]}
    assert inline["general_settings"] == bundled["general_settings"]
    assert inline["litellm_settings"] == bundled["litellm_settings"]


def test_the_install_guide_downloads_what_each_release_carries():
    """#329: from main, the files can be ahead of the released images and not start with them."""
    latest = "https://github.com/kissahq/tealeaves/releases/latest/download/"
    for page in ("README.md", "docs/install/install.md"):
        files = set(re.findall(r"curl -fsSLo (\S+) (https://\S+)", (ROOT / page).read_text()))
        # compose.yaml, because 0.12.0 has the file under that name only, and every release until 1.0.0 has both names
        assert files == {("docker-compose.yml", latest + "compose.yaml"), (".env", latest + "example.env")}, page
    steps = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]["publish"]["steps"]
    upload, publish = (next(i for i, s in enumerate(steps) if what in s["run"])
                       for what in ("gh release upload", "draft=false"))
    assert upload < publish  # a published release can't change
    run = steps[upload]["run"]
    assert "file docker/docker-compose.yml > docker-compose.yml" in run and "file docker/example.env > example.env" in run
    assert 'gh release upload "$TAG" docker-compose.yml compose.yaml example.env docker-compose.demo.yml' in run


def test_ci_runs_the_download_commands_as_they_are_written():
    """A file the newest release doesn't have stops a newcomer at the first step, and no test here can see that."""
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["test"]["steps"]
    run = next(s["run"] for s in steps if s.get("name", "").startswith("The install's download commands"))
    assert "README.md" in run and "docs/install/install.md" in run and "config --quiet" in run


def test_every_file_in_the_folder_says_who_it_is_for_and_where_to_get_it():
    """What someone new sees first (#369)."""
    names = {p.name for p in DOCKER.iterdir() if p.name not in {".env", "secrets", "backups"}}
    assert names == {"docker-compose.yml", "docker-compose.build.yml", "docker-compose.demo.yml", "example.env"}
    for name, words in {"docker-compose.yml": ["for anyone who wants to run it", "from the latest release, not from main"],
                        "docker-compose.build.yml": ["For changing tealeaves", "builds its images from this checkout"],
                        "docker-compose.demo.yml": ["demo", "to look around", "No real chats", "not from main"],
                        "example.env": ["Settings and keys for docker-compose.yml", "from the latest release, not from main"]}.items():
        head = " ".join(line.lstrip("# ") for line in (DOCKER / name).read_text().splitlines()[:8])
        assert all(w in head for w in words), name


def test_the_name_of_the_file_in_older_releases_still_downloads():
    """0.12.0's guide fetches compose.yaml from the newest release, which must lead to the same file."""
    run = "\n".join(s.get("run", "") for s in yaml.safe_load(
        (ROOT / ".github/workflows/release.yml").read_text())["jobs"]["publish"]["steps"])
    assert "cp docker-compose.yml compose.yaml" in run


def test_building_from_source_changes_only_where_the_images_come_from():
    """docker-compose.build.yml goes on top of docker-compose.yml, so it holds a build and an image name for each service
    that runs a tealeaves image, and nothing else, plus the Grafana whose dashboards are in the checkout."""
    base = yaml.safe_load(COMPOSE.read_text())["services"]
    build = yaml.safe_load((DOCKER / "docker-compose.build.yml").read_text())["services"]
    grafana = build.pop("grafana")
    ours = {name: s["image"].rsplit("/", 1)[1].split(":")[0] for name, s in base.items() if "/tealeaves/" in s["image"]}
    assert set(build) == set(ours)
    target = {"app": ("../app", "base"), "app-gpu": ("../app", "gpu"), "app-postgres": ("../app/postgres", None)}
    for name, service in build.items():
        assert set(service) == {"build", "image"}, name
        assert (service["build"]["context"], service["build"].get("target")) == target[ours[name]], name
        assert (DOCKER / service["build"]["context"] / "Dockerfile").is_file()
    assert grafana["profiles"] == ["obs"] and "grafana" not in base
    for source in (v.split(":")[0] for v in grafana["volumes"] if isinstance(v, str) and v.startswith(".")):
        assert (DOCKER / source).is_dir(), source


def test_the_demo_shares_no_service_or_volume_with_an_install():
    """COMPOSE_PROJECT_NAME in .env also names the demo's project when both are in one folder. With a shared name, the
    demo's `down -v` would then delete the install's database."""
    base = yaml.safe_load(COMPOSE.read_text())
    demo = yaml.safe_load((DOCKER / "docker-compose.demo.yml").read_text())
    assert demo["name"] == "tealeaves-demo"
    assert not set(demo["services"]) & set(base["services"])
    assert not set(demo["volumes"]) & set(base["volumes"])
    assert all(v["name"].startswith("tealeaves-demo-") for v in demo["volumes"].values())
    password = demo["services"]["demo-init"]["environment"]["ADMIN_PASSWORD"]
    assert f"`{password}`" in (ROOT / "docs/install/demo.md").read_text() and len(password) >= auth.MIN_CHARACTERS


def test_the_demo_needs_only_its_one_file():
    """#369: released images, no build and no other file, and each release carries it."""
    text = (DOCKER / "docker-compose.demo.yml").read_text()
    demo = yaml.safe_load(text)
    for name, s in demo["services"].items():
        assert "build" not in s and "ghcr.io/kissahq/tealeaves/" in s["image"], name
        assert not any(str(v).startswith((".", "/")) for v in s.get("volumes") or []), name
    version = re.search(r'^__version__ = "([^"]+)"', (APP / "tealeaves" / "__init__.py").read_text(), re.M)[1]
    lines = [line for line in text.splitlines() if "image:" in line]
    assert lines and all(f"${{TEALEAVES_DEMO_TAG:-{version}}}" in x and "x-release-please-version" in x for x in lines)
    assert "docker/docker-compose.demo.yml" in (ROOT / "release-please-config.json").read_text()
    for page in ("README.md", "docs/install/demo.md"):
        assert "releases/latest/download/docker-compose.demo.yml" in (ROOT / page).read_text(), page


def test_images_from_elsewhere_are_the_same_in_every_compose_file():
    """An update of one file only would leave every installed copy on the older image."""
    def images(path: Path) -> dict[str, str]:
        found = {s["image"] for s in yaml.safe_load(path.read_text())["services"].values() if "image" in s}
        return dict(i.rsplit(":", 1) for i in found if "/" in i and "TEALEAVES" not in i)
    released, developed = images(COMPOSE), images(APP / "docker-compose.yml")
    assert released and released == {name: developed[name] for name in released}
    built = images(DOCKER / "docker-compose.build.yml")
    assert built and built == {name: developed[name] for name in built}


def test_each_way_to_set_up_is_all_in_one_place():
    """#369, #296: four ways, chosen before the first command, each with what it needs, does, downloads and how it ends."""
    install = (ROOT / "docs/install/install.md").read_text()
    assert install.index("(setups.md)") < install.index("```bash")
    page = (ROOT / "docs/install/setups.md").read_text()
    ways = dict(re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", page, re.M | re.S))
    assert list(ways) == ["Counts only", "Search without a graphics card", "Your own model server", "The bundled Ollama"]
    example = ENV.read_text()
    for name, text in ways.items():
        for part in ("**Hardware:**", "**What works:**", "**In `.env`", "**Start:** `docker compose up -d`",
                     "**Downloads:**", "**It is ready when**"):
            assert part in text, (name, part)
        for line in re.findall(r"^([A-Z_]+)=", text, re.M):  # every line it asks for is one example.env explains
            assert re.search(rf"^(# )?{line}=", example, re.M), (name, line)


def test_the_bundled_programs_fetch_nothing_the_app_doesnt_use():
    """#529: LiteLLM, Ollama and Grafana each contact the internet by themselves unless told not to."""
    grafana = {"GF_ANALYTICS_REPORTING_ENABLED": "false", "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
               "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false", "GF_PLUGINS_PREINSTALL_AUTO_UPDATE": "false",
               "GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED": "true",
               "GF_SECURITY_DISABLE_GRAVATAR": "true", "GF_NEWS_NEWS_FEED_ENABLED": "false"}
    want = {"berriai/litellm": {"LITELLM_OFFLINE_MODE": "true"},
            "ollama/ollama": {"OLLAMA_NO_CLOUD": "${OLLAMA_NO_CLOUD:-1}"},
            "grafana/grafana": grafana}
    seen = []
    for path in (COMPOSE, DOCKER / "docker-compose.build.yml", APP / "docker-compose.yml"):
        for name, service in yaml.safe_load(path.read_text())["services"].items():
            for image, settings in want.items():
                if image in service.get("image", ""):
                    env = service.get("environment") or {}
                    assert settings.items() <= env.items(), (path.name, name)
                    if image == "grafana/grafana":   # the apps it would download at its first start
                        apps = set(env["GF_PLUGINS_DISABLE_PLUGINS"].split(","))
                        assert {"grafana-lokiexplore-app", "grafana-metricsdrilldown-app"} <= apps, path.name
                    seen.append(image)
    assert sorted(set(seen)) == sorted(want) and len(seen) == 6
