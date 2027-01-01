"""The privacy level As written (#595): real names and messages leave, only while it is on, and never those of people who were
forgotten or kept out. test_privacy_level.py has the other two levels. Invented names only. Needs DATABASE_URL (see conftest.py)."""
import json
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_check_jobs import _archive, _as, _caller, keys  # noqa: E402, F401 - fixtures
from test_check_jobs import _cfg as _checks_cfg  # noqa: E402
from test_cov_mcp_server import _person, _prepared, archive, secrets  # noqa: E402, F401 - fixtures
from test_every_check import (SENT, SWEPT, TEXT, Model, _nothing_left, every_check, everywhere)  # noqa: E402, F401 - fixtures
from test_privacy_level import _ask_outside, _levels, _on, _page, _set, _switch, checks  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg  # noqa: E402
from tealeaves.privacy import level, outbound  # noqa: E402
from tealeaves.privacy.anonymiser import Anonymiser, ForgottenUnknown  # noqa: E402
from tealeaves.privacy.as_written import AsWritten  # noqa: E402

SAID = "Ana Example told Cleo Example that Zorbina is at 12 Elm Street, call +65 6123 4567"
WRITTEN = SAID.replace("Cleo Example", "[NAME]")   # the archive has Cleo kept out


def _made(conn, text=SAID, way="outside") -> AsWritten:
    return Anonymiser(conn, cfg.Config.load(conn), llm=Model()).as_written({"user": text}, purpose=f"{way}:topics", way=way)


def _job(conn) -> int:
    return conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'topics', gen_random_uuid(), 'running') RETURNING id").fetchone()[0]


# ---------------------------------------------------------------- what leaves

def test_a_job_sends_the_text_as_it_is_and_no_check_is_asked(conn, archive, checks):
    for key in ("recall", "presidio", "name_model", "extra_check"):
        checks[key] = "down"
    _on(conn, outside="as_written")
    res, route, _model = _ask_outside(conn, text=SAID)
    ((sent_to, messages),) = SENT
    assert sent_to == route == "outside" and messages[-1]["content"] == WRITTEN and res["summary"] == WRITTEN
    assert SWEPT == [] and _levels(conn) == [level.AS_WRITTEN]
    assert conn.execute("SELECT replacements, caught FROM outbound_log").fetchone() == (1, 0)


def test_only_the_highest_level_makes_such_a_text(conn, archive):
    for outside, apps in (("careful", "as_written"), ("own_decision", "careful")):
        _on(conn, outside, apps)
        with pytest.raises(level.Changed):
            _made(conn)
    _on(conn, apps="as_written")
    assert _made(conn, way="apps").payload == {"user": WRITTEN}


def test_no_door_takes_it_on_another_level_or_for_the_other_way(conn, archive, checks):
    _on(conn, "as_written", "as_written")
    c, job = cfg.Config.load(conn), _job(conn)
    clean, for_apps = _made(conn), _made(conn, way="apps")
    with pytest.raises(outbound.NotAllowed):
        outbound.send_to_outside(conn, c, Model(), job, "topics", for_apps, [], {}, [])
    for door in (lambda: outbound.log_mcp(conn, clean, "topics"), lambda: outbound.hold_for_mcp(conn, c, "check_labels", clean),
                 lambda: outbound.log_mcp(conn, for_apps, "get_metrics", text=False),
                 lambda: outbound.log_mcp(conn, AsWritten({}, [], "mcp:topics", "apps", ""), "topics")):
        with pytest.raises(outbound.NotAllowed):
            door()
    for lower in ("own_decision", "careful"):
        _on(conn, lower, lower)
        with pytest.raises(outbound.GateShut, match="was changed while this was made ready"):
            outbound.send_to_outside(conn, c, Model(), job, "topics", clean, [], {}, [])
        with pytest.raises(level.Changed):
            outbound.log_mcp(conn, for_apps, "topics")
    assert SENT == [] and _levels(conn) == []


def test_going_back_holds_for_a_further_try(conn, archive, checks):
    class Busy(Model):
        def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
            _on(conn, outside="own_decision")
            gate.still()
    _on(conn, outside="as_written")
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn, text=SAID, model=Busy())


