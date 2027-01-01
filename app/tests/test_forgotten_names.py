"""The name of someone you forgot, in other people's messages (#598): it is found by its hash and replaced like a stranger's,
also in small letters, and nothing says whose it was. Invented names. Those with conn need DATABASE_URL."""
import hashlib
import json
import random
import re
import unicodedata

import pytest
from cryptography.fernet import Fernet

from test_beside_other_scripts import Finds, Sweep, _anon, _person, needs_db
from test_id_key import keys  # noqa: F401  (fixture)

from tealeaves import config as cfg, db
from tealeaves.privacy import anonymiser as an, forget, forgotten_names as gone, id_key

KEY = b"k" * 32


def _gone(*names, nicknames=(), usernames=()):
    forms = set().union(*(gone.person_forms(n, nicknames, usernames, forgotten=True) for n in names))
    return gone.Forgotten(KEY, {gone.form_hash(KEY, f) for f in set().union(*map(gone._also, forms))})


def _forget(conn, name, **more):
    pid = _person(conn, name, **more)
    conn.commit()
    forget.forget(conn, pid)
    conn.commit()
    return pid


def _clean(a, text, **more):
    return a.clean_text(text, False, **more)[0]


def nfd(s):
    return unicodedata.normalize("NFD", s)


# ---------------------------------------------------------------- the finder

@pytest.mark.parametrize("text, found", [
    ("lunch with zorbina", ["zorbina"]), ("ZORBINA!", ["ZORBINA"]), ("zorbina's cat", ["zorbina"]), ("zorbina\u2019s", ["zorbina"]),
    ("zorbina3 and 3zorbina", ["zorbina", "zorbina"]), ("zorbina/kai", ["zorbina"]), ("(zorbina)", ["zorbina"]), ("@zorbina", ["@zorbina"]),
    ("zorbina_x", ["zorbina"]), ("和zorbina吃", ["zorbina"]), ("Иванzorbina", ["zorbina"]), ("zor\u200bbina came", ["zor\u200bbina"]),
    ("zorbina vexley", ["zorbina vexley"]), ("zorbina  vexley", ["zorbina  vexley"]), ("zorbina-vexley", ["zorbina-vexley"]),
    ("zorbina.vexley", ["zorbina.vexley"]), ("zorbina\u00a0vexley", ["zorbina\u00a0vexley"]), ("zorbina_vexley", ["zorbina_vexley"]),
    ("zorbina\nvexley", ["zorbina", "vexley"]), ("zorbina: vexley", ["zorbina", "vexley"]), ("zorbina, vexley", ["zorbina", "vexley"]),
    ("zorbinas", []), ("azorbina", []), ("zorb", []), ("", []), ("good morning", []),
])
def test_however_it_is_written(text, found):
    spans = _gone("Zorbina Vexley").spans(text)
    assert [text[s:e] for s, e in spans] == found


@pytest.mark.parametrize("name, text", [
    ("Mary-Quill", "mary quill came"), ("Mary-Quill", "mary\u2013quill"), ("Mary\u2013Quill", "mary-quill"), ("O'Zorb", "o\u2019zorb said"), ("O\u2019Zorb", "o'zorb said"),
    ("J.Z. Vexmar", "j.z. vexmar"), ("Zorbiné", nfd("zorbiné")), (nfd("Zorbiné"), "zorbiné"), ("김 민준", "김민준이 왔어"), ("김민준", "민준이가 왔어"), ("陈小明", "和小明去"),
    ("田中 ゆい", "今日はゆいと"), ("สมชาย", "เจอสมชายแล้ว"), ("प्रिया", "प्रिया आई"), ("Наташа Зорб", "наташа пришла"), ("Zorbel 小华", "zorbel 小华 came"), ("Team Zorb 20", "team zorb 20"),
])
def test_names_of_every_kind(name, text):
    assert _gone(name).spans(an.composed(text)), text


def test_nicknames_and_usernames():
    there = _gone("Ann Example", nicknames=["Big Zorb"], usernames=["@zorb_99"])
    assert there.spans("big zorb was here") == [(0, 8)] and there.spans("ask @zorb_99 or zorb_99") == [(4, 12), (16, 23)]
    assert not there.spans("ask zorb_991 or zorb 98")


