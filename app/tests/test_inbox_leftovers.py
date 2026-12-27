"""What an upload or an import that stopped midway leaves in the inbox (#459): a hidden copy of the export that the
importer skips and no page shows. Invented names only. Two tests need DATABASE_URL (see conftest.py).
"""
import json
import os
import subprocess
import sys
import time

import pytest

from tealeaves.importers import inbox as box

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
OLD = box.SETTLED + 60


def _aged(path, seconds=OLD):
    at = time.time() - seconds
    for p in ([*path.iterdir(), path] if path.is_dir() else [path]):
        os.utime(p, (at, at))
    return path


def _file(inbox, name, text="Wilhelmina Quaresma"):
    (inbox / name).write_text(text)
    return inbox / name


@pytest.fixture()
def web(conn, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    inbox = tmp_path / "inbox"
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {inbox}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    client = TestClient(app, raise_server_exceptions=False)

    def post(name="result.json", body=b'{"chats": {"list": []}}'):
        return client.post("/import", files={"file": (name, body, "application/json")}, follow_redirects=False)
    return inbox, post


@needs_db
@pytest.mark.parametrize("name", ["result.json", "messages.html"])
def test_a_write_that_fails_removes_its_own_file(web, monkeypatch, name):
    from tealeaves.api.pages import imports
    inbox, post = web

    def full(src, dst, length):
        dst.write(b"half of it")
        dst.flush()
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(imports.shutil, "copyfileobj", full)
    assert post(name).status_code == 500 and list(inbox.iterdir()) == []


@needs_db
def test_an_upload_that_cant_be_put_in_place_leaves_nothing(web, monkeypatch):
    from tealeaves.importers import upload_check
    inbox, post = web
    monkeypatch.setattr(upload_check, "check", lambda *a: ("ok", None))
    real = box.Path.rename

    def rename(self, target):
        if not str(target).endswith("messages.html"):
            raise OSError("disk trouble")
        return real(self, target)
    monkeypatch.setattr(box.Path, "rename", rename)
    assert post("messages.html").status_code == 500 and list(inbox.iterdir()) == []
    assert post("result.json").status_code == 500 and list(inbox.iterdir()) == []
    monkeypatch.setattr(box.Path, "rename", real)
    assert post("messages.html").headers["location"] == "/import?uploaded=1#upload"
    (kept,) = inbox.iterdir()
    assert kept.name.endswith("-messages") and [p.name for p in kept.iterdir()] == ["messages.html"]


def test_what_stopped_uploads_left_is_deleted_and_nothing_else(tmp_path, caplog):
    left = [_aged(_file(tmp_path, ".upload-20270102030405-0a1b2c3d.part")),
            _aged(_file(tmp_path, ".upload-20261220010203.part"))]
    pages, empty = tmp_path / ".20270102-030405-messages.part", tmp_path / ".20270102-030406-messages.part"
    pages.mkdir()
    _file(pages, "messages.html")
    empty.mkdir()
    left += [_aged(pages), _aged(empty)]
    kept = [_aged(_file(tmp_path, n)) for n in ("result.json", "big.json.part", ".notes.part", ".upload-mine.part")]
    kept.append(_file(tmp_path, ".upload-20270102030406-0a1b2c3d.part"))  # written a moment ago
    link = tmp_path / ".upload-20270102030407-0a1b2c3d.part"
    link.symlink_to(kept[0])
    kept.append(link)
    with caplog.at_level("INFO"):
        assert box.clear_uploads(tmp_path) == 4
    assert not any(p.exists() for p in left) and all(p.exists() for p in kept)
    assert "deleted 4 uploads" in caplog.text and "messages" not in caplog.text  # a file's name can hold a chat's
    assert box.clear_uploads(tmp_path) == 0 and box.clear_uploads(tmp_path / "none") == 0


def test_a_running_upload_is_left_alone_however_long_it_takes(tmp_path, monkeypatch):
    """Checking a large zip can take many minutes after the last byte was written."""
    with box.uploading(tmp_path) as (tmp, f):
        f.write(b"{}")
        f.flush()
        _aged(tmp)
        assert box.clear_uploads(tmp_path) == 0 and tmp.read_text() == "{}"
        real, seen = box.Path.rename, []

        def rename(self, target):  # it moves on without its lock, but was changed just now
            seen.append(box.clear_uploads(tmp_path))
            return real(self, target)
        monkeypatch.setattr(box.Path, "rename", rename)
        box.put(tmp_path, tmp, f, "messages.html")
    assert seen == [0, 0] and [p.name.endswith("-messages") for p in tmp_path.iterdir()] == [True]


def test_an_upload_that_ends_during_the_look_is_no_error(tmp_path, monkeypatch):
    gone = tmp_path / ".upload-20270102030405-0a1b2c3d.part"
    monkeypatch.setattr(box.Path, "iterdir", lambda self: iter([gone]))
    assert box.clear_uploads(tmp_path) == 0


def test_the_upload_of_a_process_that_was_killed_is_deleted(tmp_path):
    code = ("import sys, time; from pathlib import Path; from tealeaves.importers import inbox\n"
            "with inbox.uploading(Path(sys.argv[1])) as (tmp, f):\n    f.write(b'half'); f.flush(); print('up', flush=True); time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline() == "up\n"
    (tmp,) = tmp_path.iterdir()
    _aged(tmp)
    assert box.clear_uploads(tmp_path) == 0  # another process's, and it is still running
    p.kill()
    p.wait()
    assert tmp.exists() and box.clear_uploads(tmp_path) == 1 and list(tmp_path.iterdir()) == []


def test_on_a_disk_without_locks_only_a_day_tells(tmp_path, monkeypatch):
    def flock(f, how):
        raise OSError(95, "Operation not supported")
    monkeypatch.setattr(box.fcntl, "flock", flock)
    with box.uploading(tmp_path) as (tmp, _f):  # the upload itself goes on
        _aged(tmp)
        assert box.clear_uploads(tmp_path) == 0
    old = _aged(_file(tmp_path, ".upload-20270102030405-0a1b2c3d.part"), box.UNLOCKABLE + 60)
    assert box.clear_uploads(tmp_path) == 1 and not old.exists()


def test_one_that_cant_be_deleted_is_logged_and_the_rest_go(tmp_path, monkeypatch, caplog):
    for n in range(3):
        _aged(_file(tmp_path, f".upload-2027010203040{n}-0a1b2c3d.part"))
    real, asked = box.Path.unlink, []

    def unlink(self, *a, **kw):
        asked.append(self)
        if len(asked) < 3:
            raise PermissionError("read-only") if len(asked) == 1 else FileNotFoundError("gone meanwhile")
        real(self, *a, **kw)
    monkeypatch.setattr(box.Path, "unlink", unlink)
    monkeypatch.setattr(box, "_warned", set())
    assert box.clear_uploads(tmp_path) == 1 and caplog.text.count("can't be deleted") == 1
    asked.clear()
    box.clear_uploads(tmp_path)
    assert caplog.text.count("can't be deleted") == 1  # once, not each minute


@needs_db
def test_the_importer_clears_both_when_it_starts(conn, tmp_path, monkeypatch, caplog):
    from tealeaves import importer_service as svc
    inbox = tmp_path / "inbox"
    work = inbox / ".extract"
    (work / "export.part").mkdir(parents=True)
    _file(work / "export.part", "result.json")
    _file(work, "stray")
    upload = _aged(_file(inbox, ".upload-20270102030405-0a1b2c3d.part"))
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {json.dumps(str(inbox))}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(svc.signal, "signal", lambda *a: None)

    def idle(seconds):
        raise SystemExit(0)
    monkeypatch.setattr(svc, "_idle", idle)
    with pytest.raises(SystemExit):
        svc.main()
    assert not upload.exists() and list(work.iterdir()) == []

    (work / "export").mkdir()
    monkeypatch.setattr(box.shutil, "rmtree", lambda p: (_ for _ in ()).throw(PermissionError("read-only")))
    box.clear_extracted(inbox)  # logged, and the importer starts all the same
    assert "what a stopped import unpacked can't be deleted" in caplog.text
    box.clear_extracted(tmp_path / "none")
    monkeypatch.setattr(box.Path, "iterdir", lambda self: (_ for _ in ()).throw(OSError("stale file handle")))
    box.clear_extracted(inbox)
    assert "can't be looked at" in caplog.text


@needs_db
def test_a_disk_whose_locks_keep_others_out_is_no_trouble(web, tmp_path, monkeypatch):
    """There a shared lock keeps the file from being written, also by its holder, and a conflict is a PermissionError."""
    held, copy = [], box.shutil.copyfileobj
    monkeypatch.setattr(box.fcntl, "flock", lambda f, how: held.append(how & ~box.fcntl.LOCK_NB))

    def copied(*a, **k):
        assert held == [box.fcntl.LOCK_EX]
        return copy(*a, **k)
    monkeypatch.setattr(box.shutil, "copyfileobj", copied)
    web[1]()
    assert held[:3] == [box.fcntl.LOCK_EX, box.fcntl.LOCK_UN, box.fcntl.LOCK_SH]

    def refused(f, how):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(box.fcntl, "flock", refused)
    old = _aged(_file(tmp_path, ".upload-20270102030405-0a1b2c3d.part"), box.UNLOCKABLE + 60)
    assert box.clear_uploads(tmp_path) == 0 and old.exists()


def test_a_folder_with_a_like_name_and_something_else_in_it_stays(tmp_path):
    folder = tmp_path / ".20270102-030405-notes.part"
    folder.mkdir()
    (folder / "mine.txt").write_text("keep")
    _aged(folder, box.UNLOCKABLE + 60)
    assert box.clear_uploads(tmp_path) == 0 and (folder / "mine.txt").exists()
