"""Shared fixtures.

Tests that need a database take the conn fixture: DATABASE_URL must point at a pgvector Postgres that the
tests may wipe (CI starts one). Each such test module skips itself when DATABASE_URL is unset.
"""
import ipaddress
import os
import socket
import time

import pytest


# Each run of an analysis is kept with its commit. Asking git for it takes 0.1 s, and a test can make a hundred (#671).
# test_cov_runs.py has the tests of asking.
os.environ.setdefault("TEALEAVES_COMMIT", "a commit of the tests")


def _local(host) -> bool:
    if host is None or host in ("", b"", "localhost", b"localhost"):
        return True
    try:
        return ipaddress.ip_address(host.decode() if isinstance(host, bytes) else host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _no_network():
    """Tests reach this computer only. The settings' default addresses are short names such as victoriametrics, which
    a home network's DNS can turn into a real server: a test would then wait on it, or send it made-up figures."""
    look_up, connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *args, **kwargs):
        if not _local(host):
            raise socket.gaierror(socket.EAI_NONAME, "tests don't use the network")
        return look_up(host, *args, **kwargs)

    def local_connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _local(address[0]):
            raise ConnectionRefusedError("tests don't use the network")
        return connect(self, address)

    with pytest.MonkeyPatch.context() as own:  # its own, so a test that undoes its changes keeps this one
        own.setattr(socket, "getaddrinfo", getaddrinfo)
        own.setattr(socket.socket, "connect", local_connect)
        yield


@pytest.fixture(scope="session")
def _a_key(tmp_path_factory):
    """A secrets folder with nothing but a pseudonym.key, as every install has one."""
    from cryptography.fernet import Fernet
    folder = tmp_path_factory.mktemp("secrets")
    (folder / "pseudonym.key").write_text(Fernet.generate_key().decode())
    return folder


@pytest.fixture(autouse=True)
def _forgotten_under_a_key(_a_key):
    """Nobody can be forgotten without that key (#596). A test with secrets of its own sets SECRETS_DIR again."""
    with pytest.MonkeyPatch.context() as patch:  # its own: a test's monkeypatch has to be undone before the fixtures here
        if "SECRETS_DIR" not in os.environ:
            patch.setenv("SECRETS_DIR", str(_a_key))
        yield


def migrated(c) -> bool:
    """Whether every migration is in this database: migrate() writes more than a test keeps, each time (#671)."""
    from importlib import resources
    there = c.execute("SELECT to_regclass('public.schema_migrations') IS NOT NULL").fetchone()[0]
    done = {r[0] for r in c.execute("SELECT name FROM schema_migrations")} if there else set()
    c.commit()
    return done == {p.name for p in resources.files("tealeaves.migrations").iterdir() if p.name.endswith(".sql")}


def nobody_else_writes(c, seconds: float = 5) -> None:
    """An earlier test may have left a connection with a transaction open. Its rows can't be seen yet, and would turn up in the next
    test: wait for it, and fail when it stays."""
    until = time.monotonic() + seconds
    while open_ones := c.execute("""SELECT state, left(query, 200) FROM pg_stat_activity WHERE datname = current_database()
                                    AND pid <> pg_backend_pid() AND backend_type = 'client backend' AND xact_start IS NOT NULL""").fetchall():
        c.rollback()  # or the same answer comes again
        assert time.monotonic() < until, f"an earlier test left a transaction open: {open_ones}"
        time.sleep(0.05)
    c.rollback()


