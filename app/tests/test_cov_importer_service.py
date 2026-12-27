"""The importer service (importer_service.py) one step at a time: finding exports in the inbox, importing a
file, a folder or a zip, moving each to done/ or failed/, listing refused exports with a plain reason, asking
for and picking up Telegram pulls, stopping on SIGTERM, and one pass of the main loop. Also the zip extraction
edge cases (importers/export_archive.py).

The service's forever loop is driven for two passes only, by making the idle wait stop it. Needs DATABASE_URL
(see conftest.py) except where noted.
"""
import io
import json
import os
import signal as real_signal
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from tealeaves import config as cfg
from tealeaves import importer_service as svc
from tealeaves.importers import export_archive

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 11, 1, 10, 0)


def _export(cid=42, name="Ana Lee", n=3, owner=1) -> dict:
    msgs = [{"id": i, "type": "message", "date": (T0 + timedelta(minutes=i)).isoformat(),
             "date_unixtime": str(int((T0 + timedelta(minutes=i)).timestamp())),
             "from": name if i % 2 else "Me", "from_id": f"user{cid if i % 2 else owner}", "text": f"line {i}"}
            for i in range(1, n + 1)]
    return {"personal_information": {"user_id": owner},
            "chats": {"list": [{"name": name, "type": "personal_chat", "id": cid, "messages": msgs}]}}


def _html_page(title="Book club", mid=301) -> str:
    return ('<html><body><div class="page_header"><div class="content"><div class="text bold">'
            f'{title}</div></div></div><div class="history">'
            f'<div class="message default clearfix" id="message{mid}"><div class="body">'
            '<div class="pull_right date details" title="19.12.2026 10:00:00 UTC+08:00">10:00</div>'
            '<div class="from_name">Ana Lee</div><div class="text">chapter 3?</div></div></div>'
            '</div></body></html>')


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


