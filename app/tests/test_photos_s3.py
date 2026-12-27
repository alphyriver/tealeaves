"""Optional S3 storage for profile pictures (#270): the signer against AWS's published examples, the small client, and
pictures kept in a fake S3, each encrypted with a key that stays in the database. No test reaches a real endpoint."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from psycopg.errors import CheckViolation

from tealeaves import config as cfg
from tealeaves import photos, s3
from test_cov_api_import import secrets, telegram  # noqa: F401  (fixtures)
from test_profile_pictures import JPEG, PHOTO_ID, PNG, _client, _person, _track, _user, pull  # noqa: F401

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
SRC = Path(photos.__file__).parent
EMPTY = hashlib.sha256(b"").hexdigest()


# --- the signer, against the examples AWS publishes ------------------------------------------------------

def test_the_signer_matches_the_s3_get_object_example():
    headers = {"Host": "examplebucket.s3.amazonaws.com", "Range": "bytes=0-9", "x-amz-content-sha256": EMPTY,
               "x-amz-date": "20130524T000000Z"}
    assert s3.authorization("GET", "/test.txt", "", headers, EMPTY, access_key="AKIAIOSFODNN7EXAMPLE",
                            secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1") == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


def test_the_signer_matches_the_s3_put_object_example():
    body = b"Welcome to Amazon S3."
    headers = {"Host": "examplebucket.s3.amazonaws.com", "Date": "Fri, 24 May 2013 00:00:00 GMT",
               "x-amz-date": "20130524T000000Z", "x-amz-storage-class": "REDUCED_REDUNDANCY",
               "x-amz-content-sha256": s3.sha256_hex(body)}
    assert s3.authorization("PUT", "/test%24file.text", "", headers, s3.sha256_hex(body),
                            access_key="AKIAIOSFODNN7EXAMPLE", secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                            region="us-east-1").endswith(
        "Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd")


def test_the_signer_matches_the_signature_v4_test_suite_get_vanilla():
    headers = {"Host": "example.amazonaws.com", "X-Amz-Date": "20150830T123600Z"}
    assert s3.authorization("GET", "/", "", headers, EMPTY, access_key="AKIDEXAMPLE",
                            secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", region="us-east-1",
                            service="service").endswith(
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31")


# --- a fake S3 ---------------------------------------------------------------------------------------------

class FakeS3:
    """One bucket, "pictures" on http://s3.test. It checks each request's signature against what was sent, so the
    client signs exactly the address, host and body it sends. fail: the methods that answer 500. trouble: what every
    request gets instead of an answer from the bucket, a response or an exception."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail: set[str] = set()
        self.trouble: httpx.Response | Exception | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "s3.test" and request.url.raw_path.startswith(b"/pictures/")
        signed = {k: request.headers[k] for k in ("host", "x-amz-date", "x-amz-content-sha256")}
        assert signed["x-amz-content-sha256"] == hashlib.sha256(request.content).hexdigest()
        assert request.headers["authorization"] == s3.authorization(
            request.method, request.url.raw_path.decode(), "", signed, signed["x-amz-content-sha256"],
            access_key="AKTEST", secret_key="SKTEST", region="eu-test-1")
        name = request.url.raw_path.decode()[len("/pictures/"):]
        self.calls.append((request.method, name))
        if isinstance(self.trouble, Exception):
            raise self.trouble
        if self.trouble is not None:
            return self.trouble
        if request.method in self.fail:
            return httpx.Response(500)
        if request.method == "PUT":
            self.objects[name] = request.content
            return httpx.Response(200)
        if request.method == "GET":
            return httpx.Response(200, content=self.objects[name]) if name in self.objects else _s3_404("NoSuchKey")
        self.objects.pop(name, None)
        return httpx.Response(204)


def _s3_404(code: str) -> httpx.Response:
    return httpx.Response(404, text='<?xml version="1.0" encoding="UTF-8"?>\n'
                                    f"<Error><Code>{code}</Code><Message>Not found.</Message></Error>")


# What S3, or whatever stands in front of it, may answer for a while with every picture still in the bucket.
PASSING = {
    "503": lambda: httpx.Response(503), "403": lambda: httpx.Response(403),
    "timeout": lambda: httpx.ReadTimeout("slow"), "connection refused": lambda: httpx.ConnectError("refused"),
    "404 for the bucket": lambda: _s3_404("NoSuchBucket"),
    "404 from a proxy": lambda: httpx.Response(404, text="404 page not found"),
}


