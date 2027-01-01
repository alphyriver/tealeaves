"""The names that a check found and saved go with the person they are of (#598), and once for those forgotten before. Invented
names. Needs DATABASE_URL."""
import logging
import os

import pytest
from cryptography.fernet import Fernet

from test_beside_other_scripts import Finds, _person
from test_id_key import keys  # noqa: F401  (fixture)

from tealeaves import config as cfg, people_merge
from tealeaves.privacy import anonymiser as an, forget, forgotten_names as gone, id_key

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _find(conn, value, source="presidio", kind="person", retired=False, key=None):
    k = key or an.Keyring.load()
    n = conn.execute("SELECT coalesce(max(id), 0) FROM pseudonyms").fetchone()[0]
    conn.execute("""INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source, retired_at)
                    VALUES (%s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)""", (kind, k.enc(value), k.h(value), f"Person_9{n:02d}", source, retired))
    conn.commit()


def _finds(conn):
    k = an.Keyring.load()
    return {k.dec(r[0]) for r in conn.execute("SELECT real_value_enc FROM pseudonyms WHERE source <> 'known'")}


def _clean(conn, text):
    return an.Anonymiser(conn, cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False}})), name_detector=None).clean_text(text, False)[0]


def _forget(conn, name, **more):
    pid = _person(conn, name, **more)
    conn.commit()
    forget.forget(conn, pid)
    conn.commit()


def test_a_find_that_is_exactly_their_name_goes(conn, keys):  # noqa: F811
    _person(conn, "Kai Quill", nicknames=["brixo"])
    for value, source in (("Zorbina Vexley", "presidio"), ("zorbina", "llm_sweep"), ("ZORBINA-VEXLEY", "name_model"), ("@zorbs_7", "llm_sweep"), ("Zorbina Vexley Smith", "presidio"),
                          ("Quill", "presidio"), ("Brixo", "presidio"), ("Wrenfold", "presidio"), ("Flowers", "presidio")):
        _find(conn, value, source)
    _find(conn, "Vexley", kind="org")
    _find(conn, "vexley", retired=True)
    before = {w: _clean(conn, f"met {w} today") for w in ("zorbina", "zorbina vexley", "wrenfold")}
    _forget(conn, "Zorbina Vexley", nicknames=["Brixo", "Flowers"], username="zorbs_7")
    assert _finds(conn) == {"Zorbina Vexley Smith", "Quill", "Brixo", "Wrenfold", "Flowers"}  # a contact's too, or an everyday word
    after = {w: _clean(conn, f"met {w} today") for w in before}
    assert after["zorbina"] == after["zorbina vexley"] == "met [NAME] today" and after["wrenfold"] == before["wrenfold"]


def test_your_own_name_stays(conn, keys, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TEALEAVES__ME__NAMES", '["Zorbina"]')
    _find(conn, "Zorbina")
    _find(conn, "Vexley")
    _forget(conn, "Zorbina Vexley")
    assert _finds(conn) == {"Zorbina"}


def test_those_forgotten_before_lose_theirs_once(conn, keys, caplog):  # noqa: F811
    _forget(conn, "Zorbina Vexley")
    _find(conn, "Zorbina")
    _find(conn, "Wrenfold")
    caplog.set_level(logging.INFO)
    first = keys.folder.joinpath("pseudonym.key").read_text()
    keys()  # not with another key, which can't read the finds, nor say whose the hashes are
    id_key.update_at_start(conn)
    keys(first)
    assert _finds(conn) == {"Zorbina", "Wrenfold"} and not cfg.get_state(conn, gone.FINDS_REMOVED)
    conn.commit()
    id_key.update_at_start(conn)
    assert _finds(conn) == {"Wrenfold"} and cfg.get_state(conn, gone.FINDS_REMOVED)
    assert "1 saved finds that were the name of someone you forgot are deleted" in caplog.text and "orbina" not in caplog.text
    _find(conn, "Zorbina")
    id_key.update_at_start(conn)
    assert _finds(conn) == {"Zorbina", "Wrenfold"}  # only once


def test_work_that_began_before_forget_saves_no_such_find_after_it(conn, keys):  # noqa: F811
    """It knows the names from before, and nothing would delete what it saves now."""
    pid = _person(conn, "Zorbina Vexley")
    conn.commit()
    a = an.Anonymiser(conn, cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False}})), name_detector=Finds("zorbina", "wrenfold"))
    a.clean_text("hello", False)
    forget.forget(conn, pid)
    conn.commit()
    assert "orbina" not in a.clean_text("met zorbina and wrenfold", False)[0]
    assert _finds(conn) == {"wrenfold"}