@pytest.fixture()
def quiet(monkeypatch):
    """No waiting: the 2-second "still being copied?" pause and the idle sleep return at once."""
    monkeypatch.setattr(svc, "time", SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(svc, "_stopping", False)
    monkeypatch.setattr(svc, "_idling", False)
    return monkeypatch


# --- finding exports, no database -------------------------------------------------------------------

def test_find_export_prefers_the_shallowest_result_json_then_html_pages(tmp_path):
    (tmp_path / "deep" / "er").mkdir(parents=True)
    (tmp_path / "deep" / "er" / "result.json").write_text("{}")
    (tmp_path / "deep" / "result.json").write_text("{}")
    assert svc._find_export(tmp_path) == ("json", tmp_path / "deep" / "result.json")
    html = tmp_path / "html"
    html.mkdir()
    (html / "messages.html").write_text(_html_page())
    assert svc._find_export(html) == ("html", html)
    (tmp_path / "empty").mkdir()
    assert svc._find_export(tmp_path / "empty") is None


def test_size_of_a_file_and_of_a_folder(tmp_path):
    (tmp_path / "a").write_bytes(b"12345")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b").write_bytes(b"123")
    assert svc._size(tmp_path / "a") == 5 and svc._size(tmp_path) == 8


def test_a_folder_without_an_export_is_refused(tmp_path):
    (tmp_path / "photos").mkdir()
    with pytest.raises(export_archive.ExportArchiveError, match="photos holds no result.json"):
        svc.import_path(tmp_path / "photos", cfg.Config(cfg.DEFAULTS), tmp_path / ".extract")


def test_a_zip_that_extracts_to_nothing_is_refused_and_cleaned_up(tmp_path, monkeypatch):
    z = _zip(tmp_path / "e.zip", {"a/result.json": b"{}"})

    def extract_nothing(zip_path, dest, max_bytes):
        dest.mkdir(parents=True)
        return "json", dest
    monkeypatch.setattr(export_archive, "extract_export", extract_nothing)
    with pytest.raises(export_archive.ExportArchiveError, match="nothing to import"):
        svc.import_path(z, cfg.Config(cfg.DEFAULTS), tmp_path / ".extract")
    assert not (tmp_path / ".extract" / "e").exists()


# --- zip extraction edge cases, no database ---------------------------------------------------------

def test_extracting_into_an_existing_folder_is_refused(tmp_path):
    z = _zip(tmp_path / "e.zip", {"Export/result.json": b"{}"})
    (tmp_path / "out").mkdir()
    with pytest.raises(export_archive.ExportArchiveError, match="already exists"):
        export_archive.extract_export(z, tmp_path / "out", 10 ** 6)


def test_a_password_protected_zip_is_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Export/result.json", b"{}")
    data = bytearray(buf.getvalue())
    # set the encrypted bit, as a zip made with a password has it, in the central directory entry
    cd = data.index(b"PK\x01\x02")
    data[cd + 8] |= 0x1
    buf = io.BytesIO(bytes(data))
    p = tmp_path / "locked.zip"
    p.write_bytes(buf.getvalue())
    with pytest.raises(export_archive.ExportArchiveError, match="password-protected"):
        export_archive.extract_export(p, tmp_path / "out", 10 ** 6)
    assert not (tmp_path / "out").exists()


def test_a_damaged_member_leaves_no_half_extracted_folder(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("Export/result.json", b'{"messages": ["' + b"x" * 200 + b'"]}')
    data = bytearray(buf.getvalue())
    data[data.index(b"xxxx")] = ord("y")  # one flipped byte: the CRC no longer matches
    p = tmp_path / "damaged.zip"
    p.write_bytes(bytes(data))
    with pytest.raises(export_archive.ExportArchiveError, match="a chat file in this zip is damaged"):
        export_archive.extract_export(p, tmp_path / "out", 10 ** 6)  # refused, so it is listed with the imports
    assert not (tmp_path / "out").exists() and not (tmp_path / "out.part").exists()
    assert svc.REFUSED["damaged"] == "the zip can't be opened: it may be cut short or damaged"


def test_unsafe_member_names_are_passed_over_for_a_safe_one(tmp_path):
    z = _zip(tmp_path / "e.zip", {"../result.json": b"evil", "C:/Export/result.json": b"evil",
                                  "Export/result.json": b"{}"})
    kind, out = export_archive.extract_export(z, tmp_path / "out", 10 ** 6)
    assert kind == "json" and (out / "result.json").read_bytes() == b"{}"
    assert not (tmp_path / "result.json").exists()


def test_declared_size_over_the_limit_is_refused_before_extracting(tmp_path):
    z = _zip(tmp_path / "e.zip", {"Export/result.json": b"0" * 2000})
    with pytest.raises(export_archive.ExportArchiveError, match="come to 2000 bytes, over the limit of 1000"):
        export_archive.extract_export(z, tmp_path / "out", 1000)
    assert not (tmp_path / "out.part").exists()


def test_html_pages_in_several_chat_folders_keep_their_layout(tmp_path):
    z = _zip(tmp_path / "e.zip", {"Export/chats/chat_1/messages.html": b"a",
                                  "Export/chats/chat_2/messages.html": b"b",
                                  "Export/chats/chat_2/messages2.html": b"c"})
    kind, out = export_archive.extract_export(z, tmp_path / "out", 10 ** 6)
    assert kind == "html"
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*.html")) == [
        "chat_1/messages.html", "chat_2/messages.html", "chat_2/messages2.html"]


# --- importing, with a database ---------------------------------------------------------------------

@needs_db
def test_import_path_takes_a_file_a_folder_and_zips_of_json_or_html(conn, tmp_path):
    c = cfg.Config.load(conn)
    work = tmp_path / ".extract"
    f = tmp_path / "result.json"
    f.write_text(json.dumps(_export(cid=1)))
    assert svc.import_path(f, c, work)["messages_new"] == 3

    folder = tmp_path / "DataExport"
    folder.mkdir()
    (folder / "result.json").write_text(json.dumps(_export(cid=2)))
    assert svc.import_path(folder, c, work)["messages_new"] == 3

    jz = _zip(tmp_path / "json.zip", {"Export/result.json": json.dumps(_export(cid=3)).encode(),
                                      "Export/photos/p.jpg": b"\xff\xd8"})
    assert svc.import_path(jz, c, work)["messages_new"] == 3

    hz = _zip(tmp_path / "html.zip", {"ChatExport/messages.html": _html_page().encode()})
    res = svc.import_path(hz, c, work)
    assert res["status"] == "done" and res["messages_new"] == 1
    assert not any(work.iterdir())  # the extracted copies are removed
    sources = [r[0] for r in conn.execute("SELECT source FROM imports ORDER BY id")]
    assert sources == ["desktop_json"] * 3 + ["desktop_html"]
    assert conn.execute("SELECT count(DISTINCT chat_id) FROM messages").fetchone()[0] == 4


def _inbox(tmp_path, monkeypatch) -> tuple[Path, cfg.Config]:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    yaml = tmp_path / "config.yaml"
    yaml.write_text(f"import:\n  inbox_dir: {inbox}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(yaml))
    return inbox, cfg.Config.load()


@needs_db
def test_the_note_beside_a_failed_export_quotes_no_message(conn, tmp_path, quiet):
    """Postgres quotes the row that it refuses, and the note stays when you delete the export (#476)."""
    inbox, c = _inbox(tmp_path, quiet)
    (inbox / "refused.json").write_text(json.dumps(_export()))
    conn.execute("ALTER TABLE messages ADD CONSTRAINT refuses CHECK (body <> 'line 2')")
    conn.commit()
    try:
        assert svc.scan_inbox(c) == []
    finally:
        conn.execute("ALTER TABLE messages DROP CONSTRAINT refuses")
        conn.commit()
    note = next((inbox / "failed").glob("*.error")).read_text()
    assert note == "CheckViolation (23514)"
    # the row is quoted where the app shows it to someone who is signed in, so the test did refuse one
    assert "line 2" in conn.execute("SELECT error FROM imports").fetchone()[0]


@needs_db
def test_scan_inbox_imports_good_exports_and_sets_aside_bad_ones(conn, tmp_path, quiet):
    inbox, c = _inbox(tmp_path, quiet)
    (inbox / "good.json").write_text(json.dumps(_export()))
    (inbox / "broken.json").write_text("{nope")
    (inbox / "fake.zip").write_bytes(b"not a zip at all")
    _zip(inbox / "photos.zip", {"photos/p.jpg": b"\xff\xd8"})
    (inbox / "still-copying.zip.part").write_bytes(b"")
    (inbox / "ChatExport_html").mkdir()
    (inbox / "ChatExport_html" / "messages.html").write_text(_html_page())
    (inbox / "just_photos").mkdir()  # a folder with no export in it is not picked up at all

    results = svc.scan_inbox(c)
    assert [r["status"] for r in results] == ["done", "done"]
    done = sorted(p.name.split("-", 2)[-1] for p in (inbox / "done").iterdir())
    assert done == ["ChatExport_html", "good.json"]
    assert (inbox / "just_photos").exists()
    failed = sorted(p.name.split("-", 2)[-1] for p in (inbox / "failed").iterdir())
    assert failed == ["broken.json", "broken.json.error", "fake.zip", "fake.zip.error",
                      "photos.zip", "photos.zip.error"]
    assert (inbox / "still-copying.zip.part").exists()  # an upload in progress is left alone
    err = next((inbox / "failed").glob("*broken.json.error")).read_text()
    assert "JSONDecodeError" in err

    # the refused zips are listed with the imports, with a reason a person can act on
    rows = conn.execute("SELECT file_name, status, error FROM imports ORDER BY id").fetchall()
    by_name = {r[0]: r[1:] for r in rows}
    assert by_name["fake.zip"] == ("failed", svc.REFUSED["damaged"])
    assert by_name["photos.zip"] == ("failed", svc.REFUSED["not_export"])
    assert by_name["broken.json"][0] == "failed" and "JSONDecodeError" in by_name["broken.json"][1]
    assert by_name["good.json"] == ("done", None) and by_name["ChatExport_html"] == ("done", None)


@needs_db
def test_a_file_still_growing_waits_for_the_next_scan(conn, tmp_path, quiet):
    inbox, c = _inbox(tmp_path, quiet)
    (inbox / "result.json").write_text(json.dumps(_export()))
    sizes = iter([100, 200])
    quiet.setattr(svc, "_size", lambda p: next(sizes))
    assert svc.scan_inbox(c) == []
    assert (inbox / "result.json").exists()
    assert conn.execute("SELECT count(*) FROM imports").fetchone()[0] == 0


def test_a_refusal_that_cant_be_recorded_is_only_logged(tmp_path, monkeypatch, caplog):
    def broken_tx():
        raise RuntimeError("database down")
    monkeypatch.setattr(svc.db, "tx", broken_tx)
    svc._record_refused(tmp_path / "x.zip", export_archive.ExportArchiveError("the zip is password-protected"))
    assert "could not record the refused import" in caplog.text


@needs_db
def test_record_refused_keeps_an_unknown_reason_short(conn, tmp_path):
    svc._record_refused(tmp_path / "odd.zip", export_archive.ExportArchiveError("x" * 500))
    assert conn.execute("SELECT length(error) FROM imports").fetchone()[0] == 200


@needs_db
def test_record_refused_goes_by_the_reason_not_the_wording(conn, tmp_path):
    """#240: a reworded error keeps its plain reason, and an HTML export folder is recorded as one."""
    (tmp_path / "Export" / "chats" / "chat_001").mkdir(parents=True)
    (tmp_path / "Export" / "chats" / "chat_001" / "messages.html").write_text("<html></html>")
    svc._record_refused(tmp_path / "Export", export_archive.ExportArchiveError("anything at all", "locked"))
    assert conn.execute("SELECT source, error FROM imports").fetchone() == ("desktop_html", svc.REFUSED["locked"])


# --- Telegram pulls ---------------------------------------------------------------------------------

@needs_db
def test_a_requested_pull_is_handed_out_once(conn):
    assert svc.pull_requested() is None
    stamp = svc.request_pull(conn, "resume")
    conn.commit()
    assert svc.pull_requested() == (stamp, "resume")
    assert svc.pull_requested() is None  # marked started
    stamp2 = svc.request_pull(conn)
    conn.commit()
    assert stamp2 != stamp and svc.pull_requested() == (stamp2, "pull_now")


@needs_db
def test_pulls_pause_while_telegram_has_signed_us_out(conn, monkeypatch):
    from tealeaves.importers import telegram_api

    calls = []

    async def fake_pull(conn_, c, started_by=None):
        calls.append(started_by)
        return {"status": "done", "messages_new": 0}
    monkeypatch.setattr(telegram_api, "pull", fake_pull)
    c = cfg.Config(cfg.DEFAULTS)
    assert svc.run_api_pull(c, "schedule") == {"status": "done", "messages_new": 0} and calls == ["schedule"]

    cfg.set_state(conn, "telegram_signed_out", {"at": "2026-12-19T10:00:00+00:00", "why": "SessionRevokedError"})
    conn.commit()
    assert svc.run_api_pull(c, "pull_now") == {"status": "paused", "reason": "signed out of Telegram"}
    assert calls == ["schedule"]


def test_pull_logs_a_failure_and_carries_on(monkeypatch, caplog):
    monkeypatch.setattr(svc, "_stopping", False)

    def boom(c, started_by=None):
        raise ConnectionError("no network")
    monkeypatch.setattr(svc, "run_api_pull", boom)
    svc._pull(cfg.Config(cfg.DEFAULTS), "nightly Telegram API pull")
    assert "Telegram API pull failed" in caplog.text and not svc._stopping


def test_a_pull_stopped_by_sigterm_stops_the_importer(monkeypatch):
    monkeypatch.setattr(svc, "_stopping", False)
    monkeypatch.setattr(svc, "run_api_pull", lambda c, s=None: {"status": "stopped"})
    with pytest.raises(SystemExit):
        svc._pull(cfg.Config(cfg.DEFAULTS), "pull")
    assert svc._stopping

    started = []
    monkeypatch.setattr(svc, "run_api_pull", lambda c, s=None: started.append(s))
    with pytest.raises(SystemExit):  # a SIGTERM already arrived: nothing new starts
        svc._pull(cfg.Config(cfg.DEFAULTS), "pull")
    assert started == []


def test_sigterm_leaves_at_once_when_idle_and_after_the_work_in_hand_otherwise(monkeypatch):
    monkeypatch.setattr(svc, "_stopping", False)
    monkeypatch.setattr(svc, "_idling", False)
    svc._on_sigterm(real_signal.SIGTERM, None)  # busy importing: only noted
    assert svc._stopping
    with pytest.raises(SystemExit):  # and the next idle wait ends the service
        svc._idle(60)

    monkeypatch.setattr(svc, "_stopping", False)
    monkeypatch.setattr(svc, "_idling", True)
    with pytest.raises(SystemExit):
        svc._on_sigterm(real_signal.SIGTERM, None)


def test_idle_waits_and_clears_its_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(svc, "_stopping", False)
    monkeypatch.setattr(svc, "time", SimpleNamespace(sleep=lambda s: seen.append((s, svc._idling))))
    svc._idle(5)
    assert seen == [(5, True)] and not svc._idling


# --- one start-up and two passes of the main loop ---------------------------------------------------

class _PastCron:
    """Every scheduled pull is already due."""

    def __init__(self, schedule, start):
        self.start = start

    def get_next(self, kind):
        return self.start - timedelta(seconds=1)


@needs_db
def test_main_recovers_resumes_imports_and_pulls_then_stops(conn, tmp_path, quiet):
    from tealeaves import telegram_account

    inbox, _ = _inbox(tmp_path, quiet)
    (inbox / "result.json").write_text(json.dumps(_export()))
    # an earlier pull that stopped midway, after keeping messages, and an import cut off by a restart
    conn.execute("INSERT INTO imports (platform, source, status, error, messages_new) VALUES "
                 "('telegram', 'api', 'failed', 'interrupted: stopped for a restart', 7)")
    running = conn.execute("INSERT INTO imports (platform, source, file_name) VALUES "
                           "('telegram', 'desktop_json', 'cut.json') RETURNING id").fetchone()[0]
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    conn.commit()

    pulls, handlers, idles = [], [], []
    quiet.setattr(telegram_account, "logged_in_session", lambda c: "session")
    quiet.setattr(svc, "run_api_pull", lambda c, started_by=None: pulls.append(started_by) or {"status": "done"})
    quiet.setattr(svc.schedules, "croniter", _PastCron)
    quiet.setattr(svc, "signal", SimpleNamespace(signal=lambda s, h: handlers.append((s, h)),
                                                 SIGTERM=real_signal.SIGTERM))

    def idle(seconds):
        idles.append(seconds)
        if len(idles) == 1:  # the schedule is changed on the settings page between passes
            with svc.db.tx() as c2:
                cfg.set_ui_setting(c2, "import.schedule", "30 4 * * *")
            return
        raise SystemExit(0)
    quiet.setattr(svc, "_idle", idle)

    with pytest.raises(SystemExit):
        svc.main()
    assert handlers == [(real_signal.SIGTERM, svc._on_sigterm)]
    # the resume asked for at start-up runs first, then the due nightly pull, on both passes
    assert pulls == ["resume", "schedule", "schedule"]
    assert idles == [60, 60]
    assert conn.execute("SELECT status, error FROM imports WHERE id = %s", (running,)).fetchone() == \
        ("failed", "interrupted: the importer stopped before this import finished")
    assert [p.name.split("-", 2)[-1] for p in (inbox / "done").iterdir()] == ["result.json"]
    assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 3


@needs_db
def test_main_without_api_pull_only_scans_the_inbox(conn, tmp_path, quiet):
    _inbox(tmp_path, quiet)
    pulls = []
    quiet.setattr(svc, "run_api_pull", lambda c, started_by=None: pulls.append(started_by))
    quiet.setattr(svc.schedules, "croniter", _PastCron)
    quiet.setattr(svc, "signal", SimpleNamespace(signal=lambda s, h: None, SIGTERM=real_signal.SIGTERM))
    quiet.setattr(svc, "scan_inbox", lambda c: (_ for _ in ()).throw(OSError("inbox unreadable")))

    def idle(seconds):
        raise SystemExit(0)
    quiet.setattr(svc, "_idle", idle)
    with pytest.raises(SystemExit):
        svc.main()  # a failed scan is logged, not fatal
    assert pulls == []


def test_a_schedule_that_cant_be_read_stops_only_the_nightly_pull(caplog):
    from zoneinfo import ZoneInfo
    c = SimpleNamespace(get=lambda key, default=None: "03:00")
    assert svc._next_pull(c, ZoneInfo("UTC")) is None
    assert "import.schedule is 03:00, which can't be read, so no pull runs by itself" in caplog.text