def _config(tmp_path, monkeypatch, **storage):
    p = tmp_path / "config.yaml"
    s3_keys = storage.pop("s3", {"endpoint": "http://s3.test", "bucket": "pictures", "region": "eu-test-1"})
    lines = ["storage:", f"  photos: {storage.get('photos', 's3')}", "  s3:"]
    lines += [f"    {k}: {v}" for k, v in s3_keys.items()]
    p.write_text("\n".join(lines) + "\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(p))


@pytest.fixture()
def fake_s3(tmp_path, monkeypatch, secrets):  # noqa: F811
    """storage.photos s3, fully set, against a fake S3."""
    (secrets / "s3_access_key").write_text("AKTEST\n")
    (secrets / "s3_secret_key").write_text("SKTEST\n")
    _config(tmp_path, monkeypatch)
    fake = FakeS3()
    monkeypatch.setattr(photos, "transport", httpx.MockTransport(fake))
    return fake


@pytest.fixture()
def no_s3(monkeypatch):
    """Any request to S3 fails the test."""
    def refuse(request):
        raise AssertionError(f"S3 was asked: {request.method} {request.url}")
    monkeypatch.setattr(photos, "transport", httpx.MockTransport(refuse))


def _c(conn=None):
    return cfg.Config.load(conn)


def _queue(conn):
    return [r[0] for r in conn.execute("SELECT object_name FROM photo_deletes ORDER BY object_name")]


def _row(conn, pid):
    return conn.execute("SELECT bytes, object_name, data_key FROM person_photos WHERE person_id = %s",
                        (pid,)).fetchone()


# --- the client ---------------------------------------------------------------------------------------------

def test_the_client_puts_gets_and_deletes_path_style(fake_s3):
    b = photos.bucket(_c())
    b.put("photos/ab12", b"x")
    assert b.get("photos/ab12") == b"x" and b.get("photos/none") is None
    b.delete("photos/ab12")
    b.delete("photos/ab12")  # already gone counts as done
    assert fake_s3.calls == [("PUT", "photos/ab12"), ("GET", "photos/ab12"), ("GET", "photos/none"),
                             ("DELETE", "photos/ab12"), ("DELETE", "photos/ab12")]


def test_the_client_raises_on_failure_and_never_says_its_keys(fake_s3, monkeypatch):
    b = photos.bucket(_c())
    fake_s3.fail = {"PUT", "GET", "DELETE"}
    for call in (lambda: b.put("n", b"x"), lambda: b.get("n"), lambda: b.delete("n")):
        with pytest.raises(s3.S3Error, match="answered 500") as e:
            call()
        assert "SKTEST" not in str(e.value) and "AKTEST" not in str(e.value)

    def down(request):
        raise httpx.ConnectError("refused")
    b.transport = httpx.MockTransport(down)
    with pytest.raises(s3.S3Error, match="could not reach S3"):
        b.get("n")


@pytest.mark.parametrize("trouble", PASSING.values(), ids=PASSING)
def test_only_s3_saying_so_means_an_object_is_gone(fake_s3, trouble):
    b = photos.bucket(_c())
    assert b.get("photos/none") is None
    fake_s3.trouble = trouble()
    with pytest.raises(s3.S3Error):
        b.get("photos/none")


# --- where pictures go -----------------------------------------------------------------------------------

def test_the_database_is_the_default_and_needs_nothing_else(tmp_path, monkeypatch, secrets):  # noqa: F811
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "none.yaml"))
    assert photos.place(_c()) == ("database", None) and photos.bucket(_c()) is None


@pytest.mark.parametrize("s3_keys, secret_files, missing", [
    ({"endpoint": "http://s3.test"}, ("s3_access_key", "s3_secret_key"), "storage.s3.bucket is not set"),
    ({"endpoint": "http://s3.test", "bucket": "pictures"}, ("s3_access_key",), "the key s3_secret_key is"),
    ({}, (), "storage.s3.endpoint, storage.s3.bucket, the key s3_access_key and the key s3_secret_key "
             "are not set"),
])
def test_half_set_s3_is_reported_and_pictures_pause(tmp_path, monkeypatch, secrets, caplog,  # noqa: F811
                                                    s3_keys, secret_files, missing):
    for name in secret_files:
        (secrets / name).write_text("value\n")
    _config(tmp_path, monkeypatch, s3=s3_keys)
    where, problem = photos.place(_c())
    assert where is None and problem.startswith("S3 is asked for (storage.photos: s3), but ")
    assert missing in problem
    assert "no profile picture is fetched or shown, and none is deleted" in caplog.text


