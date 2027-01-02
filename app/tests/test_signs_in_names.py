"""Between the words of a name any signs are read as any others, on every way out, and what comes with that (#651, #652).
Made-up names only, each known to one check alone. Needs DATABASE_URL (see conftest.py)."""
import itertools
import os
import random
import re
import sys
import time
import unicodedata

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_beside_other_scripts import Finds, _person  # noqa: E402
from test_check_jobs import keys  # noqa: E402, F401 - a fixture
from test_labels import _anon, _out  # noqa: E402
from test_names_as_written import nfd  # noqa: E402

from tealeaves import config as cfg  # noqa: E402
from tealeaves.analysis.llm_jobs import _norm  # noqa: E402
from tealeaves.check_jobs import name_left  # noqa: E402
from tealeaves.privacy import anonymiser as an  # noqa: E402
from tealeaves.privacy import own_names  # noqa: E402

SIGNS = ["-", " ", "_", "--", "__", " - ", "_ ", "  "]
EVERY_SIGN = [sign for first, others in an._SIGNS.items() for sign in first + others]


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
    ("zorb_2024", "back in 2024"), ("unknown_user", "an unknown user"), ("Unknown_User", "An Unknown User"), ("In-A Kimmo", "live in a flat"), ("In_A Kimmo", "live in a flat"),
])
def test_words_that_say_nothing_about_who_stay(conn, nobody, name, text):
    pid = _person(conn, name)
    a = nobody()
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert a.clean_text(f"ok {name}", False)[0] == f"ok {a.person_token(pid)}"


@pytest.mark.parametrize("name,text,out", [
    ("Chan 2", "chan 20 people", "[NAME] 20 people"), ("Tan_2", "ok tan 20, Tan 20", "ok [NAME] 20, [NAME] 20"), ("Jo_2", "jo-204", "[NAME]-204"),
    ("Jo 2", "jo\n20", "[NAME]\n20"), ("2_Tan", "12 tan", "12 [NAME]"), ("Lim.Tan 2", "tan_24", "[NAME]_24"), ("Tan 2", "a tan 2, tan 20", "a {}, [NAME] 20"),
])
def test_a_surname_beside_a_longer_number_than_its_own(conn, nobody, name, text, out):
    """In lower case too: with its own number it is the contact, and alone it has to have a capital."""
    tok = nobody().person_token(_person(conn, name))
    a = nobody()
    assert a.known_left(text) and a.clean_text(text, False)[0] == out.format(tok)
    assert not a.known_left(out.format(tok)) and an.composed(text).count("\n") == out.count("\n")


@pytest.mark.parametrize("name,text,out", [
    ("Jo-2", "jo 20", "[NAME] 20"), ("Jo-2", "ask jo-20, Jo 204", "ask [NAME]-20, [NAME] 204"), ("Jo \u2013 2", "jo_20", "[NAME]_20"), ("Tan-2", "TAN\n24", "[NAME]\n24"),
    ("2-Jo", "12 jo", "12 [NAME]"), ("Quorl-2", "quorl 20", "[NAME] 20"), ("Mira-Jo-2", "mira jo 20", "[NAME] 20"), ("Vexmar Jo-2", "jo-20", "[NAME]-20"),
    ("Нель-2", "нель 20", "[NAME] 20"), ("Jo--2", "jo 20", "[NAME] 20"),
    ("Jo \u2013- 2", "jo-20", "[NAME]-20"), ("2--Jo", "12 jo", "12 [NAME]"), ("राजे-2", "राजे 20", "[NAME] 20"), ("राजू-2", "राजू-20", "[NAME]-20"), ("Jo-2", "jo 2, jo-2, jo 20", "{0}, {0}, [NAME] 20"),
])
def test_a_longer_number_than_the_one_after_a_dash_in_a_name(conn, nobody, name, text, out):
    tok = nobody().person_token(_person(conn, name))
    a = nobody()
    assert a.known_left(text) and a.clean_text(text, False)[0] == out.format(tok)
    assert not a.known_left(out.format(tok))


def test_a_longer_number_than_the_one_after_a_dash_in_your_own_name(conn, nobody):
    own_names.keep(conn, 11, "Jo-2")
    assert nobody().clean_text("jo-2, jo 20 and jo-20", False)[0] == "Self, [NAME] 20 and [NAME]-20"


@pytest.mark.parametrize("name", ["Team-2", "Rose-2", "In-2", "Ok-2", "Mr-2", "K-2", "2-May", "Jo-2", "Covid-19", "Pick-Up-2"])
@pytest.mark.parametrize("text", ["team 20", "rose-20", "in 20 minutes", "ok 20", "mr 20", "k-20", "12 may", "jo, jo 3, jo 12, banjo 20, 20 jo", "covid", "pick-up 20", "@jo_20"])
def test_other_words_and_numbers_stay_beside_a_name_with_a_dash_and_a_number(conn, nobody, name, text):
    _person(conn, name)
    a = nobody()
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text


@pytest.mark.parametrize("name", ["Will 2", "An 2", "May 2", "Tan 2", "2 Rose", "Chan Quorlen"])
@pytest.mark.parametrize("text", ["we will 20 times", "an 20 minute walk", "a tan, tan 3, tan 300", "by may 21", "12 rose bushes", "chan 20", "call @tan_20"])
def test_words_beside_a_number_stay(conn, nobody, name, text):
    _person(conn, name)
    a = nobody()
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text


def test_a_find_that_is_written_like_a_stand_in(conn, nobody):
    """A longer number is another one, and isn't taken apart."""
    a = nobody()
    for find in ("Person_1", "handle 2"):
        a.token_for("person", find, "presidio")
    a._names = None
    text = "Person_12, person 10 and Handle_24"
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    cleaned = a.clean_text("Person_1, PERSON_1 and Person_12", False)[0]
    assert cleaned.endswith(" and Person_12") and a.detokenise(cleaned) == "Person_1, Person_1 and Person_12"


@pytest.mark.parametrize("name,text,out", [
    ("Team_2", "team 20 people", "{} 20 people"), ("Team_2", "Team 2024", "{} 2024"), ("Team_2", "Team-20", "{}-20"), ("Team_2", "a team\n20 in all", "a {}\n20 in all"),
    ("2_Teams", "12 teams", "12 {}"), ("2_Teams", "in 2012-Teams", "in 2012-{}"),
    ("Team_2", "Team_2, team 2 and TEAM-2", "{0}, {0} and {0}"), ("Team_2", "team\u200b2", "{}"), ("Team_2", "Team_20", "{} 0"), ("Team_2", "team_2024", "{} 024"),
    ("2_Teams", "2 teams, 12_teams", "{0}, 1 {0}"), ("Team_2_Vex", "team 2 vex3", "{} 3"),
    ("Team 2", "team 20, team 2", "{0} 20, {0}"), ("Team_2", "Team_\u200b20", "{} 0"),
])
def test_a_number_after_a_low_line(conn, nobody, name, text, out):
    """With another sign before it, a longer number is another one, and isn't taken apart (#656). The word alone is the
    contact's all the same."""
    pid = _person(conn, name)
    a = nobody()
    assert a.clean_text(text, False)[0] == out.format(a.person_token(pid))


