"""When the reminder's message is sent (#593), how often, and what the page does with the address. Nothing leaves here: what would go to
the service is caught. Needs DATABASE_URL."""
import os
import threading
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet
from test_follow_ups import _client, _flat
from test_follow_ups_next import write  # noqa: F401  (a fixture)

from tealeaves import db, notify, reminder

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

ADDRESS = "ntfys://me:tea-leaf-secret@ntfy.example/topic"
TZ = ZoneInfo("Europe/Berlin")


@pytest.fixture(autouse=True)
def secrets(tmp_path, monkeypatch):
    folder = tmp_path / "secrets"
    folder.mkdir()
    (folder / "session.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(folder))
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Europe/Berlin")
    return folder


@pytest.fixture()
def sent(monkeypatch):
    """What would have been sent, as (address, number, whether it is those due today, link), and what the service makes of it."""
    out = []
    out_is = {"result": notify.SENT}

    def send(*what):
        out.append(what)
        return out_is["result"]
    monkeypatch.setattr(notify, "send", send)
    out_is["all"] = out
    return out_is


def _set(conn, enabled=True, days=("SU",), at="18:00", due_at="08:00", address=ADDRESS):
    reminder.save(conn, enabled, list(days), time.fromisoformat(at), time.fromisoformat(due_at), "https://tea.example.com", address)
    conn.commit()


def _at(day: date, clock: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(clock), TZ)


def _day(conn, weekday: int) -> date:
    """The next such day, and today when it is one: follow-ups are written with dates from today on."""
    from test_follow_ups import _today
    today = _today(conn)
    conn.commit()
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def _go(conn, now):
    """One round of the importer's thread at that time."""
    reminder.plan(conn, now)
    conn.commit()
    while reminder.send_next(now):
        pass


def _due(conn, day):
    conn.execute("UPDATE follow_ups SET due = %s, due_by = 'you' WHERE id = (SELECT max(id) FROM follow_ups)", (day,))
    conn.commit()


def test_on_the_days_you_ticked_once_with_at_most_three(conn, write, sent):  # noqa: F811
    for i in range(5):
        write(f"Thing {i}")
    _set(conn)
    sunday = _day(conn, 6)
    for clock in ("07:00", "17:59"):
        _go(conn, _at(sunday, clock))
    _go(conn, _at(sunday - timedelta(days=1), "18:30"))
    assert sent["all"] == []
    for clock in ("18:00", "18:01", "20:59"):
        _go(conn, _at(sunday, clock))
    assert sent["all"] == [(ADDRESS, 3, False, "https://tea.example.com/follow-ups/next")]
    _go(conn, _at(sunday + timedelta(days=7), "18:00"))
    assert len(sent["all"]) == 2


def test_nothing_is_sent_when_there_is_nothing_or_it_is_off(conn, write, sent):  # noqa: F811
    _set(conn)
    sunday = _day(conn, 6)
    _go(conn, _at(sunday, "18:00"))
    write("Thing")
    _set(conn, enabled=False, address="")
    _go(conn, _at(sunday, "18:05"))
    assert sent["all"] == [] and conn.execute("SELECT count(*) FROM reminder_messages").fetchone()[0] == 0
    conn.commit()
    _set(conn, address="")
    _go(conn, _at(sunday, "18:10"))
    assert len(sent["all"]) == 1  # one that came up later the same evening, and the address is still there


def test_on_the_morning_of_a_day_on_which_something_is_due(conn, write, sent):  # noqa: F811
    _set(conn)
    tuesday = _day(conn, 1)
    for text in ("One", "Two"):
        write(text)
        _due(conn, tuesday)
    theirs = write("Theirs", owner="them")
    _due(conn, tuesday)
    back = write("Put off until then")
    conn.execute("UPDATE follow_ups SET state = 'snoozed', snoozed_until = %s WHERE id = %s", (tuesday, back))
    conn.commit()
    _go(conn, _at(tuesday - timedelta(days=1), "08:00"))
    assert sent["all"] == []
    _go(conn, _at(tuesday, "08:00"))
    _go(conn, _at(tuesday, "18:00"))
    assert [(n, due) for _, n, due, _ in sent["all"]] == [(3, True)] and theirs


def test_one_message_at_the_earlier_time_when_both_fall_on_a_day(conn, write, sent):  # noqa: F811
    _set(conn)
    sunday = _day(conn, 6)
    write("Undated")
    write("Dated")
    _due(conn, sunday)
    _go(conn, _at(sunday, "08:00"))
    _go(conn, _at(sunday, "18:00"))
    assert [(n, due) for _, n, due, _ in sent["all"]] == [(2, False)]


def test_up_to_three_hours_late_and_then_not_that_day(conn, write, sent):  # noqa: F811
    write("Thing")
    _set(conn)
    sunday = _day(conn, 6)
    _go(conn, _at(sunday, "21:01"))
    _go(conn, _at(sunday + timedelta(days=1), "07:00"))
    assert sent["all"] == []
    _go(conn, _at(sunday, "21:00"))
    assert len(sent["all"]) == 1


def test_a_service_that_is_down_is_tried_twice_more(conn, write, sent):  # noqa: F811
    write("Thing")
    _set(conn)
    sunday = _day(conn, 6)
    sent["result"] = notify.NO_ANSWER
    for n, wait in ((1, timedelta(minutes=10)), (2, timedelta(hours=1)), (3, None)):
        _go(conn, _at(sunday, "18:00"))
        tries, at, next_at = conn.execute("SELECT tries, tried_at, next_at FROM reminder_messages").fetchone()
        assert len(sent["all"]) == tries == n and (next_at is None if wait is None else abs(next_at - at - wait) < timedelta(seconds=5))
        assert bool(reminder.in_words(conn)["wrong"]) == (wait is None)
        conn.execute("UPDATE reminder_messages SET next_at = now() WHERE next_at IS NOT NULL")
        conn.commit()
    _go(conn, _at(sunday, "19:30"))
    assert len(sent["all"]) == 3
    assert "Your reminder didn't arrive. The last one wasn't sent: the service didn't answer." in _flat(_client().get("/status").text)
    sent["result"] = notify.SENT
    _go(conn, _at(sunday + timedelta(days=7), "18:00"))
    assert sent["all"][-1][1] == 1  # today's number, not a sum
    assert "didn't arrive" not in _flat(_client().get("/status").text)


def test_what_went_wrong_before_it_was_set_again_is_over(conn, write, sent):  # noqa: F811
    write("Thing")
    _set(conn)
    sent["result"] = notify.REFUSED
    for _ in range(3):
        _go(conn, _at(_day(conn, 6), "18:00"))
        conn.execute("UPDATE reminder_messages SET next_at = now() WHERE next_at IS NOT NULL")
        conn.commit()
    assert reminder.in_words(conn)["wrong"] and "The last message of a day" in _client().get("/follow-ups/reminder").text
    _set(conn, address="ntfys://ntfy.example/other")
    assert not reminder.in_words(conn)["wrong"] and "The last message of a day" not in _client().get("/follow-ups/reminder").text
    _go(conn, _at(_day(conn, 6), "18:05"))
    assert len(sent["all"]) == 3  # still one message a day


def test_one_that_may_have_arrived_isnt_sent_again(conn, write, sent):  # noqa: F811
    write("Thing")
    _set(conn)
    sent["result"] = notify.UNCLEAR
    _go(conn, _at(_day(conn, 6), "18:00"))
    assert conn.execute("SELECT result, next_at FROM reminder_messages").fetchall() == [("no_answer", None)]
    _go(conn, _at(_day(conn, 6), "19:00"))
    assert len(sent["all"]) == 1


def test_one_that_was_cut_short_says_so_after_a_while(conn):
    _set(conn)
    conn.execute("INSERT INTO reminder_messages (day, tries, tried_at) VALUES ('2026-03-01', 1, now()), (NULL, 1, now())")
    assert not reminder.in_words(conn)["wrong"] and reminder.last(conn, True)["result"] is None
    conn.execute("UPDATE reminder SET updated_at = now() - interval '1 hour'")
    conn.execute("UPDATE reminder_messages SET tried_at = now() - interval '6 minutes'")
    assert reminder.in_words(conn)["wrong"] == "the service didn't answer" and reminder.last(conn, True)["result"] == "no_answer"


def test_a_test_that_nobody_sent_in_time_isnt_sent_later(conn, sent):
    """The importer was off: no message comes in the middle of the night."""
    _set(conn)
    reminder.ask_for_test(conn)
    conn.execute("UPDATE reminder_messages SET next_at = now() - interval '11 minutes'")
    assert reminder.last(conn, True) is None
    conn.commit()
    _go(conn, _at(_day(conn, 2), "03:00"))
    assert sent["all"] == [] and not conn.execute("SELECT 1 FROM reminder_messages").fetchone()
    conn.execute("INSERT INTO reminder_messages (next_at) VALUES (now() - interval '11 minutes')")
    reminder.ask_for_test(conn)
    conn.commit()
    _go(conn, _at(_day(conn, 2), "03:00"))
    assert len(sent["all"]) == 1


@pytest.mark.parametrize("meanwhile", ["done", "off", "tomorrow"])
def test_what_changed_between_two_tries_counts(conn, write, sent, meanwhile):  # noqa: F811
    fid = write("Thing")
    _set(conn)
    sunday = _day(conn, 6)
    sent["result"] = notify.REFUSED
    _go(conn, _at(sunday, "18:00"))
    if meanwhile == "done":
        conn.execute("UPDATE follow_ups SET state = 'done' WHERE id = %s", (fid,))
    if meanwhile == "off":
        conn.execute("UPDATE reminder SET enabled = false")
    conn.execute("UPDATE reminder_messages SET next_at = now()")
    conn.commit()
    _go(conn, _at(sunday + timedelta(days=meanwhile == "tomorrow"), "18:10" if meanwhile != "tomorrow" else "00:05"))
    assert len(sent["all"]) == 1
    left = conn.execute("SELECT tries, result, next_at FROM reminder_messages").fetchall()
    assert left == ([(1, "refused", None)] if meanwhile == "tomorrow" else [])  # no try that never was, and none that no longer matters


def test_it_is_taken_before_it_is_sent(conn, write, monkeypatch):  # noqa: F811
    """A stop in the middle never sends it twice, and two processes send it once."""
    write("Thing")
    _set(conn)
    sunday = _day(conn, 6)

    def stops(*what):
        raise SystemExit(0)
    monkeypatch.setattr(notify, "send", stops)
    with pytest.raises(SystemExit):
        _go(conn, _at(sunday, "18:00"))
    sent, slow = [], threading.Barrier(2)
    monkeypatch.setattr(notify, "send", lambda *what: sent.append(what) or notify.SENT)
    _go(conn, _at(sunday, "18:00"))
    assert sent == []
    later = _at(sunday + timedelta(days=7), "18:00")

    def round_():
        slow.wait()
        with db.tx() as c:
            reminder.plan(c, later)
        while reminder.send_next(later):
            pass
    both = [threading.Thread(target=round_) for _ in range(2)]
    [t.start() for t in both], [t.join() for t in both]
    assert len(sent) == 1


def test_a_test_goes_at_once_whatever_the_day_and_also_with_nothing_to_say(conn, sent):
    _set(conn, enabled=False)
    c = _client()
    for _ in range(3):  # pressed again while the first waits
        page = c.post("/follow-ups/reminder/test").text
    assert "The test is on its way." in _flat(page) and 'data-live-every="2"' in page
    _go(conn, _at(_day(conn, 2), "03:00"))
    assert [(n, due) for _, n, due, _ in sent["all"]] == [(0, False)]
    assert "It was sent (today at" in _flat(c.get("/follow-ups/reminder").text)
    sent["result"] = notify.NO_ANSWER
    c.post("/follow-ups/reminder/test")
    _go(conn, _at(_day(conn, 2), "03:00"))
    assert "The service didn't answer (today" in _flat(c.get("/follow-ups/reminder").text) and len(sent["all"]) == 2
    conn.execute("UPDATE reminder_messages SET next_at = NULL")
    conn.commit()
    _go(conn, _at(_day(conn, 2), "04:00"))
    assert len(sent["all"]) == 2  # a test isn't tried again by itself


def test_the_address_is_kept_encrypted_and_shown_nowhere(conn, sent, secrets, caplog):
    c = _client()
    page = c.get("/follow-ups/reminder").text
    assert 'name="on" value="1">' in page and "Send a test to" not in page and 'value="http://testserver"' in page
    form = {"on": "1", "day": ["MO", "SU"], "at": "18:00", "due_at": "08:00", "base_url": "https://tea.example.com/", "address": f" {ADDRESS} "}
    page = c.post("/follow-ups/reminder", data=form).text
    assert "Saved." in page and "Send a test to ntfy" in page and 'name="on" value="1" checked' in page
    stored = str(conn.execute("SELECT to_jsonb(r), address_enc FROM reminder r").fetchone())
    dump = "".join(str(conn.execute(f'SELECT to_jsonb(t) FROM "{t}" t').fetchall()) for (t,) in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall())
    conn.commit()
    pages = "".join(c.get(p).text for p in ("/follow-ups/reminder", "/settings/schedules", "/status", "/", "/recovery"))
    for where in (stored, dump, pages, page, caplog.text):
        assert "tea-leaf-secret" not in where and "ntfy.example" not in where
    assert "Mondays and Sundays at 18:00, and at 08:00 on a day when something is due, to ntfy" in _flat(c.get("/settings/schedules").text)
    # a wrong one isn't shown again either, and changes nothing
    r = c.post("/follow-ups/reminder", data=form | {"address": "ntfys://me:other-secret@ntfy.example/topic?verify=no", "day": ["TU"]})
    assert r.status_code == 400 and "After a ? only these options can be used here" in _flat(r.text) and "other-secret" not in r.text and 'value="TU" checked' in r.text
    conn.commit()
    c.post("/follow-ups/reminder/test")
    _go(conn, _at(_day(conn, 2), "12:00"))
    assert sent["all"][0][0] == ADDRESS
    # another session.key: it can't be read, and the page asks for it again
    (secrets / "session.key").write_text(Fernet.generate_key().decode())
    c.post("/follow-ups/reminder/test")
    _go(conn, _at(_day(conn, 2), "12:00"))
    page = _flat(c.get("/follow-ups/reminder").text)
    assert len(sent["all"]) == 1 and "Enter it again" in page and "can't be read" in _flat(c.get("/settings/schedules").text)
    r = c.post("/follow-ups/reminder", data=form | {"address": ""})
    assert r.status_code == 400 and "Give the address of the service that it goes to." in _flat(r.text)
    assert "The address is deleted" in c.post("/follow-ups/reminder/remove").text
    assert conn.execute("SELECT enabled, service, address_enc FROM reminder").fetchone() == (False, None, None)


@pytest.mark.parametrize("wrong, says", [({"at": "1800"}, "Say at what time"), ({"due_at": "24:00"}, "Say at what time"), ({"base_url": "tea"}, "Give the address that you open"),
                                         ({"address": ""}, "Give the address of the service"), ({"address": "syslog://"}, "begin as the address of a service")])
def test_what_is_wrong_is_said_and_nothing_is_saved(conn, wrong, says):
    form = {"on": "1", "day": ["SU"], "at": "18:00", "due_at": "08:00", "base_url": "https://tea.example.com", "address": ADDRESS}
    r = _client().post("/follow-ups/reminder", data=form | wrong)
    assert r.status_code == 400 and says in _flat(r.text)
    assert conn.execute("SELECT count(*) FROM reminder").fetchone()[0] == 0


def test_without_a_session_key_it_says_so(conn, secrets):
    (secrets / "session.key").unlink()
    r = _client().post("/follow-ups/reminder", data={"on": "1", "at": "18:00", "due_at": "08:00", "base_url": "https://tea.example.com", "address": ADDRESS})
    assert r.status_code == 400 and "no session.key" in _flat(r.text)


def test_a_session_key_that_isnt_one_is_said_in_our_words(conn, secrets):
    (secrets / "session.key").write_text("not a key")
    r = _client().post("/follow-ups/reminder", data={"on": "1", "at": "18:00", "due_at": "08:00", "base_url": "https://tea.example.com", "address": ADDRESS})
    assert r.status_code == 400 and "no session.key that works here" in _flat(r.text) and "Fernet" not in r.text
    assert conn.execute("SELECT count(*) FROM reminder").fetchone()[0] == 0


@pytest.mark.parametrize("days, text", [(list(reminder.DAYS), "Every day at 18:00, and at 08:00 on a day when something is due, to ntfy"),
                                        ([], "At 08:00 on a day when something is due, to ntfy"), (["SU"], "Sundays at 18:00, and at 08:00 on a day when something is due, to ntfy")])
def test_settings_says_when(conn, days, text):
    _set(conn, days=days)
    assert reminder.in_words(conn)["text"] == text


def test_the_thread_goes_on_after_an_error_and_says_it_once(conn, sent, monkeypatch, caplog):
    _set(conn)
    reminder.ask_for_test(conn)
    conn.commit()
    stop, rounds = threading.Event(), []
    real = reminder.plan

    def plan(c, now):
        rounds.append(now)
        if len(rounds) < 3:
            raise OSError("the database is away")
        stop.set()
        return real(c, now)
    monkeypatch.setattr(reminder, "plan", plan)
    reminder.run(stop, every_s=0.01, plan_every=1)
    assert len(sent["all"]) == 1 and caplog.text.count("the reminder couldn't be looked at") == 1