def test_an_unknown_place_is_reported(tmp_path, monkeypatch, secrets):  # noqa: F811
    _config(tmp_path, monkeypatch, photos="disk")
    assert photos.place(_c()) == (None, "The setting storage.photos is 'disk', and it takes database or s3")


# --- pictures in S3 ----------------------------------------------------------------------------------------

@needs_db
def test_s3_holds_an_encrypted_picture_under_a_random_name_and_the_key_stays_here(conn, fake_s3):
    pid = _person(conn, picture=JPEG)
    data, name, key = _row(conn, pid)
    assert data is None and re.fullmatch(r"photos/[0-9a-f]{32}", name)
    assert str(PHOTO_ID) not in name
    assert photos.save(conn, pid, PHOTO_ID, JPEG)  # the same picture saved again gets a new random name
    conn.commit()
    data, renamed, key = _row(conn, pid)
    assert renamed != name and _queue(conn) == [name]
    name = renamed
    held = fake_s3.objects[name]
    assert JPEG not in held and Fernet(bytes(key)).decrypt(held) == JPEG
    assert _queue(conn) == [_queue(conn)[0]] and name not in _queue(conn)  # its own safety entry went with the row
    assert photos.stored(conn) == {pid: PHOTO_ID}


@needs_db
def test_the_route_reads_and_decrypts_the_picture_from_s3(conn, fake_s3):
    pid = _person(conn, picture=PNG)
    res = _client().get(f"/people/{pid}/photo?v={PHOTO_ID}")
    assert res.status_code == 200 and res.content == PNG and res.headers["content-type"] == "image/png"
    assert res.headers["cache-control"] == "private, max-age=86400" and res.headers["etag"] == f'"{PHOTO_ID}"'
    again = _client().get(f"/people/{pid}/photo", headers={"If-None-Match": f'"{PHOTO_ID}"'})
    assert again.status_code == 304 and fake_s3.calls.count(("GET", _row(conn, pid)[1])) == 1  # no S3 call for 304


@needs_db
def test_the_route_says_unavailable_when_s3_fails_and_not_found_when_the_object_went(conn, fake_s3):
    pid = _person(conn, picture=JPEG)
    fake_s3.fail = {"GET"}
    res = _client().get(f"/people/{pid}/photo")
    assert res.status_code == 503 and res.headers["cache-control"] == "no-store"
    fake_s3.fail = set()
    fake_s3.objects.clear()
    res = _client().get(f"/people/{pid}/photo")
    assert res.status_code == 404 and res.headers["cache-control"] == "no-store"


@needs_db
def test_forget_leaves_no_key_and_the_object_is_deleted_from_s3(conn, fake_s3):
    from tealeaves.privacy.forget import forget
    pid, other = _person(conn, picture=JPEG), _person(conn, "Ben Example", picture=PNG)
    name = _row(conn, pid)[1]
    forget(conn, pid)
    conn.commit()
    assert conn.execute("SELECT count(*) FROM person_photos WHERE object_name = %s", (name,)).fetchone()[0] == 0
    assert _queue(conn) == [name] and name in fake_s3.objects  # unreadable now: its key went with the row
    assert photos.run_deletes(conn, _c(conn)) == 1
    assert name not in fake_s3.objects and _queue(conn) == [] and photos.stored(conn) == {other: PHOTO_ID}


@needs_db
def test_excluding_someone_and_switching_pictures_off_queue_their_objects(conn, fake_s3):
    pid, other = _person(conn, picture=JPEG, tracked=True), _person(conn, "Ben Example", picture=PNG)
    names = {pid: _row(conn, pid)[1], other: _row(conn, other)[1]}
    _client().post("/people/act", data={"action": "exclude", "id": pid})
    assert _queue(conn) == [names[pid]]
    _client().post("/settings/importing", data={photos.SETTING: "False"})
    assert photos.stored(conn) == {} and _queue(conn) == sorted(names.values())
    photos.run_deletes(conn, _c(conn))
    assert fake_s3.objects == {}


@needs_db
def test_a_replaced_picture_queues_the_old_object(conn, fake_s3):
    pid = _person(conn, picture=JPEG)
    old = _row(conn, pid)[1]
    assert photos.save(conn, pid, PHOTO_ID + 1, PNG)
    conn.commit()
    assert _row(conn, pid)[1] != old and _queue(conn) == [old]


