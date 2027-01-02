"""The connection to an outside service at an address that an admin typed (#8): which addresses it takes, and that nothing goes
anywhere else. Only a server of the test's own on this computer is asked."""
import ast
import logging
import socket
import ssl
import threading
import time
from pathlib import Path

import pytest
from service_server import NAME, PUBLIC, Service, certificate, chat, pem, says

from tealeaves import outside_service
from tealeaves.outside_service import Answer, BadAddress, Failed

AT, KEY = f"https://{NAME}/v1", "an-invented%key-for-tests-EEE5"
BODY = {"model": "some/model", "messages": [{"role": "user", "content": "An invented sentence."}]}


@pytest.fixture()
def service(tmp_path, monkeypatch):
    it = Service(tmp_path, monkeypatch)
    yield it
    it.close()


def ask(seconds=10, at=AT):
    return outside_service.ask(at, KEY, BODY, seconds)


# ---------------------------------------------------------------- the address

@pytest.mark.parametrize("typed, is_", [
    ("https://api.example.com/v1", "https://api.example.com/v1"), ("  HTTPS://API.Example.com/v1/ ", "https://api.example.com/v1"),
    ("https://api.example.com", "https://api.example.com"), ("https://api.example.com:443/v1", "https://api.example.com/v1"),
    ("https://api.example.com:8443/a/b-c_d.e/v1", "https://api.example.com:8443/a/b-c_d.e/v1"),
    ("https://api.example.com/v1/chat/completions", "https://api.example.com/v1"), ("https://api.xn--p1ai/v1", "https://api.xn--p1ai/v1")])
def test_a_public_services_address_is_taken(typed, is_):
    assert str(outside_service.parse(typed)) == is_


@pytest.mark.parametrize("typed, why", [
    *[(x, "begins with https") for x in (
        "", "api.example.com/v1", "http://api.example.com/v1", "ftp://api.example.com", "https://", "https:///v1", "https://a:b@api.example.com/",
        "https://a@api.example.com/", "https://api.example.com/v1?a=b", "https://api.example.com/v1#a", "https://api.example.com/?",
        "https://api.example.com\\@b.example.com/", "https://api.example.com/%2e%2e/", "https://api.example.com/a b", "https://api.example.com/a\nb",
        "https://api.example.com//v1", "https://api.example.com:/v1", "https://api.example.com:+443/", "https://api.example.com/" + "a" * 300)],
    *[(x, "LLM_READER") for x in (
        "https://localhost/v1", "http://ollama:11434/v1", "https://nas.local", "https://metadata.google.internal/", "https://a.home.arpa", "https://a.lan",
        "http://192.168.1.5:11434/v1", "https://127.0.0.1", "https://[::1]/v1", "https://[fd00::5]:8443", "https://169.254.169.254/latest")],
    *[(x, "in numbers can't be used") for x in (
        "https://8.8.8.8/v1", "https://[2606:4700::1]/", "https://2130706433/", "https://0x7f000001/", "https://0x7f.1/", "https://0177.0.0.1/", "https://127.1/",
        "https://api.example.com./v1", "https://a_b.com", "https://-a.com", "https://a..com", "https://b\u00fccher.com", "https://a.c0m", "https://" + "a." * 127 + "com")],
    *[(f"https://api.example.com:{p}/", "port 443") for p in (0, 1, 22, 25, 80, 444, 1023, 65536, 99999)],
    *[(f"https://api.example.com/{p}", "without dots") for p in ("../a", "a/./b", "a/..")]])
def test_any_other_address_is_refused(typed, why):
    with pytest.raises(BadAddress, match=why):
        outside_service.parse(typed)


@pytest.mark.parametrize("address", ["1.2.3.4", "8.8.8.8", "93.184.216.34", "2606:4700::1111", "2a00:1450::5"])
def test_a_public_address(address):
    assert outside_service.is_public(address)


