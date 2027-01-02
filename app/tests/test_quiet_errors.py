"""litellm/quiet_errors.py starts the model gateway with a log that can't hold a key (#8). Each test runs it in a process of its own, with
a stand-in for LiteLLM that logs in every way the key could get out. tools/check_gateway_key.py does the same with the real one."""
import subprocess
import sys
from pathlib import Path

import pytest

STARTER = Path(__file__).resolve().parents[1] / "litellm" / "quiet_errors.py"
KEY = "invented-key-of-a-test"
BEGIN = f'''
import asyncio, json, logging, os, sys, threading, traceback, warnings
KEY = "{KEY}"
class Refused(Exception):
    status_code = 401
class WithAll(logging.Formatter):
    """As LiteLLM's for JSON: everything that a record has."""
    def format(self, record):
        return super().format(record) + " " + json.dumps(record.__dict__, default=str)
logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)
logging.getLogger().handlers[0].setFormatter(WithAll("%(levelname)s:%(name)s:%(message)s"))
def run_server():
    assert sys.argv[1:] == ["--config", "x.yaml"] and os.environ["QUIET_LOG"] == "yes"
'''


def started(tmp_path, body: str, before: str = "") -> subprocess.CompletedProcess:
    folder = tmp_path / "litellm" / "proxy"
    folder.mkdir(parents=True)
    for f in (tmp_path / "litellm" / "__init__.py", folder / "__init__.py"):
        f.write_text("")
    (folder / "proxy_cli.py").write_text(BEGIN + "".join(f"    {line}\n" for line in body.strip().splitlines()) + before)
    return subprocess.run([sys.executable, "-P", str(STARTER), "--config", "x.yaml"], capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(tmp_path), "PATH": "/usr/bin:/bin"})


@pytest.mark.parametrize("body, says", [
    ('logging.getLogger("LiteLLM").error("failed with %s", KEY)', "proxy_cli.py:"),
    ('logging.getLogger("LiteLLM Proxy").error(f"failed with {KEY}")', "proxy_cli.py:"),
    ('logging.getLogger("a.name.of.tomorrow").info(KEY)', "INFO:a.name.of.tomorrow:proxy_cli.py:"),
    ('logging.warning(KEY)', "WARNING:root:proxy_cli.py:"),
    ('logging.getLogger("x").error("failed", extra={"request": {"api_key": KEY}})', "ERROR:x:"),
    ('logging.getLogger("x").error("failed", {"api_key": KEY})', "ERROR:x:"),
    ('logging.getLogger("x").error("failed", stack_info=True)  # ' + KEY, "ERROR:x:"),
    ('try:\n    raise Refused(KEY)\nexcept Refused:\n    logging.getLogger("x").exception("bad %s", KEY)', "Refused 401"),
    ('try:\n    try:\n        raise Refused(KEY)\n    except Refused as e:\n        raise ValueError(KEY) from e\n'
     'except ValueError as e:\n    logging.getLogger("x").error(str(e))', "ValueError, from Refused 401"),
    ('logging.getLogger("uvicorn.error").error("Exception in ASGI application", exc_info=Refused(KEY))', "ERROR:uvicorn.error:"),
    ('logging.getLogger("uvicorn.error").debug("< authorization: %s", KEY)', "DEBUG:uvicorn.error:"),
    ('logging.getLogger("uvicorn.error").info("stopped", exc_info=Refused(KEY))', "INFO:uvicorn.error:"),
    ('logging.getLogger("uvicorn.errors").info(KEY)', "INFO:uvicorn.errors:"),
    # a line that no logger made, as LiteLLM's own hooks write it with json_logs
    ('logging.getLogger().handlers[0].handle(logging.LogRecord("LiteLLM", logging.ERROR, "x.py", 1, KEY, (KEY,), (Refused, Refused(KEY), None)))',
     "ERROR:LiteLLM:x.py:1 Refused 401"),
    ('def hook(kind, error, tb):\n    logging.getLogger().handlers[0].handle(logging.LogRecord("LiteLLM", 40, "x.py", 1, str(error), (), (kind, error, tb)))\n'
     'sys.excepthook = hook\nraise Refused(KEY)', "ERROR:LiteLLM:x.py:1 Refused 401"),
    ('logging.getLogger().handle(logging.makeLogRecord({"name": "x", "levelno": 40, "msg": KEY, "api_key": KEY}))', ":x:"),
    ('class Mine(logging.LogRecord):\n    pass\nlogging.setLogRecordFactory(Mine)\nlogging.getLogger("x").error(KEY)', "ERROR:x:"),
    ('async def fails():\n    raise Refused(KEY)\nasync def main():\n    asyncio.create_task(fails())\n    await asyncio.sleep(0.01)\nasyncio.run(main())',
     "ERROR:asyncio:"),
    ('def fails():\n    raise Refused(KEY)\nt = threading.Thread(target=fails)\nt.start()\nt.join()', "stopped on Refused 401"),
    ('raise Refused(KEY)', "stopped on Refused 401"),
    ('try:\n    raise Refused(KEY)\nexcept Refused:\n    traceback.print_exc()\nsys.stderr.write("went on")', "went on"),
    ('print(KEY)\nprint(KEY, file=sys.stderr, flush=True)\nsys.stderr.write("went on")', "went on"),
    ('warnings.warn(KEY)', "UserWarning proxy_cli.py:"),
    ('class Gone:\n    def __del__(self):\n        raise Refused(KEY)\nGone()', "stopped on Refused 401"),
])
def test_nothing_that_was_said_is_in_the_log(tmp_path, body, says):
    got = started(tmp_path, body)
    said = got.stdout + got.stderr
    assert KEY not in said and says in said, said.replace(KEY, "[the key]")


def test_hooks_that_litellm_sets_as_it_is_loaded_are_taken_back(tmp_path):
    got = started(tmp_path, "raise Refused(KEY)", "sys.excepthook = sys.__excepthook__\nlogging.Logger.makeRecord = lambda *a: None\n")
    assert KEY not in got.stdout + got.stderr and "stopped on Refused 401" in got.stderr and got.returncode == 1


def test_the_start_and_the_addresses_asked_for_stay(tmp_path):
    got = started(tmp_path, 'logging.getLogger("uvicorn.error").info("Uvicorn running on %s", "http://0.0.0.0:4000")\n'
                            'logging.getLogger("uvicorn.access").info(\'%s - "%s %s" %d\', "127.0.0.1", "POST", "/chat/completions", 200)')
    assert "INFO:uvicorn.error:Uvicorn running on http://0.0.0.0:4000" in got.stderr and '"POST /chat/completions" 200' in got.stderr
    assert got.returncode == 0
