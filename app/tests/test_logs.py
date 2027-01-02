"""What failures put in the container log (#212): the error's class and where it happened, never its message, which
can carry data (a database error's DETAIL quotes the row). The whole message stays in jobs.last_error.
Needs DATABASE_URL for the worker test (see conftest.py)."""
import io
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

MARKER = "Example Person 4417"  # stands for data an exception's message might carry


class Detailed(Exception):
    sqlstate = "23505"


def test_what_names_the_class_and_the_sqlstate_only():
    from tealeaves import logs
    assert logs.what(ValueError(MARKER)) == "ValueError"
    assert logs.what(Detailed(f'duplicate key value: Key (name)=({MARKER})')) == "Detailed (23505)"


def test_where_gives_the_frames_without_the_message():
    from tealeaves import logs
    try:
        raise ValueError(MARKER)
    except ValueError as e:
        frames = logs.where(e)
    assert "test_where_gives_the_frames_without_the_message" in frames
    assert MARKER not in frames


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_a_failed_job_logs_its_kind_and_keeps_the_message_in_the_database(conn, monkeypatch, caplog):
    from tealeaves import jobs, worker

    def boom(conn, c, job_id, scope):
        raise Detailed(f"Key (name)=({MARKER}) already exists")

    monkeypatch.setitem(worker.CPU_HANDLERS, "metrics_push", boom)  # not a recorded job: no model servers asked
    jid = jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    with caplog.at_level(logging.INFO):
        worker.loop("cpu", threading.Event(), once=True)
    conn.commit()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert f"metrics_push job {jid} failed" in logged and "Detailed (23505)" in logged
    assert MARKER not in logged
    last_error = conn.execute("SELECT last_error FROM jobs WHERE id = %s", (jid,)).fetchone()[0]
    assert MARKER in last_error


# ---------- the password of an address that has one (#479) ----------

@pytest.fixture
def log():
    """What a container's log gets, with the logging every command sets up, from two loggers: httpx's and one whose
    handler is its own, like uvicorn's."""
    from tealeaves import logs
    before, hooks, out = logging.getLogRecordFactory(), (sys.excepthook, threading.excepthook, sys.unraisablehook), io.StringIO()
    handler = logging.StreamHandler(out)
    loggers = [logging.getLogger(n) for n in ("httpx", "tealeaves", "uvicorn")]
    levels = [lg.level for lg in loggers]
    for lg in loggers:
        lg.addHandler(handler)
        lg.setLevel(logging.INFO)
    logs.setup()
    yield out
    logging.setLogRecordFactory(before)
    sys.excepthook, threading.excepthook, sys.unraisablehook = hooks
    for lg, level in zip(loggers, levels):
        lg.removeHandler(handler)
        lg.setLevel(level)