@pytest.mark.parametrize("name,text", [
    ("Chan_2", "chan 20 people come"), ("Chan_2", "Chan 20"), ("Chan_2", "chan-20 wrote"), ("Will_2", "will 20 of us come"), ("2_June", "on 12 june"),
    ("Chan_2", "ask chan\u200b20")])
def test_a_longer_number_after_a_name_that_is_an_ordinary_word(conn, nobody, name, text):
    """Such a word is the contact's only with a capital, so the whole of it is found as before."""
    pid = _person(conn, name)
    a = nobody()
    cleaned = a.clean_text(text, False)[0]
    assert a.person_token(pid) in cleaned and "[NAME]" not in cleaned and not name_left(cleaned, [name])


@pytest.mark.parametrize("text", ["vexorra-20 wrote", "@vexorra-20", "Vexorra 20"])
@pytest.mark.parametrize("as_well", ["username", "nickname", "yours"])
def test_a_longer_number_where_the_username_or_the_nickname_is_the_same(conn, nobody, text, as_well):
    pid = _person(conn, "Vexorra_2", **({"username": "vexorra_2"} if as_well == "username" else {}))
    if as_well == "nickname":
        conn.execute("UPDATE persons SET nicknames = '{vexorra_2}' WHERE id = %s", (pid,))
    a = nobody()
    if as_well == "yours":
        a.c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"me": {"names": ["vexorra_2"]}}))
    assert re.fullmatch(r"@?\S+ 0( wrote)?", a.clean_text(text, False)[0])


@pytest.mark.parametrize("text,out", [
    ("vexorra-20", "{} 0"), ("@vexorra-20", "{} 0"), ("zorblie 20 now", "{} 0 now"), ("@pellix 20", "@{} 0"),
])
def test_a_longer_number_where_the_word_alone_isnt_known(conn, nobody, text, out):
    """A username, a saved find, and a name after an @: the whole of it is found as before, or nothing of it would be."""
    _person(conn, "Ana", username="vexorra_2")
    _person(conn, "Pellix_2")
    a = nobody()
    a.token_for("person", "Zorblie_2", "presidio")
    a._names = None
    cleaned = a.clean_text(text, False)[0]
    assert cleaned == out.format(an.TOKEN_RE.search(cleaned).group(0))


def test_a_contact_written_like_the_placeholder_holds_nothing_back():
    assert not name_left("an unknown user", ["unknown_user"]) and not name_left("Unknown User", ["unknown_user "])
    assert all(name_left(f"ask {form}", ["unknown_user"]) for form in ("unknown_user", "UNKNOWN-USER", "@unknown_user"))
    assert name_left("an unknown user", ["Unknown_User Vex", "unknown-user"])


