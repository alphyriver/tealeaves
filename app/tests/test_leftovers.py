"""What a delete says it removes and what it says can stay (#403), against a real Postgres (DATABASE_URL, see
conftest.py). The deletes themselves are in test_chat_delete.py and test_forget.py."""
import os
import re
from html import unescape

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg, leftovers
from test_cov_llm_jobs import _cfg
from test_forget import _seed

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def ana(conn, tmp_path, monkeypatch):
    """Ana, with a chat and a group, on an install that never made a backup, an export or a request."""
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())  # Forget needs it (#596)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    for key, folder in (("IMPORT__INBOX_DIR", "inbox"), ("EXPORTS__RUNS_DIR", "runs")):
        monkeypatch.setenv(f"TEALEAVES__{key}", str(tmp_path / folder))
    _seed(conn)
    pid = conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user555'").fetchone()[0]
    chat = conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (pid,)).fetchone()[0]
    conn.commit()
    return pid, chat


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _lists(page: str) -> tuple[list[str], list[str]]:
    """(what the page says goes, what it says can stay)."""
    def items(key):
        part = page.split(f'<ul data-key="{key}">')
        return [" ".join(unescape(re.sub(r"<[^>]+>", "", x)).split())
                for x in re.findall(r"<li>(.*?)</li>", part[1].split("</ul>")[0], re.S)] if len(part) > 1 else []
    return items("removes"), items("can-stay")


def _everything(conn, tmp_path):
    """Every kind of copy this server can know of."""
    from tealeaves import config as cfg
    from tealeaves.privacy import names_train
    from tealeaves.run_export import MANIFEST
    conn.execute("INSERT INTO backups (status, finished_at) VALUES ('done', now())")
    conn.execute("UPDATE imports SET source = 'desktop_json'")
    for path in (tmp_path / "inbox" / "done" / "result.json", tmp_path / "runs" / "2026-12-01-run-1" / MANIFEST):
        path.parent.mkdir(parents=True)
        path.write_text("{}")
    for place in ("outside", "mcp"):
        conn.execute("INSERT INTO outbound_log (destination, payload_hash) VALUES (%s, 'h')", (place,))
    cfg.set_state(conn, names_train.UNSEEN_KEY, {"2026-12-01": {"key": "k", "names": []}})
    conn.commit()


def test_only_what_applies_to_this_install_is_listed(conn, ana, tmp_path):
    from tealeaves import config as cfg, leftovers
    pid, chat = ana
    c = cfg.Config.load(conn)
    assert leftovers.can_stay(conn, c) == [] and leftovers.words([]) == ""
    assert [x.key for x in leftovers.can_stay(conn, c, person=True)] == ["mentions"]
    conn.execute("INSERT INTO backups (status) VALUES ('failed')")   # one that failed holds nothing
    (tmp_path / "inbox" / "done").mkdir(parents=True)
    assert leftovers.can_stay(conn, c) == []
    (tmp_path / "inbox" / "done").rmdir()
    (tmp_path / "inbox").rmdir()
    _everything(conn, tmp_path)
    keys = [x.key for x in leftovers.can_stay(conn, c)]
    assert keys == ["backups", "uploads", "exports", "outside", "apps", "name_model"]
    assert [x.key for x in leftovers.can_stay(conn, c, person=True)] == [*keys[:5], "mentions", "name_model"]


def test_the_first_backup_counts_while_it_is_being_made(conn, ana):
    from tealeaves import config as cfg, leftovers
    conn.execute("INSERT INTO backups (status) VALUES ('running')")
    assert [x.key for x in leftovers.can_stay(conn, cfg.Config.load(conn))] == ["backups"]


def test_an_upload_is_named_whichever_import_stored_the_messages_and_also_when_it_failed(conn, ana, tmp_path):
    from tealeaves import config as cfg, leftovers
    c = cfg.Config.load(conn)
    assert conn.execute("SELECT DISTINCT source FROM imports").fetchall() == [("api",)]   # a pull had them first
    failed = tmp_path / "inbox" / "failed"
    failed.mkdir(parents=True)
    (failed / "result.json").write_text("{}")
    [upload] = leftovers.can_stay(conn, c)
    assert upload.key == "uploads" and f"stays in {failed} afterwards" in upload.text
    done = tmp_path / "inbox" / "done"
    done.mkdir()
    (done / "result.json").write_text("{}")
    [upload] = leftovers.can_stay(conn, c)
    assert f"{done} or {failed}" in upload.text and f"exec importer ls -A {done} {failed} lists" in upload.todo
    for folder in (done, failed):   # a step for each, as a path in the other finds nothing
        assert f"docker compose exec importer rm -r {folder}/NAME deletes the one called NAME in {folder.name}" in upload.todo