def test_a_text_with_stand_ins_never_counts_as_one_as_written(conn, archive, checks):
    """Made on My own decision, and sent while As written is on by then."""
    _switch(conn, name_model__enabled=True, llm_sweep=False)
    _on(conn, outside="own_decision")
    clean = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True, own_decision="outside")
    _on(conn, outside="as_written")
    assert level.fits(conn, clean, "outside") == level.OWN_DECISION


# ---------------------------------------------------------------- whom you keep out or forgot

def test_a_name_they_share_is_theirs_only_where_it_stands_alone(conn, archive):
    """Cleo Example is kept out, and Ana Example isn't."""
    _on(conn, outside="as_written")
    assert _made(conn, "Ana Example and Cleo met example, said Ana").payload["user"] == "Ana Example and [NAME] met [NAME], said Ana"


def test_someone_forgotten_is_not_named_to_anyone(conn, archive, checks):
    from tealeaves.privacy import forget
    forget.forget(conn, _person(conn, "Milo Quorvix"))
    conn.commit()
    _on(conn, outside="as_written")
    _ask_outside(conn, text="milo quorvix and Ana Example, then QUORVIX")
    assert SENT[0][1][-1]["content"] == "[NAME] and Ana Example, then [NAME]"


def test_without_the_key_that_says_who_was_forgotten_nothing_goes(conn, archive, checks, monkeypatch):
    _on(conn, "as_written", "as_written")
    checks["forgotten_names"] = "other_key"
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn, text=SAID)
    del checks["forgotten_names"]           # the gate looked before the key was changed
    real = Anonymiser._read_gone

    def waiting(self):
        real(self)
        self.gone = type("Waiting", (), {"waiting": True, "__bool__": lambda s: True, "spans": lambda s, t: []})()
    monkeypatch.setattr(Anonymiser, "_read_gone", waiting)
    with pytest.raises(ForgottenUnknown):
        _made(conn)
    assert SENT == []


def test_a_request_about_someone_who_is_kept_out_is_not_sent(conn, archive, checks):
    _on(conn, outside="as_written")
    with pytest.raises(outbound.NotAllowed, match="excluded person"):
        outbound.send_to_outside(conn, cfg.Config.load(conn), Model(), _job(conn), "topics", _made(conn), [], {}, [archive["cleo"]])


@pytest.mark.parametrize("name, text", [
    ("Milo Quorvix", "Milo Quorvix has a key"), ("Ben Lim", "Ben has a key"), ("Grace Tan", "so GRACE TAN has a key")])
def test_forget_deletes_what_names_them(conn, archive, checks, name, text):
    """Nothing in the text is replaced, so its words say who is named in it: what waits, and an answer that was kept."""
    from tealeaves.analysis import llm_jobs
    them, other = _person(conn, name), _person(conn, "Ari Stone")
    _on(conn, outside="as_written")
    with pytest.raises(outbound.HeldForApproval):
        _ask_outside(conn, mode="always", text=text)
    conn.commit()
    _set(conn, analysis__outside__require_preview="never")
    outbound.send_to_outside(conn, cfg.Config.load(conn), Model(), _job(conn), "topics", _made(conn, text), [{"content": text}], llm_jobs.SCHEMAS["topics"], [])
    assert outbound.made_from(conn, [other]) == (0, 0) and outbound.made_from(conn, [them]) == (1, 0)
    assert outbound.purge_previews(conn, [other]) == 0 and outbound.purge_previews(conn, [them]) == 1
    assert conn.execute("SELECT count(*) FROM outside_answers").fetchone()[0] == 0


@pytest.mark.parametrize("name, text, left", [
    ("Grace Tan", "I saw Grace today. Ben and Tan came", "I saw [NAME] today. Ben and [NAME] came"),
    ("Ben Lim", "ben lim and Ben Stone, then Ben", "[NAME] and Ben Stone, then [NAME]"),
    ("Milo Quorvix", "Milo Quorvix's mum called, and Milo", "[NAME]'s mum called, and [NAME]"),
    ("Zoë Quorvix", "zoë quorvix, Zoe\u0308 and ZOË_QUORVIX", "[NAME], [NAME] and [NAME]"),
    ("Zoë Quörvix", "zoe and QUORVIX", "[NAME] and [NAME]"), ("May Tan", "MAY and TAN", "[NAME] and [NAME]"),
    ("Milo O'Quorvix", "ask o\u2019quorvix", "ask [NAME]")])
