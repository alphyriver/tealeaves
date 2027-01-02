"""The checks for names read everything in a text that the app didn't write itself, in every pass and on every way out (#638).
Made-up names only, each known to one check alone. Needs DATABASE_URL (see conftest.py)."""
import json
import os
import re
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

import test_every_check  # noqa: E402
from test_beside_other_scripts import Finds, Sweep, _person  # noqa: E402
from test_check_jobs import _label_tasks, keys  # noqa: E402, F401 - a fixture
from test_ask import AskLLM, _index  # noqa: E402
from test_cov_llm_jobs import FakeLLM, _cfg, _seed, _summarise  # noqa: E402
from test_cov_mcp_server import archive, secrets  # noqa: E402, F401 - fixtures
from test_every_check import everywhere  # noqa: E402, F401 - a fixture
from test_follow_ups import _chat, _saved  # noqa: E402

from tealeaves import config as cfg  # noqa: E402
from tealeaves.analysis import llm_jobs  # noqa: E402
from tealeaves.privacy import anonymiser as an  # noqa: E402
from tealeaves.privacy import gate, names  # noqa: E402

FORMS = ["[Day 3 {} 18:00]", "[Day -3 {} 8:05] someone: ok", "#12 [Day 3 {} 18:00] ok", "[2026-11-01 {} 18:00]",
         "#3 [2026-11-01 {} 18:00] someone: ok"]
HIDDEN = ("Ana", "Vex", "Tov", "Qil", "Pel", "Zub", "Sun")


class Presidio:
    supported_languages = ["en"]

    def analyze(self, text, language, entities):
        return [SimpleNamespace(start=m.start(), end=m.end(), entity_type="PERSON", score=0.9)
                for m in re.finditer("Pel", text)]


@pytest.fixture()
def anon(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """An anonymiser with every check, for which each of HIDDEN is a name to one of them."""
    an._sweep_cache_clear()
    monkeypatch.setattr(an, "_PRESIDIO", {"engine": Presidio()})
    _person(conn, "Ana Quellmark")
    _person(conn, "Wei Sun")
    a = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Sweep("Qil"), name_detector=Finds("Tov"))
    a.token_for("person", "Zub", "presidio")
    a._names = None
    return a


def _left(text) -> list[str]:
    return [w for w in HIDDEN if re.search(rf"\b{w}\b", text)]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("name", HIDDEN)
def test_every_check_reads_every_line(anon, name, form):
    said = form.format(name)
    for text in (said, f"look:\n{said}\nbye", f"a\n\n{said}\n{said}"):
        out = anon.pseudonymise({"event": text}, "mcp:life_events", every_check=True).payload["event"]
        assert not _left(out) and out.count("\n") == text.count("\n"), out


@pytest.mark.parametrize("name", [n for n in HIDDEN if n != "Sun"])
def test_a_transcript_too(anon, name):
    """Also were a line to come into one some other way than through transcript()."""
    text = f"[Day 3 Sun 18:00] Self: look\n{FORMS[0].format(name)} ok"
    out = anon.pseudonymise({"user": text}, "outside:x", every_check=True, transcripts=frozenset({"user"})).payload["user"]
    assert out.startswith("[Day 3 Sun 18:00] Self: look\n") and not _left(out.split("\n")[1])


def test_a_date_goes_there_too_when_days_are_counted(anon):
    out = anon.pseudonymise({"event": "[2026-11-01 Mon 18:00] ok"}, "mcp:life_events", every_check=True).payload["event"]
    assert "2026" not in out and "[DATE]" in out


def test_only_the_seven_days_are_a_headers():
    days = "Mon Tue Wed Thu Fri Sat Sun".split()
    assert all(an.LINE_HEADER_RE.match(f"[Day 3 {d} 18:00]") for d in days)
    assert not any(an.LINE_HEADER_RE.match(f"[Day 3 {d} 18:00]") for d in (*HIDDEN[:-1], "Mai", "sun", "Sunny", "Day"))