def test_what_is_in_the_inbox_counts_wherever_it_ends_up(conn, ana, tmp_path, monkeypatch):
    """An export goes to done or failed once it is read, and stays where it is when it can't be moved."""
    from tealeaves import config as cfg, leftovers
    c, inbox = cfg.Config.load(conn), tmp_path / "inbox"
    for folder in (".extract", "lost+found"):
        (inbox / folder).mkdir(parents=True)
    (inbox / "notes.txt").write_text("not an export")   # the importer leaves it where it is
    assert leftovers.can_stay(conn, c) == []
    all_three = f"{inbox / 'done'} or {inbox / 'failed'} or {inbox}"
    for name in ("result.json", ".upload-20261201-ab.part", ".extract/2026", "Telegram Desktop"):   # the last may be closed inside
        path = inbox / name
        path.write_text("{") if path.suffix else path.mkdir()
        [upload] = leftovers.can_stay(conn, c)
        assert f"stays in {all_three} afterwards" in upload.text
        assert f"rm -r {inbox}/NAME deletes the one called NAME in inbox. One may still be arriving or being read" in upload.todo
        assert upload.todo.endswith("belongs to another user: delete it on the server itself.")
        path.unlink() if path.is_file() else path.rmdir()
    listed = leftovers.Path.iterdir

    def refused(p):   # a stand-in, as root in some containers can open any folder
        if p == inbox:
            raise PermissionError(p)
        return listed(p)
    monkeypatch.setattr(leftovers.Path, "iterdir", refused)
    assert [x.key for x in leftovers.can_stay(conn, c)] == ["uploads"]


def test_your_own_models_at_an_outside_address_have_a_line_also_after_they_moved_back(conn, ana, monkeypatch):
    from tealeaves import config as cfg, leftovers
    from tealeaves.privacy import gate
    c = cfg.Config.load(conn)
    places = {}
    monkeypatch.setattr(gate, "gateway_place", lambda c: "lan")
    monkeypatch.setattr(gate, "network_place", lambda c, alias, *_a: places["embedding"])
    monkeypatch.setattr(gate, "_place_from_routes", lambda routes, alias: places["reader"])
    monkeypatch.setattr("tealeaves.runs.read_routes", lambda c, **_kw: [{"alias": "local-reader"}])

    def listed(reader, embedding):
        places.update(reader=reader, embedding=embedding)
        gate.record_place(conn, c)
        gate.record_embedding(conn, c)
        return [x.key for x in leftovers.can_stay(conn, c)]

    def forget():
        conn.execute("DELETE FROM settings WHERE key LIKE 'state.%%'", ())
    assert listed("lan", "lan") == []
    assert listed("outside", "lan") == ["own_outside"] and listed("lan", "lan") == ["own_outside"]
    # an embedding model gets no text at such an address since #408: what counts is what was embedded there before
    forget()
    conn.execute("DELETE FROM embeddings")
    assert listed("lan", "outside") == [] and listed("lan", "gateway") == []
    forget()
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', 1, 'm', %s)", (str([0.0] * 1024),))
    assert listed("lan", "lan") == [] and listed("lan", "outside") == [] and listed("lan", "gateway") == []
    for first in (("outside",), ("gateway",), ("unknown", "outside")):
        forget()
        assert [listed("lan", place) for place in first][-1] == ["own_outside"]
        assert listed("lan", "lan") == ["own_outside"]
    forget()
    # the version before kept only the place: it is read before it is written over
    cfg.set_state(conn, gate.PLACE_KEY, {"place": "outside", "at": 0})
    assert listed("lan", "lan") == ["own_outside"]
    [line] = leftovers.can_stay(conn, c)
    assert "which can include names" in line.text and "stand-ins" not in line.text and not line.todo