def test_every_name_of_someone_you_keep_out(conn, archive, name, text, left):
    _person(conn, name, excluded=True)
    _person(conn, "Ben Stone")
    _person(conn, "Milo Quorvix's mum")
    _on(conn, outside="as_written")
    assert _made(conn, text).payload["user"] == left


@pytest.mark.parametrize("name, text, left", [
    ("Ben Lim", "Ben Lim and ben lim", "[NAME] and [NAME]"), ("Will Young", "Will Young, will-young and WILL_YOUNG", "[NAME], [NAME] and [NAME]"),
    ("Rose Hill", "met rose hill", "met [NAME]"), ("Zoë Müller", "zoe muller and Zoe", "[NAME] and [NAME]"), ("Milo Quorvix", "Milo Quorvix's mum called", "[NAME]'s mum called"),
    ("Milo Quorvix", "Ana Quorvix and milo", "Ana [NAME] and [NAME]")])
def test_every_name_of_someone_you_forgot(conn, archive, name, text, left):
    from tealeaves.privacy import forget
    _person(conn, "Milo Quorvix's mum")
    _person(conn, "Ana Quorvix")
    forget.forget(conn, _person(conn, name))
    _on(conn, outside="as_written")
    assert _made(conn, text).payload["user"] == left


@pytest.mark.parametrize("gone", [False, True])
def test_a_name_that_only_their_chat_or_an_export_had(conn, archive, checks, gone):
    from tealeaves.privacy import forget
    coach = _person(conn, "Vexmar", excluded=not gone)
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id) VALUES ('telegram', 'z1', 'direct', 'Milo Quorvix', %s)", (coach,))
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'name:Zarbo Plint')", (coach,))
    if gone:
        forget.forget(conn, coach)
    _on(conn, outside="as_written")
    assert _made(conn, "milo, Zarbo Plint and vexmar").payload["user"] == "[NAME], [NAME] and [NAME]"


@pytest.mark.parametrize("how", ["forgotten", "kept out", "a new name", "merged"])
def test_someone_who_goes_in_the_middle_of_a_job(conn, archive, checks, how):
    """A job keeps one anonymiser for all its requests, and a text can wait between being made and being sent."""
    from tealeaves import people_merge
    from tealeaves.privacy import forget
    milo, zarbo = _person(conn, "Milo Quorvix"), _person(conn, "Zarbo Plint", excluded=True)
    _on(conn, outside="as_written")
    anon = Anonymiser(conn, cfg.Config.load(conn), llm=Model())

    def made():
        return anon.as_written({"user": "Milo Quorvix has a key"}, purpose="outside:topics", way="outside")
    before = made()
    assert before.payload["user"] == "Milo Quorvix has a key"
    if how == "forgotten":
        forget.forget(conn, milo)
    elif how == "kept out":
        conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (milo,))
    elif how == "a new name":
        conn.execute("UPDATE persons SET nicknames = '{Milo Quorvix}' WHERE id = %s", (zarbo,))
    else:
        people_merge.merge(conn, zarbo, milo)
    conn.commit()
    with pytest.raises(outbound.GateShut, match="forgotten or kept out"):
        outbound.send_to_outside(conn, cfg.Config.load(conn), Model(), _job(conn), "topics", before, [], {}, [])
    assert made().payload["user"] == "[NAME] has a key" and SENT == []


def test_an_answer_isnt_kept_when_someone_was_forgotten_meanwhile(conn, archive, checks):
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import forget
    milo = _person(conn, "Milo Quorvix")
    _on(conn, outside="as_written")
    _set(conn, analysis__outside__require_preview="never")

    class Slow(Model):
        def complete_json(self, *a, **k):
            forget.forget(conn, milo)
            return super().complete_json(*a, **k)
    outbound.send_to_outside(conn, cfg.Config.load(conn), Slow(), _job(conn), "topics", _made(conn, "a key"), [{"content": "a key"}], llm_jobs.SCHEMAS["topics"], [])
    assert conn.execute("SELECT count(*) FROM outside_answers").fetchone()[0] == 0


