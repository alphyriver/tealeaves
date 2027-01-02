"""Any config key from the server's environment (#271): TEALEAVES__A__B for a.b, read as YAML, winning over the
Settings page and config.yaml, shown on Settings as set there; secrets stay files, with an optional path in
TEALEAVES_SECRET_<NAME>_FILE; and the keys step that makes the secrets tealeaves can make itself.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it."""
import html
import json
import logging
import os
import re
import shutil
import stat
import subprocess

import pytest
import yaml

from tealeaves import config as cfg
from tealeaves import keys

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)).strip())


@pytest.fixture()
def no_yaml(tmp_path, monkeypatch):
    """No config.yaml and no TEALEAVES__ variable from the machine running the tests."""
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "absent.yaml"))
    for name in [n for n in os.environ if n.startswith(cfg.ENV_PREFIX)]:
        monkeypatch.delenv(name)
    return tmp_path


# ---------- names and values ----------

def test_the_name_follows_the_key():
    assert cfg.env_name("storage.photos") == "TEALEAVES__STORAGE__PHOTOS"
    assert cfg.env_name("analysis.session_gap_hours") == "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS"
    assert cfg.env_name("timezone") == "TEALEAVES__TIMEZONE"


def test_values_are_read_as_yaml_and_checked_against_the_key():
    env = cfg.from_env({
        "TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM": "false",
        "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS": "6",
        "TEALEAVES__ANONYMISER__REGIONS": "[sg]",
        "TEALEAVES__IMPORT__SCHEDULE": "0 3 * * *",       # text stays exactly as written
        "TEALEAVES__ME__DISPLAY_NAME": "yes",             # not read as true: the key takes text
        "TEALEAVES__FILTERS__HISTORY_FROM": "2024-01-01",  # a date stays the text the settings use
        "TEALEAVES__LLM__MODEL_SERVER__IDS": "{local-reader: tl-reader}",
        "TEALEAVES__ANALYSIS__CONTEXT_TOKENS": "null",
    })
    assert env.values == {"analysis.tracked_only_llm": False, "analysis.session_gap_hours": 6,
                          "anonymiser.regions": ["sg"], "import.schedule": "0 3 * * *", "me.display_name": "yes",
                          "filters.history_from": "2024-01-01", "llm.model_server.ids": {"local-reader": "tl-reader"},
                          "analysis.context_tokens": None}
    assert env.names["analysis.session_gap_hours"] == "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS"
    assert not env.unknown and not env.retired and not env.problems


def test_a_value_the_key_cant_take_is_reported_and_left_out():
    env = cfg.from_env({"TEALEAVES__ANALYSIS__SESSION_GAP_HOURS": "six",
                        "TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM": "maybe",
                        "TEALEAVES__ANONYMISER__REGIONS": "[sg",
                        "TEALEAVES__ANONYMISER__NAME_MODEL__THRESHOLD": "low",  # not set unless you set it, and then a number
                        "TEALEAVES__ANALYSIS__TOPICS_GROUP_DISTANCE": "0.3"})
    assert env.values == {"analysis.topics_group_distance": 0.3}
    assert sorted(env.problems) == ["TEALEAVES__ANALYSIS__SESSION_GAP_HOURS takes a whole number",
                                    "TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM takes true or false",
                                    "TEALEAVES__ANONYMISER__NAME_MODEL__THRESHOLD takes a number",
                                    "TEALEAVES__ANONYMISER__REGIONS isn't valid YAML"]


def test_unknown_and_retired_names_are_reported_and_a_new_name_wins_over_its_old_one():
    env = cfg.from_env({"TEALEAVES__STORAGE__PHOTO": "s3",
                        "TEALEAVES__LLM__OLLAMA_URL": "http://old:11434",
                        "TEALEAVES__ANALYSIS__ROUTES__TOPICS": "claude",
                        "TEALEAVES_SECRET_S3_ACCESS_KEY_FILE": "/elsewhere",   # not a setting: one underscore
                        "TEALEAVES_OIDC_ISSUER": "https://sign-in.example.net/"})
    assert env.unknown == ["TEALEAVES__STORAGE__PHOTO"]
    assert env.values == {"llm.model_server.url": "http://old:11434", "analysis.routes.topics": "outside"}
    assert "TEALEAVES__LLM__OLLAMA_URL (now TEALEAVES__LLM__MODEL_SERVER__URL)" in env.retired
    assert "TEALEAVES__ANALYSIS__ROUTES__TOPICS=claude (now outside)" in env.retired
    both = cfg.from_env({"TEALEAVES__LLM__OLLAMA_URL": "http://old:11434",
                         "TEALEAVES__LLM__MODEL_SERVER__URL": "http://new:8080"})
    assert both.values == {"llm.model_server.url": "http://new:8080"}
    assert both.names == {"llm.model_server.url": "TEALEAVES__LLM__MODEL_SERVER__URL"}


