"""A small S3 client for profile pictures (#270): put, get and delete one object, signed with AWS Signature Version 4.

Three calls don't warrant boto3 and botocore, tens of megabytes in the image, so this signs requests itself over the
httpx client the app already has. It uses path-style addresses (endpoint/bucket/object), which S3-compatible servers
such as SeaweedFS, MinIO and Garage take, and AWS too. The signer is tested against the examples AWS publishes
(tests/test_photos_s3.py). Only photos.py uses it, and only when storage.photos is s3.
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

ALGORITHM = "AWS4-HMAC-SHA256"
TIMEOUT_SECONDS = 10


class S3Error(Exception):
    """S3 answered with something other than success, or could not be reached."""


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_query(query: str) -> str:
    pairs = []
    for part in filter(None, query.split("&")):
        k, _, v = part.partition("=")
        pairs.append((quote(k, safe="-_.~"), quote(v, safe="-_.~")))
    return "&".join(f"{k}={v}" for k, v in sorted(pairs))


def authorization(method: str, path: str, query: str, headers: dict[str, str], payload_hash: str, *,
                  access_key: str, secret_key: str, region: str, service: str = "s3") -> str:
    """The Authorization header for a request whose headers (host and x-amz-date among them) are all signed. path is
    sent as given, already encoded."""
    signed = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
    names = sorted(signed)
    amz_date = signed["x-amz-date"]
    scope = f"{amz_date[:8]}/{region}/{service}/aws4_request"
    canonical = "\n".join([method, path or "/", _canonical_query(query),
                           "".join(f"{n}:{signed[n]}\n" for n in names), ";".join(names), payload_hash])
    to_sign = "\n".join([ALGORITHM, amz_date, scope, sha256_hex(canonical.encode())])
    key = _hmac(_hmac(_hmac(_hmac(f"AWS4{secret_key}".encode(), amz_date[:8]), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{ALGORITHM} Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, Signature={signature}"


class Bucket:
    """One bucket on an S3-compatible server. transport is for tests (an httpx.MockTransport)."""

    def __init__(self, endpoint: str, bucket: str, *, access_key: str, secret_key: str, region: str = "us-east-1",
                 transport: httpx.BaseTransport | None = None):
        self.endpoint, self.bucket, self.region = endpoint.rstrip("/"), bucket, region or "us-east-1"
        self._keys = (access_key, secret_key)
        self.transport = transport

    def _call(self, method: str, name: str, body: bytes = b"") -> httpx.Response:
        url = f"{self.endpoint}/{quote(self.bucket, safe='')}/{quote(name, safe='/-_.~')}"
        parts = urlsplit(url)
        payload = sha256_hex(body)
        headers = {"host": parts.netloc, "x-amz-date": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                   "x-amz-content-sha256": payload}
        headers["authorization"] = authorization(method, parts.path, parts.query, headers, payload,
                                                 access_key=self._keys[0], secret_key=self._keys[1],
                                                 region=self.region)
        try:
            with httpx.Client(transport=self.transport, timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
                return client.request(method, url, headers=headers, content=body or None)
        except httpx.HTTPError as e:
            raise S3Error(f"{method} could not reach S3 ({type(e).__name__})") from None

    def put(self, name: str, data: bytes) -> None:
        res = self._call("PUT", name, data)
        if res.status_code != 200:
            raise S3Error(f"PUT answered {res.status_code}")

    def get(self, name: str) -> bytes | None:
        """The object, or None when S3 says it has no such object (NoSuchKey). Any other 404, for the bucket itself
        or from a proxy in front of a server that is down, says nothing about the object and is an S3Error."""
        res = self._call("GET", name)
        if res.status_code == 404 and b"<Code>NoSuchKey</Code>" in res.content:
            return None
        if res.status_code != 200:
            raise S3Error(f"GET answered {res.status_code}")
        return res.content

    def delete(self, name: str) -> None:
        """Deleting an object that is already gone counts as done."""
        res = self._call("DELETE", name)
        if res.status_code not in (200, 204, 404):
            raise S3Error(f"DELETE answered {res.status_code}")