@pytest.fixture
def server():
    """A server that answers every request with server.answer."""
    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(self.server.answer)
            self.end_headers()

        do_GET = do_POST = _answer

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    srv.answer = 204
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("text, clean", [
    ("POST http://ada:hunter2@host:8428/api", "POST http://host:8428/api"),
    ("for url 'https://ada:hun'ter@2@host/x'\nmore: https://example.org/401", "for url 'https://host/x'\nmore: https://example.org/401"),
    ("postgresql://ada:hunter2@db/tealeaves", "postgresql://db/tealeaves"),
    ("Invalid port: 'hunt'", "Invalid port"),   # http://ada:hunt/er2@host
    ('invalid percent-encoded token: "hunter"2%zz"\n', "invalid percent-encoded token\n"),   # psycopg's three
    ('unexpected spaces found in "hun ter2", use %20', "unexpected spaces found in"),
    ('forbidden value %00 in percent-encoded value: "h%00"', "forbidden value %00 in percent-encoded value"),
    ("at -http://ada:hunter2@host", "at -http://host"),
    ("http://host:8428/x, or write to ada@example.org", "http://host:8428/x, or write to ada@example.org"),
])
def test_no_password_takes_it_out_of_addresses_only(text, clean):
    from tealeaves import logs
    assert logs.clean_addresses(text) == clean


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
@pytest.mark.parametrize("answer, status", [(204, "done"), (401, "pending")])
def test_neither_the_log_nor_a_jobs_error_has_the_password(conn, monkeypatch, log, server, answer, status):
    import httpx
    from tealeaves import jobs, worker

    at = f"127.0.0.1:{server.server_port}"

    def send(conn, c, job_id, scope):
        try:
            httpx.post(f"http://ada:hunter2@{at}/import").raise_for_status()
        except httpx.HTTPError as e:   # a second error: the traceback quotes the first one too
            raise RuntimeError(f"not sent: {e}") from e

    server.answer = answer
    monkeypatch.setitem(worker.CPU_HANDLERS, "metrics_push", send)
    jid = jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    worker.loop("cpu", threading.Event(), once=True)
    conn.commit()
    got, error = conn.execute("SELECT status, last_error FROM jobs WHERE id = %s", (jid,)).fetchone()
    assert got == status
    assert f"http://{at}/import" in log.getvalue()   # the request is logged, its password isn't
    assert "hunter2" not in log.getvalue() and "hunter2" not in (error or "")
    if answer == 401:
        assert f"http://{at}/import" in error


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_every_way_a_job_ends_keeps_the_password_out(conn):
    from tealeaves import jobs
    why = "no answer from http://ada:hunter2@host/v1"
    ways = {"finish": lambda j: jobs.finish(conn, j, "failed", why),
            "hold": lambda j: jobs.hold(conn, j, "waiting_gate", why),
            "wait": lambda j: jobs.wait_for_model(conn, j, why, 5),
            "fail": lambda j: jobs.fail(conn, j, 1, why),
            "over": lambda j: jobs.fail(conn, j, jobs.MAX_TRIES, why)}
    for name, end in ways.items():
        jid = jobs.enqueue(conn, "metrics_push", {"n": name})
        end(jid)
        assert conn.execute("SELECT last_error FROM jobs WHERE id = %s", (jid,)).fetchone()[0] \
            == "no answer from http://host/v1", name


def test_a_traceback_in_the_log_has_no_password(log, capsys):
    try:
        raise ValueError("http://ada:hunter2@host/x")
    except ValueError as e:
        logging.getLogger("uvicorn").exception("Exception in ASGI application")
        sys.excepthook(type(e), e, e.__traceback__)   # the error that ends a command
    ended = capsys.readouterr().err
    assert "ValueError: http://host/x" in ended
    for text in (log.getvalue(), ended):
        assert "ValueError" in text and "Traceback" in text and "hunter2" not in text


def test_lines_with_other_arguments_are_left_to_logging(log):
    from tealeaves import logs
    args = ("1.2.3.4:5", "GET", "/x", "1.1", 200)
    for path in ("/x", "/x?next=http://a:b@host", "/x?q=a?b"):  # the formatter of uvicorn needs all five
        said = logs._record("uvicorn.access", logging.INFO, "f", 1, '%s "%s %s %s" %s', (*args[:2], path, *args[3:]), None)
        assert said.args == args
    assert logs._record("uvicorn.access", logging.INFO, "f", 1, "%s", ("x?y",), None).args == ("x?y",)
    assert logs._record("tealeaves", logging.INFO, "f", 1, "%d", ("x",), None).args == ("x",)


def test_every_command_sets_the_logging_up(log, tmp_path):
    from tealeaves import __main__, logs
    logging.setLogRecordFactory(logging.LogRecord)
    __main__.main(["synth", "--out", str(tmp_path / "export")])
    assert logging.getLogRecordFactory() is logs._record


def test_every_container_of_the_app_starts_through_the_command_line():
    import yaml
    folder = Path(__file__).resolve().parents[2] / "docker"
    if not folder.is_dir():
        pytest.skip("the compose files aren't here")
    found = 0
    for name in ("docker-compose.yml", "docker-compose.demo.yml"):
        for service, s in yaml.safe_load((folder / name).read_text())["services"].items():
            runs = [*(s.get("entrypoint") or []), *(s.get("command") or [])]
            if service != "litellm" and "python" in " ".join(runs):  # the gateway has a file of its own (#8)
                assert runs[:3] == ["python", "-m", "tealeaves"], service
                found += 1
    assert found