def test_open_maps_take_keys_of_their_own():
    env = cfg.from_env({"TEALEAVES__FILTERS__EXCLUDE__CHATS": "[12, 34]"})
    assert env.values == {"filters.exclude.chats": [12, 34]} and not env.unknown


def test_the_environment_wins_over_config_yaml_and_the_log_says_what_it_couldnt_use(no_yaml, monkeypatch, caplog):
    (no_yaml / "config.yaml").write_text("analysis:\n  session_gap_hours: 4\nstorage:\n  photos: s3\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(no_yaml / "config.yaml"))
    monkeypatch.setenv("TEALEAVES__ANALYSIS__SESSION_GAP_HOURS", "5")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__NOPE", "1")
    monkeypatch.setattr(cfg, "_warned_env", set())
    with caplog.at_level(logging.WARNING, logger="tealeaves.config"):
        c = cfg.Config.load()
        cfg.Config.load()
    assert c.get("analysis.session_gap_hours") == 5 and c.get("storage.photos") == "s3"
    assert c.env == {"analysis.session_gap_hours": "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS"}
    said = [r.getMessage() for r in caplog.records if "TEALEAVES__ANALYSIS__NOPE" in r.getMessage()]
    assert len(said) == 1 and "doesn't read" in said[0]  # once, not on every load


# ---------- secrets stay files ----------

def test_a_secret_file_can_be_named_in_the_environment_but_never_its_value(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path / "dir"))
    (tmp_path / "dir").mkdir()
    (tmp_path / "dir" / "pseudonym.key").write_text("from-the-folder\n")
    assert cfg.read_secret("pseudonym.key") == "from-the-folder"
    assert cfg.secret_env_name("pseudonym.key") == "TEALEAVES_SECRET_PSEUDONYM_KEY_FILE"
    (tmp_path / "mine").write_text("from-elsewhere\n")
    monkeypatch.setenv("TEALEAVES_SECRET_PSEUDONYM_KEY_FILE", str(tmp_path / "mine"))
    assert cfg.read_secret("pseudonym.key") == "from-elsewhere"
    # a variable can't carry the value itself: there is no config key for any secret
    leaves = {k.rsplit(".", 1)[-1] for k in cfg.public_keys()}
    assert not leaves & (set(keys.GENERATED) | set(keys.OUTSIDE) | {"password", "secret_key", "access_key", "api_key"})
    env = cfg.from_env({"TEALEAVES__S3_SECRET_KEY": "plain", "TEALEAVES__STORAGE__S3__SECRET_KEY": "plain"})
    assert not env.values and len(env.unknown) == 2


# ---------- moving a config.yaml into compose ----------

def test_env_lines_print_what_differs_from_the_defaults_and_read_back_the_same(no_yaml):
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {
        "analysis": {"session_gap_hours": 5, "tracked_only_llm": False},
        "anonymiser": {"regions": ["sg"]},
        "storage": {"photos": "s3", "s3": {"bucket": "tl", "endpoint": "http://seaweedfs:8333", "prefix": ""}},
        "me": {"display_name": " padded "},
        "llm": {"model_server": {"ids": {"local-reader": "tl-reader"}}},
    }))
    lines = cfg.env_lines(c)
    assert "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS=5" in lines
    assert "TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM=false" in lines
    assert "TEALEAVES__ANONYMISER__REGIONS=[sg]" in lines
    assert "TEALEAVES__STORAGE__PHOTOS=s3" in lines
    assert 'TEALEAVES__STORAGE__S3__PREFIX=""' in lines
    assert not any(line.startswith("TEALEAVES__TIMEZONE=") for line in lines)  # still the default
    back = {}
    for line in lines:
        name, raw = line.split("=", 1)
        back[name] = yaml.safe_load(raw) if raw.startswith('"') else raw  # as compose's .env reads a quoted value
    env = cfg.from_env(back)
    assert not env.problems and not env.unknown
    assert env.values["analysis.session_gap_hours"] == 5 and env.values["anonymiser.regions"] == ["sg"]
    assert env.values["me.display_name"] == " padded " and env.values["storage.s3.prefix"] == ""
    assert env.values["llm.model_server.ids"] == {"local-reader": "tl-reader"}


HARD_VALUES = ["a$b", "$HOME ${HOME} $$", "a #b", "#a", "it's", "'a'", '"a"', 'say "hi"', "back\\slash", "ends\\", "\\n", "it's $5 \\ \"q\" #1",
               " padded ", "two\nlines", "0 3 * * *", "[a, b]"]