def test_every_header_the_app_writes_is_known(conn, keys):  # noqa: F811
    from datetime import datetime, timedelta, timezone
    start = datetime(2026, 11, 1, 10, tzinfo=timezone.utc)
    typed = FORMS[0].format("Sun")
    cfg.set_state(conn, "me_person_id", _person(conn, "Self Quellmark"))
    for dates in ("relative", "exact"):
        ctx = llm_jobs.Ctx(conn, _cfg(anonymiser__dates=dates), None, job_id=None)
        rows = [(k, start + timedelta(days=k), "x", False, f"hi\n{typed} hello\n{typed}", "Ana", None) for k in range(7)]
        for numbers in (None, {k: k + 1 for k in range(7)}):
            text = llm_jobs.transcript(ctx, rows, start, numbers)
            headers = [m.group(0) for m in an.LINE_HEADER_RE.finditer(text)]
            assert len(headers) == 7 and typed not in headers
            assert text.split("\n")[1:3] == [f" {typed} hello", f" {typed}"]   # the message's own lines, moved by a space


# ---------- on every way out ----------

SAID = "tea\n" + "\n".join(f.format(n) for f in FORMS[::2] for n in ("Ana", "Vex", "toviq", "quellmark", "Sun"))
SAID += "\n[ANA] ok\n[ANA_ANA] ok"
NEVER = ("ana", "vex", "toviq", "quellmark", "sun")


def _nothing_left(text, never=NEVER) -> None:
    said = json.dumps(text).lower()
    assert not [w for w in never if re.search(rf"(?<![a-z]){w}(?![a-z])", said.replace("\\n", " "))], said


@pytest.fixture()
def model(conn, monkeypatch, gate_open, no_presidio):
    """The gateway and the names service of test_every_check, which find quellmark and toviq."""
    import tealeaves.llm
    test_every_check.SENT.clear()
    an._sweep_cache_clear()
    monkeypatch.setattr(names, "for_anonymiser", lambda c: test_every_check.Names())
    monkeypatch.setattr(tealeaves.llm, "LLM", test_every_check.Model)


def test_the_answers_to_connected_apps(conn, archive, model, monkeypatch, request):  # noqa: F811
    from tealeaves.mcp_server import server
    monkeypatch.setattr(test_every_check, "TEXT", SAID)
    _person(conn, "Wei Sun")
    who = request.getfixturevalue("everywhere")
    test_every_check._prepared(conn)
    for tool, args in ((server.person_profile, (who,)), (server.self_profile, ()), (server.open_loops, ()),
                       (server.summaries, ()), (server.topics, ()), (server.life_events, ()), (server.search, ("tea",))):
        out = tool(*args)
        assert "18:00] ok" in json.dumps(out), tool.__name__
        _nothing_left(out)
    logged = conn.execute("SELECT array_agg(l::text) FROM outbound_log l").fetchone()[0]
    assert len(logged) == 7
    _nothing_left(logged)


def test_a_task_for_the_reviewing_model(conn, keys, model):  # noqa: F811
    out = _label_tasks(conn, [SAID, "ok"], contact="Wei Sun", person="Ana Vexmark")
    lines = out["tasks"][0]["conversation"].split("\n")
    own = [ln for ln in lines if re.match(r"\[Day 0 Sun \d\d:\d\d\] \w+: ", ln)]
    assert len(own) == 7 and len(lines) == 7 + SAID.count("\n")
    _nothing_left([ln[18:] if ln in own else ln for ln in lines])


class Reads(FakeLLM):
    """Your own model, which finds quellmark in the extra check, and the outside one. sent: what each job showed them."""

    def _answer(self, job_type, messages):
        if job_type == "anonymiser_sweep":
            return {"items": [{"text": "quellmark", "kind": "person"}] if "quellmark" in messages[-1]["content"] else []}
        return super()._answer(job_type, messages)

    @property
    def sent(self):
        return [c for c in self.calls if c["job_type"] != "anonymiser_sweep"]