@pytest.mark.parametrize("name", ["sunny_day", "coffee.lover", "sunny-day", "good_guy_7", "lucky7"])
def test_a_username_of_everyday_words_is_found_as_it_is_written(name):
    there = gone.Forgotten(KEY, {gone.form_hash(KEY, f) for f in gone.person_forms(None, [], [name], forgotten=True)})
    assert there.spans(f"ask @{name} or {name}!") == [(4, 5 + len(name)), (9 + len(name), 9 + 2 * len(name))]
    assert not there.spans("a sunny day, a coffee lover and a good guy 7, lucky 7")


@pytest.mark.parametrize("name, texts", [
    ("Zorbina_Vexley", ["zorbina", "vexley", "zorbina vexley"]), ("Zorbina.Vexley", ["zorbina", "vexley", "zorbina vexley"]),
    ("Zorbina\u00b7Vexley", ["zorbina", "vexley", "zorbina vexley"]), ("J.Z. Vexmar", ["j.z. vexmar", "vexmar"]),
    ("vexmar_", ["vexmar"]), ("_zorb_", ["zorb"]), ("J.Z.", ["j.z."]), ("Zorbina\U0001f338", ["zorbina", "zorbina\U0001f338"]), ("\u0130zmarx", ["izmarx", "IZMARX", "\u0130zmarx"]),
    ("สมชาย", ["เจอสม\u200bชายแล้ว"])])
@needs_db
def test_what_a_contact_is_found_by_too(conn, name, texts):
    """Forget keeps those forms, as another sign or none can be between the words."""
    conn.execute("DELETE FROM forgotten_name_hashes")
    gone.forget_names(conn, name, [], [])
    there = gone.Forgotten.load(conn)
    assert all(there.spans(an.composed(t)) for t in texts), texts


def test_a_nickname_of_five_words():
    assert _gone("Ann", nicknames=["the tall zorb from upstairs"]).spans("saw the tall zorb from upstairs") == [(4, 31)]


@pytest.mark.parametrize("text, found", [
    ("good morning, good job", []), ("Good morning", []), ("ok. Good one", []), ("dinner with Good today", ["Good"]), ("a good jane", ["jane"]),
    ("jane good", ["jane good"])])
def test_a_name_that_is_also_an_everyday_word_needs_its_capital(text, found):
    assert [text[s:e] for s, e in _gone("Jane Good").spans(text)] == found


@pytest.mark.parametrize("text, n", [("10kai", 0), ("kai3", 0), ("Kai3", 1), ("kai came", 1)])
def test_a_short_name_beside_a_digit_needs_its_capital(text, n):
    assert len(_gone("Kai Zorbina").spans(text)) == n


@pytest.mark.parametrize("name, text, found", [
    ("Ah Boy", "met ah boy today", ["ah boy"]), ("Grace Lim", "met grace lim, and lim", ["grace lim"]), ("Mark Tan", "mark_tan", ["mark_tan"]),
    ("Grace Summer", "met grace summer", []), ("Grace Summer", "met Grace Summer", ["Grace Summer"]), ("Will Young", "will young people come", []),
    ("The Can", "then the can fell", []), ("Will Tan", "he will tan easily", []), ("Ah Can", "ah can lah", []), ("Ah Can", "met Ah Can", ["Ah Can"]),
    ("Tan May Ling", "mr tan may be late", []), ("Lee Can Wei", "only lee can do it", []), ("Tan Lim Zorbel", "saw tan lim there", ["tan lim"]),
    ("Mark Tan", "got full mark. tan lines", []), ("Mark Will", "got full mark. Will you come", []),
    ("You Are", "You Are late", []), ("Zorbina Good Mark", "a good mark", [])])
def test_a_whole_name_of_everyday_words(name, text, found):
    """With a surname as Lim in it also in small letters, and otherwise with its capital. Never one such word alone."""
    assert [text[s:e] for s, e in _gone(name).spans(text)] == found


def test_a_piece_of_a_korean_or_japanese_word_is_no_name():
    assert not _gone("김민준").spans("서민준비") and not _gone("田中 ゆい").spans("まゆいろ")


def test_ordinary_words_stay():
    """Every word on the lists, whoever was forgotten: Forget keeps no hash of them."""
    there = _gone("Grace Will", "April May", "Hope Rose", "Mark Summers", "Zorbina Vexley")
    text = " ".join(sorted(w for w in gone.ORDINARY if w.isalpha()))
    assert [text[s:e] for s, e in there.spans(text)] in ([], ["summers"])