def test_a_line_is_quoted_only_where_compose_would_change_it():
    lines = [cfg.env_line("me.display_name", v).split("=", 1)[1] for v in ("0 3 * * *", "a$b", "it's", "it's $5", "ends\\", "")]
    assert lines == ["0 3 * * *", "'a$b'", '"it\'s"', '"it\'s \\$5"', '"ends\\\\"', '""']
    assert cfg.env_line("me.names", ["Alex", "Al"]) == "TEALEAVES__ME__NAMES=[Alex, Al]"


@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker compose, which only reads the file here")
def test_compose_reads_each_line_back_as_it_was(tmp_path):
    """#395: the line on the Settings page can be pasted into .env, whatever is in the value."""
    lines = [cfg.env_line("me.display_name", v).replace("TEALEAVES__ME__DISPLAY_NAME", f"V{i}") for i, v in enumerate(HARD_VALUES)]
    names = cfg.env_line("me.names", HARD_VALUES)
    (tmp_path / ".env").write_text("\n".join([*lines, names]) + "\n", encoding="utf-8")
    (tmp_path / "compose.yaml").write_text("services: {app: {image: none, env_file: [.env]}}\n")
    done = subprocess.run(["docker", "compose", "--project-directory", str(tmp_path), "config", "--format", "json"], cwd=tmp_path,
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)})
    if "is not a docker command" in done.stderr:
        pytest.skip("docker without compose")
    assert done.returncode == 0, done.stderr
    read = {k: v.replace("$$", "$") for k, v in json.loads(done.stdout)["services"]["app"]["environment"].items()}  # it prints $ as $$
    assert [read[f"V{i}"] for i in range(len(HARD_VALUES))] == HARD_VALUES
    assert cfg.from_env({"TEALEAVES__ME__NAMES": read["TEALEAVES__ME__NAMES"]}).values["me.names"] == HARD_VALUES


def test_config_env_prints_the_lines_without_a_database(no_yaml, monkeypatch, capsys):
    from tealeaves import __main__ as cli
    from tealeaves import db
    monkeypatch.setenv("TEALEAVES__STORAGE__PHOTOS", "s3")

    def down():
        raise OSError("no database here")
    monkeypatch.setattr(db, "tx", down)
    cli.main(["config", "env"])
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("# the database didn't answer") and "TEALEAVES__STORAGE__PHOTOS=s3" in out
    monkeypatch.delenv("TEALEAVES__STORAGE__PHOTOS")
    cli.main(["config", "env"])
    assert capsys.readouterr().out.splitlines()[-1] == "# every setting has its default value; nothing to set"


# ---------- Settings ----------

@needs_db
def test_the_environment_wins_over_the_settings_page_which_shows_it_and_cant_change_it(conn, no_yaml, monkeypatch):
    cfg.set_ui_setting(conn, "analysis.session_gap_hours", 4)
    conn.commit()
    assert cfg.Config.load(conn).get("analysis.session_gap_hours") == 4
    monkeypatch.setenv("TEALEAVES__ANALYSIS__SESSION_GAP_HOURS", "5")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__TRACKED_ONLY_LLM", "false")
    c = cfg.Config.load(conn)
    assert c.get("analysis.session_gap_hours") == 5 and c.get("analysis.tracked_only_llm") is False
    with pytest.raises(ValueError, match="server's environment"):
        cfg.set_ui_setting(conn, "analysis.session_gap_hours", 7)
    conn.rollback()

    client = _client()
    raw = client.get("/settings/analysis").text
    assert ("Set in the server's environment (<code>TEALEAVES__ANALYSIS__SESSION_GAP_HOURS</code>), so it can't be "
            "changed here.") in html.unescape(raw)
    assert html.unescape(raw).count("in the server's environment (<code>") == 2
    assert re.search(r'name="analysis\.session_gap_hours"[^>]*disabled', raw)
    assert re.search(r'name="analysis\.tracked_only_llm"[^>]*disabled', raw)
    monkeypatch.setenv("TEALEAVES__LLM__MODEL_SERVER__URL", "http://192.168.1.20:8080")
    server = _text(client.get("/settings/server").text)
    assert server.count("From the server's environment") == 1  # on the Model server row only
    assert "TEALEAVES__LLM__MODEL_SERVER__URL http://192.168.1.20:8080 From the server's environment" in server

    # A disabled checkbox sends nothing, which must not read as false; the env-set keys are skipped, the rest saved.
    form = {"analysis.label_window_days": "120", "analysis.label_min_words": "2000",
            "analysis.open_loops_window_days": "90", "analysis.max_session_messages": "200",
            "analysis.rollup_history_runs": "10"}
    res = client.post("/settings/analysis", data=form, follow_redirects=False)
    assert res.status_code == 303 and "error" not in res.headers["location"]
    rows = dict(conn.execute("SELECT key, value FROM settings WHERE source = 'ui'").fetchall())
    assert rows["analysis.label_window_days"] == 120
    assert rows["analysis.session_gap_hours"] == 4 and "analysis.tracked_only_llm" not in rows

    # A ticked checkbox set in the environment: its disabled control sends nothing, which mustn't save it as unticked
    monkeypatch.setenv("TEALEAVES__FILTERS__INCLUDE_CHANNELS", "true")
    raw = client.get("/settings/importing").text
    assert re.search(r'name="filters\.include_channels"[^>]*checked[^>]*disabled|name="filters\.include_channels"'
                     r'[^>]*disabled[^>]*checked', raw)
    assert "Channels: set in the server's environment" in _text(raw)
    client.post("/settings/importing", data={"filters.include_bots": "on"}, follow_redirects=False)
    rows = dict(conn.execute("SELECT key, value FROM settings WHERE source = 'ui'").fetchall())
    assert rows["filters.include_bots"] is True and "filters.include_channels" not in rows
    monkeypatch.delenv("TEALEAVES__FILTERS__INCLUDE_CHANNELS")
    assert cfg.Config.load(conn).get("filters.include_channels") is False  # back to config.yaml's value