@pytest.mark.parametrize("route", ["outside", "away"])
def test_the_jobs_that_read_conversations(conn, keys, model, monkeypatch, route):  # noqa: F811
    """What an outside model gets, and your own while it isn't known to be on your network: that one gets stand-ins without
    the extra check and the one for capitalised words."""
    never = NEVER if route == "outside" else ("ana", "toviq", "sun")
    _chat_id, pid = _chat(conn, 77, "Ana", [(9, ["hello", SAID]), (2, [SAID, "nice"])])
    _person(conn, "Wei Sun")
    _saved(conn, pid, text="Bring the wine\n" + FORMS[0].format("Sun"), said="hello")
    conn.execute("DELETE FROM findings WHERE kind = 'summary'")
    conn.execute("DELETE FROM jobs")
    conn.commit()
    over = {}
    if route == "outside":
        from conftest import goes_outside
        goes_outside(conn, "session_summary", "open_loops")
        over = {"analysis__routes": {"session_summary": "outside", "open_loops": "outside"},
                "analysis__outside": {"enabled": True, "require_preview": "never"}}
    else:
        monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    c, llm = _cfg(**over), Reads()
    _summarise(conn, _chat_id, llm=llm, c=c)
    summaries = len(llm.sent)
    llm_jobs.job_open_loops(llm_jobs.Ctx(conn, c, llm, job_id=None), {"person_id": pid})
    conn.commit()
    assert summaries == 2 and len(llm.sent) == 4   # the saved follow-ups, and the search for others
    if route == "outside":
        assert {x["route"] for x in llm.sent} == {"outside"}
    for call in llm.sent:
        system, user = (m["content"] for m in call["messages"])
        lines = user.split("\n")
        own = [ln for ln in lines if re.match(r"(?:#\d+ )?\[Day -?\d+ [A-Z][a-z]{2} \d\d:\d\d\] \S+: ", ln)]
        assert len(own) == user.count(": hello") + user.count(": nice") + user.count(": tea") > 0
        _nothing_left([ln.split("] ", 1)[1] if ln in own else ln for ln in lines if not ln.startswith("===")],
                      never)
        _nothing_left(system.partition("Follow-ups:")[2], never)


@pytest.mark.parametrize("job", ["topics", "person_labels", "self_profile", "ask"])
def test_the_jobs_that_read_summaries(conn, keys, model, monkeypatch, job):  # noqa: F811
    """None of these is a conversation as the app lays it out, so nothing in them counts as that."""
    from tealeaves import ask
    typed = "tea\n" + FORMS[0].format("Sun") + " more tea with everyone"
    chat_id, pid = _seed(conn, sessions=6, body_me=typed, body_them=typed)
    _person(conn, "Wei Sun")
    _summarise(conn, chat_id)
    conn.execute("""UPDATE findings SET payload = payload || jsonb_build_object('summary', %s::text)
                    WHERE kind = 'summary'""", (typed,))
    sids = [sid for (sid,) in conn.execute("SELECT id FROM sessions ORDER BY id")]
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    scope, llm = {"person_id": pid}, Reads()
    if job == "ask":
        _index(conn, sids)
        scope, llm = {"question_id": ask.ask(conn, "about 1\n" + FORMS[0].format("Sun"))}, AskLLM()
    conn.commit()
    getattr(llm_jobs, f"job_{job}")(llm_jobs.Ctx(conn, _cfg(), llm, job_id=None), scope)
    said = [x["messages"][1]["content"] for x in llm.calls if x["job_type"] == job]
    assert said and all("tea" in user for user in said)
    _nothing_left([re.sub(r"(?m)^S\d+ .*?\)", "", user) for user in said], ("sun",))