def test_without_a_key_or_names_it_finds_nothing():
    assert not gone.Forgotten(None, {b"x"}).spans("zorbina") and not gone.Forgotten(KEY, set()).spans("zorbina")


# ---------------------------------------------------------------- in a text that leaves

@needs_db
def test_it_becomes_name_as_a_strangers_does(conn):
    _forget(conn, "Zorbina Vexley", nicknames=["zizi"], username="zorbs_7")
    a = _anon(conn)
    for text, out in {"lunch with zorbina": "lunch with [NAME]", "zorbina vexley, ZORBINA, zorbina's, zorbina3": "[NAME], [NAME], [NAME]'s, [NAME]3",
                      "zizi and @zorbs_7": "[NAME] and [NAME]", "good morning all": "good morning all"}.items():
        assert _clean(a, text) == out
    assert a.known_left("lunch with zorbina") and not a.known_left("lunch with [NAME]")
    log = a.clean_text("lunch with zorbina", False)[1]
    assert [(r.source, r.token) for r in log] == [("caps", "[NAME]")]  # as a word with a capital, so a log names nobody
    assert _clean(a, nfd("kézorbina")) == "ké[NAME]"  # as a contact's, where a loose accent ends a word


@needs_db
def test_in_every_text_that_leaves_and_put_back_at_home(conn, gate_open):
    _forget(conn, "Zorbina Vexley")
    a = _anon(conn, detector=Finds(), llm=Sweep([]))
    for purpose, more in (("mcp:person", {"every_check": True}), ("mcp:check_next", {"every_check": True}),
                          ("outside:labels", {"every_check": True, "numbered": True}), ("local:labels", {"sweep": False, "numbered": True, "leaves": True})):
        clean = a.pseudonymise({"user": "met zorbina and zorbina vexley, then zorbina"}, purpose, **more)
        assert "orbina" not in clean.json() and "exley" not in clean.json()
        if "numbered" in more:
            assert clean.payload == {"user": "met [NAME_1] and [NAME_2], then [NAME_1]"}
            assert clean.put_back(clean.payload["user"]) == "met zorbina and zorbina vexley, then zorbina"


@needs_db
def test_a_contact_with_the_same_name_keeps_their_stand_in(conn):
    _forget(conn, "Zorbina Vexley")
    tok = _anon(conn).person_token(_person(conn, "Zorbina Quill"))
    a = _anon(conn)
    assert _clean(a, "zorbina came") == f"{tok} came"
    assert _clean(a, "zorbina vexley came") == "[NAME] came"
    assert _clean(a, "zorbina quill and vexley") == f"{tok} and [NAME]"


@needs_db
def test_a_find_that_is_their_name_isnt_used_or_saved_again(conn):
    key = an.Keyring(Fernet.generate_key().decode())
    _forget(conn, "Zorbina Vexley")
    for n, value in enumerate(("zorbina vexley", "Zorbina Vexley Smith", "Quellmark"), 7):
        conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) VALUES ('person', %s, %s, %s, 'presidio')",
                     (key.enc(value), key.h(value), f"Person_00{n}"))
    a = _anon(conn, detector=Finds("zorbina", "zorbina vexley", "zorbina ottoline", "wrenfold"))
    a.keys = key
    assert _clean(a, "zorbina vexley and zorbina vexley smith met quellmark") == "[NAME] and [NAME] met Person_009"
    out = _clean(a, "zorbina ottoline met zorbina and wrenfold")
    assert re.fullmatch(r"\[NAME\] \[NAME\] met \[NAME\] and Person_\d{3}", out)
    saved = {key.dec(r[0]) for r in conn.execute("SELECT real_value_enc FROM pseudonyms WHERE source <> 'known'")}
    assert saved == {"zorbina vexley", "Zorbina Vexley Smith", "Quellmark", "wrenfold", "zorbina ottoline"}  # somebody else's


@pytest.mark.parametrize("gone_name, nicknames, find, later", [
    ("Zorbina Vexley", [], "Zorbina Ottoline", "i met zorbina ottoline today"),  # a stranger with the same first name
    ("Jane Flowers", [], "Flowers", "i met flowers today"),                      # found by its hash only with a capital
    ("Ann Vexley", ["Big Zorb"], "Zorb", "i met zorb today"),                    # a word of a nickname
    ("Zorbina Vexley", [], "Zorbina V", "i met zorbina v today")])
