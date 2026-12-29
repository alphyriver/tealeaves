"""New stand-ins from two pieces of work at the same time (#487), on two real connections. Made-up names only. Needs
DATABASE_URL (see conftest.py)."""
import re
import threading

import psycopg
import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves import db
from tealeaves.privacy import anonymiser as an
from tealeaves.privacy import forget
from test_beside_other_scripts import Finds, _person, needs_db

pytestmark = needs_db
KEYS = an.Keyring(Fernet.generate_key().decode())


@pytest.fixture()
def other(conn):
    with db.connect() as c:
        c.execute("SET lock_timeout = '5s'")
        yield c
        c.rollback()


def _anon(conn, **kw):
    return an.Anonymiser(conn, cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False}})), keyring=KEYS,
                         **{"name_detector": None, **kw})


def _saved(conn):
    return conn.execute("SELECT count(*), count(DISTINCT token) FROM pseudonyms").fetchone()


def test_two_new_names_at_once_get_two_stand_ins(conn, other):
    """Neither transaction ends before the other one asks."""
    one, two = _anon(conn), _anon(other)
    a, b = one.token_for("person", "Zorbina", "presidio"), two.token_for("person", "Quillon", "presidio")
    assert a != b and re.fullmatch(r"Person_\d{3}", a) and re.fullmatch(r"Person_\d{3}", b)
    conn.commit()
    other.commit()
    assert _saved(conn) == (2, 2)


def test_the_same_name_found_by_both_is_one(conn, other):
    one, two = _anon(conn), _anon(other)
    assert one.token_for("person", "Zorbina", "presidio") == two.token_for("person", "zorbina", "name_model")
    conn.rollback()  # the work that found it first fails: its stand-in is in the other's text already
    assert two.token_for("person", "Zorbina", "presidio") == _anon(conn).token_for("person", "Zorbina", "presidio")
    assert _saved(conn) == (1, 1)


def test_two_that_find_the_same_names_in_turn_dont_wait_for_each_other(conn, other):
    one, two = _anon(conn), _anon(other)
    x, y = one.token_for("person", "Zorbina", "presidio"), two.token_for("person", "Quillon", "presidio")
    assert one.token_for("person", "Quillon", "presidio") == y and two.token_for("person", "Zorbina", "presidio") == x


def test_many_at_the_same_moment(conn):
    """Eight threads that clean texts with the same people and overlapping new names."""
    ids = [_person(conn, f"Vexmar{chr(97 + i)} Quell{chr(97 + i)}") for i in range(12)]
    conn.commit()
    names = [f"Zorb{chr(97 + i)}{chr(97 + i)}x" for i in range(20)]
    start, seen, wrong = threading.Barrier(8), [], []

    def work(n):
        try:
            with db.connect() as c:
                a = _anon(c, name_detector=Finds(*names))
                start.wait()
                mine = names[n:] + names[:n]
                clean, _ = a.clean_text("\n".join(mine), False)
                seen.append((dict(zip(mine, clean.split("\n"))), a._person_tokens(ids)))
        except Exception as e:
            wrong.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert not wrong and len(seen) == 8 and all(s == seen[0] for s in seen)
    found, people = seen[0]
    assert len({*found.values(), *people.values()}) == 32 and _saved(conn) == (32, 32)


def test_a_number_isnt_given_again_after_its_person_is_gone(conn):
    pids = [_person(conn, n) for n in ("Zorbina Quell", "Vexmar Thrune")]
    conn.commit()
    was = _anon(conn).person_token(pids[1])
    conn.commit()
    forget.forget(conn, pids[1])
    conn.commit()
    assert _anon(conn).person_token(_person(conn, "Kelvane Osk")) != was


def test_a_person_only_this_transaction_knows_is_saved_in_it(conn, other):
    pid = _person(conn, "Zorbina Quell")  # not committed
    a = _anon(conn)
    tok = a.person_token(pid)
    assert _saved(conn) == (1, 1) and _saved(other) == (0, 0) and not a._own_transaction
    assert a.token_for("person", "Quillon", "presidio") != tok and _saved(other) == (1, 1)
    conn.rollback()
    assert _saved(conn) == (1, 1)


def test_a_lock_of_the_callers_own_holds_nothing_up(conn, monkeypatch):
    monkeypatch.setattr(an, "SAVE_WAIT_MS", 50)
    conn.execute("LOCK TABLE pseudonyms IN ACCESS EXCLUSIVE MODE")
    a = _anon(conn)
    assert a.token_for("person", "Zorbina", "presidio") == "Person_001" and a._own_transaction
    assert a.token_for("person", "Quillon", "presidio") == "Person_002" and _saved(conn) == (2, 2)


def test_no_second_connection_is_no_error(conn, monkeypatch):
    a = _anon(conn)

    def full(*_a, **_k):
        raise psycopg.OperationalError("too many clients")
    monkeypatch.setattr(an.psycopg, "connect", full)
    assert a.token_for("person", "Zorbina", "presidio") == "Person_001" and _saved(conn) == (1, 1)


def test_a_number_put_in_by_hand_is_passed_over(conn, other):
    other.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token) VALUES ('person', 'x', 'x', 'Person_001')")
    other.commit()
    assert _anon(conn).token_for("person", "Zorbina", "presidio") == "Person_002"
    a = _anon(conn)
    next_token, taken = a._next_token, iter(["Person_001"])  # as if it came in between the look and the save
    a._next_token = lambda prefix: next(taken, None) or next_token(prefix)
    assert a.token_for("person", "Quillon", "presidio") == "Person_003"


def test_a_measurement_saves_nothing_and_takes_no_number(conn, other):
    _anon(other).token_for("person", "Zorbina", "presidio")
    a = _anon(conn, saves=False, name_detector=Finds("Quillon", "Marlock"))
    assert a.clean_text("Quillon, Marlock and Zorbina", False)[0] == "Person_002, Person_003 and Person_001"
    a._names = None
    assert a.clean_text("quillon again", False)[0] == "Person_002 again"
    pid = _person(conn, "Vexmar Thrune")
    assert a.person_token(pid) == a.person_token(pid) == "Person_004" and _saved(conn) == (1, 1)
    assert _anon(conn).token_for("person", "Marlock", "presidio") == "Person_002"


def test_the_numbers_go_on_after_the_ones_in_use(conn):
    """The migration, on a database that has stand-ins already."""
    from importlib import resources
    sql = resources.files("tealeaves.migrations").joinpath("060_own_names.sql").read_text()
    conn.execute("DROP TABLE own_names")
    for kind in ("person", "place", "org", "handle", "name"):
        conn.execute(f"DROP SEQUENCE pseudonym_numbers_{kind}")
    for n, tok in enumerate(("Person_007", "Person_1012", "Place_003")):
        conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token) VALUES ('person', 'x', %s, %s)", (str(n), tok))
    conn.execute(sql)
    a = _anon(conn)
    assert [a._next_token(p) for p in ("Person", "Place", "Org", "Handle", "Name")] == ["Person_1013", "Place_004", "Org_001", "Handle_001", "Name_001"]