@needs_db
def test_status_names_the_settings_the_environment_couldnt_use(conn, no_yaml, monkeypatch):
    client = _client()
    assert "data-key=\"env-settings\"" not in client.get("/status").text
    monkeypatch.setenv("TEALEAVES__STORAGE__PHOTO", "s3")
    monkeypatch.setenv("TEALEAVES__ANALYSIS__SESSION_GAP_HOURS", "six")
    monkeypatch.setenv("TEALEAVES__LLM__OLLAMA_URL", "http://ollama:11434")
    page = _text(client.get("/status").text)
    assert "Some TEALEAVES__ settings in the server's environment need a look." in page
    assert "match no setting, so they do nothing: TEALEAVES__STORAGE__PHOTO." in page
    assert "TEALEAVES__LLM__OLLAMA_URL (now TEALEAVES__LLM__MODEL_SERVER__URL)" in page
    assert "TEALEAVES__ANALYSIS__SESSION_GAP_HOURS takes a whole number" in page


# ---------- the keys step ----------

def _mode(p):
    return stat.S_IMODE(p.stat().st_mode)


def test_keys_makes_the_secrets_it_can_once_and_sets_out_the_rest(tmp_path):
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    (src / "s3_access_key").write_text("access\n")
    done = keys.prepare(dest, src)
    assert sorted(done.made) == sorted(keys.GENERATED) and done.copied == ["s3_access_key"]
    assert set(done.empty) == set(keys.OUTSIDE) - {"s3_access_key"}
    assert _mode(dest) == 0o750
    assert {p.name for p in dest.iterdir()} == set(keys.GENERATED) | set(keys.OUTSIDE) | {keys.FROM_ENV}  # no temp file left behind
    assert all(_mode(p) == 0o640 for p in dest.iterdir())
    from cryptography.fernet import Fernet
    Fernet((dest / "pseudonym.key").read_text().encode())  # a real key
    assert (dest / "litellm_master_key").read_text().startswith("sk-")
    assert len({(dest / n).read_text() for n in keys.GENERATED}) == len(keys.GENERATED)
    before = {p.name: p.read_text() for p in dest.iterdir()}

    again = keys.prepare(dest, src)
    assert not (again.made or again.copied or again.empty)
    assert {p.name: p.read_text() for p in dest.iterdir()} == before

    # a changed outside secret is copied; a made one is never replaced, even by a file in the folder
    (src / "s3_access_key").write_text("rotated\n")
    (src / "pseudonym.key").write_text("not-this-one\n")
    (src / "telegram_api_hash").write_text("")
    third = keys.prepare(dest, src)
    assert third.copied == ["s3_access_key"] and not third.made
    assert (dest / "s3_access_key").read_text() == "rotated"
    assert (dest / "pseudonym.key").read_text() == before["pseudonym.key"]