def empty(c) -> None:
    """Take every row away and let every number start at 1 again. Only the tables that have rows are truncated, with
    those that point at them: all of them take 0.1 s to 0.3 s, for each of more than 3,000 tests (#671)."""
    nobody_else_writes(c)
    tables = [r[0] for r in c.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
    if filled := [r[0] for r in c.execute(" UNION ALL ".join(f"SELECT '{t}' WHERE EXISTS (SELECT 1 FROM {t})" for t in tables))]:
        c.execute("TRUNCATE " + ", ".join(filled) + " RESTART IDENTITY CASCADE")
    c.execute("""SELECT setval(format('%I.%I', schemaname, sequencename)::regclass, start_value, false) FROM pg_sequences
                 WHERE schemaname = 'public' AND (last_value IS NOT NULL OR sequencename LIKE 'pseudonym_numbers_%')""")
    # of a table whose rows a test deleted; the stand-ins' numbers can be set to a start of their own, which looks unused
    c.commit()


@pytest.fixture()
def conn(monkeypatch):
    """A migrated database with every table emptied."""
    from tealeaves import ask, db
    monkeypatch.setattr(ask, "SLOW", float("inf"))  # a count on a busy machine isn't kept for the next page or test
    with db.connect() as c:
        if not migrated(c):
            db.migrate()
        empty(c)
        yield c
        c.rollback()


@pytest.fixture()
def seeded(conn, tmp_path, monkeypatch):
    """The demo's own data, with the keys its app makes on the first start: the ids that demo.seed() gives. Its data are the same
    whatever a test sets in its settings file or environment."""
    import copy

    import demo_copy
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("TEALEAVES_DEMO", raising=False)
    return copy.deepcopy(demo_copy.fill(conn, tmp_path))


@pytest.fixture()
def gate_open(monkeypatch):
    """The privacy gate before free text leaves (#3) open, as on a server where every check passes: for tests of
    what happens once tasks may go out."""
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": True, "checks": []})
    checks_that_run(monkeypatch)


class FindsNothing:
    """A names service that answers and finds no name."""
    kind, name, url = "trained", "test", "http://names"

    def find(self, texts):
        return [[] for _ in texts]

    def health(self):
        return {"ok": True}


def checks_that_run(monkeypatch):
    """The name model and the extra check of a server where the gate is open: every text that leaves gets them (#453).
    They find nothing, unless a test switches the name model on or puts a model client of its own in place."""
    from tealeaves import llm
    from tealeaves.privacy import anonymiser, names
    serves, reads, asks = names.for_anonymiser, anonymiser._sweep_piece, llm.LLM.complete_json
    monkeypatch.setattr(names, "for_anonymiser", lambda c: serves(c) or FindsNothing())
    monkeypatch.setattr(anonymiser, "_sweep_piece", lambda model, text: (
        [] if getattr(type(model), "complete_json", None) in (asks, None) and "complete_json" not in vars(model) else reads(model, text)))


@pytest.fixture()
def no_presidio(monkeypatch):
    """Presidio finding nothing, whether or not it is installed here: for tests that count what the other checks find, or
    miss."""
    from tealeaves.privacy import anonymiser
    monkeypatch.setattr(anonymiser, "_PRESIDIO", {"engine": QuietPresidio()})


class QuietPresidio:
    """A Presidio that works and finds nothing."""
    supported_languages = ["en"]

    def analyze(self, text, language, entities):
        return []


@pytest.fixture(autouse=True)
def _presidio_as_on_a_server(monkeypatch):
    """CI doesn't install Presidio (#352), and text that leaves needs it to work (#454): there it finds nothing."""
    import importlib.util
    if importlib.util.find_spec("presidio_analyzer") is None:
        from tealeaves.privacy import anonymiser
        monkeypatch.setattr(anonymiser, "_PRESIDIO", {"engine": QuietPresidio()})


@pytest.fixture(autouse=True)
def _fresh_reader_place(request):
    """Where local-reader runs is remembered for a minute in a process (#3); no test inherits another's answer. There is
    no gateway to ask here, and a model whose place isn't known reads stand-ins (#464), so it is on your network unless
    a test asks for the real answer: pytest.mark.real_reader_place."""
    from tealeaves.privacy import gate
    gate._forget_place()
    with pytest.MonkeyPatch.context() as patch:  # one of its own, which a test's monkeypatch.undo() leaves alone
        if not request.node.get_closest_marker("real_reader_place"):
            patch.setattr(gate, "reader_place", lambda c: "lan")
        yield
    gate._forget_place()


@pytest.fixture(autouse=True)
def _a_model_is_set_up(request):
    """Pages say other things on an install that never had a language model (#586). A test's install has one, the bundled
    Ollama as its .env would name it, unless it asks for none: pytest.mark.no_model."""
    with pytest.MonkeyPatch.context() as patch:
        if request.node.get_closest_marker("no_model"):
            patch.delenv("COMPOSE_PROFILES", raising=False)
        else:
            patch.setenv("COMPOSE_PROFILES", "ollama")
        yield


def pytest_configure(config):
    config.addinivalue_line("markers", "no_model: an install without a language model")
    config.addinivalue_line("markers", "real_reader_place: where your own model runs is asked, not taken as your network")


@pytest.fixture()
def server_here(monkeypatch):
    """The model server's address is on your network (#408), though its made-up name can't be looked up in a test."""
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "address_place", lambda url: "lan")


@pytest.fixture()
def models_here(server_here, monkeypatch):
    """Every model the gateway routes to is on your network (#408): for tests of what is sent to it."""
    from tealeaves import runs
    names = ("local-reader", "local-reader-alt", "local-embed", "model-a", "model-b")
    monkeypatch.setattr(runs, "read_routes", lambda c, **_kw: [
        {"alias": n, "model": f"openai/{n}", "api_base": "http://models:8080/v1"} for n in names])


SIGNED_IN = {"id": 0, "provider": "builtin", "username": "admin", "access": "admin", "session_id": 0}


@pytest.fixture(autouse=True)
def _signed_in(request, monkeypatch):
    """Every page needs a session (#6). Tests of pages run signed in as an admin, unless they take real_sign_in,
    which leaves the sign-in gate as it is on a server."""
    if "real_sign_in" not in request.fixturenames:
        from tealeaves.api import signin
        monkeypatch.setattr(signin, "lookup", lambda token: (dict(SIGNED_IN), False))
    yield


@pytest.fixture()
def real_sign_in():
    """Marks a test that goes through the real sign-in gate (see _signed_in)."""
    yield


@pytest.fixture()
def singapore(tmp_path, monkeypatch):
    """A config.yaml for tests whose data is set in Singapore: its time zone and the anonymiser's sg patterns. The
    defaults name no country (#204)."""
    p = tmp_path / "singapore.yaml"
    p.write_text("timezone: Asia/Singapore\nanonymiser:\n  regions: [sg]\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(p))
    return p


def goes_outside(conn, *types: str) -> None:
    """Set these jobs to the outside model where the settings are, as a send reads them again."""
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    for job_type in types:
        cfg.set_ui_setting(conn, f"analysis.routes.{job_type}", "outside")