@needs_db
def test_what_a_check_found_stays_found_in_a_later_text(conn, gone_name, nicknames, find, later):
    """Only a name that is found by its hash wherever it is needs no stand-in: the rest would be left in a text that no check
    finds it in."""
    key = an.Keyring(Fernet.generate_key().decode())
    _forget(conn, gone_name, nicknames=nicknames)
    for detector, text in ((Finds(find), f"Lunch with {find} today"), (Finds(), later)):
        a = _anon(conn, detector=detector)
        a.keys = key
        out = _clean(a, text)
    assert re.fullmatch(r"i met (\[NAME\]|Person_\d{3}) today", out), out


@needs_db
def test_nothing_that_a_check_finds_is_left_in_a_later_text(conn, monkeypatch):
    """Invented names that a check finds in one text, and then in small letters where no check does: whatever goes there without
    the names of people you forgot goes with them too."""
    for name in ("Zorbina Vexley", "Jane Flowers", "Kai Quill-Marsh"):
        _forget(conn, name, nicknames=["Big Zorb"] if name == "Zorbina Vexley" else ())
    conn.commit()
    pick, left = random.Random(717), []
    words = ["Zorbina", "Vexley", "Flowers", "Zorb", "Kai", "Quill", "Ottoline", "Wrenfold", "Grace", "Tan", "Big", "Little", "Mo"]
    for n in range(60):
        find, outs = " ".join(pick.sample(words, pick.choice([1, 2, 2, 3]))), []
        for with_them in (True, False):
            conn.execute("DELETE FROM pseudonyms")
            conn.commit()
            key = an.Keyring(Fernet.generate_key().decode())
            for detector, text in ((Finds(find), f"Lunch with {find} today"), (Finds(), f"i met {find.lower()} today")):
                a = _anon(conn, detector=detector)
                a.keys = key
                if not with_them:
                    a.gone = gone.Forgotten(None, set())
                    monkeypatch.setattr(a, "_read_gone", lambda: None)
                out = _clean(a, text)
            outs.append(set(re.findall("[a-z]+", out)))
        if more := (outs[0] - outs[1]):
            left.append((find, more))
    assert not left


@needs_db
def test_the_apps_own_words_and_the_box_for_trying_a_text_tell_nothing(conn, gate_open):
    """A word missing there would say that it was someone's name."""
    _forget(conn, "Ledger Vexley")
    a = _anon(conn, detector=Finds(), llm=Sweep([]))
    own = a.pseudonymise({"system": "fill the ledger", "user": "my ledger"}, "outside:labels", every_check=True, own={"system": frozenset()}, numbered=True)
    assert own.payload == {"system": "fill the ledger", "user": "my [NAME_1]"}
    assert a.pseudonymise("the ledger", purpose="preview", sweep=False, caps=True).payload == "the ledger"  # the box on Privacy checks


@needs_db
def test_a_find_in_the_box_for_trying_a_text_looks_like_any_other(conn):
    """The same stand-in each time, and nothing of the name is saved."""
    _forget(conn, "Zorbina Vexley")
    key = an.Keyring(Fernet.generate_key().decode())
    words, seen = ("wrenfold", "zorbina", "zorbina vexley"), []
    for _ in range(2):
        a = _anon(conn, detector=Finds(*words))
        a.keys = key
        seen.append([a.pseudonymise(w, "preview", sweep=False).payload for w in words])
    assert seen[0] == seen[1] and all(re.fullmatch(r"Person_\d{3}", o) for o in seen[0]) and len(set(seen[0])) == 3
    assert a.detokenise(seen[1][1]) == "zorbina" and _anon(conn).detokenise(seen[1][1]) == seen[1][1]
    assert not any("zorbina" in key.dec(r[0]) for r in conn.execute("SELECT real_value_enc FROM pseudonyms"))


@needs_db
def test_a_measurement_counts_it_as_a_strangers_name(conn):
    """Or the figure behind the gate would be better than what a stranger's name gets."""
    _forget(conn, "Zorbina Vexley")
    a = _anon(conn)
    a.saves = False
    assert _clean(a, "lunch with zorbina") == "lunch with zorbina"