@needs_db
def test_a_failed_delete_is_tried_again_later_and_status_says_so(conn, fake_s3):
    pid = _person(conn, picture=JPEG)
    name = _row(conn, pid)[1]
    photos.delete(conn, pid)
    conn.commit()
    fake_s3.fail = {"DELETE"}
    assert photos.run_deletes(conn, _c(conn)) == 0
    tries, error, later = conn.execute(
        "SELECT tries, last_error, next_try > now() FROM photo_deletes WHERE object_name = %s", (name,)).fetchone()
    assert (tries, error, later) == (1, "DELETE answered 500", True)
    assert photos.run_deletes(conn, _c(conn)) == 0 and fake_s3.calls.count(("DELETE", name)) == 1  # not due yet
    page = _client().get("/status").text
    assert "1 profile picture waits to be deleted from S3." in page and "DELETE answered 500" in page
    assert "so what S3 still holds can" in page
    fake_s3.fail = set()
    conn.execute("UPDATE photo_deletes SET next_try = now()")
    conn.commit()
    assert photos.run_deletes(conn, _c(conn)) == 1 and _queue(conn) == [] and name not in fake_s3.objects
    assert "wait to be deleted" not in _client().get("/status").text


@needs_db
def test_an_upload_that_is_never_written_down_is_deleted_by_its_own_entry(conn, fake_s3, monkeypatch):
    pid = _person(conn)
    assert photos.save(conn, pid, PHOTO_ID, JPEG)
    conn.rollback()  # the pull stopped before it committed
    (name,) = fake_s3.objects
    assert conn.execute("SELECT next_try > now() + interval '50 minutes' FROM photo_deletes WHERE object_name = %s",
                        (name,)).fetchone() == (True,)
    conn.execute("UPDATE photo_deletes SET next_try = now()")  # an hour later
    conn.commit()
    photos.run_deletes(conn, _c(conn))
    assert fake_s3.objects == {} and photos.stored(conn) == {}


@needs_db
def test_someone_forgotten_while_their_picture_uploaded_gets_it_deleted_now(conn, fake_s3):
    pid = _person(conn)
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (pid,))
    conn.commit()
    assert photos.save(conn, pid, PHOTO_ID, JPEG)
    conn.commit()
    assert photos.stored(conn) == {}
    assert conn.execute("SELECT next_try <= now() FROM photo_deletes").fetchall() == [(True,)]


@needs_db
def test_the_table_keeps_a_picture_in_one_place_only(conn, fake_s3):
    pid = _person(conn)
    for values in ((JPEG, "photos/x", b"k"), (None, None, None), (None, "photos/x", None), (JPEG, None, b"k")):
        with pytest.raises(CheckViolation), conn.transaction():
            conn.execute("""INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes, object_name, data_key)
                            VALUES (%s, 1, 'image/jpeg', %s, %s, %s)""", (pid, *values))


@needs_db
def test_the_dashboards_role_cannot_read_the_delete_queue(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'photo_deletes', 'SELECT')").fetchone() == (False,)


# --- switching storage -------------------------------------------------------------------------------------

@needs_db
def test_switching_to_the_database_deletes_the_s3_pictures_and_queues_their_objects(conn, fake_s3, tmp_path,
                                                                                     monkeypatch):
    pid = _person(conn, picture=JPEG)
    name = _row(conn, pid)[1]
    _config(tmp_path, monkeypatch, photos="database")
    assert photos.shown(conn, _c(conn), [pid]) == {}  # kept where storage.photos no longer says: not shown
    assert photos.housekeep(conn, _c(conn)) == 1
    assert photos.stored(conn) == {} and name not in fake_s3.objects  # S3 still set: deleted in the same round
    assert _queue(conn) == []


@needs_db
def test_switching_to_s3_deletes_the_database_pictures(conn, tmp_path, monkeypatch, fake_s3):
    _config(tmp_path, monkeypatch, photos="database")
    pid = _person(conn, picture=JPEG)
    assert _row(conn, pid)[0] is not None
    _config(tmp_path, monkeypatch)
    assert photos.shown(conn, _c(conn), [pid]) == {}
    assert photos.housekeep(conn, _c(conn)) == 1 and photos.stored(conn) == {} and _queue(conn) == []