@pytest.mark.parametrize("name", ["Do-A Lee", "do-a lee", "DO-A Lee"])
def test_a_part_of_everyday_words_counts_with_its_capitals(conn, nobody, name):
    pid = _person(conn, name)
    a = nobody()
    tok = a.person_token(pid)
    for text in ("Do A said", "met Do A, ok", "Do\u00a0A", "Do  A", "Do_A", "do-a", "met Do\u2011A", "met Do A, é", nfd("é Do A")):
        assert a.known_left(text), text
        assert not a.known_left(a.clean_text(text, False)[0]) and tok in a.clean_text(text, False)[0], text
    for text in ("do a", "Do a favour", "so do a flip", "to do\na list", "Do Able", "UnDo A"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text


def test_such_a_part_beside_a_low_line(conn, nobody):
    pid = _person(conn, "So-7_Kimmo")
    a = nobody()
    assert a.clean_text("so-7, So\u20117, met So 7, so 7", False)[0] == "{0}, {0}, met {0}, so 7".format(a.person_token(pid))


def test_a_capital_that_says_nothing(conn, nobody):
    pid, _other = _person(conn, "So-I Kimmo"), _person(conn, "A-12 Vexlo")
    a = nobody()
    tok = a.person_token(pid)
    for text in ("So I went", "ok. So I went", "and so I went", "A 12 year old", "[Day 3 Sun 18:00] Self: So I went", "ok\nSo I went"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert a.clean_text("I met So I there, so-i", False)[0] == f"I met {tok} there, {tok}"
    assert a.known_left("we met A 12 there")


def test_a_nickname_that_only_looks_like_the_placeholder(conn, nobody):
    pid, other = _person(conn, "Pellix", nicknames=["Unknown\u00a0Vexlor"]), _person(conn, "Unknown\u3164Quorl")
    _person(conn, "Unknown\u00a0Tovi")
    a = nobody()
    assert a.clean_text("Unknown\u00a0Vexlor, unknown\u3164quorl, unknown tovi", False)[0] == \
        f"{a.person_token(pid)}, {a.person_token(other)}, unknown tovi"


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


# ---------- every sign on the list ----------

def test_every_space_and_dash_is_on_the_list():
    every = {ch for ch in map(chr, range(sys.maxunicode + 1)) if unicodedata.category(ch) in ("Zs", "Zl", "Zp", "Pd", "Pc") or ch.isspace()}
    assert every <= set(EVERY_SIGN) and len(EVERY_SIGN) == len(set(EVERY_SIGN))
    for sign in EVERY_SIGN:  # no letter of a word, but for the fillers of Hangul, which show as a blank
        assert not sign.isalnum() or "FILLER" in unicodedata.name(sign), ascii(sign)
    text = "".join(EVERY_SIGN)
    assert all(len(read) == len(text) for read in (an.signs_read(text), an.readings(text)[an.AS_IT_IS]))


@pytest.mark.parametrize("stored", ["Rose Hill", "Rose-Hill", "Rose_Hill"])
def test_every_sign_in_a_text(conn, nobody, stored):
    pid = _person(conn, stored)
    a = nobody()
    tok = a.person_token(pid)
    said, wanted = {}, {}
    for sign in EVERY_SIGN:
        for run in (sign, f" {sign}", f"{sign}-{sign}"):
            text = f"ok rose{run}hill ok"
            assert a.known_left(text) and name_left(text, [stored]), ascii(run)
            said[ascii(run)] = text
            wanted[ascii(run)] = "ok {0}{1}{0} ok".format(tok, run) if "\n" in run else f"ok {tok} ok"
    assert a.pseudonymise(said, "mcp:summaries", every_check=True).payload == wanted
    for cleaned in wanted.values():
        assert not a.known_left(cleaned) and not name_left(cleaned, [stored])


@pytest.mark.parametrize("sign", EVERY_SIGN, ids=ascii)
def test_every_sign_in_a_stored_name(sign):
    unseen = sign in an._BLANK
    for name in (f"Rose{sign}Hill", f"{sign}Rose{sign} Hill" if unseen else f"Rose{sign} Hill"):
        for text in ("rose hill", "ROSE-HILL", "rose_hill", f"rose{sign}hill"):
            assert name_left(f"ok{sign}{text}{sign}ok", [name]), (ascii(name), ascii(text))
    assert not name_left("rose or hill", [f"Rose{sign}Hill"])


def test_every_sign_in_what_the_app_knows(conn, nobody):
    ids = [_person(conn, "Mira\u2011Jo Orvex", nicknames=["Sunny\u2013Day", "\u2060Zubby\u200b"]), _person(conn, "Quorl\u00a0Vexley"),
           _person(conn, "Pellix", username="call_me")]
    a = nobody()
    find = a.token_for("person", "Tovi\u202fQuill", "presidio")
    a._names = None
    mira, quorl, user = map(a.person_token, ids)
    assert a.clean_text("mira jo orvex, mira\u2014jo; sunny day; zubby; vexley; tovi-quill", False)[0] == \
        f"{mira}, {mira}; {mira}; {mira}; {quorl}; {find}"
    assert a.token_for("person", "Tovi\u00a0Quill", "presidio") == find
    # A username goes on being read without a space in it
    assert a.clean_text("call\u2011me, call\u2060_me, call me, call\u00a0me", False)[0] == f"{user}, {user}, call me, call\u00a0me"


@pytest.mark.parametrize("name", ["\u3164", "\u2060\u200b", "\u2800 \u3164"])
def test_a_name_that_shows_nothing_is_none(conn, nobody, name):
    _person(conn, name, nicknames=[name])
    a = nobody()
    text = f"ok ok-ok\n\n{name} ok"
    assert not a.known_left(text) and not name_left(text, [name]) and a.clean_text(text, False)[0] == text


def test_a_line_break_in_a_name_leaves_one_label_for_each_speaker(conn, nobody):
    a_name = _person(conn, "7\u2029민준")
    a = nobody()
    text = "[Day 3 Sun 18:00] 7\u2029민준: ok\n[Day 3 Sun 18:01] Self: hi"
    cleaned = a.clean_text(text, False)[0]
    assert cleaned == text.replace("7\u2029민준", a.person_token(a_name)) and an.structure_kept(text, cleaned)


def test_a_name_on_two_lines_leaves_the_lines(conn, nobody):
    pid = _person(conn, "Will May Orvex")
    a = nobody()
    tok = a.person_token(pid)
    assert a.clean_text("- will\n- may\r\n\r\nok will may\norvex", False)[0] == f"- {tok}\n- {tok}\r\n\r\nok {tok}\n{tok}"


def test_an_answer_of_the_extra_check_with_other_signs(conn, keys, monkeypatch, gate_open):  # noqa: F811
    a = _anon(conn, monkeypatch, presidio=(), model=(), sweep=("Pellix Quorl", "Zub-Vexlo"))
    a._sweep_finds = lambda text: [{"text": "Pellix Quorl", "kind": "person"}, {"text": "Zub-Vexlo", "kind": "person"}]
    out = a.clean_text("Pellix\u00a0Quorl, Zub\u2011Vexlo, Zub Vexlo, Pellix\nQuorl", True)[0]
    one, two = out.split(", ")[:2]
    assert "Pellix" not in out and "Zub\u2011" not in out and out.count("\n") == 1 and one != two


def test_a_quote_with_other_signs_is_still_in_the_message(conn, nobody):
    _person(conn, "Rose Hill")
    a = nobody()
    for sign in EVERY_SIGN:
        if sign == "_" or sign in an._SIGNS["_"] + "\u115f\u1160\u3164\uffa0":
            continue
        cleaned = a.clean_text(f"so rose{sign}hill said well{sign}known things", False)[0]
        quote = an.signs_read(cleaned).replace("\xad", " ")
        assert _norm(quote) in _norm(cleaned), ascii(sign)


# ---------- a saved find in a later text ----------

FINDS = ["9123\u20134567", "9123\u20114567", "020\u20117946\u20110958", "4111\u20111111\u20111111\u20111111", "S123\u20114567", "Pellix\u2028Quorl",
         "Pellix\u2029Quorl", "Pellix\x85Quorl", "Pellix\x1cQuorl", "Grace\ufe0f", "Mark\u200b", "\u200bGrace", "Grace\u3164", "Pellix\u2011Quorl"]


@pytest.mark.parametrize("check", ["presidio", "model", "sweep"])
def test_a_saved_find_is_found_again_as_it_was_written(conn, keys, monkeypatch, gate_open, check):  # noqa: F811
    nothing = {"presidio": (), "model": (), "sweep": ()}
    for find in FINDS:
        conn.execute("DELETE FROM pseudonyms")
        conn.commit()
        text = f"ok ({find}) ok"
        first = _anon(conn, monkeypatch, **nothing | {check: (find,)}).clean_text(text, True)[0]
        later = _anon(conn, monkeypatch, **nothing)
        assert later.known_left(text), ascii(find)
        again = later.clean_text(text, False)[0]
        assert not later.known_left(again) and not set(find.split()) & set(again.split()), ascii(find)
        tok = an.TOKEN_RE.search(first).group(0)
        assert again == f"ok ({tok}) ok"
        assert later.token_for("person", find, "presidio") == tok
        assert not later.known_left("grace, mark, 9123-4567, 9123 4567, Grace")
    assert later.clean_text("pellix quorl", False)[0] != "pellix quorl"


def test_a_find_that_is_not_saved_is_found_again_too(conn, keys, monkeypatch, gate_open):  # noqa: F811
    monkeypatch.setattr(an, "_PRESIDIO", {"engine": None})
    a = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), saves=False, name_detector=None)
    for find in FINDS:
        a.token_for("person", find, "presidio")
    a._names = None
    assert all(a.known_left(f"ok ({find}) ok") for find in FINDS) and not a.known_left("grace, mark, 9123-4567")


