"""An invented outside service on this computer, for the tests of the connection to one (#8): a TLS server with certificates of the test's
own. A test gives the answer of the look-up, and the connection to that address ends here. The app has no switch for any of it."""
import contextlib
import datetime
import json
import socket
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tealeaves import outside_service

NAME = "api.example.com"
PUBLIC = "1.2.3.4"  # what the look-up answers; nothing is ever sent there
REAL_CONNECT = outside_service._connect


def certificate(name, by=None, days=1):
    """(key, certificate) for a name, made by another one, or by itself."""
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    me = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    made = (x509.CertificateBuilder().subject_name(me).issuer_name(by[1].subject if by else me).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=9))
            .not_valid_after(now + datetime.timedelta(days=days)).add_extension(x509.BasicConstraints(by is None, None), critical=True))
    if by:
        made = made.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    return key, made.sign(by[0] if by else key, hashes.SHA256())


def pem(path, key, cert):
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return path


def says(data, status=200, headers=()) -> bytes:
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    more = "".join(f"{k}: {v}\r\n" for k, v in headers)
    return f"HTTP/1.1 {status} x\r\n{more}Content-Length: {len(body)}\r\n\r\n".encode() + body


def chat(content, usage=True) -> bytes:
    return says({"choices": [{"message": {"content": content if isinstance(content, str) else json.dumps(content)}, "finish_reason": "stop"}],
                 **({"usage": {"prompt_tokens": 10, "completion_tokens": 5}} if usage else {})})


class Service:
    """answers: for each request the bytes to send, or what does it with the connection. asked: (headers, body) of each request."""

    def __init__(self, folder, monkeypatch, *answers):
        self.answers, self.asked, self.names, self.looked_up, self.connected = list(answers), [], [], [], []
        self.found = [PUBLIC]
        self.folder, self.ca = folder, certificate("An invented authority")
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.sni_callback = lambda _s, name, _c: self.names.append(name)
        self.shows(NAME)
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()
        monkeypatch.setattr(outside_service, "_look_up", self._look_up)
        monkeypatch.setattr(outside_service, "_connect", self._connect)
        roots = pem(folder / "roots.pem", *self.ca)
        monkeypatch.setattr(outside_service, "_roots", lambda: str(roots))

    def shows(self, name, by=None, days=1):
        """The certificate that it has from now on."""
        self.tls.load_cert_chain(pem(self.folder / "server.pem", *certificate(name, by or self.ca, days)))

    def _look_up(self, host, port):
        self.looked_up.append((host, port))
        return list(self.found)

    def _connect(self, address, port, seconds):
        self.connected.append((address, port))
        return REAL_CONNECT("127.0.0.1", self.port, seconds)

    def _serve(self):
        while True:
            try:
                s, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(s,), daemon=True).start()

    def _one(self, plain):
        with contextlib.suppress(OSError, ValueError), plain, self.tls.wrap_socket(plain, server_side=True) as s, s.makefile("rb") as f:
            line = f.readline().decode().strip()
            headers = {"": line}
            while line := f.readline().decode().strip():
                k, _, v = line.partition(":")
                headers[k.lower()] = v.strip()
            self.asked.append((headers, json.loads(f.read(int(headers["content-length"])))))
            answer = self.answers.pop(0) if self.answers else chat({"summary": "fine"})
            if callable(answer):
                answer(s)
            else:
                s.sendall(answer)

    def close(self):
        self.server.close()