@needs_db
def test_someone_forgotten_while_an_answer_is_made_is_found(conn, monkeypatch):
    pid = _person(conn, "Zorbina Vexley")
    conn.commit()
    a, real = _anon(conn), an.own_names.known

    def meanwhile(c):
        monkeypatch.setattr(an.own_names, "known", real)
        with db.connect() as other:
            forget.forget(other, pid)
            other.commit()
        return real(c)
    monkeypatch.setattr(an.own_names, "known", meanwhile)
    assert "zorbina" not in _clean(a, "lunch with zorbina")
    a._names = None
    assert _clean(a, "lunch with zorbina") == "lunch with [NAME]"


@needs_db
def test_nothing_that_was_replaced_before_is_left_now(conn, monkeypatch):
    """Invented texts, each with and without the names of people forgotten: whatever goes without them goes with them too, no
    ordinary word goes in addition, and the lines stay."""
    _forget(conn, "Zorbina Vexley", nicknames=["zizi"])
    _forget(conn, "김민준")
    _person(conn, "Kai Quellmark", nicknames=["zorb"])
    with_them, without = _anon(conn), _anon(conn)
    without.gone = gone.Forgotten(None, set())
    monkeypatch.setattr(without, "_read_gone", lambda: None)
    pick = random.Random(598)
    names = ["zorbina", "Vexley", "zorbina vexley", "zizi", "민준이", "김민준"]
    words = ["lunch", "the", "Kai", "quellmark", "zorb", "Ottoline", "good", "3pm", "in Bedok", "\n", "ana@x.example", "和", "don't", ",", "[NAME]", "Person_001"]
    for _ in range(400):
        said = [pick.choice(names if pick.random() < 0.2 else words) for _ in range(pick.randint(1, 14))]
        text = pick.choice([" ", " ", "", "-"]).join(said)
        new, old = _clean(with_them, text, caps=True), _clean(without, text, caps=True)
        assert new.count("\n") == old.count("\n") == text.count("\n")
        for w in ("zorbina", "vexley", "zizi", "quellmark"):
            assert not re.search(rf"(?<![^\W_]){w}(?![^\W_])", new, re.IGNORECASE), (text, new)
        left = [w for w in re.findall(r"[a-z]+", old) if w not in "zorbina vexley zizi"]
        assert [w for w in re.findall(r"[a-z]+", new) if w in left] == [w for w in left if w in re.findall(r"[a-z]+", new)] and len(re.findall("lunch|the|good", new)) == len(re.findall("lunch|the|good", old)), (text, old, new)


# ---------------------------------------------------------------- the key

def _broken(key: str) -> str:
    """The same key with a line break in it, as a file can have it."""
    return f"{key[:20]}\n{key[20:]}"


@pytest.mark.parametrize("name, alone", [("Zorbina's", True), ("@zorbina", True), ("zorbina VEXLEY\u2019s", True), ("zorbina & vexley", False), ("zorbina", True),
                                         ("Mark Tan", False), ("Wrenfold's", False), ("'s", False), ("", False), ("@", False), ("\U0001f338", False)])
def test_whether_a_find_needs_no_stand_in_of_its_own(name, alone):
    assert _gone("Zorbina Vexley", "Mark Tan").finds_alone(name) == alone


@needs_db
def test_what_a_training_run_left_out_is_read_with_either_form_of_the_key(conn, keys):  # noqa: F811
    from tealeaves.privacy import names_train
    broken = _broken(keys())
    keys(broken)
    now, before = gone.forgotten_keys()
    for at, key in (("2026-12-01", before), ("2026-12-02", now)):
        names_train.keep_unseen(conn, key, at, {"wrenfold"})
        assert names_train.load_unseen(conn, at)("Wrenfold")


@needs_db
def test_a_line_break_in_the_key_file_changes_nothing(conn, keys):  # noqa: F811
    """Everything else takes it as the same key."""
    first = keys()
    _forget(conn, "Zorbina Vexley")
    keys(_broken(first))
    a = _anon(conn)
    assert not a.pseudonymise("hello", "mcp:metrics", sweep=False).payload.count("[") and not gone.Forgotten.load(conn).waiting
    assert _clean(a, "met zorbina") == "met [NAME]"