@needs_db
def test_deletes_wait_while_s3_is_not_set_and_status_says_why(conn, fake_s3, tmp_path, monkeypatch, secrets):  # noqa: F811
    pid = _person(conn, picture=JPEG)
    (secrets / "s3_secret_key").unlink()
    _config(tmp_path, monkeypatch, photos="database", s3={})
    photos.housekeep(conn, _c(conn))
    assert photos.stored(conn) == {} and len(_queue(conn)) == 1 and fake_s3.calls == [("PUT", fake_s3.calls[0][1])]
    conn.execute("UPDATE photo_deletes SET queued_at = now() - interval '1 hour', next_try = now() - interval '1 hour'")
    conn.commit()
    page = _client().get("/status").text
    assert "1 profile picture waits to be deleted from S3." in page
    assert "S3 is no longer fully set up, so they wait until it is" in page
    assert "its two keys are files: s3_access_key and s3_secret_key in app/secrets." in page   # as it has a config.yaml
    assert pid


@needs_db
def test_status_says_when_s3_is_asked_for_but_not_set(conn, tmp_path, monkeypatch, secrets):  # noqa: F811
    _config(tmp_path, monkeypatch, s3={"endpoint": "http://s3.test"})
    page = _client().get("/status").text
    assert "Profile pictures are paused." in page
    assert "storage.s3.bucket, the key s3_access_key and the key s3_secret_key are not set" in page
    assert "its two keys are files: s3_access_key and s3_secret_key in app/secrets." in page   # as it has a config.yaml


@needs_db
def test_a_missing_key_file_pauses_pictures_and_deletes_none(conn, fake_s3, secrets):  # noqa: F811
    """S3 asked for but not usable for a while (a secret file missing, say): pages show initials and nothing is
    fetched, kept or deleted; once the file is back, the same pictures show again with nothing fetched anew."""
    pid = _person(conn, picture=JPEG)
    name = _row(conn, pid)[1]
    key = (secrets / "s3_secret_key").read_text()
    (secrets / "s3_secret_key").unlink()
    c = _c(conn)
    assert photos.place(c)[0] is None
    assert photos.housekeep(conn, c) == 0 and photos.stored(conn) == {pid: PHOTO_ID} and _queue(conn) == []
    assert photos.shown(conn, c, [pid]) == {}
    assert not photos.save(conn, pid, PHOTO_ID + 1, PNG, c)  # nothing kept while paused
    assert _client().get(f"/people/{pid}/photo").status_code == 404
    (secrets / "s3_secret_key").write_text(key)
    c = _c(conn)
    assert photos.housekeep(conn, c) == 0 and photos.shown(conn, c, [pid]) == {pid: PHOTO_ID}
    assert _row(conn, pid)[1] == name and _client().get(f"/people/{pid}/photo").content == JPEG


@needs_db
def test_a_misspelt_place_deletes_none_of_the_database_pictures(conn, tmp_path, monkeypatch, secrets):  # noqa: F811
    _config(tmp_path, monkeypatch, photos="database", s3={})
    pid = _person(conn, picture=JPEG)
    _config(tmp_path, monkeypatch, photos="databse", s3={})
    c = _c(conn)
    assert photos.housekeep(conn, c) == 0 and photos.stored(conn) == {pid: PHOTO_ID}
    assert photos.shown(conn, c, [pid]) == {}
    _config(tmp_path, monkeypatch, photos="database", s3={})
    assert photos.shown(conn, _c(conn), [pid]) == {pid: PHOTO_ID}


@needs_db
def test_with_the_database_s3_is_never_asked(conn, no_s3, tmp_path, monkeypatch, secrets):  # noqa: F811
    (secrets / "s3_access_key").write_text("AKTEST\n")
    (secrets / "s3_secret_key").write_text("SKTEST\n")
    _config(tmp_path, monkeypatch, photos="database")  # S3 fully set, but not chosen
    pid = _person(conn, picture=JPEG)
    assert photos.housekeep(conn, _c(conn)) == 0
    assert _client().get(f"/people/{pid}/photo").content == JPEG
    assert "S3" not in _client().get("/status").text


# --- the pull -------------------------------------------------------------------------------------------------