def test_the_names_service_is_named_without_its_password():
    from tealeaves.privacy import names
    with pytest.raises(names.NameModelUnavailable, match="the name model at http://127.0.0.1:9 didn't answer"):
        names.RemoteDetector("http://ada:hunter2@127.0.0.1:9", timeout=1).find(["x"])


@pytest.mark.parametrize("text", ["a." * 200_000, "a://" * 100_000, "@" * 400_000])
def test_a_long_text_is_read_in_one_go(text):
    from tealeaves import logs
    began = time.monotonic()
    assert logs.clean_addresses(text) == text
    assert time.monotonic() - began < 2


def test_what_psycopg_says_of_a_password_it_cannot_read_is_left_out():
    import psycopg
    from tealeaves import logs
    for password in ("hunter2%zz", "hun ter2%zz", "hunter2%00"):
        with pytest.raises(psycopg.Error) as e:
            psycopg.connect(f"postgresql://ada:{password}@127.0.0.1:9/x")
        assert "ter2" in str(e.value) and "ter2" not in logs.clean_addresses(str(e.value))


def test_the_error_that_ends_a_thread_has_no_password(log, capsys):
    def boom(e):
        raise e

    for e in (ValueError("http://ada:hunter2@host/x"), SystemExit(1)):
        t = threading.Thread(target=boom, args=(e,), name="worker-cpu")
        t.start()
        t.join()
    err = capsys.readouterr().err
    assert err.count("Exception in thread") == 1 and "Exception in thread worker-cpu:" in err
    assert "\nValueError\n" in err and "host" not in err.splitlines()[-1] and "hunter2" not in err


def test_httpxs_line_of_a_request_has_the_status_in_our_words(log):
    """A server can put any text after its status, and httpx logs it (#568)."""
    line = 'HTTP Request: %s %s "%s %d %s"'
    logging.getLogger("httpx").info(line, "POST", "http://host/v1", "HTTP/1.1", 400, MARKER)
    logging.getLogger("httpx").info(line, "POST", "http://host/v1", "HTTP/1.1", 599, MARKER)
    assert log.getvalue() == ('HTTP Request: POST http://host/v1 "HTTP/1.1 400 Bad Request"\n'
                              'HTTP Request: POST http://host/v1 "HTTP/1.1 599 "\n')


def test_the_names_service_is_named_without_a_password_with_a_space():
    from tealeaves.privacy import names
    assert names.RemoteDetector("http://ada:hun ter2@names:8082/").name == "http://names:8082"


def test_anonymiser_eval_says_which_names_service_without_its_password(monkeypatch):
    from tealeaves import __main__, config as cfg
    c = cfg.Config({"anonymiser": {"name_model": {"url": "http://ada:hunter2@127.0.0.1:9", "timeout_seconds": 1}}})
    with pytest.raises(SystemExit) as e:
        __main__._name_detector(None, c, "service")
    assert "the names service at http://127.0.0.1:9 isn't answering" in str(e.value)


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_an_error_kept_before_the_upgrade_is_shown_without_its_password(conn):
    from fastapi.testclient import TestClient
    from tealeaves import ask
    from tealeaves.api.app import app
    why = "401 for url 'http://ada:hunter2@host:8428/x'"
    qid = ask.ask(conn, "ok?")
    conn.execute("UPDATE jobs SET status = 'failed', attempts = 3, last_error = %s", (why,))
    run = conn.execute("""INSERT INTO analysis_runs (kind, code_version, config_hash, config, status, result)
                          VALUES ('ask', 'v', 'h', '{}', 'failed', jsonb_build_object('error', %s::text)) RETURNING id""",
                       (why,)).fetchone()[0]
    conn.commit()
    web = TestClient(app)
    for page in ("/status", f"/ask/{qid}", f"/runs/{run}"):
        text = web.get(page).text
        assert "http://host:8428/x" in text and "hunter2" not in text, page
