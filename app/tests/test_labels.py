"""The labels that the app writes in a text, such as [PHONE], are those of one list, and every check reads the rest (#649).
Made-up names only, each known to one check alone. Needs DATABASE_URL (see conftest.py)."""
import inspect
import os
import re
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_beside_other_scripts import Finds, Sweep, _person  # noqa: E402
from test_check_jobs import keys  # noqa: E402, F401 - a fixture

from tealeaves import config as cfg  # noqa: E402
from tealeaves.privacy import anonymiser as an  # noqa: E402

FORMS = ["ok [{}] ok", "[{}]", "look:\n[{}]\nbye", "[{0}] and [{0}]", "[{}]和", "[{}_] ok", "[_{}_9]"]
NAMES = {"known": "ANA", "saved": "ZUB", "presidio": "PELLO", "name model": "TOVIQ", "extra check": "QILLA"}


class Presidio:
    supported_languages = ["en"]

    def __init__(self, *words):
        self.words = words

    def analyze(self, text, language, entities):
        return [SimpleNamespace(start=m.start(), end=m.end(), entity_type="PERSON", score=0.9)
                for w in self.words for m in re.finditer(re.escape(w), text)]


def _anon(conn, monkeypatch, presidio=("PELLO",), model=("TOVIQ",), sweep=("QILLA",)):
    an._sweep_cache_clear()
    monkeypatch.setattr(an, "_PRESIDIO", {"engine": Presidio(*presidio)})
    return an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Sweep(*sweep), name_detector=Finds(*model))


@pytest.fixture()
def anon(conn, keys, monkeypatch, gate_open):  # noqa: F811
    _person(conn, "Ana Quellmark", username="quell_9")
    a = _anon(conn, monkeypatch)
    a.token_for("person", "Zub", "presidio")
    a._names = None
    return a


def _out(a, text, **more):
    return a.pseudonymise({"x": text}, "mcp:summaries", every_check=True, **more).payload["x"]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("check", NAMES)
def test_every_check_reads_what_is_no_label(anon, check, form):
    for more in ({}, {"transcripts": frozenset({"x"})}, {"numbered": True}):
        out = _out(anon, form.format(NAMES[check]), **more)
        assert NAMES[check] not in out and out.count("\n") == form.count("\n"), out
        assert re.search(r"\[ ?Person_\d{3}", out), out


@pytest.mark.parametrize("check", ["presidio", "name model", "extra check"])
def test_a_find_with_its_brackets(conn, keys, monkeypatch, gate_open, check):  # noqa: F811
    """What is saved of it is the word alone, so the next text has the same stand-in for it."""
    found = {"presidio": "presidio", "name model": "model", "extra check": "sweep"}[check]
    nothing = {"presidio": (), "model": (), "sweep": ()}
    first = _out(_anon(conn, monkeypatch, **nothing | {found: ("[VEXLO]",)}), "ok [VEXLO] ok")
    assert re.fullmatch(r"ok \[Person_\d{3}\] ok", first)
    assert _out(_anon(conn, monkeypatch, **nothing), "ok [vexlo] ok") == first


def test_a_full_name_and_a_username(anon):
    person = _out(anon, "Ana Quellmark")
    assert _out(anon, "[ANA_QUELLMARK], [QUELL_9], [quell_9]") == f"[{person}], [{person}], [{person}]"


def test_a_number_right_after_it(conn, keys, monkeypatch, gate_open):  # noqa: F811
    _person(conn, "Ana Quellmark")
    out = _out(_anon(conn, monkeypatch, ("PELLO12",), ("TOVIQ3",), ("QILLA45",)), "[ANA12] [PELLO12] [TOVIQ3] [QILLA45]")
    assert re.fullmatch(r"\[Person_\d{3} 12\]( \[Person_\d{3}\]){3}", out), out