@needs_db
def test_names_kept_before_with_a_line_break_in_the_key_file_are_found(conn, keys, monkeypatch):  # noqa: F811
    """0.13.0 made their key from the text in the file."""
    broken = _broken(keys())
    keys(broken)
    with monkeypatch.context() as m:
        m.setattr(gone, "forgotten_key", lambda: hashlib.sha256(gone.FORGOTTEN_LABEL + broken.encode()).digest())
        _forget(conn, "Zorbina Vexley")
    assert _clean(_anon(conn), "met zorbina") == "met [NAME]"

@needs_db
def test_with_another_key_nothing_leaves_until_the_earlier_one_is_back(conn, keys, capsys, monkeypatch):  # noqa: F811
    first = keys()
    _forget(conn, "Zorbina Vexley")
    keys()
    a = _anon(conn)
    with pytest.raises(an.ForgottenUnknown, match="can't look for every name"):
        a.pseudonymise("hello", "mcp:metrics", sweep=False)
    with pytest.raises(an.ForgottenUnknown):
        a.pseudonymise("hello", "local:labels", sweep=False, leaves=True)
    assert a.pseudonymise("hello", "preview", sweep=False).payload == "hello"  # stays here
    keys(first)
    assert _anon(conn).pseudonymise("zorbina", "mcp:metrics", sweep=False).payload == "[NAME]"
    # Gone for good
    keys()
    marks, _people = id_key.waits_for(conn)
    assert len(marks) == 1 and id_key.names_wait_for(conn) == marks
    id_key.give_up(conn, id_key.waits_for(conn))
    conn.commit()
    assert _anon(conn).pseudonymise("zorbina", "mcp:metrics", sweep=False).payload == "zorbina"  # as a stranger's
    keys(first)
    assert _anon(conn).pseudonymise("zorbina", "mcp:metrics", sweep=False).payload == "[NAME]"  # and found again


@needs_db
@pytest.mark.parametrize("groups", [0, 2])
def test_training_waits_for_the_key_too(conn, keys, tmp_path, groups):  # noqa: F811
    from tealeaves.privacy import names_train

    def start():
        with pytest.raises(SystemExit) as e:  # there are no messages to learn from, so it stops there at the latest
            names_train.run(conn, cfg.Config(cfg.DEFAULTS), names_train.Settings(groups=groups), str(tmp_path / "v1"))
        conn.rollback()
        return "leaves out the names of people you forgot" in str(e.value)

    first = keys()
    _forget(conn, "Zorbina Vexley")
    _person(conn, "Wren Tolliver")
    conn.commit()
    assert not start()
    keys()
    assert start()
    id_key.give_up(conn, id_key.waits_for(conn))  # gone for good
    conn.commit()
    assert not start()
    keys(first)
    assert not start()
    conn.execute("UPDATE forgotten_name_hashes SET key_mark = NULL")  # kept by 0.13.0
    conn.commit()
    assert not start()
    keys.folder.joinpath("pseudonym.key").unlink()
    assert start() == bool(groups)  # without groups the key itself is asked for before


@needs_db
def test_names_alone_can_wait_and_be_given_up(conn, keys):  # noqa: F811
    conn.execute("INSERT INTO forgotten_name_hashes (hash, key_mark) VALUES ('x', 'abcdefabcdef')")
    assert id_key.trouble(conn) is None and id_key.waits_for(conn) == (["abcdefabcdef"], 0)
    with pytest.raises(id_key.CantTell):
        id_key.give_up(conn, ([], 0))
    id_key.give_up(conn, (["abcdefabcdef"], 0))
    assert id_key.waits_for(conn) == ([], 0) and not gone.Forgotten.load(conn).waiting


@needs_db
def test_names_kept_before_get_the_mark_of_the_key_at_the_start(conn, keys):  # noqa: F811
    _forget(conn, "Zorbina Vexley", username="zorbs")  # someone with an id
    marks = {r[0] for r in conn.execute("SELECT key_mark FROM forgotten_name_hashes")}
    assert marks == {id_key.mark(id_key.key())}
    conn.execute("UPDATE forgotten_name_hashes SET key_mark = NULL")
    assert _clean(_anon(conn), "zorbina") == "[NAME]"
    first = keys.folder.joinpath("pseudonym.key").read_text()
    keys()  # another key, which the ids say: they aren't marked with it
    id_key.update_at_start(conn)
    assert {r[0] for r in conn.execute("SELECT key_mark FROM forgotten_name_hashes")} == {None}
    with pytest.raises(an.ForgottenUnknown):  # the ids say that it was replaced, so those without a mark wait too
        _anon(conn).pseudonymise("hello", "mcp:metrics", sweep=False)
    keys(first)
    id_key.update_at_start(conn)
    assert {r[0] for r in conn.execute("SELECT key_mark FROM forgotten_name_hashes")} == marks