@pytest.mark.parametrize("address", [
    "10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1", "127.0.0.1", "127.9.9.9", "0.0.0.0", "0.1.2.3", "169.254.1.1", "169.254.169.254",
    "100.64.0.1", "100.100.100.200", "100.127.255.255", "224.0.0.1", "239.255.255.250", "240.0.0.1", "255.255.255.255", "192.0.0.9", "192.0.0.192",
    "192.0.2.1", "198.18.0.1", "198.19.255.255", "198.51.100.1", "203.0.113.1", "192.88.99.1", "168.63.129.16",
    "::", "::1", "fe80::1", "fe80::1%eth0", "2606:4700::1%eth0", "fec0::1", "fc00::1", "fd00::1", "fd00:ec2::254", "ff02::1", "100::1", "2001:db8::1", "3fff::1", "4000::1",
    "::ffff:10.0.0.1", "::ffff:8.8.8.8", "::8.8.8.8", "::ffff:0:8.8.8.8", "64:ff9b::8.8.8.8", "64:ff9b:1::8.8.8.8", "2002:0a00:0001::1", "2002:0808:0808::1",
    "2001::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "2606:4700::5efe:10.0.0.1", "2606:4700::200:5efe:8.8.8.8",
    "2130706433", "0x7f.1", "127.1", "0177.0.0.1", "a.example.com", ""])
def test_an_address_that_isnt_public(address):
    assert not outside_service.is_public(address)


# ---------------------------------------------------------------- the look-up

def test_it_is_looked_up_once_as_a_whole_name_and_never_again(monkeypatch):
    asked = []

    def look(host, port, **more):
        asked.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, port))] * 2
    monkeypatch.setattr(socket, "getaddrinfo", look)
    with pytest.raises(Failed, match="isn't answering"):  # conftest lets nothing go to another computer
        ask()
    assert asked == [(NAME + ".", 443)]


@pytest.mark.parametrize("found", [["10.0.0.1"], [PUBLIC, "192.168.1.1"], ["2606:4700::1", "fd00::1"], [PUBLIC, "::ffff:127.0.0.1"], ["127.0.0.1"], []])
def test_one_address_that_isnt_public_and_nothing_is_sent(service, found):
    service.found = found
    with pytest.raises(BadAddress):
        outside_service.checked(outside_service.parse(AT))
    with pytest.raises(Failed, match="^nothing was sent"):
        ask()
    assert service.connected == [] and len(service.looked_up) == 2


def test_a_name_that_leads_home_since_the_last_time(service):
    assert ask().status == 200
    service.found = ["192.168.1.1"]
    with pytest.raises(Failed, match="isn't public"):
        ask()
    assert len(service.asked) == len(service.connected) == 1


def test_a_look_up_that_fails_or_takes_too_long(monkeypatch):
    monkeypatch.setattr(outside_service, "LOOK_UP_SECONDS", 0.1)

    def unknown(host, port):
        raise socket.gaierror("x")
    for look in (lambda *a: time.sleep(1), unknown, lambda *a: "\udcff".encode("idna")):
        monkeypatch.setattr(outside_service, "_look_up", look)
        t0 = time.monotonic()
        with pytest.raises(BadAddress, match="can't be looked up"):
            outside_service.checked(outside_service.parse(AT))
        assert time.monotonic() - t0 < 0.9


# ---------------------------------------------------------------- the connection

def test_one_request_to_the_address_that_was_checked_under_the_right_name(service):
    got = ask()
    assert got == Answer(200, chat({"summary": "fine"}).partition(b"\r\n\r\n")[2].decode())
    assert service.looked_up == [(NAME, 443)] and service.connected == [(PUBLIC, 443)] and service.names == [NAME]
    ((headers, body),) = service.asked
    assert headers[""] == "POST /v1/chat/completions HTTP/1.1" and headers["host"] == NAME
    assert headers["authorization"] == f"Bearer {KEY}" and headers["accept-encoding"] == "identity" and body == BODY
    ask(at=f"https://{NAME}:8443")
    assert service.connected[-1] == (PUBLIC, 8443) and service.asked[-1][0]["host"] == f"{NAME}:8443"
    assert service.asked[-1][0][""].startswith("POST /chat/completions ")