def test_a_link_goes_whole(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """Whatever is in it, up to the next space, as before."""
    _person(conn, "Phone Zorb")
    a = _anon(conn, monkeypatch, (), (), ())
    for link in ("https://x.com/a[USER_ID]=998877", "www.zorb.dev/?q[FOO_BAR]=vexlo&u=1", "https://zorb.example/p[FOO_BAR]/quiet",
                 "https://x.com/[PHONE]/vexlo", "https://[FOO_BAR]/quiet"):
        out = _out(a, f"see {link} now")
        assert out.startswith("see [URL]") and out.endswith(" now")
        assert not re.search("998877|vexlo|quiet|FOO|USER|u=1|PHONE", out), out


def test_a_name_beside_the_signs_of_a_link(anon):
    out = _out(anon, "to/[ANA_QUELLMARK] or a=[ANA_9]")
    assert "ANA" not in out and "QUELLMARK" not in out


def test_the_words_of_a_line_header_are_never_saved(conn, keys, monkeypatch, gate_open):  # noqa: F811
    for found in ("[Day 3", "[Day 3 Sun 18:00]", "[2026-11-01"):
        a = _anon(conn, monkeypatch, (found,), (found,), (found,))
        text = f"{'[2026-11-01' if '-' in found else '[Day 3'} Sun 18:00] Self: on Day 3 ok"
        assert _out(a, text, transcripts=frozenset({"x"})) == text
    assert not conn.execute("SELECT 1 FROM pseudonyms WHERE source <> 'known'").fetchall()


def test_everything_in_an_answer(anon):
    person = _out(anon, "Ana Quellmark")
    said = {"a": ["[ANA]", {"b": ("[ANA_QUELLMARK]", 3)}], "kept": "[ANA]"}
    assert anon.pseudonymise(said, "mcp:summaries", every_check=True, keep=frozenset({"kept"})).payload == \
        {"a": [f"[{person}]", {"b": [f"[{person}]", 3]}], "kept": "[ANA]"}


def test_a_transcript_keeps_its_layout(anon):
    text = "[Day 3 Sun 18:00] [ANA_QUELLMARK]: hi [ANA]\n[Day 3 Sun 18:01] Self: ok [PHONE]\n[Day 3 Sun 18:02] [ANA_QUELLMARK]: ok"
    out = _out(anon, text, transcripts=frozenset({"x"}))
    assert an.structure_kept(text, out) and "ANA" not in out and out.count("Sun 18:0") == 3 and "Self: ok [PHONE]" in out


def test_a_capitalised_word_goes_there_too(anon):
    assert _out(anon, "Vexlora said [VEXLORA]") == "[NAME] said [[NAME]]"


def test_every_label_the_app_writes_is_on_the_list():
    kinds = {kind for kind, _p, _r in an.PATTERNS}
    written = set(re.findall(r'"\[([A-Z]+)\]"', inspect.getsource(an)))
    assert kinds | written == set(an.LABELS) and "NAME" in written


def test_a_label_stays_as_it_is(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """Also when a check takes the word in it for a name, and when a text that has labels comes back, such as a summary."""
    a = _anon(conn, monkeypatch, *[an.LABELS] * 3)
    text = "\n".join([*(f"[{label}] ok" for label in an.LABELS), "[NAME_1] ok", "[NAME_12] ok", "Person_001, Self ok"])
    assert _out(a, text) == text and not a.known_left(text)
    assert not conn.execute("SELECT 1 FROM pseudonyms WHERE source <> 'known'").fetchall()
    once = _out(a, "call +44 20 7946 0958 or x@zorb.dev, Vexlora")
    assert once == "call [PHONE] or [EMAIL], [NAME]" and _out(a, once) == once


def test_a_known_name_that_is_written_like_a_label_or_a_stand_in(conn, keys, monkeypatch, gate_open):  # noqa: F811
    code, number = _person(conn, "Tov Vexlo", ["Code", "[ZORB_X]", "[ZORB_X] Vex"]), _person(conn, "Pello Zorb", username="Name_2001")
    a = _anon(conn, monkeypatch, (), (), ())
    code, number = a.person_token(code), a.person_token(number)
    for said, out in (("[CODE] ok", f"[ {code}] ok"), ("[ZORB_X] ok", f"{code} ok"), ("[Zorb_x] vex", code), ("[ZORB_X] vex", code),
                      ("ask Name_2001", f"ask {number}"),
                      ("ask @Name_2001", f"ask {number}"), ("[NAME_2001]", f"[ {number}]"), ("[Name_2001]", f"[{number}]")):
        assert _out(a, said) == out
        assert not a.known_left(out)
    assert a.known_left("ask Name_2001") and a.known_left("ask [Name_2001]")
    _person(conn, "Vexlo Id")
    a._names = None
    assert _out(a, "ref [ID] ok") == "ref [ID] ok"    # "Id" is found only as it is written, so nothing is gained there
    assert _out(a, "code ZX81QW99") == f"{code} [CODE]"    # the app's own, written after the name was replaced


def test_a_stand_in_that_was_given_out_stays_one(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """Though it is someone's username as well."""
    tok = _anon(conn, monkeypatch, (), (), ()).person_token(_person(conn, "Tov Vexlo"))
    _person(conn, "Pello Zorb", username=tok)
    a = _anon(conn, monkeypatch, (), (), ())
    assert _out(a, f"{tok} ok") == f"{tok} ok" and not a.known_left(tok)