def test_the_names_are_looked_up_once_while_they_are_the_same(conn, archive, monkeypatch):
    milo, built = _person(conn, "Milo Quorvix", excluded=True), []
    _on(conn, outside="as_written")
    anon, only = Anonymiser(conn, cfg.Config.load(conn), llm=Model()), Anonymiser._only_names_of
    monkeypatch.setattr(Anonymiser, "_only_names_of", lambda self, people, titles=False: built.append(people) or only(self, people, titles))

    def made():
        return anon.as_written({"user": "milo and Zarbo"}, purpose="outside:topics", way="outside").payload["user"]
    assert made() == made() == "[NAME] and Zarbo" and len(built) == 2 and milo in built[0]
    conn.execute("UPDATE persons SET display_name = 'Zarbo' WHERE id = %s", (milo,))
    assert made() == "milo and [NAME]" and len(built) == 4


def test_a_contact_with_the_name_of_a_chat_that_nobody_added(conn, archive):
    for n, title in enumerate(("Ana Example", "Milo Quorvix")):
        conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, title) VALUES ('telegram', %s, 'direct', %s)", (f"x{n}", title))
    _on(conn, outside="as_written")
    assert _made(conn, "Ana Example and Milo Quorvix").payload["user"] == "Ana Example and [NAME]"


@pytest.mark.parametrize("job", ["topics", "open_loops", "person_labels", "self_profile"])
def test_the_instructions_name_nobody_who_is_kept_out(conn, checks, job):
    """A contact can be called after somebody you keep out, and the instructions of a job name the contact."""
    from test_cov_llm_jobs import FakeLLM, _seed, _summarise
    from tealeaves.analysis import llm_jobs
    chat, pid = _seed(conn, name="Milo Quorvix's mum")
    _person(conn, "Milo Quorvix", excluded=True)
    _person(conn, "Day Hansen", excluded=True)   # the app's own words stay, as "Day 14" for a date
    _summarise(conn, chat)
    _on(conn, outside="as_written")
    _set(conn, analysis__outside__enabled=True, analysis__outside__require_preview="never", analysis__label_min_words=10, anonymiser__dates="relative",
         **{f"analysis__routes__{job}": "outside"})
    llm = FakeLLM()
    getattr(llm_jobs, f"job_{job}")(llm_jobs.Ctx(conn, cfg.Config.load(conn), llm, job_id=_job(conn)), {"person_id": pid})
    sent = [m["content"] for call in llm.calls if call["route"] == "outside" for m in call["messages"]]
    assert sent and "quorvix" not in json.dumps(sent).lower() and "{" not in sent[0].split("\n")[0]
    assert job == "self_profile" or "[NAME]'s mum" in sent[0]
    assert "[NAME] 14" not in sent[0] and (job != "open_loops" or "Day 14" in sent[0])


def test_instructions_that_say_nothing_of_their_names_are_read_as_text(conn, archive, checks):
    from tealeaves.analysis import llm_jobs
    _on(conn, outside="as_written")
    _ask_outside(conn, text="a key")
    ctx = llm_jobs.Ctx(conn, cfg.Config.load(conn), Model(), job_id=_job(conn))
    ctx.budget = lambda *a, **k: type("Any", (), {"check": lambda self, user, **k: None})()
    ctx.run("session_summary", "Summarise this for Cleo Example.", "a key", [])
    assert SENT[-1][1][0]["content"] == "Summarise this for [NAME]."


def test_an_answer_is_kept_as_it_came(conn, archive, checks):
    """A text as written had no stand-ins, so what looks like one is somebody's words."""
    _on(conn, outside="as_written")
    conn.execute("UPDATE persons SET display_name = 'Test Owner' WHERE id = (SELECT (value #>> '{}')::bigint FROM settings WHERE key = 'state.me_person_id')")
    tok = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).clean_text("Ben Example", False)[0]  # a stand-in that is in use
    conn.commit()
    assert tok.startswith("Person_")
    said = f"Self care and Self Storage, and {tok} likes tea"
    assert _ask_outside(conn, text=said)[0]["summary"] == said
    conn.execute("UPDATE persons SET display_name = 'Me' WHERE display_name = 'Test Owner'")  # you have no name: a prompt calls you Self
    conn.commit()
    assert _ask_outside(conn, text=f"Self and {tok} like tea")[0]["summary"] == f"Me and {tok} like tea"