@pytest.mark.parametrize("what", ["chat", "person"])
@pytest.mark.parametrize("place, record, kept", [("unknown", True, True), ("lan", True, False), ("unknown", False, False)])
def test_a_delete_before_the_worker_looked_keeps_that_names_may_have_been_read(conn, ana, monkeypatch, what, place, record, kept):
    """The delete takes the only sign of it, what your own model wrote (#552). Without a record, as in the demo, nothing is."""
    from tealeaves import config as cfg, leftovers
    from tealeaves.privacy import gate
    pid, chat = ana
    c = cfg.Config.load(conn)
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    conn.execute("DELETE FROM findings")
    conn.execute("DELETE FROM embeddings")  # the search model has a test of its own
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, chat_id, route, model, prompt_version, payload)
                    VALUES ('label', 'k', %s, %s, 'local', 'local-reader', 'v1', '{}')""", (pid, chat))
    if record:
        cfg.set_state(conn, gate.PLACE_KEY, {"place": "lan", "base_url": c.get("llm.base_url"), "alias": "local-reader", "at": 0})
    title = conn.execute("SELECT title FROM chats WHERE id = %s", (chat,)).fetchone()[0]
    conn.commit()
    path, confirm = (f"/chats/{chat}/delete", title or "delete") if what == "chat" else (f"/people/{pid}/forget", "forget")
    assert "error" not in _client().post(path, data={"confirm": confirm, "keep_out": "1"}, follow_redirects=False).headers["location"]
    assert not conn.execute("SELECT EXISTS (SELECT 1 FROM findings)").fetchone()[0]
    assert ("own_outside" in [x.key for x in leftovers.can_stay(conn, c)]) == kept


def test_forget_names_the_files_whose_name_keeps_one_of_theirs(conn, ana, tmp_path):
    """One that Forget can't tell from someone else's name or an ordinary word stays, and its page says so before (#594)."""
    from tealeaves.privacy import forget
    pid, chat = ana
    conn.execute("UPDATE persons SET display_name = 'Rowan Tamsin', nicknames = '{Rowan}' WHERE id = %s", (pid,))
    conn.execute("UPDATE chats SET title = 'Rowan Tamsin' WHERE id = %s", (chat,))  # their own chat is no one else's
    names = {"Rowan Tamsin.json": False, "chat_Rowan_Tamsin (1).json": False, "rowan.json": False, "rowan trees.json": True,
             "Rowan Tamsin and Rowan.json": True, "rowans.json": False, "result.json": False,
             "20261231-180230-Rowan.json": False, "20261231-180230-Rowan-2.zip": False, "20261231-180230-Rowan at sea.zip": True}
    conn.execute("DELETE FROM imports")
    for name in names:
        conn.execute("INSERT INTO imports (platform, source, file_name, status) VALUES ('telegram', 'desktop_json', %s, 'done')", (name,))
    conn.commit()
    kept = sorted(f for f, stays in names.items() if stays)
    assert sorted(forget.file_names_kept(conn, pid)) == kept
    [line] = [x for x in _lists(_client().get(f"/people/{pid}").text)[1] if "list of imports" in x]
    assert line == ("File names in the list of imports, with a name that can also be someone else's or an ordinary word: "
                    + ", ".join(kept) + ".") and len(kept) == 3
    _client().post(f"/people/{pid}/forget", data={"confirm": "forget"})
    after = [r[0] for r in conn.execute("SELECT file_name FROM imports ORDER BY file_name")]
    assert sorted(f for f in after if re.search(r"rowan\b", f, re.I)) == sorted(
        ["(forgotten) and Rowan.json", "rowan trees.json", "20261231-180230-Rowan at sea.zip"])
    assert {"20261231-180230-(forgotten).json", "20261231-180230-(forgotten)-2.zip"} <= set(after)


@pytest.mark.parametrize("name, kept, others", [
    ("Rowan Tamsin", ["RowanTamsin.json", "rowan-tamsin2.json"], ["Rowan Tamsins.json", "Rowan.json"]),
    ("José Pérez", ["20261231-180230-Jose__Pe_rez.json", "Jose\u0301 Pe\u0301rez.json"], ["Pérez.json"]),
    ("陈明华", ["与陈明华的聊天.json"], ["明华.json"]), ("Ana Li", ["AnaLi.json"], ["analisis.json", "canal.json"])])
def test_the_page_lists_what_can_still_be_read_in_a_file_name(conn, ana, name, kept, others):
    """Forget replaces a name only where it is sure of it; someone who reads the list knows it in more ways of writing."""
    from tealeaves.privacy import forget
    pid, chat = ana
    conn.execute("UPDATE persons SET display_name = %s WHERE id = %s", (name, pid))
    conn.execute("UPDATE chats SET title = %s WHERE id = %s", (name, chat))
    conn.execute("DELETE FROM imports")
    for f in kept + others:
        conn.execute("INSERT INTO imports (platform, source, file_name, status) VALUES ('telegram', 'desktop_json', %s, 'done')", (f,))
    assert sorted(forget.file_names_kept(conn, pid)) == sorted(kept)


@pytest.mark.parametrize("other", ["person", "chat", "dialog"])
def test_a_file_name_that_fits_someone_else_too_is_named_before_forget(conn, ana, other):
    from tealeaves.privacy import forget
    pid, chat = ana
    conn.execute("UPDATE persons SET display_name = 'Rowan Tamsin' WHERE id = %s", (pid,))
    conn.execute("UPDATE chats SET title = 'Rowan Tamsin' WHERE id = %s", (chat,))
    conn.execute("UPDATE imports SET file_name = 'Rowan Tamsin.json'")
    assert forget.file_names_kept(conn, pid) == []
    conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id, skipped_reason)
                    SELECT platform, platform_chat_id || '@2', kind, title, counterpart_person_id, 'other_account' FROM chats WHERE id = %s""", (chat,))
    assert forget.file_names_kept(conn, pid) == []  # nor is another account's chat with them (#668)
    conn.execute({"person": "INSERT INTO persons (display_name) VALUES ('Rowan Tamsin-Oduya')",
                  "chat": "INSERT INTO chats (platform, platform_chat_id, kind, title) VALUES ('telegram', '4711', 'group', 'For Rowan Tamsin')",
                  "dialog": "INSERT INTO telegram_dialogs (platform_chat_id, kind, title) VALUES ('4711', 'direct', 'Rowan Tamsin')"}[other])
    assert forget.file_names_kept(conn, pid) == ["Rowan Tamsin.json"]
    conn.commit()
    _client().post(f"/people/{pid}/forget", data={"confirm": "forget"})
    assert conn.execute("SELECT DISTINCT file_name FROM imports").fetchall() == [("Rowan Tamsin.json",)]


@pytest.mark.parametrize("what", ["chat", "person"])
@pytest.mark.parametrize("place, kept", [("unknown", True), ("unlisted", True), ("lan", False), (None, False)])
def test_a_delete_keeps_that_the_search_model_may_have_read_names(conn, ana, monkeypatch, what, place, kept):
    """The delete takes the embeddings, the only sign of it (#572). A record of the version before says where the model was,
    and the worker hasn't looked since the update."""
    from tealeaves import config as cfg, leftovers
    from tealeaves.llm import embed_alias
    from tealeaves.privacy import gate
    pid, chat = ana
    c = cfg.Config.load(conn)
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    conn.execute("DELETE FROM embeddings")
    message = conn.execute("SELECT id FROM messages WHERE chat_id = %s LIMIT 1", (chat,)).fetchone()[0]
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', %s, 'm', %s)", (message, str([0.0] * 1024)))
    if place:
        cfg.set_state(conn, gate.EMBED_KEY, {"place": place, "base_url": c.get("llm.base_url"), "alias": embed_alias(c), "at": 0,
                                             "rules": gate.PLACE_RULES, "was_lan": place == "lan"})
    title = conn.execute("SELECT title FROM chats WHERE id = %s", (chat,)).fetchone()[0]
    conn.commit()
    path, confirm = (f"/chats/{chat}/delete", title or "delete") if what == "chat" else (f"/people/{pid}/forget", "forget")
    assert "error" not in _client().post(path, data={"confirm": confirm, "keep_out": "1"}, follow_redirects=False).headers["location"]
    assert not conn.execute("SELECT EXISTS (SELECT 1 FROM embeddings)").fetchone()[0]
    assert [x.text for x in leftovers.can_stay(conn, c) if x.key == "own_outside"] == [leftovers._may_have_read(["search"])] * kept


def test_a_model_trained_in_groups_is_trained_in_groups_again(conn, ana, monkeypatch):
    from tealeaves import config as cfg, leftovers
    from tealeaves.privacy import gate, names_train

    def todo():
        [model] = leftovers.can_stay(conn, cfg.Config.load(conn))
        assert ("--profile names restart names." in model.todo) is in_use   # nothing to restart while it is off
        return "names-train --replace --groups." in model.todo
    in_use = False
    cfg.set_state(conn, gate.GROUPS_KEY, {"model": {"trained_at": "2026-12-02T10:00:00+00:00"}})
    assert todo()
    cfg.set_state(conn, names_train.UNSEEN_KEY, {"2026-12-01T10:00:00+00:00": {"key": "k", "names": []}})
    assert todo()
    cfg.set_state(conn, names_train.UNSEEN_KEY, {"2026-12-03T10:00:00+00:00": {"key": "k", "names": []}})
    assert not todo()
    monkeypatch.setenv("TEALEAVES__ANONYMISER__NAME_MODEL__ENABLED", "true")
    in_use = True
    assert not todo()


def test_a_name_model_in_use_counts_as_trained_and_one_trained_on_no_chats_doesnt(conn, ana):
    from tealeaves import config as cfg
    from tealeaves.privacy import names_train
    on = {"anonymiser__name_model__enabled": True}
    assert names_train.trained_here(conn, _cfg(**on)) and not names_train.trained_here(conn, _cfg())
    assert not names_train.trained_here(conn, _cfg(**on, anonymiser__name_model__kind="gliner"))
    for kind, trained in (("gliner", False), ("trained", True)):   # one from before 0.12.0, by its last measurement
        cfg.set_state(conn, "anonymiser_archive_recall", {"model": {"kind": kind}})
        assert names_train.trained_here(conn, _cfg()) is trained


def test_a_folder_that_cant_be_read_counts_and_an_importers_note_doesnt(tmp_path, monkeypatch):
    from pathlib import Path
    from tealeaves import leftovers
    assert not leftovers._holds(tmp_path / "nowhere")
    (tmp_path / "result.json.error").write_text("ValueError()")   # beside a failed export, and left when that is deleted
    assert not leftovers._holds(tmp_path)

    def closed(self):
        raise PermissionError
    monkeypatch.setattr(Path, "iterdir", closed)
    assert leftovers._holds(tmp_path)


def test_the_chat_page_says_both_and_the_message_says_what_is_left_to_do(conn, ana, tmp_path):
    _pid, chat = ana
    client = _client()
    page = client.get(f"/chats/{chat}/delete").text
    removes, stays = _lists(page)
    assert removes[0] == "Its 4 messages, from Telegram pulls" and stays == []
    assert "No backup, export or request sent out is on record here." in page and "This can't be undone." in page
    _everything(conn, tmp_path)
    removes, stays = _lists(client.get(f"/chats/{chat}/delete").text)
    assert removes[0].endswith("from uploaded exports") and len(stays) == 6
    assert stays[0] == "Backups made before now. Restoring one brings all of this back."
    assert all(f"<h2>{x}</h2>" in client.get(f"/chats/{chat}/delete").text for x in ("This removes", "This can stay"))
    done = client.post(f"/chats/{chat}/delete", data={"confirm": "Ana", "keep_out": "1"})
    said = unescape(re.search(r'<p class="ok">(.*?)</p>', done.text)[1])
    assert said.startswith("Deleted 4 messages. Later imports skip it. Left for you to do: If you restore a backup")
    assert "names-train --replace" in said and str(tmp_path / "inbox" / "done") in said


def test_the_chat_page_says_that_messages_about_the_people_it_deletes_stay(conn, ana):
    _pid, chat = ana
    about = "Other people's messages that mention the people deleted with this chat, and what was made from those messages. " \
            "tealeaves no longer knows their names, so it treats them there like a stranger's."
    assert about not in _lists(_client().get(f"/chats/{chat}/delete").text)[1]   # Ana is in a group as well
    conn.execute("DELETE FROM messages WHERE chat_id <> %s", (chat,))
    conn.execute("DELETE FROM chats WHERE id <> %s", (chat,))
    conn.commit()
    page = _client().get(f"/chats/{chat}/delete").text
    assert "1 person who appears in no other chat" in page and about in _lists(page)[1]


def test_both_pages_say_that_the_follow_ups_you_saved_go(conn, ana):
    """#289: open and closed ones alike. What the page says is what the delete does."""
    from datetime import date

    from tealeaves import follow_ups
    pid, chat = ana
    client, message = _client(), conn.execute("SELECT min(id) FROM messages WHERE chat_id = %s", (chat,)).fetchone()[0]

    def said():
        return [[x for x in _lists(client.get(page).text)[0] if "follow-up" in x] for page in (f"/chats/{chat}/delete", f"/people/{pid}")]
    assert said() == [[], []]
    fid = follow_ups.write(conn, message, "Book a table", "me", "promise")
    conn.commit()
    assert said() == [["1 follow-up saved from the chat"], ["1 follow-up saved from your chats with them"]]
    follow_ups.write(conn, message, "Bring the umbrella", "them", "promise")
    follow_ups.change(conn, fid, "done", date(2026, 12, 1))
    conn.commit()
    assert said() == [["2 follow-ups saved from the chat"], ["2 follow-ups saved from your chats with them"]]
    client.post(f"/chats/{chat}/delete", data={"confirm": "Ana", "keep_out": "1"})
    assert conn.execute("SELECT count(*) FROM follow_ups").fetchone()[0] == 0


def test_forgetting_says_both_and_opens_again_on_a_wrong_word(conn, ana, tmp_path):
    pid, _chat = ana
    client = _client()
    page = client.get(f"/people/{pid}").text
    removes, stays = _lists(page)
    assert removes[:2] == ["Your chats with them, both sides", "Their messages in group chats"]
    assert stays == ["Other people's messages that mention them, and what was made from those messages. Their name is still looked "
                     "for there when text leaves, but one that is also an everyday word or has two letters can stay."]
    assert '<details class="folded" id="forget"><summary>Forget Ana</summary>' in page
    _everything(conn, tmp_path)
    wrong = client.post(f"/people/{pid}/forget", data={"confirm": "no"}).text
    assert 'id="forget" open>' in wrong and len(_lists(wrong)[1]) == 7
    assert "<h3>This removes</h3>" in wrong and "<h3>This can stay</h3>" in wrong   # under the section's own h2
    done = client.post(f"/people/{pid}/forget", data={"confirm": "forget"}).text
    said = unescape(re.search(r'<p class="ok">(.*?)</p>', done)[1])
    assert said.startswith("Forgotten. 5 messages") and "Left for you to do: If you restore a backup" in said


# ---------------------------------------------------------------- looking for the gateway (#161)

@pytest.fixture()
def looked(monkeypatch):
    """The addresses that are looked up, none of which is found."""
    from tealeaves.privacy import gate
    asked = []

    def nowhere(host, *_):
        asked.append(host)
        raise OSError("no such name")
    monkeypatch.setattr(gate.socket, "getaddrinfo", nowhere)
    monkeypatch.setattr(gate, "_NOT_FOUND", {})
    monkeypatch.setenv("LLM_BASE_URL", "http://nowhere:4000")
    return asked


def test_the_demo_looks_for_no_gateway(conn, looked, monkeypatch):
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    leftovers.can_stay(conn, cfg.Config.load(conn), person=True)
    assert looked == []


def test_a_gateway_that_cannot_be_found_is_looked_for_once_a_minute(conn, looked, monkeypatch):
    from tealeaves.privacy import gate
    c = cfg.Config.load(conn)
    assert gate.were_outside(conn, c) is None and gate.were_outside(conn, c) is None and looked == ["nowhere"]
    monkeypatch.setenv("LLM_BASE_URL", "http://elsewhere:4000")
    gate.were_outside(conn, c)
    assert looked == ["nowhere", "elsewhere"]
    gate._NOT_FOUND["http://elsewhere:4000"] = 0  # the minute is over, and it is there now, outside
    monkeypatch.setattr(gate.socket, "getaddrinfo", lambda *_: [(0, 0, 0, "", ("8.8.8.8", 0))])
    assert gate.were_outside(conn, c) == "did"


def test_what_is_sent_never_goes_by_the_remembered_answer(conn, looked, monkeypatch):
    from tealeaves.privacy import gate
    c = cfg.Config.load(conn)
    gate.were_outside(conn, c)
    monkeypatch.setattr(gate.socket, "getaddrinfo", lambda *_: [(0, 0, 0, "", ("8.8.8.8", 0))])
    assert gate.gateway_place(c) == "outside" and gate.gateway_outside(c)