def test_keys_takes_secrets_from_the_environment_and_these_win(tmp_path, capsys):
    """#369: every key can be a line in .env. The names are the files' in capitals."""
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    (src / "s3_access_key").write_text("from the folder\n")
    (src / "telegram_api_id").write_text("7304958216")  # no temporary folder's number
    restored, another = keys.GENERATED["pseudonym.key"](), keys.GENERATED["pseudonym.key"]()
    env = {"S3_ACCESS_KEY": " from-env ", "PSEUDONYM_KEY": restored, "ADMIN_PASSWORD": "a long password",
           "S3_SECRET_KEY": "", "PATH": "/bin"}
    assert keys.main(str(dest), str(src), env=env) == 0
    out = capsys.readouterr().out
    assert (dest / "s3_access_key").read_text() == "from-env" and (dest / "telegram_api_id").read_text() == "7304958216"
    assert (dest / "pseudonym.key").read_text() == restored
    assert (dest / "admin_password").read_text() == "a long password"
    assert "set from the environment: pseudonym.key, admin_password, s3_access_key" in out
    assert not any(v in out for v in ("from-env", restored, "a long password", "7304958216"))
    again = keys.prepare(dest, src, env=env)
    assert again == keys.Prepared(unused=["s3_access_key"])

    # a changed value takes effect, also of the admin password; the other made ones are kept, and the log says so
    env |= {"S3_ACCESS_KEY": "new", "PSEUDONYM_KEY": another, "ADMIN_PASSWORD": "another long one"}
    keys.main(str(dest), str(src), env=env)
    out = capsys.readouterr().out
    assert (dest / "s3_access_key").read_text() == "new" and (dest / "admin_password").read_text() == "another long one"
    assert (dest / "pseudonym.key").read_text() == restored
    assert "PSEUDONYM_KEY: another value is in use" in out and "ADMIN_PASSWORD" not in out


def test_only_an_empty_line_removes_a_key_and_a_missing_one_leaves_it(tmp_path, capsys):
    """A command run by hand has none of a deploy tool's variables. It mustn't erase the keys the tool gave."""
    dest = tmp_path / "keys"
    given = {"S3_ACCESS_KEY": "s3", "BACKUP_AGE_RECIPIENT": "age1x", "TELEGRAM_API_HASH": "h", "MCP_TOKEN": "t",
             "ADMIN_PASSWORD": "a long password"}
    keys.main(str(dest), env=given)
    before = {p.name: p.read_text() for p in dest.iterdir()}
    capsys.readouterr()
    keys.main(str(dest), env={})
    assert "nothing changed" in capsys.readouterr().out
    assert {p.name: p.read_text() for p in dest.iterdir()} == before and before["backup_age_recipient"] == "age1x"
    keys.main(str(dest), env={"S3_ACCESS_KEY": "", "ADMIN_PASSWORD": "", "POSTGRES_PASSWORD": ""})
    assert "removed: s3_access_key\n" in capsys.readouterr().out
    after = {p.name: p.read_text() for p in dest.iterdir()}
    assert after == before | {"s3_access_key": ""}   # and a made one can't be removed

    # A file in ./secrets doesn't keep it: the line is what .env and the docs say removes a key. Nor does it bring it back.
    src = tmp_path / "supplied"
    src.mkdir()
    (src / "mcp_token").write_text("t")
    for env in ({"MCP_TOKEN": ""}, {"MCP_TOKEN": ""}, {}):
        keys.main(str(dest), str(src), env=env)
        out = capsys.readouterr().out
        assert (dest / "mcp_token").read_text() == "" and ("removed: mcp_token\n" in out) == ("nothing changed" not in out)
        assert "in the secrets folder but not used: mcp_token. Each of these" in out


def test_an_upgraded_install_loses_a_key_kept_as_a_file_when_its_line_is_empty(tmp_path):
    """The key came from the file only, before there was a line for it, so nothing is on record yet."""
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    (src / "mcp_token").write_text("from the folder")
    keys.prepare(dest, src)
    done = keys.prepare(dest, src, env={"MCP_TOKEN": ""})
    assert (dest / "mcp_token").read_text() == "" and done.removed == done.unused == ["mcp_token"] and not done.empty
    assert keys.prepare(dest, src, env={}).unused == ["mcp_token"] and (dest / "mcp_token").read_text() == ""
    # Before the key ever had a value, an empty line is only a line nobody filled in: a file made later is used.
    keys.prepare(dest, src, env={"S3_ACCESS_KEY": ""})
    (src / "s3_access_key").write_text("new")
    assert keys.prepare(dest, src, env={}).copied == ["s3_access_key"]