def test_a_find_of_everyday_words_with_another_sign_leaves_the_words(conn, nobody):
    a = nobody()
    will, inn, rose = (a.token_for("person", find, "presidio") for find in ("I\u2014Will", "In\u200bThe\u200bSky", "Rose\u2013Garden"))
    a._names = None
    for text in ("i will go", "I will go", "in the sky", "a rose garden", "I\nwill"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert a.clean_text("I\u2014Will, i-will, met I Will, @I\u2014Will; In\u200bThe\u200bSky, In The Sky; rose\u2014garden, Rose Garden", False)[0] == \
        f"{will}, {will}, met {will}, @{will}; {inn}, {inn}; {rose}, {rose}"


def test_such_a_find_counts_with_a_sign_that_is_no_space(conn, nobody):
    a = nobody()
    tok, two = a.token_for("person", "I\u2014Will", "presidio"), a.token_for("person", "sun_-the\u3000rose", "presidio")
    a._names = None
    for sign in (" \u2014 ", " - ", "\u2011\t", "\u200b\u00a0", "\u2060\u2028", "-", "_"):
        assert a.clean_text(f"ok i{sign}will, @i{sign}will, sun{sign}the rose", False)[0] == f"ok {tok}, @{tok}, {two}"
    # One such sign is enough where the find has several
    assert a.clean_text("sun the - rose, sun-the rose", False)[0] == f"{two}, {two}"
    for text in ("i will", "i  will", "i\u00a0will", "i\nwill", "sun the rose", "sun\u00a0the\nrose"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text


@pytest.mark.parametrize("find", ["Good\u00adman", "Free\u200bman", "Black\u2060well", "Grace\u200bPark"])
def test_a_name_of_two_everyday_words_is_found_as_one_word(conn, nobody, find):
    a = nobody()
    tok = a.token_for("person", find, "presidio")
    a._names = None
    name = "".join(filter(str.isalpha, find)).capitalize()
    for text in (name, name.lower(), name.upper(), find):
        assert a.known_left(f"met {text} today")
        assert a.clean_text(f"met {text} today", False)[0] == f"met {tok} today"


def test_a_find_with_a_dot_leaves_the_words_written_as_one(conn, nobody):
    a = nobody()
    for find in ("go.In", "to.Day", "in.To", "may.Be", "work.Out", "lunch.Will"):
        a.token_for("person", find, "presidio")
    a._names = None
    text = "today we go into town, maybe a workout, then lunch will be at noon"
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text


def test_such_a_find_with_a_space_in_it_counts_with_any_sign(conn, nobody):
    a = nobody()
    tok = a.token_for("person", "sun\u2028the\u3000-rose", "presidio")
    a._names = None
    for text in ("sun\u2028the\u3000-rose", "sun the rose", "SUN\u00a0the\u2014rose"):
        assert a.clean_text(f"ok {text}, @{text}x {text}", False)[0].count(tok) == 2


def test_a_find_that_can_be_a_name_is_found_with_any_sign(conn, nobody):
    a = nobody()
    finds = ("Grace\u2014Lee", "An\u2014Lee", "Rose\u2014Hope", "I-Will", "Pellix\u2014Will", "Hope-Garden\ufe0f")
    toks = [a.token_for("person", find, "presidio") for find in finds]
    a._names = None
    assert a.clean_text("grace lee, an lee, rose hope, i will, pellix will, hope garden", False)[0] == ", ".join(toks)
    tok = a.token_for("person", "Rose\u2014the\u2014Garden", "presidio")
    a._names = None
    assert a.clean_text("Rose the Garden, ROSE_THE_GARDEN, rose the garden", False)[0] == f"{tok}, {tok}, rose the garden"
    # One that the usual signs, or none, would make an everyday word is that find only as it is written
    tok = a.token_for("person", "gr\u00adace", "presidio")
    a._names = None
    assert a.clean_text("gr\u00adace, grace", False)[0] == f"{tok}, grace"


DOTTED = ["lunch.Will", "go.In", "today.The", "work.It", "I.Will", "dinner\u00b7plan", "home.Rose", "hope.Will", "ok.Sunday", "go-in.The", "lunch\u30fbwill"]


@pytest.mark.parametrize("saved_now", [True, False])
def test_a_find_of_everyday_words_with_a_dot_leaves_the_words(conn, keys, monkeypatch, gate_open, saved_now):  # noqa: F811
    if saved_now:
        first = _anon(conn, monkeypatch, presidio=(), model=tuple(DOTTED), sweep=())
        first.pseudonymise([f"ok {find} ok" for find in DOTTED], "local:test", sweep=False)
    a = _anon(conn, monkeypatch, presidio=(), model=(), sweep=())
    toks = {find: a.token_for("person", find, "presidio") for find in DOTTED}
    a._names = None
    for text in ("lunch will be at noon", "Lunch will be at noon", "go in today", "today the work", "work it out", "I will, i will", "our dinner plan",
                 "go home. Rose is here", "I hope will", "ok sunday", "lunch-will", "lunch. Will you"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    for find, tok in toks.items():
        assert a.clean_text(f"ok {find} ok, {find.upper()}", False)[0] == f"ok {tok} ok, {tok}"
    assert a.clean_text("go in.the", False)[0] == toks["go-in.The"]


def test_a_find_with_a_dot_that_can_be_a_name(conn, nobody):
    a = nobody()
    toks = [a.token_for("person", find, "presidio") for find in ("Pellix.Quorl", "Rose.Garden", "Grace.Lee", "Orvex.Will")]
    a._names = None
    assert a.clean_text("pellix quorl, Rose Garden, grace lee, orvex-will", False)[0] == ", ".join(toks)
    assert a.clean_text("a rose garden", False)[0] == "a rose garden"
    pid = _person(conn, "Rose Garden")  # one who has that name is found in any case
    a._names = None
    assert a.clean_text("rose garden, rose.garden", False)[0] == "{0}, {0}".format(a.person_token(pid))


# ---------- signs that don't show inside a word ----------

@pytest.mark.parametrize("sign", ["\u00ad", *an._SIGNS["\u00ad"]], ids=ascii)
def test_a_sign_that_does_not_show_inside_a_word(conn, nobody, sign):
    ids = [_person(conn, "Vexmar Quill", username="vex_quorl"), _person(conn, "김민준"), _person(conn, "Вера-Нель"), _person(conn, "美玲玲"),
           _person(conn, "Do-Aa Kim"), _person(conn, f"Pel{sign}lix")]
    a = nobody()
    find = a.token_for("person", "Toviq", "presidio")
    a._names = None
    vex, min_jun, vera, mei, doaa, pellix = map(a.person_token, ids)
    assert a.clean_text(f"민{sign}준이", False)[0] == f"{min_jun}이"
    said = {f"ok vex{sign}mar ok": f"ok {vex} ok", f"V{sign * 2}E{sign}XMAR{sign} Qu{sign}ill": vex, f"@vex{sign}_quo{sign}rl, zoé": f"{vex}, zoé",
            f"민{sign}준": min_jun, f"ве{sign}ра не{sign}ль": vera, f"美玲{sign}玲": mei, f"do a{sign}a": doaa, "pellix": pellix, f"p{sign}ellix": pellix,
            f"to{sign}viq": find, nfd(f"é vex{sign}mar"): f"é {vex}"}
    for text, out in said.items():
        cleaned = a.clean_text(text, False)[0]
        assert a.known_left(text) and cleaned.rstrip(sign) == out, ascii(text)
        assert not a.known_left(cleaned)
    assert name_left(f"ok ve{sign}xmar", ["Vexmar"]) and not name_left(f"ok ve{sign}xmarin", ["Vexmar"])
    assert not a.known_left(f"vex{sign}mart, a{sign}bout, tov{sign}i")


# ---------- a dot between the words of a name ----------

@pytest.mark.parametrize("dot", list(".\u00b7\u2022\u2024\u2027\u2219\u22c5\u30fb\uff0e\uff65"), ids=ascii)
def test_a_dot_between_the_words_of_a_name(conn, nobody, dot):
    ids = [_person(conn, "Rose Hill"), _person(conn, f"Pellix{dot}Quorl"), _person(conn, "Вера Нель"), _person(conn, "J. Orvex"), _person(conn, "マリア ヴェクス")]
    a = nobody()
    rose, pellix, vera, orvex, maria = map(a.person_token, ids)
    said = {f"ok rose{dot}hill ok": f"ok {rose} ok", f"Rose{dot}Hill": rose, "pellix quorl": pellix, f"PELLIX{dot}QUORL": pellix, f"вера{dot}нель": vera,
            f"j{dot}orvex": orvex, f"マリア{dot}ヴェクス": maria}
    for text, out in said.items():
        assert a.known_left(text) and a.clean_text(text, False)[0] == out, ascii(text)
    assert name_left(f"rose{dot}hill", ["Rose Hill"]) and name_left("rose hill", [f"Rose{dot}Hill"])


@pytest.mark.parametrize("name,text", [
    ("P. M. Quorn", "at 3 p.m. sharp, 3 pm"), ("A. M. Quorn", "at 9 a.m. or 9.30 A.M"), ("E. G. Quorn", "some, e.g. these"), ("I. E. Quorn", "i.e. now"),
    ("D. H. Quorn", "d.h. heute"), ("E G Quorn", "some, e.g. these"), ("S. Will", "it's will"), ("M. Rose", "I'm Rose"), ("The.One", "the one"),
])
def test_initials_leave_everyday_text(conn, nobody, name, text):
    pid = _person(conn, name)
    a = nobody()
    if name != "M. Rose":  # "Rose" goes on its own there
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert not name_left(text, [name])
    tok = a.person_token(pid)
    for form in (name, name.upper(), name.replace(". ", "."), name.replace(". ", ".\u00a0")):
        assert name_left(f"ok {form}", [name]) and a.clean_text(f"ok {form}, ok", False)[0] == f"ok {tok}, ok"


def test_initials_are_found_as_before(conn, nobody):
    pid, other = _person(conn, "P. M. Quorn"), _person(conn, "E G Vexlo")
    a = nobody()
    tok, tok2 = a.person_token(pid), a.person_token(other)
    assert a.clean_text("P. M., p. m. said; Quorn, m. quorn; E G, e-g", False)[0] == f"{tok}, {tok} said; {tok}, {tok}; {tok2}, {tok2}"


@pytest.mark.parametrize("name", ["Pellix.Quorl", "Pellix\u30fbQuorl"])
def test_a_dot_in_a_name_is_no_end_of_a_sentence(conn, nobody, name):
    tok = nobody().person_token(_person(conn, name))
    a = nobody()
    find = a.token_for("person", "Vexmar.Rose", "presidio")
    a._names = None
    assert a.clean_text("ask pellix. Quorl is here", False)[0] == f"ask {tok}. {tok} is here"  # each part, not the two as one
    text = "ask Vexmar. Rose is here"
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    _person(conn, "Rose")
    a._names = None
    out = a.clean_text("Vexmar.Rose, vexmar rose; ask Vexmar. Rose is here", False)[0]
    assert out.startswith(f"{find}, {find}; ask Vexmar. Person_") and "Rose" not in out


@pytest.mark.parametrize("stored,like", [
    ("Rose.Hill", "Rose Hill"), ("Mei.Ling.Tan", "Mei Ling Tan"), ("Zor\u00b7Vexley", "Zor Vexley"), ("Vex_Quell.Zorbin", "Vex Quell Zorbin"),
    ("Zoë.Valen", "Zoë Valen"), ("マイケル\u30fbジャクソン", "マイケル ジャクソン"), ("김.민준", "김 민준"), ("Dr.Vexley", "Dr Vexley"),
])
def test_the_words_of_a_name_that_is_stored_with_a_dot(conn, nobody, stored, like):
    """Each is found alone, as of the name that has spaces there."""
    texts = [t for w in (*like.split(), *(" ".join(like.split()[i:i + 2]) for i in range(2))) for t in (f"ok {w}, ok", f"ok {w.lower()} ok")]
    pid = _person(conn, like)
    a = nobody()
    expected = [a.clean_text(t, False)[0] for t in texts]
    assert sum(a.person_token(pid) in t for t in expected) > 1
    conn.execute("UPDATE persons SET display_name = %s", (stored,))
    a = nobody()
    assert [a.clean_text(t, False)[0] for t in texts] == expected
    assert [a.known_left(t) for t in texts] == [t != e for t, e in zip(texts, expected)]


@pytest.mark.parametrize("name,text", [
    ("vexorra.com", "a dot com, vexorra"), ("www.vexorra.dev", "www, dev"), ("rose@vexorra.dev", "rose dev"), ("lunch.Do", "lunch, Do it"),
    ("P.M. Quorlen", "such an M. at 5"), ("Mei.S.Long", "mei s, the s long"), ("Unknown.Quorlen", "unknown, quorlen"),
])
def test_what_a_dot_doesnt_part(conn, nobody, name, text):
    """An address, everyday words, and an initial from what is beside it."""
    tok = nobody().person_token(_person(conn, name))
    a = nobody()
    assert a.clean_text(text, False)[0] == (f"{tok} s, the s {tok}" if name == "Mei.S.Long" else text)
    assert a.clean_text(f"ok {name} ok", False)[0] == f"ok {tok} ok"


def test_a_dot_that_ends_a_sentence_or_is_in_a_number(conn, nobody):
    _person(conn, "Pellix", nicknames=["Rose Hill", "Block 12", "A.I", "Vex 3 5"], username="call_me")
    a = nobody()
    for text in ("a rose. Hill walks", "rose .. hill", "block.12", "such a. I went", "a i", "vex 3.5"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert not a.known_left("call.me")
    assert a.known_left("the A.I said")


# ---------- the patterns and the towns ----------

@pytest.fixture()
def region(nobody):
    a = nobody()
    a.loc = an.locale(("sg",))
    return a


@pytest.mark.parametrize("sign", an._SIGNS["-"], ids=ascii)
def test_every_dash_in_a_number(region, sign):
    for text, out in {f"ok 9123{sign}4567 ok": "ok [PHONE] ok", f"+44{sign}20{sign}7946{sign}0958": "[PHONE]", f"at #12{sign}345": "at [ADDRESS]",
                      f"on 12{sign}05{sign}2024": "on [DATE]", f"ana{sign}vex@vexmail.example": "[EMAIL]", f"vex{sign}quorl.com": "[URL]"}.items():
        assert region.clean_text(text, False)[0] == out, ascii(text)
    for text in (f"2020{sign}2024", f"10{sign}12 people", f"3{sign}4"):
        assert region.clean_text(text, False)[0] == text


@pytest.mark.parametrize("text,out", [
    ("\uff19\uff11\uff12\uff13\uff14\uff15\uff16\uff17", "[PHONE]"), ("\uff0b44 20 7946 0958", "[PHONE]"), ("91\u200b23\u00ad4567", "[PHONE]"),
    ("a\u200bna\uff20vexmail.example", "[EMAIL]"), ("https\uff1a\uff0f\uff0fvex.example", "[URL]"), ("S1234\u20605 67D", "S1234\u20605 67D"),
    ("S1234\u2060567D", "[ID]"), ("56\u200b0123", "[POSTCODE]"), ("12\u2044 05", "12\u2044 05"), ("12\u204405\u20442024", "[DATE]"),
    ("Person_002\u2011Person_003", "Person_002\u2011Person_003"), ("Self\u20119123\u20114567", "Self\u2011[PHONE]"),
    ("[Day 3 Sun 18:00] Self: 9123\u20134567", "[Day 3 Sun 18:00] Self: [PHONE]"),
])
def test_signs_that_a_pattern_does_not_have(region, text, out):
    assert region.clean_text(text, False)[0] == out


def test_a_town_with_other_signs(conn, region):
    out = region.clean_text("toa payoh, Toa-Payoh, TOA_PAYOH, toa\u2011payoh, Toa\u200bPayoh, toa  payoh; bis\u200bhan, \uff3fBishan", False)[0]
    first, second = out.split("; ")
    second = second.replace("\uff3f ", "").replace("\uff3f", "")
    assert len(set(first.split(", "))) == 1 and len(set(second.split(", "))) == 1 and len(set(an.TOKEN_RE.findall(out))) == 2
    assert region.clean_text("east.coast, toapayoh", False)[0] == "east.coast, toapayoh"


def test_a_town_that_another_check_finds_too_is_saved_as_a_town(conn, keys, monkeypatch, gate_open):  # noqa: F811
    a = _anon(conn, monkeypatch, presidio=("Toa-Payoh", "Toa-Payoh Vexpark"), model=("Toa-Payoh",), sweep=())
    a.loc = an.locale(("sg",))
    out = a.clean_text("in Toa-Payoh, toa payoh; Toa-Payoh Vexpark", False)[0]
    assert "Vexpark" not in out and conn.execute("SELECT count(*) FROM pseudonyms WHERE source = 'town'").fetchone()[0] == 1
    assert len(set(out.split(";")[0].removeprefix("in ").split(", "))) == 1


# ---------- of two people, the one whose name is written so ----------

def test_a_name_written_as_one_of_two_people_have_it(conn, nobody):
    ids = [_person(conn, "Ana Hill"), _person(conn, "Ana-Hill"), _person(conn, "Zub", username="ana_hill")]
    a = nobody()
    spaced, joined, user = map(a.person_token, ids)
    for form in (str, nfd):
        assert a.clean_text(form("Ana Hill, ANA-HILL, ana_hill, @ana_hill, ana - hill, é"), False)[0] == \
            f"{spaced}, {joined}, {user}, {user}, {spaced}, é"


@pytest.mark.parametrize("kind,names,text", [
    ("name", ("Ana Hill", "Ana-Hill"), "ana - hill"), ("username", ("Ana_Hill", "ana_hill"), "ana_Hill"),
    ("find", ("Quorlen Tibb", "Quorlen-Tibb"), "quorlen - tibb"),
])
def test_the_stand_in_stays_when_the_rows_are_stored_in_another_order(conn, nobody, kind, names, text):
    """Postgres gives rows back in the order that they are stored, which a change to one of them can turn round."""
    a = nobody()
    if kind == "find":
        first = [a.token_for("person", name, "presidio") for name in names][0]
        rows = "UPDATE pseudonyms SET source = source WHERE id = %s", "SELECT id FROM pseudonyms WHERE source = 'presidio' ORDER BY id"
    elif kind == "username":
        people = [_person(conn, name, username=user) for name, user in zip(("Pellix", "Vexmar"), names, strict=True)]
        first = [a.person_token(pid) for pid in people][0]
        rows = "UPDATE handles SET username = username WHERE id = %s", "SELECT id FROM handles WHERE username IS NOT NULL ORDER BY id"
    else:
        first = [a.person_token(_person(conn, name)) for name in names][0]
        rows = "UPDATE persons SET tracked = tracked WHERE id = %s", "SELECT id FROM persons ORDER BY id"
    change, ids = rows[0], [row_id for row_id, in conn.execute(rows[1]).fetchall()]
    assert nobody().clean_text(text, False)[0] == first
    for _ in range(3):
        for row_id in ids:
            conn.execute(change, (row_id,))
            assert nobody().clean_text(text, False)[0] == first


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
    ("ok <PELLIX> KIPP ok", "PELLIX> KIPP", "ok <[NAME]> [NAME] ok"),
    ("<PELLIX>", "<PELLIX>", "<[NAME]>"),
    ("PELLIX\nKIPP ok", "PELLIX\nKIPP", "[NAME]\n[NAME] ok"),
    ("PELLIX\r\n\r\nKIPP ok", "PELLIX\r\n\r\nKIPP", "[NAME]\r\n\r\n[NAME] ok"),
    ("PELLIX: KIPP", "PELLIX: KIPP", "[NAME]: [NAME]"),
    ("KIPP sent <photo> ok", "KIPP sent <photo>", "[NAME] <photo> ok"),
    ("<voice_message> KIPP", "<voice_message> KIPP", "<voice_message> [NAME]"),
    ("[Day 3 Sun 18:00] KIPP ok", "[Day 3 Sun 18:00] KIPP", "[Day 3 Sun 18:00] [NAME] ok"),
    ("[Day 3 Sun 18:00] KIPP ok", "Sun 18:00] KIPP", "[Day 3 Sun 18:00] [NAME] ok"),
    ("PELLIX\n[Day 3 Sun 18:00] KIPP ok", "PELLIX\n[Day 3 Sun 18:00] KIPP", "[NAME]\n[Day 3 Sun 18:00] [NAME] ok"),
    ("[Person_902] KIPP ok", "[Person_902] KIPP", "[Person_902] [NAME] ok"),
    ("[Person_902] KIPP ok", "902] KIPP", "[Person_902] [NAME] ok"),
    ("[Self] KIPP ok", "[Self] KIPP", "[Self] [NAME] ok"),
    ("PELLIX [NAME_1] KIPP ok", "PELLIX [NAME_1] KIPP", "[NAME] [NAME_1] [NAME] ok"),
    ("Person_902 KIPP, Self", "Person_902 KIPP, Self", "Person_902 [NAME], Self"),
    ("Person_902's KIPP ok", "Person_902's KIPP", "Person_902's [NAME] ok"),
    ("Person_902 and the Self", "Person_902 and the Self", "Person_902 and the Self"),
])
def test_a_find_that_reaches_past_a_bracket(conn, keys, monkeypatch, gate_open, check, text, find, out):  # noqa: F811
    a = _anon(conn, monkeypatch, **{"presidio": (), "model": (), "sweep": (), check: (find,)})
    assert a.clean_text(text, True)[0] == out
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE source <> 'town'").fetchone()[0] == 0  # none is saved


@pytest.mark.parametrize("check", ["presidio", "model", "sweep"])
def test_a_part_that_is_a_find_itself_has_its_own_stand_in(conn, keys, monkeypatch, gate_open, check):  # noqa: F811
    _person(conn, "Vexmar Quill")
    a = _anon(conn, monkeypatch, **{"presidio": (), "model": (), "sweep": (), check: ("Pellix\nok", "Pellix", "Quill: Zubb", "Tovi> Kipp")})
    vex = a.clean_text("Vexmar", False)[0]
    out = a.pseudonymise(["Pellix\nok then Pellix said", "Tovi> Kipp", "Quill: Zubb"], "local:test", sweep=True).payload
    pellix = an.TOKEN_RE.search(out[0]).group(0)
    beside = "Zubb" if check == "sweep" else "[NAME]"  # the extra check is shown the stand-in, and finds nothing with it
    assert out == [f"{pellix}\nok then {pellix} said", "[NAME]> [NAME]", f"{vex}: {beside}"]
    assert _anon(conn, monkeypatch, (), (), ()).clean_text("Pellix", False)[0] == pellix


def test_a_part_that_another_text_has_as_a_find(conn, keys, monkeypatch, gate_open):  # noqa: F811
    a = _anon(conn, monkeypatch, presidio=(), model=(), sweep=())
    a.name_detector = Finds("Pellix\nok")
    ask = a.name_detector.find
    a.name_detector.find = lambda texts: [[(0, 6, 0.9)] if t == "Pellix came" else ask([t])[0] for t in texts]
    one, two = a.pseudonymise(["Pellix\nok", "Pellix came"], "local:test", sweep=False).payload
    assert two == one.replace("\nok", " came") and an._STAND_IN.match(two)


@pytest.mark.parametrize("check", ["presidio", "model", "sweep"])
@pytest.mark.parametrize("who", ["Unknown 12345", "Unknown user12345", "Unknown"])
def test_a_sender_without_a_name_keeps_the_label(conn, keys, monkeypatch, gate_open, check, who):  # noqa: F811
    text = f"[Day 3 Sun 18:00] {who}: the\n[Day 3 Sun 18:01] {who}: KIPP"
    a = _anon(conn, monkeypatch, **{"presidio": (), "model": (), "sweep": (), check: (f"{who}: the", f"{who}: KIPP")})
    out = a.clean_text(text, True)[0]
    assert out == text.replace("KIPP", "[NAME]") and an.structure_kept(text, out)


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

@pytest.mark.parametrize("name", ["Ana - Hill", "- Hill", "Hill -", "Ana -- - Hill", "- -", "Ana\u200bHill", "Ana Hill", "A.Hill", "Al.Hill"])
def test_a_long_row_of_signs_takes_no_longer(name):
    start = time.perf_counter()
    for row in ("-" * 60_000, " " * 60_000, "- " * 30_000, "_-" * 30_000, "\u200b" * 60_000, "\n" * 60_000, "\u2013\u00a0" * 30_000, "." * 60_000, "\u200b." * 30_000,
                "".join(EVERY_SIGN) * 400):
        assert len(an.as_stored(row + "x" + row)) < 130_000
        for text in (f"hill, ana{row}x", f"hill ana {row}hil"):
            list(an.name_finder(name).find(an.readings(text)))
    assert not name_left("Person_002 " * 20_000, ["Person"])
    assert time.perf_counter() - start < 5
    assert name_left("Ana" + "-" * 60_000 + "Hill", ["Ana - Hill"])


@pytest.mark.parametrize("part", ["[", "]", "<", ">", "[]", "_", "\n", ": ", " \n", "[A_B] ", "KIPP> ", "Sun 18:00] ", "[Self] ", "-\u200b", "So I ", "a\u200bn", "9\u2013", "An.", "\uff0d\uff11"])
def test_a_long_find_and_many_everyday_words_take_no_longer(conn, nobody, part):
    _person(conn, "So-I Kimmo", nicknames=["Ana - Hill"])
    a, text = nobody(), "KIPP " + part * (60_000 // len(part)) + "KIPP"
    a._known_names()
    start = time.perf_counter()
    an._around_structure(text, 0, len(text), [m.span() for m in an.TOKEN_RE.finditer(text)])
    an.re.search(an._any_stand_in(text[:an.SWEEP_CHARS]), an.signs_read(text))  # an answer quotes no more than was read
    a.known_left(text)
    a._fixed_spans(text)
    name_left(text, ["Ana - Hill"])
    assert time.perf_counter() - start < 15  # a second or less, but for CI, where coverage makes it ten times that


@pytest.mark.parametrize("text,finds", [("So I met So I ", ()), ("rose\nhill\n", ()), ("KIPP\nPELLIX ok ", ("KIPP\nPELLIX",))])
def test_many_names_in_a_text_take_no_longer(conn, keys, monkeypatch, gate_open, text, finds):  # noqa: F811
    _person(conn, "So-I Kimmo"), _person(conn, "Rose Hill")
    a = _anon(conn, monkeypatch, presidio=(), model=finds, sweep=())
    a._known_names()
    start = time.perf_counter()
    cleaned = a.clean_text(text * 6000, False)[0]
    assert time.perf_counter() - start < 10 and cleaned != text * 6000  # half a second or less, but for CI


@pytest.mark.parametrize("text", ["Yishun Vorpexa ", "Moon. ", "Moon ", "S3 (Moon: ", "Person_001 Vorpexa ", "Vor\u200bpex ", "Zorbina Vorpex ", "Vorpe\u0301x "])
def test_many_capitalised_words_in_a_text_take_no_longer(conn, keys, monkeypatch, gate_open, text):  # noqa: F811
    a = _anon(conn, monkeypatch, presidio=(), model=("Zorbina",), sweep=())
    a.loc = an.locale(("sg",))
    start = time.perf_counter()
    a.clean_text(text * 9000, False, caps=True)
    assert time.perf_counter() - start < 15  # a second or so, but for CI


SAME_START = " ".join("A" + "a" * n for n in range(2, 87))


@pytest.mark.parametrize("payload", [SAME_START + " " + "a" * 200_000, [SAME_START, *["b" + "a" * (3_900 + n) for n in range(50)]]])
def test_many_words_that_start_the_same_take_no_longer(nobody, payload):
    a = nobody()
    start = time.perf_counter()
    assert "a" * 3_000 in str(a.pseudonymise(payload, "mcp:test", every_check=True).payload)
    assert time.perf_counter() - start < 6  # half a second or less, but for CI


@pytest.mark.parametrize("words,text", [
    (["a" * n for n in range(3, 440)], "b" + "a" * 100_000), (["a" * n for n in range(3, 440)], "aaa aaab " * 11_000),
    (["ก" * n + "ข" for n in range(2, 440)], "ก" * 100_000), (["ก" * n + "a" for n in range(2, 440)], "ก" * 100_000)])
def test_words_that_start_the_same_are_found_again_as_fast(words, text):
    start = time.perf_counter()
    assert len(an.WordsAgain(words).find(text)) == text.count("aaa ")
    assert time.perf_counter() - start < 5  # half a second or less, but for CI


def test_many_different_words_take_no_longer():
    letters = "bcdfghklmnprstvw"
    words = ["vor" + "".join(x) for x in itertools.product(letters, repeat=4)]
    start = time.perf_counter()
    assert len(an.WordsAgain(words).find(" ".join(words))) == len(words) == 65_536
    assert time.perf_counter() - start < 10


# ---------- what makes it fast finds the same ----------

def test_words_are_found_again_as_the_pattern_finds_them():
    rnd = random.Random(7)
    letters, unspaced, others = "abAéÉяЯюİiıIſsSßẞKkσςΣµμﬁªιΙᾳȺⱥ\u0345", "和กคุ민가さー", "_3 @#/-\u0301.\u200b'"
    found = longer = 0
    for _ in range(150):
        words = {"".join(rnd.choices(kind, k=rnd.randint(3, 5))).lower() for kind in rnd.choices((letters, letters, unspaced), k=rnd.randint(1, 5))}
        words = {w for x in words for w in re.findall(f"(?:{an._LETTER}|\u0345)+|[{an._UNSPACED}]+", x) if len(w) > 2}
        if rnd.random() < 0.3:
            words = {*map(nfd, words)}
        words = sorted(words)
        pattern = re.compile(an.whole_words(words, not_after="@#/", digits=False), re.IGNORECASE)
        again = an.WordsAgain(words)
        for _ in range(40):
            text = "".join(rnd.choice([str, str.upper, str.title])(rnd.choice([*words, *letters, *unspaced, *others])) + rnd.choice(["", *others])
                           for _ in range(6))
            got, want = again.find(text), [m.span() for m in pattern.finditer(text)]
            if got != want:  # only where the pattern takes a shorter word
                assert {i for s, e in want for i in range(s, e)} < {i for s, e in got for i in range(s, e)}, (words, text)
                longer += 1
            found += len(got)
    assert found > 1000 and longer < 10


def test_the_longest_word_is_found_where_their_first_letters_are_of_two_kinds():
    assert an.WordsAgain(["\u03b9\u0399\u03b9a", "\u0345\u0345\u03b9a\u0345\u0345"]).find("\u0345\u0345\u03b9a\u0345\u0345_") == [(0, 6)]


def test_a_word_is_found_again_beside_a_sign_that_stands_for_its_first_letter(nobody):
    assert nobody().clean_text("\u0399vorpex ok\u0345vorpex", False, caps=True)[0] == "[NAME] ok[NAME]"


def test_places_are_told_as_by_looking_at_each():
    rnd = random.Random(7)
    for _ in range(1500):
        spans = [(s, s + rnd.randint(1, 5)) for s in rnd.choices(range(9), k=rnd.randint(0, 5))]
        places = an.Places(spans)
        for s, e in itertools.combinations(range(14), 2):
            over = [x for x in spans if s < x[1] and e > x[0]]
            around = [x for x in over if x[0] <= s and e <= x[1]]
            assert places.over(s, e) == bool(over) and places.around(s, e) == bool(around)
            assert places.another_over(s, e) == any(x != (s, e) for x in over)
            assert (s, e) not in spans or places.another_around(s, e) == any(x != (s, e) for x in around)
            assert places.part_of(s, e) == any(x not in around for x in over)
            assert places.within(s, e) == sorted({x for x in over if s <= x[0] and x[1] <= e})


@pytest.mark.parametrize("text,first", [
    ("^Moon", True), ("ok. ^Moon", True), ("ok ^Moon", False), ("Dr. ^Moon", False), ("ok\n- ^Moon", True), ("S3 (with Self): ^Moon", True), ("S3 ^Moon", True),
    ("S3 ok ^Moon", False), ("S3 (with ^Moon", False), ("ok S3 ^Moon", False), ("[Day 3 Sun 18:00] KIPP: ^Moon", True), ("[Day 3 Sun 18:00] KIPP: ok: ^Moon", False),
    ("ok\n[Day 3 Sun 18:00] KIPP: ^Moon\nok", True), ("ok: ^Moon", False), ("ok_ ^Moon", False)])
def test_what_is_first_in_a_sentence(text, first):
    assert an.starts_sentence(text.replace("^", ""), text.index("^")) is first


# ---------- a name that nobody knows, with a sign in it that doesn't show ----------

@pytest.mark.parametrize("sign", ["\u200b", "\xad", "\u2060\u200d"])
@pytest.mark.parametrize("name", ["Vorpex", "Zoëlark", "Юлиава", "Carmenza", "Vorpexley"])
def test_a_word_with_a_capital_goes_whole(conn, nobody, sign, name):
    hidden = name[:3] + sign + name[3:6] + (sign + name[6:] if name[6:] else "")
    a = nobody()
    for form in (hidden, nfd(hidden)):
        text = f"ok {form}, and {form.lower()}"
        assert a.clean_text(text, False, True)[0] == "ok [NAME], and [NAME]"
        a.new_request()
        out = a.pseudonymise(text, "local:test", caps=True, numbered=True)
        assert out.payload == "ok [NAME_1], and [NAME_1]" and out.put_back(out.payload) == an.composed(f"ok {form}, and {form}")
        a.new_request()
    assert a.clean_text(f"{name} and {hidden.lower()}", False, True)[0] == "[NAME] and [NAME]"


def test_a_part_that_went_before_goes_too(conn, nobody):
    """A sign in it can also be all that parts two names."""
    assert nobody().clean_text("met Zorbin\u200bVexley, zorbin and vexley", False, True)[0] == "met [NAME], [NAME] and [NAME]"
    assert nobody().clean_text("the Mark\u200bet, mark", False, True)[0] == "the [NAME]\u200bet, mark"  # "market"


@pytest.mark.parametrize("text", ["any\xadthing else", "Some\xadthing else", "foot\u200bball", "می\u200cخواهم", "क्\u200dष", "To\u200bday", "a \u200bthing"])
def test_ordinary_words_with_such_a_sign_stay(conn, nobody, text):
    assert nobody().clean_text(text, False, True)[0] == text


@pytest.mark.parametrize("check", ["presidio", "model", "sweep"])
def test_a_find_in_the_clean_spelling_is_one_with_such_a_sign_too(conn, keys, monkeypatch, gate_open, check):  # noqa: F811
    finds = {**dict.fromkeys(("presidio", "model", "sweep"), ()), check: ("vorpex",)}
    for text in ("ask vorpex or vor\u200bpex", "ask vor\xadpex"):
        cleaned = _anon(conn, monkeypatch, **finds).clean_text(text, True)[0]
        assert "pex" not in cleaned and "vor" not in cleaned and len(set(an.TOKEN_RE.findall(cleaned))) == 1, cleaned


def test_what_is_joined_to_a_name_goes_with_it(conn, nobody):
    pid = _person(conn, "Pellix")
    a = nobody()
    tok = a.person_token(pid)
    a.token_for("person", "Vexor", "presidio")
    a._names = None
    assert a.clean_text("Pellix\u200bvarn, zor\xadpellix\xadvarn", False)[0] == f"{tok}\u200b[NAME], [NAME]\xad{tok}\xad[NAME]"
    assert a.clean_text("vexor\u200bquil", False)[0].endswith("\u200b[NAME]")
    assert a.clean_text("pellix\u200bsaid, pellix\u200bSelf, pellix\u200bPerson_001", False)[0] == f"{tok}\u200bsaid, {tok}\u200bSelf, {tok}\u200bPerson_001"


def test_a_stand_in_beside_such_a_sign_stays_one(conn, nobody):
    out = nobody().clean_text("Person_001\u200bvarn, Self\u200bQuil, [NAME]\u200bvarn", False, True)[0]
    assert out == "Person_001\u200bvarn, Self\u200b[NAME], [NAME]\u200bvarn"


def test_a_find_around_a_number_is_saved(conn, keys, monkeypatch, gate_open):  # noqa: F811
    """The number goes by its pattern first, and the whole is found again, also where that pattern doesn't fit."""
    find = "30\u200b4567\u2013Quorlen"
    a = _anon(conn, monkeypatch, presidio=(), model=(), sweep=(find,))
    a.loc = an.locale(("sg",))
    tok = a.clean_text(f"call {find} ok", True)[0].split()[1]
    assert an.TOKEN_RE.fullmatch(tok) and tok.startswith("Person_")
    a = _anon(conn, monkeypatch, presidio=(), model=(), sweep=())
    a.loc = an.locale(("sg",))
    assert a.clean_text(f"9\u200b{find}", False)[0] == f"9\u200b{tok}"
