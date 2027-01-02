"""The connection to an outside service that speaks the OpenAI API, at an address that an admin typed (#8).

Only LLM.chat uses ask(), with the address and the key that the door (privacy/outbound.py) hands it for one try. The model gateway
has no part in it: it follows redirects and looks a name up by itself, so what was checked here could lead home a moment later.

Each request looks the name up once, and every address in the answer has to be public, or nothing is sent. Then it connects to one of
exactly those, and the certificate has to be for the name. No redirect is followed. Nothing is read from the environment: no proxy,
no netrc, no certificates and no file for TLS keys, which is why this is the standard library's plain connection and not httpx.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

import certifi

LOOK_UP_SECONDS = 10
CONNECT_SECONDS = 10      # for the connection and its certificate, over all addresses of the name
MOST_BYTES = 4_000_000    # of an answer
MOST_OF_AN_ERROR = 65_536  # which is read for its kind alone
PATH = "/chat/completions"

ADDRESS = re.compile(r"(https?)://([^/?#@\\:\[\]\s]+|\[[0-9A-Fa-f:.]+\])(?::([0-9]{1,5}))?((?:/[A-Za-z0-9._~-]+)*)/?", re.I)
LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
# Ends of names that are for a network of one's own, or for nothing: no public service has one
NOT_PUBLIC = ("local", "localhost", "localdomain", "internal", "intranet", "private", "corp", "home", "lan", "arpa", "test", "example",
              "invalid", "onion", "alt")
HOME = "That is on your own network. Set up a model of your own with LLM_READER in .env."

# IPv6 that is public is in the first; the others are parts of it that aren't, or that have an IPv4 address inside
GLOBAL6 = ipaddress.ip_network("2000::/3")
NOT_GLOBAL6 = [ipaddress.ip_network(n) for n in ("2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20")]  # with Teredo, and 6to4. Newer versions of Python say so too
# What Python doesn't count as private: the old 6to4 relays, and the address at which Azure's machines ask about themselves
NOT_GLOBAL4 = [ipaddress.ip_network(n) for n in ("192.0.0.0/24", "192.88.99.0/24", "240.0.0.0/4", "168.63.129.16/32")]
ISATAP = (0x00005efe, 0x02005efe)  # in the middle of an IPv6 address that has an IPv4 one at its end


class BadAddress(ValueError):
    """An address that no request goes to. The message is for the page."""


class Failed(Exception):
    """No answer to use came back. The message is in the app's own words, with nothing that the service wrote. slow: it took too long."""

    def __init__(self, message: str, slow: bool = False):
        super().__init__(message)
        self.slow = slow


@dataclass(frozen=True)
class Address:
    host: str
    port: int
    path: str

    def __str__(self) -> str:
        return f"https://{self.name}{self.path}"

    @property
    def name(self) -> str:
        """The host, as the pages name the service, with its port where that isn't the usual one."""
        return self.host + (f":{self.port}" if self.port != 443 else "")


@dataclass(frozen=True)
class Answer:
    status: int
    text: str


def parse(typed: str) -> Address:
    """An address as an admin typed it. BadAddress for any that isn't plainly the name of a public https server."""
    m = ADDRESS.fullmatch(typed.strip()) if len(typed) <= 300 else None
    plainly = "Enter an address that begins with https://, such as https://api.example.com/v1."
    if not m:
        raise BadAddress(plainly)
    host, port, path = m[2].lower().strip("[]"), int(m[3] or 443), m[4].removesuffix(PATH)
    labels = host.split(".")
    if labels[-1] in NOT_PUBLIC or len(labels) == 1 and re.match("[a-z]", host) or _in_numbers(host) and not is_public(host):
        raise BadAddress(HOME)
    if m[1].lower() != "https":
        raise BadAddress(plainly)
    if len(labels) < 2 or len(host) > 253 or not all(map(LABEL.fullmatch, labels)) or not re.fullmatch(r"[a-z]{2,}|xn--[a-z0-9-]+", labels[-1]):
        raise BadAddress("Enter the service's name, such as api.example.com. An address in numbers can't be used.")
    if port != 443 and not 1024 <= port <= 65535:
        raise BadAddress("Use port 443, or one from 1024 on.")
    if {".", ".."} & {*path.split("/")}:
        raise BadAddress("Enter the address without dots between its slashes.")
    return Address(host, port, path)


def _in_numbers(host: str) -> bool:
    try:
        return ipaddress.ip_address(host) is not None
    except ValueError:
        return False


def is_public(address: str) -> bool:
    """Whether an IP address is one that anybody on the internet has. Anything that can't be told isn't."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 4:
        return ip.is_global and not ip.is_multicast and not any(ip in n for n in NOT_GLOBAL4)
    return not ip.scope_id and ip in GLOBAL6 and ip.is_global and not any(ip in n for n in NOT_GLOBAL6) \
        and int(ip) >> 32 & 0xFFFFFFFF not in ISATAP


def within(seconds: float, do: Callable):
    """What do() gives, or TimeoutError after so long in all. It can't be stopped then, so do() may only ask, and change nothing."""
    got: list = []

    def run() -> None:
        try:
            got.append((do(), None))
        except BaseException as e:  # raised again in the thread that waits
            got.append((None, e))
    asks = threading.Thread(target=run, daemon=True)
    asks.start()
    asks.join(seconds)
    if not got:
        raise TimeoutError
    value, error = got[0]
    if error:
        raise error
    return value