def test_the_log_names_every_file_that_isnt_used_and_putting_its_value_on_the_line_uses_it(tmp_path, capsys):
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    (src / "mcp_token").write_text("right")
    keys.main(str(dest), str(src), env={"MCP_TOKEN": "", "S3_ACCESS_KEY": "s3"})   # a first start with a line nobody filled in
    out = capsys.readouterr().out
    assert "but not used: mcp_token." in out and "mcp_token" not in out.split("empty until you add it:")[1].split("\n")[0]
    keys.main(str(dest), str(src), env={"MCP_TOKEN": "right"})
    assert (dest / "mcp_token").read_text() == "right" and "not used" not in capsys.readouterr().out
    # An empty file that turns up beside a key from the environment is one of the empty ones older installs have.
    (src / "s3_access_key").write_text("")
    keys.main(str(dest), str(src), env={})
    assert (dest / "s3_access_key").read_text() == "s3" and "but not used: s3_access_key." in capsys.readouterr().out


def test_an_older_file_never_wins_over_the_key_the_environment_gave_last(tmp_path, capsys):
    """An upgraded install still has its files, and a deploy tool gives newer keys. A command run by hand, without the
    tool's variables, mustn't bring the old ones back: a retired token would work again."""
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    old = {"s3_access_key": "old-s3", "mcp_token": "old-token", "backup_age_recipient": "age1old", "telegram_api_id": "id-111"}
    for name, value in old.items():
        (src / name).write_text(value)

    def used():
        return {n: (dest / n).read_text() for n in old}
    keys.main(str(dest), str(src), env={})
    assert used() == old
    tool = {"S3_ACCESS_KEY": "new-s3", "MCP_TOKEN": "new-token", "BACKUP_AGE_RECIPIENT": "age1new"}
    new = {"s3_access_key": "new-s3", "mcp_token": "new-token", "backup_age_recipient": "age1new", "telegram_api_id": "id-111"}
    keys.main(str(dest), str(src), env=tool)
    capsys.readouterr()
    assert used() == new and keys.main(str(dest), str(src), env={}) == 0 and used() == new
    assert "nothing changed" in capsys.readouterr().out
    kept = (dest / keys.FROM_ENV).read_text()
    assert "s3_access_key" in kept and not any(v in kept for v in (*old.values(), *new.values()))
    assert stat.S_IMODE((dest / keys.FROM_ENV).stat().st_mode) == 0o640

    # an empty line removes the key, and the old file doesn't come back after it either
    keys.main(str(dest), str(src), env={**tool, "MCP_TOKEN": ""})
    keys.main(str(dest), str(src), env={})
    assert used() == new | {"mcp_token": ""}
    # a file that is changed counts again, and from then on as files do
    (src / "s3_access_key").write_text("newest-s3")
    (src / "mcp_token").write_text("file-token")
    keys.main(str(dest), str(src), env={})
    assert used() == new | {"s3_access_key": "newest-s3", "mcp_token": "file-token"}
    (src / "s3_access_key").write_text("old-s3")
    keys.main(str(dest), str(src), env={})
    assert used()["s3_access_key"] == "old-s3" and used()["backup_age_recipient"] == "age1new"
    # a key given while there was no file, or before the folder came back: the file that turns up may be as old as any
    keys.main(str(dest), str(src), env={**tool, "OIDC_CLIENT_SECRET": "new-oidc"})
    away = src.rename(tmp_path / "away")
    for env in ({}, tool, {}):
        keys.main(str(dest), str(src), env=env)
    away.rename(src)
    (src / "oidc_client_secret").write_text("old-oidc")
    capsys.readouterr()
    for _ in range(2):
        keys.main(str(dest), str(src), env={})
        assert used() == new and (dest / "oidc_client_secret").read_text() == "new-oidc"
        assert "but not used: backup_age_recipient, oidc_client_secret, s3_access_key, mcp_token." in capsys.readouterr().out
    (src / "oidc_client_secret").write_text("newest-oidc")   # until it is changed there
    keys.main(str(dest), str(src), env={})
    assert (dest / "oidc_client_secret").read_text() == "newest-oidc"
    # a record that can't be read is made again
    (dest / keys.FROM_ENV).write_text("{half")
    keys.main(str(dest), str(src), env=tool)
    keys.main(str(dest), str(src), env={})
    assert used()["s3_access_key"] == "new-s3"
    # and until then no file that differs from its key counts: any of them may be the old one
    keys.main(str(dest), str(src), env={**tool, "MCP_TOKEN": ""})
    was = used()
    (dest / keys.FROM_ENV).write_text("{half")
    for _ in range(2):
        keys.main(str(dest), str(src), env={})
        assert used() == was and was["mcp_token"] == ""
    (src / "s3_secret_key").write_text("a new one")   # a key it never had isn't one of those
    keys.main(str(dest), str(src), env={})
    assert (dest / "s3_secret_key").read_text() == "a new one"


