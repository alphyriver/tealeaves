"""Between the words of a name any signs are read as any others, on every way out, and what comes with that (#651, #652).
Made-up names only, each known to one check alone. Needs DATABASE_URL (see conftest.py)."""
import os
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_beside_other_scripts import _person  # noqa: E402
from test_check_jobs import keys  # noqa: E402, F401 - a fixture
from test_labels import _anon, _out  # noqa: E402
from test_names_as_written import nfd  # noqa: E402

from tealeaves import config as cfg  # noqa: E402
from tealeaves.check_jobs import name_left  # noqa: E402
from tealeaves.privacy import anonymiser as an  # noqa: E402

SIGNS = ["-", " ", "_", "--", "__", " - ", "_ ", "  "]


@pytest.fixture()
def nobody(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """An anonymiser whose finders find nothing: what goes is what the app knows."""
    return lambda: _anon(conn, monkeypatch, presidio=(), model=(), sweep=())


# ---------- the signs between the words of a name ----------

@pytest.mark.parametrize("stored", SIGNS)
@pytest.mark.parametrize("written", SIGNS)
def test_any_signs_in_a_stored_name_are_read_as_any_others(conn, nobody, stored, written):
    name = f"Rose{stored}Hill"
    pid = _person(conn, name)
    a = nobody()
    tok = a.person_token(pid)
    for form in (f"rose{written}hill", f"ROSE{written}HILL"):
        for text in (f"ok {form} ok", f"[{form}]", f"is that [{form}]?", f"和{form}和"):
            assert a.known_left(text) and name_left(text, [name]), text
            assert a.clean_text(text, False)[0] == text.replace(form, tok).replace(f"和{tok}和", f"和 {tok} 和").replace("和 ", "和").replace(" 和", "和")
            assert form not in _out(a, text)


@pytest.mark.parametrize("name,text", [
    ("Zoë-Lynn", "zoë lynn"), ("Mira-Jo Orvex", "MIRA_JO_ORVEX"), ("Mira Jo-Orvex", "mira-jo orvex"), ("美-玲", "美 玲"),
    ("Вера-Нель", "ВЕРА_НЕЛЬ"), ("Vex-Нель", "vex нель"), ("Block-12", "block 12"), ("Jo-A", "Jo A"),
])
def test_whole_names_with_a_hyphen(conn, nobody, name, text):
    pid = _person(conn, name)
    a = nobody()
    tok = a.person_token(pid)
    for form in (text, nfd(text)):
        assert a.known_left(form) and name_left(form, [name])
        assert a.clean_text(f"met {form}, ok", False)[0] == f"met {tok}, ok"


def test_the_words_of_a_name_that_is_stored_with_a_low_line(conn, nobody):
    pid = _person(conn, "Pellix_Quellmark", nicknames=["Big_Pell"])
    a = nobody()
    tok = a.person_token(pid)
    assert a.clean_text("pellix, Quellmark, pellix quellmark, big pell", False)[0] == f"{tok}, {tok}, {tok}, {tok}"


def test_a_name_that_is_also_a_saved_find(conn, nobody):
    ids = [_person(conn, "Pellix", nicknames=["Sunny-Day"]), _person(conn, "Vexmar", username="orvex_quill")]
    a = nobody()
    for find in ("Sunny-Day", "orvex_quill"):
        a.token_for("person", find, "presidio")
    a._names = None
    sunny, user = map(a.person_token, ids)
    assert a.known_left("sunny day") and a.known_left("orvex quill")
    assert a.clean_text("sunny day, orvex quill", False)[0] == f"{sunny}, {user}"


@pytest.mark.parametrize("name,text", [
    ("zorb_2024", "back in 2024"), ("unknown_user", "an unknown user"), ("In-A Kimmo", "live in a flat"), ("In_A Kimmo", "live in a flat"),
])
def test_words_that_say_nothing_about_who_stay(conn, nobody, name, text):
    pid = _person(conn, name)
    a = nobody()
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert a.clean_text(f"ok {name}", False)[0] == f"ok {a.person_token(pid)}"


def test_what_a_low_line_was_part_of_still_counts(conn, nobody):
    pid = _person(conn, "美_Jo 玲")
    a = nobody()
    assert a.clean_text("JO, 美 jo 玲", False)[0] == "{0}, {0}".format(a.person_token(pid))


def test_a_username_and_an_ordinary_find_are_not_read_as_words_with_a_space(conn, nobody):
    pid = _person(conn, "Pellix", username="call_me")
    a = nobody()
    tok, saved = a.person_token(pid), a.token_for("org", "Pick-Up", "presidio")
    name = a.token_for("person", "Orvex-Quill", "presidio")
    a._names = None
    assert a.clean_text("call me, call_me, CALL__ME, @call_me", False)[0] == f"call me, {tok}, {tok}, {tok}"
    assert a.clean_text("pick up, pick-up, pick_up", False)[0] == f"pick up, {saved}, {saved}"
    assert a.clean_text("orvex quill", False)[0] == name
    assert not a.known_left("call me to pick up")


def test_a_username_that_is_also_a_name_is_read_as_one(conn, nobody):
    pid = _person(conn, "Rose_Hill", username="Rose_Hill")
    a = nobody()
    assert a.clean_text("rose hill", False)[0] == a.person_token(pid)


@pytest.mark.parametrize("name", ["- Vexo", "-  Vexo", "Vexo -", "_ Vexo -", "Vexo Quill - "])
def test_signs_at_an_end_of_a_name_may_be_any_number(conn, nobody, name):
    pid = _person(conn, "Pellix", nicknames=[name])
    a = nobody()
    word = name.strip(" _-").lower()
    for n in (3, 10, 30):
        for sign in "- _":
            text = f"ok-{sign * n}{word}{sign * n}- ok"
            assert a.known_left(text) and name_left(text, [name])
            cleaned = a.clean_text(text, False)[0].replace(" ", "")  # a stand-in gets a space beside a _
            assert cleaned == text.replace(word, a.person_token(pid)).replace(" ", ""), text


def test_a_name_of_signs_alone(conn, nobody):
    _person(conn, "- -")
    a = nobody()
    assert a.known_left("ok ---- ok") and not a.known_left("ok -- ok, a-b")


# ---------- of two people, the one whose name is written so ----------

def test_a_name_written_as_one_of_two_people_have_it(conn, nobody):
    ids = [_person(conn, "Ana Hill"), _person(conn, "Ana-Hill"), _person(conn, "Zub", username="ana_hill")]
    a = nobody()
    spaced, joined, user = map(a.person_token, ids)
    for form in (str, nfd):
        assert a.clean_text(form("Ana Hill, ANA-HILL, ana_hill, @ana_hill, ana - hill, é"), False)[0] == \
            f"{spaced}, {joined}, {user}, {user}, {spaced}, é"


@pytest.mark.parametrize("names", [("Orvex_Quill", "Orvex Quill"), ("Orvex Quill", "Orvex_Quill")])
def test_two_people_in_either_order(conn, nobody, names):
    ids = {n: _person(conn, n) for n in names}
    a = nobody()
    toks = {n: a.person_token(pid) for n, pid in ids.items()}
    assert a.clean_text("Orvex Quill; orvex_quill; Orvex", False)[0] == \
        f"{toks['Orvex Quill']}; {toks['Orvex_Quill']}; {toks['Orvex Quill']}"


def test_a_part_of_a_name_and_a_whole_one(conn, nobody):
    joined, parts = _person(conn, "Mei-Ling"), _person(conn, "Mei Ling Orvex")
    a = nobody()
    assert a.clean_text("Mei Ling, Mei-Ling", False)[0] == f"{a.person_token(parts)}, {a.person_token(joined)}"


@pytest.mark.parametrize("kind", ["person", "place", "org"])
def test_a_known_name_comes_before_a_saved_find(conn, nobody, kind):
    ids = [_person(conn, "Mei Ling Orvex"), _person(conn, "Rose Hill")]
    a = nobody()
    a.c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"me": {"names": ["Zub Quorl"]}}))
    for find in ("Mei-Ling", "Rose-Hill", "Zub-Quorl", "Rose - Hill"):
        a.token_for(kind, find, "presidio")
    a._names = None
    mei, rose = map(a.person_token, ids)
    assert a.clean_text("Mei-Ling, Mei Ling; Rose-Hill, rose - hill; Zub-Quorl, zub quorl", False)[0] == \
        f"{mei}, {mei}; {rose}, {rose}; Self, Self"