# ---------------------------------------------------------------- connected apps

def test_a_contact_without_a_name_is_no_name(conn, everywhere, archive, checks):
    from tealeaves.mcp_server import server
    conn.execute("UPDATE persons SET display_name = 'Unknown 778899' WHERE id = %s", (archive["ben"],))
    _on(conn, apps="as_written")
    conn.commit()
    people = server.list_people()
    assert set(people["names"].values()) == {"Ana Example"} and "778899" not in json.dumps(people["names"])


def test_an_app_gets_the_names_and_still_asks_with_stand_ins(conn, everywhere, checks):
    from tealeaves.mcp_server import server
    checks["recall"] = "low"
    _on(conn, apps="as_written")
    _prepared(conn)
    for out in (server.person_profile(everywhere), server.summaries(), server.search("tea")):
        assert TEXT in json.dumps(out) and out["names"] == {everywhere: "Ana Example"}
    people = server.list_people()
    assert set(people["names"].values()) == {"Ana Example", "Ben Example"} and "Cleo" not in json.dumps(people)
    assert _levels(conn)[-4:] == [level.AS_WRITTEN] * 4 and SWEPT == []
    assert "names" not in server.import_status()
    _on(conn)
    assert "Ana" not in json.dumps(server.list_people())


def test_someone_forgotten_while_an_answer_is_made_stops_it(conn, everywhere, archive, checks, monkeypatch):
    from tealeaves.mcp_server import server
    _on(conn, apps="as_written")
    make = Anonymiser.as_written

    def then_kept_out(self, *a, **k):
        clean = make(self, *a, **k)
        self.conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (archive["ben"],))
        return clean
    monkeypatch.setattr(Anonymiser, "as_written", then_kept_out)
    with pytest.raises(server.Refused, match="removed or changed"):
        server.list_people()


def test_the_label_tasks_keep_their_stand_ins(conn, keys, checks):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    _archive(conn)
    conn.execute("UPDATE messages SET body = body || '. ' || %s", (TEXT,))
    check_jobs.start(conn, _checks_cfg())
    conn.commit()
    caller = _caller(conn)
    _switch(conn, llm_sweep=True)
    _on(conn, apps="as_written")
    out = _as(caller, server.check_next, limit=5)
    assert out["tasks"] and "names" not in out
    _nothing_left(out)
    assert _levels(conn)[-1] == level.OWN_DECISION
    checks["presidio"] = "down"                # their checks still have to work
    assert _as(caller, server.check_next, limit=5)["tasks"] == []


# ---------------------------------------------------------------- the pages

def test_a_waiting_request_shows_the_text_with_its_names(conn, archive, checks):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    _on(conn, outside="as_written")
    with pytest.raises(outbound.HeldForApproval):
        _ask_outside(conn, mode="per_job_type", text=SAID)
    conn.commit()
    pid = conn.execute("SELECT max(id) FROM outbound_pending").fetchone()[0]
    conn.commit()
    page = _page(TestClient(app), f"/requests/waiting/{pid}")
    assert 'Ana Example told <mark class="tok">[NAME]</mark> that' in page and "It goes with the real names and messages. Names left out, of people you forgot or keep out: 1." in page


def test_forget_and_delete_say_what_left_as_written(conn):
    from tealeaves import leftovers
    for to, on in (("outside", 3), ("outside", None), ("mcp", 2), ("mcp", 3)):
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, replacements, approved_by, level)
                        VALUES (%s, 'outside:topics', 'x', 0, 'preview', %s)""", (to, on))
    left = {x.key: x.text for x in leftovers.can_stay(conn, cfg.Config.load(conn))}
    assert {"as_written_outside", "outside", "as_written_mcp", "apps"} <= set(left)
    conn.execute("DELETE FROM outbound_log WHERE coalesce(level, 1) < 3")
    left = {x.key for x in leftovers.can_stay(conn, cfg.Config.load(conn))}
    assert {"as_written_outside", "as_written_mcp"} <= left and not {"outside", "apps"} & left