def test_a_value_that_cant_be_meant_is_refused_by_name_before_anything_is_written(tmp_path, capsys):
    """A made key is kept for good, so a comment or half a key from the first start would stay."""
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    fine = keys.GENERATED["session.key"]()
    for env, said in (
            ({"MCP_TOKEN": "# KEY, one token for every app"}, "MCP_TOKEN is a comment, not a value"),
            ({"POSTGRES_PASSWORD": "#"}, "POSTGRES_PASSWORD is a comment, not a value"),
            ({"PSEUDONYM_KEY": fine[:-4], "SESSION_KEY": fine}, "PSEUDONYM_KEY isn't a key tealeaves can use"),
            ({"SESSION_KEY": "a long password"}, "SESSION_KEY isn't a key tealeaves can use")):
        assert keys.main(str(dest), str(src), env={"S3_ACCESS_KEY": "s3", **env}) == 1
        out = capsys.readouterr().out
        assert said in out and "No key was changed" in out and not dest.exists()
        assert not any(v in out for v in (fine[:-4], "one token", "a long password", "s3,"))
    (src / "pseudonym.key").write_text("half a key")   # a restore from a file is held to the same
    assert keys.main(str(dest), str(src)) == 1 and "The file pseudonym.key isn't a key" in capsys.readouterr().out
    assert keys.main(str(dest), str(src), env={"PSEUDONYM_KEY": fine}) == 0   # the environment wins, and a key in use
    assert keys.main(str(dest), str(src)) == 0 and (dest / "pseudonym.key").read_text() == fine
    assert keys.main(str(dest), env={"ADMIN_PASSWORD": "#a-long-password"}) == 0   # quoted in .env, and no comment
    assert (dest / "admin_password").read_text() == "#a-long-password"


def test_a_supplied_key_file_is_found_under_either_name_and_one_it_may_not_read_is_named(tmp_path, capsys, monkeypatch):
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    saved = keys.GENERATED["pseudonym.key"]()
    (src / "pseudonym_key").write_text(saved)   # as config.read_secret also finds it
    assert keys.main(str(dest), str(src)) == 0 and (dest / "pseudonym.key").read_text() == saved

    def refuse(where):
        def read(p, real=keys._read):
            if p.parent == where:
                raise PermissionError(13, "Permission denied", str(p))
            return real(p)
        return read
    capsys.readouterr()
    with monkeypatch.context() as m:   # the service has no capabilities, so it needs the folder's group
        m.setattr(keys, "_read", refuse(src))
        assert keys.main(str(tmp_path / "new"), str(src)) == 1
        out = capsys.readouterr().out
        assert "may not read the secrets folder: it stopped at pseudonym.key" in out and "chgrp -R 10001 secrets" in out
        m.setattr(keys, "_read", refuse(dest))
        with pytest.raises(PermissionError):   # its own volume: not something the reader can mend that way
            keys.main(str(dest), str(src))


def test_a_too_short_admin_password_never_replaces_one_that_works(tmp_path, capsys, monkeypatch):
    """A slip in .env mustn't lock the admin out: which password signs in, not only what the log says."""
    from tealeaves import auth
    dest = tmp_path / "keys"
    monkeypatch.setenv("SECRETS_DIR", str(dest))

    def start(password: str) -> str:
        assert keys.main(str(dest), env={"ADMIN_PASSWORD": password}) == 0
        return capsys.readouterr().out

    # the first start, with nothing to fall back on: refused, and the sign-in page says what to do
    assert "signing in with it is refused" in start("short") and auth.builtin_password() is None
    assert "signing in with it is refused" in start("tiny") and auth.builtin_password() is None
    assert "shorter" not in start("a long password") and auth.builtin_password() == "a long password"
    # one that works is in use: it stays, at every start until the line is put right
    for _ in range(2):
        out = start("short")
        assert "ADMIN_PASSWORD is shorter than 12 characters, so it isn't used. The one from before still works." in out
        assert "a long password" not in out and auth.builtin_password() == "a long password"
    assert "shorter" not in start("a new long password") and auth.builtin_password() == "a new long password"
    # one made on the first start is kept the same way
    dest = tmp_path / "made"
    monkeypatch.setenv("SECRETS_DIR", str(dest))
    start("")
    made = auth.builtin_password()
    start("short")
    assert made and auth.builtin_password() == made


def test_keys_writes_over_a_file_a_running_service_has_mounted(tmp_path):
    """#374: a mounted file is followed by its inode, so a rename would leave the service with the old one."""
    dest = tmp_path / "keys"
    keys.prepare(dest, env={"S3_ACCESS_KEY": "a much longer value"})
    with (dest / "s3_access_key").open() as mounted:
        keys.prepare(dest, env={"S3_ACCESS_KEY": "short"})
        assert mounted.read() == "short"
    assert _mode(dest / "s3_access_key") == 0o640