def test_of_two_saved_finds_the_one_that_is_written_so(conn, nobody):
    a = nobody()
    one, two = a.token_for("person", "Orvex Quill", "presidio"), a.token_for("place", "Orvex-Quill", "presidio")
    a._names = None
    assert a.clean_text("Orvex-Quill, Orvex Quill", False)[0] == f"{two}, {one}"


# ---------- a find with a bracket inside it ----------

@pytest.mark.parametrize("check", ["presidio", "model", "sweep"])
@pytest.mark.parametrize("text,find,out", [
    ("ok [PELLIX] KIPP ok", "[PELLIX] KIPP", "ok [[NAME]] [NAME] ok"),
    ("ok PELLIX [KIPP] ok", "PELLIX [KIPP", "ok [NAME] [[NAME]] ok"),
    ("[the] KIPP", "[the] KIPP", "[the] [NAME]"),
    ("x [Day 3 Sun 18:00] KIPP", "[Day 3 Sun 18:00] KIPP", "x [Day 3 Sun 18:00] [NAME]"),
    ("[PELLIX]: KIPP\nZUB", "PELLIX]: KIPP\nZUB", "[[NAME]]: [NAME]\n[NAME]"),
    ("the PELLIX Sun 18:00 [KIPP]", "PELLIX Sun 18:00 [KIPP", "the [NAME] Sun 18:00 [[NAME]]"),
    ("ok [PELLIX](KIPP, ok", "PELLIX](KIPP,", "ok [[NAME]]([NAME], ok"),
])
def test_a_find_that_reaches_past_a_bracket(conn, keys, monkeypatch, gate_open, check, text, find, out):  # noqa: F811
    a = _anon(conn, monkeypatch, **{"presidio": (), "model": (), "sweep": (), check: (find,)})
    assert a.clean_text(text, True)[0] == out
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE source <> 'town'").fetchone()[0] == 0  # none is saved


