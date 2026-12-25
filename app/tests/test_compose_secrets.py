"""Each service in docker-compose.yml mounts only the secret files it reads (#208).

The table below is the intended split, written out so a change to it is a deliberate one. The tests check that the
compose file matches it, that no service mounts the whole secrets folder, that the MCP server (the service outside
apps reach) gets none of the keys that would reach the Telegram account, sign-in or the outside model, that every
mounted file is one tools/make_secrets.sh creates, and that a service which reads a secret it must have (read_secret
without required=False, reachable from its entry module) has it mounted."""
import ast
import re
from pathlib import Path

import yaml

APP = Path(__file__).resolve().parents[1]
PKG = APP / "tealeaves"
TARGET = "/run/secrets/tealeaves/"

EXPECTED = {
    "postgres": {"postgres_password"},
    "backup": {"postgres_password", "backup_age_recipient"},
    "importer": {"postgres_password", "session.key", "telegram_api_id", "telegram_api_hash", "s3_access_key",
                 "s3_secret_key"},
    "worker": {"postgres_password", "pseudonym.key", "litellm_master_key", "model_server_api_key"},
    "names": set(),
    "names-job": {"postgres_password", "pseudonym.key", "litellm_master_key", "model_server_api_key"},
    "api": {"postgres_password", "grafana_db_password", "admin_password", "session.key", "oidc_client_secret",
            "telegram_api_id", "telegram_api_hash", "pseudonym.key", "mcp_token", "s3_access_key", "s3_secret_key"},
    "mcp": {"postgres_password", "pseudonym.key", "litellm_master_key", "mcp_token"},
    "litellm": {"litellm_master_key", "outside_model_api_key", "model_server_api_key"},
    "grafana": {"grafana_admin_password", "grafana_db_password"},
    "ollama": set(),
    "victoriametrics": set(),
}
NEVER_FOR_MCP = {"session.key", "telegram_api_id", "telegram_api_hash", "admin_password", "oidc_client_secret",
                 "outside_model_api_key", "grafana_db_password", "grafana_admin_password", "s3_access_key",
                 "s3_secret_key"}
ENTRY = {"importer": "tealeaves.importer_service", "worker": "tealeaves.worker", "api": "tealeaves.api.app",
         "mcp": "tealeaves.mcp_server.server", "names-job": "tealeaves.privacy.names_train"}


def _services() -> dict:
    return yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]


def _mounted(service: dict) -> set[str]:
    out = set()
    for v in service.get("volumes") or []:
        if isinstance(v, dict):
            target = v.get("target", "")
        else:
            parts = str(v).split(":")
            target = parts[1] if len(parts) > 1 else ""
        assert target.rstrip("/") != TARGET.rstrip("/"), "a service mounts the whole secrets folder"
        if target.startswith(TARGET):
            assert isinstance(v, dict) and v.get("read_only") and v.get("source") == "./secrets/" + target[len(TARGET):], v
            out.add(target[len(TARGET):])
    return out


def test_each_service_mounts_exactly_its_secrets():
    services = _services()
    assert set(services) == set(EXPECTED)
    for name, service in services.items():
        assert _mounted(service) == EXPECTED[name], name


def test_the_mcp_server_gets_no_key_beyond_its_own():
    assert not _mounted(_services()["mcp"]) & NEVER_FOR_MCP


def test_make_secrets_creates_every_mounted_file():
    sh = (APP / "tools" / "make_secrets.sh").read_text()
    made = set(re.findall(r"^(?:mk|empty) ([\w.]+)", sh, re.M)) | set(re.findall(r"\[ -e secrets/([\w.]+) \] \|\| : >", sh))
    for name, files in EXPECTED.items():
        assert files <= made, (name, files - made)


def _modpath(mod: str) -> Path | None:
    p = APP / mod.replace(".", "/")
    if p.with_suffix(".py").is_file():
        return p.with_suffix(".py")
    if (p / "__init__.py").is_file():
        return p / "__init__.py"
    return None


def _imports(mod: str, tree: ast.AST) -> list[str]:
    path = _modpath(mod)
    pkg = mod if path.name == "__init__.py" else mod.rsplit(".", 1)[0]
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                parts = pkg.split(".")[: len(pkg.split(".")) - n.level + 1]
                base = ".".join(parts + ([base] if base else []))
            out += [base] + [f"{base}.{a.name}" for a in n.names]
    return [m for m in out if m.startswith("tealeaves") and _modpath(m)]


def _required_reads(entry: str) -> set[str]:
    """Secrets read with required=True (the default) in any module reachable from entry, imports inside functions
    included: these stop the service when missing, so they must be mounted."""
    seen, todo, out = set(), [entry], set()
    while todo:
        mod = todo.pop()
        if mod in seen:
            continue
        seen.add(mod)
        tree = ast.parse(_modpath(mod).read_text())
        todo += _imports(mod, tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "read_secret" \
                    and n.args and isinstance(n.args[0], ast.Constant):
                optional = any(k.arg == "required" and isinstance(k.value, ast.Constant) and k.value.value is False
                               for k in n.keywords)
                if not optional:
                    out.add(n.args[0].value)
    return out


def test_a_secret_a_service_cannot_run_without_is_mounted():
    # Reachable is wider than used: the MCP server imports telegram_account only to read the account's row for
    # import_status, never to decrypt it, so it needs none of the Telegram keys. Listed here on purpose.
    not_used = {"mcp": {"session.key", "telegram_api_id", "telegram_api_hash"},
                # The importer imports privacy.forget only for suppression_key and forgotten_ids. forget() itself runs
                # in the web app, and the names it hashes (#255) reach the anonymiser's word lists, not its Keyring.
                "importer": {"pseudonym.key"}}
    # (The web app reaches the model client through modules it shares with the worker, but calls no model: its
    # anonymiser preview runs without the model sweep, and the privacy gate reads the worker's record, #102. Those
    # reads all pass required=False, so this check doesn't list them.)
    for name, entry in ENTRY.items():
        missing = _required_reads(entry) - EXPECTED[name] - not_used.get(name, set())
        assert not missing, (name, missing)


def test_an_empty_secret_file_counts_as_not_set(tmp_path, monkeypatch):
    import pytest
    from tealeaves import config as cfg
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    (tmp_path / "telegram_api_id").write_text("\n")
    (tmp_path / "litellm_master_key").write_text("sk-example\n")
    assert cfg.read_secret("telegram_api_id", required=False) is None
    assert cfg.read_secret("litellm_master_key") == "sk-example"
    with pytest.raises(RuntimeError, match="missing or empty"):
        cfg.read_secret("telegram_api_id")
    with pytest.raises(RuntimeError, match="missing or empty"):
        cfg.read_secret("session.key")
