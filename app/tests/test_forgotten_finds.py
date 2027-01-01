"""The names that a check found and saved go with the person they are of (#598), and once for those forgotten before. Invented
names. Needs DATABASE_URL."""
import logging
import os

import pytest
from cryptography.fernet import Fernet

from test_beside_other_scripts import _person
from test_id_key import keys  # noqa: F401  (fixture)

from tealeaves import config as cfg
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


def test_a_find_of_another_key_is_left(conn, keys):  # noqa: F811
    _forget(conn, "Zorbina Vexley")
    _find(conn, "Zorbina", key=an.Keyring(Fernet.generate_key().decode()))
    assert gone.remove_finds(conn) == 0 and conn.execute("SELECT count(*) FROM pseudonyms WHERE source = 'presidio'").fetchone()[0] == 1