def test_a_header_that_the_app_wrote_is_kept(conn, keys, monkeypatch, gate_open):  # noqa: F811
    find = "Sun 18:00] KIPP"
    a = _anon(conn, monkeypatch, presidio=(find,), model=(find,), sweep=(find,))
    assert a.clean_text("[Day 3 Sun 18:00] KIPP", True)[0].startswith("[Day 3 Sun 18:00] ")


@pytest.mark.parametrize("check", ["presidio", "model", "sweep"])
def test_the_words_beside_a_bracket_are_put_back(conn, keys, monkeypatch, gate_open, check):  # noqa: F811
    text = "ok [Pellix][kipp] and [Pellix]"
    a = _anon(conn, monkeypatch, **{"presidio": (), "model": (), "sweep": (), check: ("Pellix][kipp",)})
    out = a.pseudonymise(text, "local:test", sweep=True, caps=True, numbered=True)
    assert out.payload == "ok [[NAME_1]][[NAME_2]] and [[NAME_1]]" and out.put_back(out.payload) == text


# ---------- a number that somebody typed ----------

def test_a_typed_number_is_put_back_as_it_was(conn, nobody):
    said = ["Quorlen said [NAME_1]", "and [name_2] to Vexlie"]
    out = nobody().pseudonymise(said, "local:test", sweep=False, caps=True, numbered=True)
    assert out.payload == ["[NAME_3] said [NAME_1]", "and [name_2] to [NAME_4]"]
    assert out.names == {"[NAME_3]": "Quorlen", "[NAME_4]": "Vexlie"}
    assert [out.put_back(t) for t in out.payload] == said


# ---------- the last check before a task goes out ----------

@pytest.mark.parametrize("name", ["Person", "Name", "Place", "Self", "Phone"])
def test_a_contact_named_like_a_stand_in_holds_nothing_back(name):
    assert not name_left("Person_002 met Place_001, Name_003 and Self, [NAME] or [NAME_1], [PHONE]", [name])
    assert name_left(f"Person_002 met {name}2", [name]) and name_left(f"{name}_Vex", [name])


def test_a_name_that_takes_in_a_stand_in_or_is_written_like_one_still_counts():
    assert name_left("Self Vexmar came", ["Self Vexmar"])
    assert all(name_left("met Person_007", [f"Person{sign}007"]) for sign in SIGNS)


def test_a_contact_named_like_a_number_is_replaced(conn, nobody):
    pid = _person(conn, "Person 907")
    a = nobody()
    assert a.known_left("met person_907, Person_907") and a.clean_text("met Person_907", False)[0] == f"met {a.person_token(pid)}"


# ---------- how fast ----------

@pytest.mark.parametrize("name", ["Ana - Hill", "- Hill", "Hill -", "Ana -- - Hill", "- -"])
def test_a_long_row_of_signs_takes_no_longer(name):
    start = time.perf_counter()
    for row in ("-" * 60_000, " " * 60_000, "- " * 30_000, "_-" * 30_000):
        for text in (f"hill, ana{row}x", f"hill ana {row}hil"):
            list(an.name_finder(name).find(an.readings(text)))
    assert not name_left("Person_002 " * 20_000, ["Person"])
    assert time.perf_counter() - start < 5
    assert name_left("Ana" + "-" * 60_000 + "Hill", ["Ana - Hill"])