@needs_db
def test_a_pull_puts_pictures_in_s3_and_moves_those_kept_in_the_database(conn, pull, fake_s3, tmp_path, monkeypatch):
    me, ann = _user(1, 10, is_self=True), _user(42, 20)
    _config(tmp_path, monkeypatch, photos="database")
    pull(me, [ann], {10: JPEG, 20: PNG})
    _track(conn, 42)
    assert pull(me, [ann], {10: JPEG, 20: PNG}) == [20] and fake_s3.objects == {}
    _config(tmp_path, monkeypatch)
    assert sorted(pull(me, [ann], {10: JPEG, 20: PNG})) == [10, 20]  # fetched again into S3
    rows = conn.execute("SELECT bytes IS NULL, object_name IS NOT NULL FROM person_photos").fetchall()
    assert rows == [(True, True), (True, True)] and len(fake_s3.objects) == 2


@needs_db
def test_a_pull_that_cannot_upload_keeps_the_import_and_tries_next_time(conn, pull, fake_s3, caplog):
    me, ann = _user(1, 10, is_self=True), _user(42, 20)
    fake_s3.fail = {"PUT"}
    assert pull(me, [ann], {10: JPEG}) == [10]  # yours: Ann isn't tracked
    assert photos.stored(conn) == {} and "could not be fetched or stored (S3Error)" in caplog.text
    fake_s3.fail = set()
    assert pull(me, [ann], {10: JPEG}) == [10] and len(photos.stored(conn)) == 1


@needs_db
def test_a_picture_s3_lost_is_fetched_again_by_the_next_pull(conn, pull, fake_s3):
    me, ann = _user(1, 10, is_self=True), _user(42, 20)
    pull(me, [ann], {10: PNG})
    _track(conn, 42)
    assert pull(me, [ann], {20: JPEG}) == [20]
    pid = conn.execute("SELECT person_id FROM person_photos WHERE telegram_photo_id = 20").fetchone()[0]
    lost = _row(conn, pid)[1]
    del fake_s3.objects[lost]
    assert pull(me, [ann], {}) == []  # no page has asked for it yet, so nobody knows
    res = _client().get(f"/people/{pid}/photo?v=20")
    assert res.status_code == 404 and res.headers["cache-control"] == "no-store"
    assert f"/people/{pid}/photo" not in _client().get(f"/people/{pid}").text  # initials until it is back
    assert pull(me, [ann], {20: JPEG}) == [20]  # hers only: yours is still there
    assert _row(conn, pid)[1] not in (None, lost) and _client().get(f"/people/{pid}/photo?v=20").content == JPEG
    assert _queue(conn) == [] and len(fake_s3.objects) == 2


@needs_db
@pytest.mark.parametrize("trouble", PASSING.values(), ids=PASSING)
def test_a_picture_s3_cannot_give_for_now_is_kept(conn, fake_s3, trouble):
    pid = _person(conn, picture=JPEG)
    before = _row(conn, pid)
    fake_s3.trouble = trouble()
    res = _client().get(f"/people/{pid}/photo")
    assert res.status_code == 503 and res.headers["cache-control"] == "no-store"
    assert _row(conn, pid) == before and _queue(conn) == []
    fake_s3.trouble = None
    assert _client().get(f"/people/{pid}/photo").content == JPEG


@needs_db
def test_a_picture_that_does_not_open_with_its_key_is_fetched_again(conn, fake_s3, caplog):
    pid = _person(conn, picture=JPEG)
    name = _row(conn, pid)[1]
    fake_s3.objects[name] = Fernet(Fernet.generate_key()).encrypt(JPEG)
    assert _client().get(f"/people/{pid}/photo").status_code == 404
    assert photos.stored(conn) == {} and _queue(conn) == [name]  # not held, so the next pull fetches it
    assert "the next pull fetches it again" in caplog.text


@needs_db
def test_a_picture_replaced_while_the_old_one_was_read_is_kept(conn, fake_s3):
    """A page can read the row just before a pull replaces the picture, and ask S3 for the old object after it went."""
    pid = _person(conn, picture=JPEG)
    read = photos.load(conn, pid)
    assert photos.save(conn, pid, PHOTO_ID + 1, PNG)
    conn.commit()
    photos.run_deletes(conn, _c(conn))
    with pytest.raises(photos.Lost):
        photos.image(_c(conn), read)
    assert not photos.delete_lost(conn, pid, read)
    assert photos.stored(conn) == {pid: PHOTO_ID + 1}


# --- what reaches what ------------------------------------------------------------------------------------------

def test_only_the_pictures_module_talks_to_s3():
    uses = re.compile(r"from \.+ import .*\bs3\b|from \.+s3 import|import tealeaves\.s3")
    assert {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if uses.search(p.read_text())} == {"photos.py"}