def test_a_new_install_has_no_server_token_and_an_old_one_keeps_its_own(tmp_path):
    """#372: apps use tokens from the Apps page. An emptied file stays empty: it was made again on every start before."""
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    src.mkdir()
    keys.prepare(dest, src)
    assert (dest / "mcp_token").read_text() == ""
    (dest / "mcp_token").write_text("made before 0.13.0")
    keys.prepare(dest, src)
    assert (dest / "mcp_token").read_text() == "made before 0.13.0"
    (src / "mcp_token").write_text("")
    for _ in range(2):
        keys.prepare(dest, src)
        assert (dest / "mcp_token").read_text() == ""


@pytest.mark.parametrize("token,file", [("in use", "retired"), ("in use", ""), ("in use", None), ("", "retired")])
def test_the_update_from_0_12_keeps_the_server_token_in_use(tmp_path, capsys, token, file):
    """0.12 used secrets/mcp_token on its first start only. The token was replaced in the volume since, so the file may
    hold a retired one."""
    dest, src = tmp_path / "keys", tmp_path / "supplied"
    for folder in (dest, src):
        folder.mkdir()
    (dest / "mcp_token").write_text(token)
    (dest / "s3_access_key").write_text("old")
    (src / "s3_access_key").write_text("new")   # 0.12 copied this one on every start, so a file that differs is newer
    if file is not None:
        (src / "mcp_token").write_text(file)
    for n in range(3):
        if n == 1 and file is None:   # the folder was away for the first run
            (src / "mcp_token").write_text("retired")
        keys.main(str(dest), str(src), env={})
        assert (dest / "mcp_token").read_text() == token and (dest / "s3_access_key").read_text() == "new"
        assert ("but not used: mcp_token." in capsys.readouterr().out) == (src / "mcp_token").exists()
    (src / "mcp_token").write_text("changed")
    assert keys.prepare(dest, src, env={}).copied == ["mcp_token"] and (dest / "mcp_token").read_text() == "changed"


def test_a_server_token_file_that_was_in_use_still_counts_after_the_update(tmp_path):
    """On the update it says what is in use, and on a new install there is no other token."""
    for had in ("same", None):
        dest, src = tmp_path / f"keys-{had}", tmp_path / f"supplied-{had}"
        for folder in (dest, src):
            folder.mkdir()
        if had:
            (dest / "mcp_token").write_text(had)
        (src / "mcp_token").write_text("same")
        assert not keys.prepare(dest, src, env={}).unused and (dest / "mcp_token").read_text() == "same"
        (src / "mcp_token").write_text("newer")
        assert keys.prepare(dest, src, env={}).copied == ["mcp_token"] and (dest / "mcp_token").read_text() == "newer"
    # a line in .env says what is meant, on the first run too
    dest = tmp_path / "keys-line"
    dest.mkdir()
    (dest / "mcp_token").write_text("in use")
    assert keys.prepare(dest, src, env={"MCP_TOKEN": "given"}).given == ["mcp_token"]


def test_keys_restores_a_made_secret_from_the_folder_and_prints_only_names(tmp_path, capsys):
    src = tmp_path / "supplied"
    src.mkdir()
    restored = keys.GENERATED["pseudonym.key"]()
    (src / "pseudonym.key").write_text(restored + "\n")
    assert keys.main(str(tmp_path / "keys"), str(src)) == 0
    out = capsys.readouterr().out
    assert (tmp_path / "keys" / "pseudonym.key").read_text() == restored
    assert "copied from" in out and "pseudonym.key" in out
    assert restored not in out
    for name in keys.GENERATED:
        assert (tmp_path / "keys" / name).read_text().strip() not in out
    keys.main(str(tmp_path / "keys"), str(src))
    assert "nothing changed" in capsys.readouterr().out


def test_keys_knows_every_secret_make_secrets_sh_creates():
    from pathlib import Path
    sh = (Path(__file__).resolve().parents[1] / "tools" / "make_secrets.sh").read_text()
    made = set(re.findall(r"^(?:mk|empty) ([\w.]+)", sh, re.M)) | set(re.findall(r"\[ -e secrets/([\w.]+) \] \|\| : >", sh))
    one_model = {n for n in keys.OUTSIDE if n.startswith("llm_")}   # docker/docker-compose.yml alone has these (#397)
    assert (set(keys.GENERATED) | set(keys.OUTSIDE)) - one_model == made
    assert not set(keys.GENERATED) & set(keys.OUTSIDE)