@needs_db
def test_no_name_is_kept_in_plain(conn):
    _forget(conn, "Zorbina Vexley")
    a = _anon(conn, detector=Finds("zorbina"))
    a.pseudonymise("met zorbina", "mcp:metrics", sweep=False)
    conn.commit()
    everything = "\n".join(json.dumps(r[0]) for t, in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
                           for r in conn.execute(f'SELECT to_jsonb(t) FROM "{t}" t'))
    assert "orbina" not in everything and cfg.get_state(conn, id_key.GIVEN_UP, []) == []


@needs_db
def test_the_pages_say_it(conn, keys):  # noqa: F811
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.leftovers import can_stay
    c = cfg.Config.load(conn)
    said = {n: " ".join(x.text for x in can_stay(conn, c, **{n: True}) if x.key == "mentions") for n in ("person", "people")}
    assert "still looked for there when text leaves" in said["person"] and "like a stranger's" in said["people"]
    web = TestClient(app)
    _forget(conn, "Zorbina Vexley")
    assert "Names of people you forgot" not in web.get("/requests/checks").text
    assert "zorbina" in web.get("/requests/checks?text=met+zorbina").text.split("Sent out")[1].split("</dl>")[0]
    keys()
    page = web.get("/requests/checks").text
    assert "Names of people you forgot" in page and "How to put the earlier key back" in page and "forgotten-key" in page


@needs_db
def test_follow_ups_you_saved_are_read_as_text_for_an_outside_model(conn, gate_open, monkeypatch):
    """They stand after the app's own words, which aren't looked through."""
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import outbound
    _forget(conn, "Zorbina Vexley")
    sent = {}
    ctx = llm_jobs.Ctx.__new__(llm_jobs.Ctx)
    ctx.conn, ctx.c, ctx.job_id, ctx.moved, ctx.llm = conn, cfg.Config.load(conn), 1, None, type("M", (), {"outside_alias": "x"})()
    ctx._anon = _anon(conn, detector=Finds(), llm=Sweep([]))
    monkeypatch.setattr(ctx.__class__, "route", lambda self, t: "outside")
    monkeypatch.setattr(ctx.__class__, "budget", lambda self, *a: type("B", (), {"check": lambda self, *a, **k: None})())
    monkeypatch.setattr(outbound, "check_gate", lambda *a: None)

    def send(conn, c, llm, job_id, kind, clean, msgs, *a, **more):
        sent.update(msgs=msgs, payload=clean.payload)
        return {"says": "[NAME_1] has it"}
    monkeypatch.setattr(outbound, "send_to_outside", send)
    res, *_ = ctx._run("topics", "Read this.", "met zorbina", [], [], saved="F1 give zorbina the book back")
    assert sent["payload"] == {"system": "Read this.\n\nF1 give [NAME_1] the book back", "user": "met [NAME_1]"} and res == {"says": "zorbina has it"}
    assert [m["content"] for m in sent["msgs"]] == list(sent["payload"].values())


@needs_db
def test_work_for_your_own_model_waits_for_the_key(conn, keys, monkeypatch):  # noqa: F811
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import NamesUnchecked
    from tealeaves.privacy import gate
    first = keys()
    _forget(conn, "Zorbina Vexley")
    keys()
    ctx = llm_jobs.Ctx.__new__(llm_jobs.Ctx)
    ctx.conn, ctx.c, ctx.job_id, ctx._anon = conn, cfg.Config.load(conn), 1, _anon(conn)
    with pytest.raises(NamesUnchecked):
        ctx._cleaned("topics", "Read this.", "hello", "outside", frozenset(), "", False)
    assert not gate.names_ready(conn, ctx.c)
    keys(first)
    assert gate.names_ready(conn, ctx.c)