def _look_up(host: str, port: int) -> list[str]:
    # The dot at the end: the whole name, never one with the home network's own ending after it
    return [info[4][0] for info in socket.getaddrinfo(host + ".", port, type=socket.SOCK_STREAM)]


def checked(to: Address) -> list[str]:
    """The addresses that the name has now, looked up once. BadAddress unless every one of them is public."""
    try:
        found = list(dict.fromkeys(within(LOOK_UP_SECONDS, lambda: _look_up(to.host, to.port))))
    except (OSError, UnicodeError):  # a TimeoutError is an OSError
        found = []
    if not found:
        raise BadAddress("That name can't be looked up. Check the address.")
    if not all(map(is_public, found)):
        raise BadAddress(HOME)
    return found


def _roots() -> str:
    return certifi.where()


def _tls() -> ssl.SSLContext:
    """Made by hand: ssl.create_default_context reads SSLKEYLOGFILE, and the system's certificates can be set by SSL_CERT_FILE."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # which checks the certificate, and that it is for the name
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.hostname_checks_common_name = False
    tls.load_verify_locations(_roots())
    tls.set_alpn_protocols(["http/1.1"])
    return tls


def _connect(address: str, port: int, seconds: float) -> socket.socket:
    """address is an IP address, so nothing is looked up again."""
    s = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(seconds)
        s.connect((address, port))
    except BaseException:
        s.close()
        raise
    return s


@contextmanager
def _ends_after(s: socket.socket, seconds: float):
    """Cut the connection after so long in all, however often something still came. TimeoutError then."""
    late = threading.Event()

    def cut() -> None:
        late.set()
        try:
            # Not s.shutdown(): for a TLS socket that first drops the encryption, and what is being sent could go on without it
            socket.socket.shutdown(s, socket.SHUT_RDWR)
        except OSError:
            pass
    timer = threading.Timer(max(seconds, 0), cut)
    timer.daemon = True
    timer.start()
    try:
        yield
    except Exception as e:
        if late.is_set():
            raise TimeoutError from e
        raise
    finally:
        timer.cancel()
    if late.is_set():
        raise TimeoutError


def _open(to: Address, found: list[str]) -> ssl.SSLSocket:
    """A connection to one of the addresses that were checked: the first that takes one. Nothing is sent before its certificate is right."""
    until, why = time.monotonic() + CONNECT_SECONDS, None
    plain = None
    for address in found:
        if (left := until - time.monotonic()) <= 0:
            break
        try:
            plain = _connect(address, to.port, left)
            break
        except OSError as e:
            why = e
    if plain is None:
        raise Failed(f"{to.name} isn't answering") from why
    try:
        s = _tls().wrap_socket(plain, server_hostname=to.host, do_handshake_on_connect=False)
    except BaseException:
        plain.close()
        raise
    try:
        with _ends_after(s, until - time.monotonic()):
            s.do_handshake()
    except ssl.SSLCertVerificationError as e:
        s.close()
        raise Failed(f"{to.name} has no certificate that is right for its name, so nothing was sent") from e
    except OSError as e:
        s.close()
        raise Failed(f"no secure connection to {to.name} could be made, so nothing was sent") from e
    except BaseException:
        s.close()
        raise
    return s


def ask(address: str, key: str, body: dict, seconds: float) -> Answer:
    """One request, sent once. The text of an answer that isn't a 200 is only for its kind: it may not be shown or kept. Failed when
    nothing came that could be one. seconds: for the whole answer."""
    try:
        to = parse(address)
        found = checked(to)
    except BadAddress as e:
        raise Failed("nothing was sent, because the service's name can't be looked up, or leads to an address that isn't public") from e
    data = json.dumps(body).encode()
    s = _open(to, found)
    web = http.client.HTTPSConnection(to.host, to.port, context=s.context)
    web.sock, web.auto_open = s, 0  # never a connection of its own, which would look the name up again
    try:
        s.settimeout(seconds)
        with _ends_after(s, seconds):
            web.request("POST", to.path + PATH, body=data, headers={
                "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json",
                "Accept-Encoding": "identity", "User-Agent": "tealeaves", "Connection": "close"})
            r = web.getresponse()
            if 300 <= r.status < 400:
                raise Failed(f"{to.name} sent the request on to another address, which isn't followed")
            if (r.getheader("Content-Encoding") or "identity").strip().lower() != "identity":
                raise Failed(f"{to.name} answered in a form that wasn't asked for")
            most = MOST_BYTES if r.status == 200 else MOST_OF_AN_ERROR
            said = r.read(most + 1)
            if r.status == 200 and len(said) > most:
                raise Failed(f"{to.name} sent an answer that is too long")
    except TimeoutError as e:
        raise Failed(f"{to.name} didn't answer in time", slow=True) from e
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise Failed(f"{to.name} ended the connection without an answer that can be read") from e
    finally:
        web.close()
        s.close()
    return Answer(r.status, said[:most].decode("utf-8", "replace"))