def test_the_next_of_the_checked_addresses_when_one_takes_no_connection(service, monkeypatch):
    service.found, real = ["2606:4700::1", PUBLIC], outside_service._connect

    def connect(address, port, seconds):
        if ":" in address:
            raise OSError("no IPv6 here")
        return real(address, port, seconds)
    monkeypatch.setattr(outside_service, "_connect", connect)
    assert ask().status == 200 and service.connected == [(PUBLIC, 443)] and len(service.looked_up) == 1


@pytest.mark.parametrize("how", ["another name", "a name with more", "unknown authority", "by itself", "too old"])
def test_a_certificate_that_isnt_right_gets_nothing(service, how):
    if how == "another name":
        service.shows("other.example.com")
    elif how == "a name with more":
        service.shows("api.example.com.example.org")
    elif how == "unknown authority":
        service.shows(NAME, by=certificate("Another authority"))
    elif how == "by itself":
        service.tls.load_cert_chain(_own(service))
    else:
        service.shows(NAME, days=-1)
    with pytest.raises(Failed, match="no certificate that is right"):
        ask()
    assert service.asked == []


def _own(service):
    return pem(service.folder / "own.pem", *certificate(NAME))


def test_a_server_without_tls_gets_nothing(monkeypatch):
    got = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(outside_service, "_look_up", lambda h, p: [PUBLIC])
        monkeypatch.setattr(outside_service, "_connect", lambda *a: socket.create_connection(server.getsockname(), 5))

        def answer():
            s, _ = server.accept()
            with s:
                got.append(s.recv(65536))
                s.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        t = threading.Thread(target=answer)
        t.start()
        with pytest.raises(Failed, match="no secure connection"):
            ask()
        t.join(5)
    assert b"invented" not in got[0]