def test_a_find_of_another_key_is_left(conn, keys):  # noqa: F811
    _forget(conn, "Zorbina Vexley")
    _find(conn, "Zorbina", key=an.Keyring(Fernet.generate_key().decode()))
    assert gone.remove_finds(conn) == 0 and conn.execute("SELECT count(*) FROM pseudonyms WHERE source = 'presidio'").fetchone()[0] == 1


@pytest.mark.parametrize("name, nicknames", [("Summer Lane", []), ("Rose Hunter", []), ("Ana Lu", []), ("\uc774 \ubbfc\uc900", []), ("Zed Quorra", ["Big Zorb"]), ("Zed Quorra", ["good_day"])])
def test_a_find_that_replaces_more_than_the_hash_stays(conn, keys, name, nicknames):  # noqa: F811
    """Nothing leaves that was replaced before, however it is written."""
    said = (nicknames or [name])[0]
    _find(conn, said)
    words = an.words_of(said)
    texts = [f"met {glue.join(words)} today" for glue in (" ", "\n", "     ", "\u200b ", "-")]
    _person(conn, "Kai Quill")
    before = [_clean(conn, t) for t in texts]
    _forget(conn, name, nicknames=nicknames)
    for text, then in zip(texts, before):
        now = _clean(conn, text)
        assert not [w for w in words if w in now.lower() and w not in then.lower()], (text, then, now)


@pytest.mark.parametrize("name", ["Zorbina_Tan", "Zorbina.Tan", "Zorbina-Tan", "Zorbina/Tan", "Zorbina Tan"])
@pytest.mark.parametrize("whose", ["contact", "nickname", "username", "html", "kept out", "typed", "account", "merged"])
def test_a_name_that_someone_here_has_stays(conn, keys, monkeypatch, name, whose):  # noqa: F811
    _find(conn, "Zorbina")
    if whose == "contact":
        _person(conn, name)
    elif whose in ("nickname", "username"):
        _person(conn, "Kai Quill", **({"nicknames": [name]} if whose == "nickname" else {"username": name}))
    elif whose == "html":
        pid = _person(conn, "Kai Quill")
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (pid, f"name:{name}"))
    elif whose == "merged":  # what Kai was called before
        kept, other = _person(conn, "Kai Quill"), _person(conn, name)
        conn.commit()
        people_merge.merge_all(conn, [kept, other], kept)
        conn.execute("UPDATE persons SET nicknames = '{}' WHERE id = %s", (kept,))  # taken off by hand since
    elif whose == "typed":
        monkeypatch.setenv("TEALEAVES__ME__NAMES", f'["{name}"]')
    elif whose == "kept out":
        monkeypatch.setattr(an, "unlinked_titles", lambda conn: [(1, name)])
    else:
        conn.execute("INSERT INTO own_names (user_id, kind, value) VALUES (77, 'name', %s)", (name,))
    conn.commit()
    _forget(conn, "Zorbina Vexley")
    assert _finds(conn) == {"Zorbina"}


def test_the_one_time_run_waits_while_names_wait(conn, keys):  # noqa: F811
    conn.execute("INSERT INTO forgotten_name_hashes (hash, key_mark) VALUES ('x', 'abcdefabcdef')")
    conn.commit()
    id_key.update_at_start(conn)
    assert not cfg.get_state(conn, gone.FINDS_REMOVED)
