"""Every container in docker-compose.yml drops all Linux capabilities and can't gain privileges (#209). Only Postgres
adds any back, the four its entrypoint needs, and the web app, MCP server and importer run on a read-only root
filesystem with /tmp as their only scratch space. Presidio then uses the public suffix list that ships with
tldextract, since tldextract's disk cache takes a lock file even to read."""
from pathlib import Path

import pytest
import yaml

APP = Path(__file__).resolve().parents[1]
POSTGRES_CAPS = {"CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE"}
READ_ONLY = {"api", "mcp", "importer"}


def _services() -> dict:
    return yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]


def test_every_service_drops_all_capabilities_and_privilege_gain():
    for name, s in _services().items():
        assert s.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in (s.get("security_opt") or []), name


def test_only_postgres_adds_capabilities_back():
    for name, s in _services().items():
        assert set(s.get("cap_add") or []) == (POSTGRES_CAPS if name == "postgres" else set()), name


def test_the_web_app_mcp_server_and_importer_run_read_only():
    for name, s in _services().items():
        if name in READ_ONLY:
            assert s.get("read_only") is True and s.get("tmpfs") == ["/tmp"], name


def test_presidio_uses_the_suffix_list_that_ships_with_tldextract():
    tx = pytest.importorskip("tldextract.tldextract")
    from tealeaves.privacy.anonymiser import _suffix_list_from_package
    before = tx.TLD_EXTRACTOR
    try:
        _suffix_list_from_package()
        ex = tx.TLD_EXTRACTOR
        assert ex.suffix_list_urls == () and not ex._cache.enabled  # no network, no disk, so no lock file
        assert tx.extract("a.example.co.uk").suffix == "co.uk"
    finally:
        tx.TLD_EXTRACTOR = before