def test_nothing_of_the_environment_changes_it(service, monkeypatch, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    (tmp_path / "netrc").write_text(f"machine {NAME} login a password b\n")
    monkeypatch.setenv("NETRC", str(tmp_path / "netrc"))
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keys.log"))
    for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.setenv(name, str(tmp_path / "netrc"))
    monkeypatch.setenv("SSL_CERT_DIR", str(other))
    assert ask().status == 200 and service.asked[0][0]["authorization"] == f"Bearer {KEY}"
    assert not (tmp_path / "keys.log").exists()
    # nor an authority that only the environment names
    theirs = certificate("Another authority")
    monkeypatch.setenv("SSL_CERT_FILE", str(pem(tmp_path / "theirs.pem", *theirs)))
    service.shows(NAME, by=theirs)
    with pytest.raises(Failed, match="no certificate"):
        ask()


def test_the_roots_are_certifis_and_the_check_cant_be_turned_off():
    import certifi
    assert outside_service._roots() == certifi.where()
    tls = outside_service._tls()
    assert tls.verify_mode == ssl.CERT_REQUIRED and tls.check_hostname and tls.keylog_filename is None
    assert tls.minimum_version == ssl.TLSVersion.TLSv1_2


# ---------------------------------------------------------------- the answer

@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_an_error_and_isnt_followed(service, status):
    service.answers = [says({}, status, [("Location", f"https://{NAME}/other")])]
    with pytest.raises(Failed, match="another address, which isn't followed"):
        ask()
    assert len(service.asked) == len(service.connected) == len(service.looked_up) == 1


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_an_error_is_asked_once(service, status):
    service.answers = [says(b"x" * 100_000, status)]
    got = ask()
    assert got.status == status and len(got.text) == outside_service.MOST_OF_AN_ERROR and len(service.asked) == 1


def _drips(first):
    def drip(s):
        s.sendall(first)
        for _ in range(100):
            s.sendall(b"x")
            time.sleep(0.05)
    return drip


@pytest.mark.parametrize("first", [b"HTTP/1.1 200 x\r\nX-A: ", b"HTTP/1.1 200 x\r\nContent-Length: 5000\r\n\r\n", b"HTTP/1.1 200 x\r\nTransfer-Encoding: chunked\r\n\r\n1;"])
def test_an_answer_that_comes_bit_by_bit_ends_in_time(service, first):
    service.answers = [_drips(first)]
    t0 = time.monotonic()
    with pytest.raises(Failed, match="in time") as e:
        ask(0.4)
    assert e.value.slow and 0.3 < time.monotonic() - t0 < 2


def test_a_server_that_says_nothing(service, monkeypatch):
    service.answers = [lambda s: time.sleep(1)]
    with pytest.raises(Failed, match="in time"):
        ask(0.2)
    # nor at the start, before its certificate
    monkeypatch.setattr(outside_service, "CONNECT_SECONDS", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(outside_service, "_connect", lambda *a: socket.create_connection(server.getsockname(), 5))
        t0 = time.monotonic()
        with pytest.raises(Failed, match="no secure connection"):
            ask()
        assert time.monotonic() - t0 < 2
        monkeypatch.setattr(outside_service, "CONNECT_SECONDS", 0)
        with pytest.raises(Failed, match="isn't answering"):
            ask()


@pytest.mark.parametrize("answer, why", [
    (lambda s: None, "ended the connection"), (b"something else\r\n\r\n", "ended the connection"),
    (b"HTTP/1.1 200 x\r\n" + b"X-A: b\r\n" * 200 + b"\r\n", "ended the connection"), (b"HTTP/1.1 200 x\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n", "ended the connection"),
    (says(b"x", headers=[("Content-Encoding", "gzip")]), "wasn't asked for")])
def test_an_answer_that_isnt_one(service, answer, why):
    service.answers = [answer]
    with pytest.raises(Failed, match=why):
        ask()
    assert len(service.asked) == len(service.looked_up) == 1  # no second connection


def test_an_answer_that_is_too_long(service, monkeypatch):
    monkeypatch.setattr(outside_service, "MOST_BYTES", 1000)
    service.answers = [says(b"x" * 1000), says(b"x" * 1001), b"HTTP/1.1 200 x\r\n\r\n" + b"x" * 5000]
    assert len(ask().text) == 1000
    for _ in range(2):
        with pytest.raises(Failed, match="too long"):
            ask()


def test_nothing_that_the_service_wrote_is_in_an_error_or_a_log(service, caplog):
    caplog.set_level(logging.DEBUG)
    loud = f"SECRET {KEY}".encode()
    service.answers = [says(loud, 302, [("Location", loud.decode())]), loud + b"\r\n\r\n", says(loud, 200, [("Content-Encoding", "SECRET")]), says(loud, 500)]
    for _ in range(3):
        with pytest.raises(Failed) as e:
            ask()
        assert "SECRET" not in str(e.value) and KEY not in str(e.value)
    ask()
    assert "SECRET" not in caplog.text and KEY not in caplog.text


def test_the_text_is_never_sent_without_encryption_when_time_is_up():
    """An SSLSocket's own shutdown drops the encryption first, and a send that is under way would go on in the clear."""
    dropped = []

    class Tls(ssl.SSLSocket):
        def __new__(cls):
            return socket.socket.__new__(cls)

        def __init__(self):
            socket.socket.__init__(self)

        def shutdown(self, how):
            dropped.append(how)
    s = Tls()
    with pytest.raises(TimeoutError), outside_service._ends_after(s, 0.01):
        time.sleep(0.1)
    socket.socket.close(s)
    assert dropped == []


def test_within():
    assert outside_service.within(1, lambda: 5) == 5
    with pytest.raises(KeyError):
        outside_service.within(1, lambda: {}["x"])
    with pytest.raises(TimeoutError):
        outside_service.within(0.05, lambda: time.sleep(0.5))


def test_only_the_model_client_asks_a_service():
    package = Path(outside_service.__file__).parent
    used = {f.name for f in package.rglob("*.py") for n in ast.walk(ast.parse(f.read_text()))
            if isinstance(n, ast.Attribute) and n.attr == "ask" and getattr(n.value, "id", "") == "outside_service"}
    imports = {f.name for f in package.rglob("*.py") for n in ast.walk(ast.parse(f.read_text()))
               if isinstance(n, ast.ImportFrom) and (n.module or "").endswith("outside_service")}
    assert used == {"llm.py"} and imports == set()
