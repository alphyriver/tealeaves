"""Prove, against the LiteLLM image that the compose file pins, that a key sent with a request reaches the provider and nobody else (#8).

    python tools/check_gateway_key.py        needs Docker, and nothing on the internet but the image

It runs the gateway with app/litellm/config.yaml as it is shipped, with one change: the two routes for a key from Settings lead to an
invented provider in this process. That provider repeats the key in its errors, whole, url-encoded, in part and in a header. Then
nothing in the gateway's log may have any of it, for a request that works and for each kind of error, while the log still says what
kind of error it was. Each request reaches the provider once. The gateway says that its log is quiet when quiet_errors.py started it,
and only then. The same run without that file has to find the key, or the check would prove nothing.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import yaml

APP = Path(__file__).resolve().parents[1]
NAME = "tl-key-check"
KEY = "INVENTED-key-for-this-check$%+/END1"  # no provider's keys look like it
MARKS = ("INVENTED", "for-this-check", "END1")
MODE = {"status": 200}
SEEN: list[str] = []


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        key = self.headers.get("x-api-key") or (self.headers.get("authorization") or "").removeprefix("Bearer ")
        SEEN.append(key)
        status = MODE["status"]
        if status != 200:
            body = {"type": "error", "error": {"type": "invented_error", "code": "invented",
                                               "message": f"Wrong key: {key}, or {quote(key, safe='')}, or {key[:12]}****{key[-4:]}"}}
        elif "messages" in self.path:
            body = {"id": "m", "type": "message", "role": "assistant", "model": "invented", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        else:
            body = {"id": "c", "object": "chat.completion", "created": 1, "model": "invented", "usage": {
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}]}
        said = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(said)))
        self.send_header("x-echo", KEY)
        self.end_headers()
        self.wfile.write(said)


def docker(*args: str) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True)
    return r.stdout + r.stderr


def start(folder: Path, quiet: bool, provider_port: int, as_json: bool) -> str:
    config = yaml.safe_load((APP / "litellm" / "config.yaml").read_text())
    for m in config["model_list"]:
        if m["model_name"].startswith(("outside-anthropic/", "outside-openai/")):
            m["litellm_params"]["api_base"] = f"http://host.docker.internal:{provider_port}" + ("/v1" if "openai" in m["model_name"] else "")
    if as_json:
        config["litellm_settings"]["json_logs"] = True
    (folder / "proxy.yaml").write_text(yaml.safe_dump(config))
    service = yaml.safe_load((APP / "docker-compose.yml").read_text())["services"]["litellm"]
    docker("rm", "-f", NAME)
    out = docker("run", "-d", "--name", NAME, "--add-host", "host.docker.internal:host-gateway", "-p", "127.0.0.1::4000",
                 "-e", "LITELLM_OFFLINE_MODE=true", "-e", "LITELLM_MASTER_KEY=sk-check", "-e", "OUTSIDE_KEY_GIVEN=no",
                 "-v", f"{folder / 'proxy.yaml'}:/app/proxy.yaml:ro", "-v", f"{APP / 'litellm' / 'quiet_errors.py'}:/app/quiet_errors.py:ro",
                 "--entrypoint", *(("python", service["image"], "-P", "/app/quiet_errors.py") if quiet else ("litellm", service["image"])),
                 "--config", "/app/proxy.yaml", "--port", "4000")
    address = re.search(r"127\.0\.0\.1:\d+", docker("port", NAME, "4000"))
    if not address:
        sys.exit(f"the gateway didn't start: {out}")
    for _ in range(90):
        try:
            urllib.request.urlopen(f"http://{address[0]}/health/liveliness", timeout=3)
            return f"http://{address[0]}"
        except OSError:
            time.sleep(1)
    sys.exit("the gateway didn't answer:\n" + docker("logs", NAME)[-3000:])


def ask(base: str, path: str, body: dict | None = None) -> tuple[int, str]:
    r = urllib.request.Request(base + path, json.dumps(body).encode() if body else None,
                               {"Authorization": "Bearer sk-check", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=90) as got:
            return got.status, got.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def log_of_all_requests(quiet: bool, port: int, as_json: bool = False) -> str:
    with tempfile.TemporaryDirectory() as folder:
        Path(folder).chmod(0o755)
        base = start(Path(folder), quiet, port, as_json)
        rows = json.loads(ask(base, "/model/info")[1])["data"]
        given = [m["model_info"].get("key_given") for m in rows if m["model_name"] == "outside-reader"]
        assert given == ["no"], f"the gateway says {given} of whether it has a key"
        for route in ("outside-anthropic/", "outside-openai/"):
            said = {m["model_info"].get("quiet_log") for m in rows if m["model_name"].startswith(route)}
            assert said == {"yes"} if quiet else said and "yes" not in said, f"{route}: the gateway says {said} of whether its log is quiet"
        for model in ("outside-anthropic/claude-sonnet-5-6", "outside-openai/not-a-listed-model"):
            for status in (200, 400, 401, 408, 429, 500, 503):
                MODE["status"] = status
                SEEN.clear()
                got, _text = ask(base, "/chat/completions", {"model": model, "messages": [{"role": "user", "content": "An invented sentence."}],
                                                             "disable_fallbacks": True, "num_retries": 0, "api_key": KEY})  # as llm.py sends it
                assert SEEN == [KEY], f"{model}, {status}: the provider got {len(SEEN)} requests, and not one with the key"
                assert (got == 200) == (status == 200), f"{model}: {got} for {status}"
        time.sleep(3)  # its log is written beside the answers
        said = docker("logs", NAME)
    docker("rm", "-f", NAME)
    return said


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        loud = log_of_all_requests(False, server.server_port)
        assert any(m in loud for m in MARKS), "without quiet_errors.py the key isn't in the log either: is that file still needed?"
        for as_json in (False, True):  # the second as in a config of your own with json_logs
            quiet = log_of_all_requests(True, server.server_port, as_json)
            assert not any(m in quiet for m in MARKS), \
                f"the key is in the gateway's log, in {sum(any(m in x for m in MARKS) for x in quiet.splitlines())} lines, json_logs: {as_json}"
            for kind in ("AuthenticationError", "RateLimitError"):
                assert kind in quiet, f"the log doesn't say {kind} any more, json_logs: {as_json}"
        print("The key reached the provider, once for each request, and isn't in the gateway's log.")
    finally:
        docker("rm", "-f", NAME)
        server.shutdown()


if __name__ == "__main__":
    main()
