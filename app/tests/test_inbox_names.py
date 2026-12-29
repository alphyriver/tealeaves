"""Long names in the inbox, exports that can't be moved on, and the order they are read in (#519). Invented names only.
Most tests need DATABASE_URL (see conftest.py).
"""
import errno
import json
import os
import time
import zipfile
from types import SimpleNamespace

import pytest

from tealeaves import config as cfg
from tealeaves import importer_service as svc
from tealeaves.importers import inbox as box

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _export(cid=7, title="Kai Moreau") -> bytes:
    message = {"id": 1, "type": "message", "date": "2026-12-01T09:00:00", "from": title, "from_id": f"user{cid}",
               "text": "hello"}
    return json.dumps({"chats": {"list": [{"name": title, "type": "personal_chat", "id": cid,
                                           "messages": [message]}]}}).encode()


PAGE = (b'<div class="page_header"><div class="text bold">Book club</div></div><div class="history">'
        b'<div class="message default" id="message1"><div class="body">'
        b'<div class="date details" title="01.12.2026 09:00:00">09:00</div>'
        b'<div class="from_name">Robin Vale</div><div class="text">hello</div></div></div></div>')


@pytest.fixture()
def inbox(tmp_path, monkeypatch):
    folder = tmp_path / "inbox"
    folder.mkdir()
    (tmp_path / "config.yaml").write_text(f"import:\n  inbox_dir: {folder}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(svc, "time", SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(svc, "_stuck", {})
    return folder


def _drop_in(inbox, name, body):
    (inbox / name).write_bytes(body)
    time.sleep(0.02)  # apart in arrival, also where the file system's clock is coarse
    return inbox / name


def _scan(conn):
    results = svc.scan_inbox(cfg.Config.load(conn))
    conn.commit()
    return results


def _imports(conn):
    rows = conn.execute("SELECT file_name, status FROM imports ORDER BY id").fetchall()
    conn.commit()
    return rows


def _names(folder):
    return sorted(p.name for p in folder.iterdir())


# --- names ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("char", ["a", "é", "語", "🍵"])
def test_a_name_is_cut_between_characters_and_keeps_its_end(char):
    for room in range(20, 30):
        cut = box.fit(char * 40, "-2.json", room)
        assert cut.endswith("-2.json") and set(cut[:-7]) == {char}
        assert room - len(char.encode()) < len(cut.encode()) <= room
    assert box.fit("result", ".json") == "result.json"


@needs_db
def test_the_longest_names_are_imported_and_moved_on(conn, inbox):
    wide = "é" * 125 + ".json"  # 255 bytes
    plain = "b" * 250 + ".json"
    broken = "c" * 250 + ".json"
    zipped = "d" * 251 + ".zip"
    folder = "Export." + "e" * 248  # a folder's dot starts no extension
    _drop_in(inbox, wide, _export(1))
    _drop_in(inbox, plain, _export(2))
    _drop_in(inbox, broken, b"{nope")
    with zipfile.ZipFile(inbox / zipped, "w") as z:
        z.writestr("result.json", _export(3))
    (inbox / folder).mkdir()
    _drop_in(inbox / folder, "result.json", _export(4))
    _drop_in(inbox, "later.json", _export(5))

    assert len(_scan(conn)) == 5
    assert sorted(_imports(conn)) == sorted([(wide, "done"), (plain, "done"), (broken, "failed"), ("result.json", "done"),
                                             ("result.json", "done"), ("later.json", "done")])
    assert _names(inbox) == [".extract", "done", "failed"]
    done = _names(inbox / "done")
    assert len(done) == 5 and all(len(os.fsencode(n)) <= box.NAME_MAX - len(box.NOTE) for n in done)
    assert sorted(n[16:18] for n in done) == ["Ex", "bb", "dd", "la", "éé"]
    assert sorted(os.path.splitext(n)[1] for n in done if not n[16:].startswith("Ex")) == [
        ".json", ".json", ".json", ".zip"]
    failed, note = _names(inbox / "failed")
    assert failed.endswith("c.json") and note == failed + ".error"
    assert (inbox / "failed" / note).read_text() == "JSONDecodeError"


def test_two_names_that_are_cut_to_the_same_are_both_kept(tmp_path):
    done = tmp_path / "done"
    done.mkdir()
    for end in ("one", "two"):
        (tmp_path / end).write_text(end)
        box.set_aside(tmp_path / end, done, "20270102-030405-" + "a" * 240 + end + ".json", lambda: True)
    first, second = sorted(done.iterdir(), key=lambda p: p.read_text())
    assert first.name.endswith("a.json") and second.name.endswith("a-2.json")


# --- an export that can't be moved ----------------------------------------------------------------------------------


def _refuse(monkeypatch, name, code=errno.EROFS):
    """Renaming that entry fails until .undo()."""
    real = box.Path.rename
    patch = pytest.MonkeyPatch()

    def rename(self, target):
        if self.name == name:
            raise OSError(code, os.strerror(code))
        return real(self, target)
    patch.setattr(box.Path, "rename", rename)
    return patch


@needs_db
@pytest.mark.parametrize("code", [errno.EROFS, errno.ENOSPC, errno.EACCES])
@pytest.mark.parametrize("body,status,sub", [(_export(), "done", "done"), (b"{nope", "failed", "failed")])
def test_one_that_cant_be_moved_is_read_once_and_holds_up_nothing(conn, inbox, monkeypatch, caplog, code, body,
                                                                  status, sub):
    _drop_in(inbox, "stuck.json", body)
    _drop_in(inbox, "next.json", _export(8, "Sam Orlo"))
    broken = _refuse(monkeypatch, "stuck.json", code)
    for _ in range(3):
        _scan(conn)
    assert _imports(conn) == [("stuck.json", status), ("next.json", "done")]
    assert (inbox / "stuck.json").exists() and len(_names(inbox / "done")) == 1 and _names(inbox / "failed") == []
    assert caplog.text.count("can't be moved") == 1

    broken.undo()  # the disk is well again: only the move is made
    assert _scan(conn) == []
    assert len(_imports(conn)) == 2 and not (inbox / "stuck.json").exists() and svc._stuck == {}
    assert any(n.endswith("-stuck.json") for n in _names(inbox / sub))
    assert [p.read_text() for p in (inbox / "failed").glob("*.error")] == (
        ["JSONDecodeError"] if sub == "failed" else [])


@needs_db
def test_one_that_was_replaced_is_read_again_and_one_taken_away_is_forgotten(conn, inbox, monkeypatch):
    _drop_in(inbox, "stuck.json", _export())
    _refuse(monkeypatch, "stuck.json")
    _scan(conn)
    _drop_in(inbox, "stuck.json", _export(9, "Sam Orlo"))  # longer or shorter, and written now
    _scan(conn)
    assert _imports(conn) == [("stuck.json", "done")] * 2
    (inbox / "stuck.json").unlink()
    _scan(conn)
    assert svc._stuck == {}


def _other_disk(monkeypatch):
    """done/ and failed/ are on another disk: a rename from the inbox into them fails."""
    real = box.Path.rename

    def rename(self, target):
        if self.parent.name == "inbox" and target.parent.name in ("done", "failed"):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real(self, target)
    monkeypatch.setattr(box.Path, "rename", rename)


@needs_db
def test_done_on_another_disk_gets_a_copy_of_a_file_a_folder_or_a_link(conn, inbox, tmp_path, monkeypatch):
    _other_disk(monkeypatch)
    _drop_in(inbox, "a.json", _export(1))
    (inbox / "Export").mkdir()
    _drop_in(inbox / "Export", "result.json", _export(2))
    elsewhere = _drop_in(tmp_path, "kept.json", _export(3))
    (inbox / "link.json").symlink_to(elsewhere)
    assert len(_scan(conn)) == 3
    assert _names(inbox) == [".extract", "done", "failed"]
    kept = {n[16:]: inbox / "done" / n for n in _names(inbox / "done")}
    assert sorted(kept) == ["Export", "a.json", "link.json"]
    assert kept["link.json"].is_symlink() and elsewhere.exists()
    assert (kept["Export"] / "result.json").read_bytes() == _export(2)


@needs_db
def test_a_copy_that_runs_out_of_room_leaves_no_part_of_itself(conn, inbox, monkeypatch):
    _other_disk(monkeypatch)

    def full(src, dst, **kw):
        dst.write_bytes(b"half")
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(box.shutil, "copy2", full)
    _drop_in(inbox, "a.json", _export())
    for _ in range(3):
        _scan(conn)
    assert _names(inbox / "done") == [] and (inbox / "a.json").exists() and len(_imports(conn)) == 1


@needs_db
@pytest.mark.parametrize("body,sub", [(_export(), "done"), (b"{nope", "failed")])
def test_one_copied_but_not_removed_is_neither_copied_nor_read_again(conn, inbox, monkeypatch, caplog, body, sub):
    _other_disk(monkeypatch)
    real = box.Path.unlink

    def unlink(self, *a, **kw):
        if self == inbox / "a.json":
            raise PermissionError(errno.EACCES, "Permission denied")
        real(self, *a, **kw)
    monkeypatch.setattr(box.Path, "unlink", unlink)
    _drop_in(inbox, "a.json", body)
    for _ in range(3):
        _scan(conn)
    copies = [n for n in _names(inbox / sub) if not n.endswith(".error")]
    assert len(copies) == 1 and len(_imports(conn)) == 1
    assert len(_names(inbox / sub)) == (2 if sub == "failed" else 1)
    assert caplog.text.count("delete it there yourself") == 1
    (inbox / "a.json").write_bytes(_export(9, "Sam Orlo"))  # written over: that one is read
    _scan(conn)
    assert len(_imports(conn)) == 2


@needs_db
def test_a_folder_removed_in_part_is_not_read_again(conn, inbox, monkeypatch):
    _other_disk(monkeypatch)
    real = box.shutil.rmtree

    def partly(path, *a, **kw):
        if path == inbox / "Export":
            (path / "notes.txt").unlink()
            raise PermissionError(errno.EACCES, "Permission denied")
        real(path, *a, **kw)
    monkeypatch.setattr(box.shutil, "rmtree", partly)
    (inbox / "Export").mkdir()
    (inbox / "Export" / "notes.txt").write_text("x")
    _drop_in(inbox / "Export", "result.json", _export())
    for _ in range(3):
        _scan(conn)
    assert len(_imports(conn)) == 1 and len(_names(inbox / "done")) == 1


# --- written over while it is read, or copied -----------------------------------------------------------------------


def _write_over_after(monkeypatch, owner, attr, path):
    """The entry is written over, once, right after that step."""
    real, done = getattr(owner, attr), []

    def step(*a, **kw):
        try:
            return real(*a, **kw)
        finally:
            if not done:
                done.append(True)
                time.sleep(0.02)
                path.write_bytes(_export(9, "Sam Orlo"))
    monkeypatch.setattr(owner, attr, step)


def _titles(conn):
    rows = conn.execute("SELECT title FROM chats ORDER BY title").fetchall()
    conn.commit()
    return [r[0] for r in rows]


@needs_db
@pytest.mark.parametrize("movable", [True, False])
def test_one_written_over_while_it_is_read_is_read_again(conn, inbox, monkeypatch, movable):
    path = _drop_in(inbox, "a.json", _export())
    broken = None if movable else _refuse(monkeypatch, "a.json")
    _write_over_after(monkeypatch, svc, "import_path", path)
    _scan(conn)
    assert path.exists() and _names(inbox / "done") == []
    _scan(conn)
    assert _titles(conn) == ["Kai Moreau", "Sam Orlo"]
    if broken:
        broken.undo()
        _scan(conn)
    assert not path.exists() and len(_names(inbox / "done")) == 1 and len(_imports(conn)) == 2


@needs_db
def test_one_written_over_while_it_is_copied_is_not_deleted(conn, inbox, monkeypatch):
    _other_disk(monkeypatch)
    path = _drop_in(inbox, "a.json", _export())
    _write_over_after(monkeypatch, box.shutil, "copy2", path)
    _scan(conn)
    assert path.read_bytes() == _export(9, "Sam Orlo") and _names(inbox / "done") == []
    _scan(conn)
    assert _titles(conn) == ["Kai Moreau", "Sam Orlo"] and not path.exists()


@needs_db
def test_one_written_over_before_a_removal_that_fails_is_never_deleted_unread(conn, inbox, monkeypatch):
    _other_disk(monkeypatch)
    path = _drop_in(inbox, "a.json", _export())
    real, held = box.Path.unlink, []

    def unlink(self, *a, **kw):
        if self == path and not held:
            held.append(True)
            time.sleep(0.02)
            path.write_bytes(_export(9, "Sam Orlo"))
            raise PermissionError(errno.EACCES, "Permission denied")
        real(self, *a, **kw)
    monkeypatch.setattr(box.Path, "unlink", unlink)
    _scan(conn)
    _scan(conn)
    assert _titles(conn) == ["Kai Moreau", "Sam Orlo"]


# --- half a copy ----------------------------------------------------------------------------------------------------


def _locked_folder(root):
    """An export folder with a subfolder that can't be written to."""
    (root / "photos").mkdir(parents=True)
    (root / "photos" / "p.jpg").write_bytes(b"x")
    (root / "result.json").write_bytes(_export())
    (root / "photos").chmod(0o500)


@needs_db
@pytest.mark.parametrize("deletable", [True, False])
def test_failed_copies_leave_at_most_one_half_of_themselves(conn, inbox, monkeypatch, deletable):
    _other_disk(monkeypatch)
    copytree, rmtree = box.shutil.copytree, box.shutil.rmtree

    def full(*a, **kw):  # copytree calls itself for a subfolder
        copytree(*a, **kw)
        raise OSError(errno.ENOSPC, "No space left on device")

    def held(path, *a, **kw):
        if path.name == box.MOVING:
            raise PermissionError(errno.EACCES, "Permission denied")
        rmtree(path, *a, **kw)
    monkeypatch.setattr(box.shutil, "copytree", full)
    if not deletable:
        monkeypatch.setattr(box.shutil, "rmtree", held)
    _locked_folder(inbox / "Export")
    try:
        for _ in range(3):
            _scan(conn)
            assert _names(inbox / "done") == ([] if deletable else [box.MOVING])
        assert len(_imports(conn)) == 1
    finally:
        for folder in inbox.rglob("photos"):
            folder.chmod(0o700)


@pytest.mark.parametrize("sub", ["done", "failed"])
def test_half_a_copy_that_a_stop_left_is_deleted(tmp_path, sub):
    _locked_folder(tmp_path / sub / box.MOVING)
    (tmp_path / sub / "kept.json").write_text("{}")
    assert box.clear_uploads(tmp_path) == 0
    assert _names(tmp_path / sub) == ["kept.json"]


@needs_db
def test_a_note_that_cant_be_written_is_only_logged(conn, inbox, monkeypatch, caplog):
    def full(self, text):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(svc.Path, "write_text", full)
    (inbox / "a.json").write_bytes(b"{nope")
    _scan(conn)
    assert len(_names(inbox / "failed")) == 1 and "can't be written" in caplog.text


@needs_db
def test_one_that_cant_be_looked_at_or_measured_holds_up_nothing(conn, inbox, monkeypatch, caplog):
    for cid, name in enumerate(("hidden.json", "gone.json", "next.json"), 1):
        _drop_in(inbox, name, _export(cid))
    arrived, size = svc._arrived, svc._size

    def looked(path):
        if path.name == "hidden.json":
            raise PermissionError("no")
        return arrived(path)

    def measured(path):
        if path.name == "gone.json":
            raise FileNotFoundError("just now")
        return size(path)
    monkeypatch.setattr(svc, "_arrived", looked)
    monkeypatch.setattr(svc, "_size", measured)
    _scan(conn)
    assert _imports(conn) == [("next.json", "done")]
    assert "in the inbox can't be looked at: PermissionError" in caplog.text
    assert "in the inbox couldn't be handled: FileNotFoundError" in caplog.text
    assert "hidden.json" not in caplog.text and "gone.json" not in caplog.text  # a file's name can be a chat's (#585)


def test_a_signature_of_what_is_gone_is_empty(tmp_path):
    assert svc._signature(tmp_path / "none") == ()


# --- the order they are read in -------------------------------------------------------------------------------------


@needs_db
def test_exports_are_read_in_the_order_they_arrived(conn, inbox):
    """Not by name, and not by the time a copy kept from where it came."""
    for cid, name in enumerate(("c.json", "a.json", "b.json"), 1):
        _drop_in(inbox, name, _export(cid))
    old = time.time() - 86400
    os.utime(inbox / "b.json", (old, old))  # also the newest change to it
    _scan(conn)
    assert [r[0] for r in _imports(conn)] == ["c.json", "a.json", "b.json"]


def test_arrivals_at_one_moment_go_by_name_result_before_result_2(tmp_path, monkeypatch):
    for name in ("result-3.json", "result.json", "result-2.json", "older.json"):
        (tmp_path / name).write_text("{}")
    monkeypatch.setattr(svc, "_arrived", lambda p: 0 if p.name == "older.json" else 1)
    assert [p.name for p in svc._candidates(tmp_path)] == ["older.json", "result.json", "result-2.json",
                                                           "result-3.json"]


# --- uploads --------------------------------------------------------------------------------------------------------


def _upload(inbox, name, body):
    with box.uploading(inbox) as (tmp, f):
        f.write(body)
        box.written(f)
        box.put(inbox, tmp, f, name)


@pytest.mark.parametrize("name", ["語" * 100 + ".json", "a" * 300 + ".zip", "a" * 230 + "/messages.html",
                                  "語" * 100 + ".html"])
def test_an_upload_with_a_long_name_is_put_in_the_inbox(tmp_path, name):
    name = name.replace("/messages", "")
    for _ in range(2):
        _upload(tmp_path, name, b"x")
    kept = _names(tmp_path)
    assert len(kept) == 2 and all(len(os.fsencode(n)) <= box.NAME_MAX - len(box.NOTE) for n in kept)
    suffix = os.path.splitext(name)[1]
    assert all(n.endswith(suffix) == (suffix != ".html") for n in kept)


@pytest.mark.parametrize("links", [True, False])
def test_a_hidden_copy_that_cant_be_removed_fails_no_upload(tmp_path, monkeypatch, caplog, links):
    real = box.Path.unlink

    def unlink(self, *a, **kw):
        if self.name.startswith(".upload-") and self.exists():
            raise PermissionError("no")
        real(self, *a, **kw)
    monkeypatch.setattr(box.Path, "unlink", unlink)
    if not links:
        def refused(src, dst):
            raise PermissionError(1, "Operation not permitted")
        monkeypatch.setattr(box.os, "link", refused)
    _upload(tmp_path, "result.json", b"x")
    assert [n for n in _names(tmp_path) if n.endswith("-result.json")]
    assert ("can't be deleted" in caplog.text) is links


@needs_db
def test_of_two_exports_of_one_chat_in_one_second_the_later_title_stays(conn, inbox, monkeypatch):
    class Stopped(box.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 2, 3, 4, 5)
    monkeypatch.setattr(box, "datetime", Stopped)
    for title in ("Book club", "Book club 2027"):
        _upload(inbox, "result.json", _export(7, title))
        time.sleep(0.02)
    _scan(conn)
    assert conn.execute("SELECT title FROM chats").fetchall() == [("Book club 2027",)]
