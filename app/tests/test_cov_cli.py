"""The command line (python -m tealeaves <command>).

migrate, synth, import-file, anonymiser-eval and model-bakeoff run for real against the test database, with
the model faked; the long-running services (importer, worker, api, mcp), the metrics push's HTTP client and
the Telegram login are replaced, so only the wiring from command to code is checked for those.
Needs DATABASE_URL (see conftest.py).
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(d))
    return d


def _run(*argv):
    from tealeaves.__main__ import main
    main(list(argv))


def _last_json(out: str):
    return json.loads(out.strip().splitlines()[-1])


def test_a_command_is_required(capsys):
    with pytest.raises(SystemExit) as e:
        _run()
    assert e.value.code == 2
    assert "required" in capsys.readouterr().err


def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as e:
        _run("--help")
    assert e.value.code == 0
    out = capsys.readouterr().out
    for cmd in ("migrate", "import-file", "importer", "worker", "api", "mcp", "push-metrics", "telegram-login",
                "anonymiser-eval", "names", "names-train", "model-bakeoff", "synth"):
        assert cmd in out


def test_migrate(conn, capsys):
    _run("migrate")
    assert capsys.readouterr().out.strip() == "database is up to date"


def test_synth_writes_a_first_and_a_later_export(tmp_path, capsys):
    from tealeaves import synth
    _run("synth", "--out", str(tmp_path / "a.json"), "--seed", "3")
    first = _last_json(capsys.readouterr().out)
    assert first["file"] == str(tmp_path / "a.json") and first["chats"] == 18
    _run("synth", "--out", str(tmp_path / "b.json"), "--seed", "3", "--later")
    later = _last_json(capsys.readouterr().out)
    assert later["messages"] == first["messages"] + 12
    assert json.loads((tmp_path / "b.json").read_text()) == synth.build(later=True, seed=3)


def test_import_file_then_a_later_export_then_the_same_file_again(conn, tmp_path, capsys, secrets):
    from tealeaves import synth
    first, later = tmp_path / "first.json", tmp_path / "later.json"
    total = synth.write(first)["messages"]
    synth.write(later, later=True)
    _run("import-file", str(first))
    res = _last_json(capsys.readouterr().out)
    # the 60-sender group, the channel, the bot and saved messages are left out
    skipped = sum(len(c["messages"]) for c in synth.build()["chats"]["list"]
                  if c.get("name") in ("Uni batch 2019", "Deals channel", "Weather bot") or c["type"] == "saved_messages")
    assert res["status"] == "done" and res["chats_skipped"] == 4
    assert res["messages_new"] == total - skipped
    me = conn.execute("SELECT value FROM settings WHERE key = 'state.me_person_id'").fetchone()
    assert me is not None  # import-file makes the owner's person row
    _run("import-file", str(later))
    res2 = _last_json(capsys.readouterr().out)
    assert (res2["status"], res2["messages_new"], res2["messages_updated"]) == ("done", 12, 1)
    _run("import-file", str(first))
    dup = _last_json(capsys.readouterr().out)
    assert dup["status"] == "duplicate" and dup["messages_new"] == 0
    assert conn.execute("SELECT count(*) FROM imports WHERE status = 'done'").fetchone()[0] == 2


@pytest.mark.parametrize("argv, module, expected", [
    (["importer"], "tealeaves.importer_service", {}),
    (["worker"], "tealeaves.worker", {"once": False}),
    (["worker", "--once"], "tealeaves.worker", {"once": True}),
    (["api"], "tealeaves.api.app", {}),
    (["mcp"], "tealeaves.mcp_server.server", {}),
    (["names"], "tealeaves.privacy.names", {}),
])
def test_service_commands_start_the_right_service(monkeypatch, argv, module, expected):
    import importlib
    mod = importlib.import_module(module)
    calls = []
    monkeypatch.setattr(mod, "main", lambda **kw: calls.append(kw))
    _run(*argv)
    assert calls == [expected]


def test_push_metrics_prints_what_was_sent(conn, monkeypatch, capsys):
    import httpx
    from tealeaves.metrics import push
    sent = []

    class FakeHTTP:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, params=None, content=None, timeout=None):
            sent.append(url)
            return httpx.Response(204, request=httpx.Request("POST", url))

    monkeypatch.setattr(push.httpx, "Client", FakeHTTP)
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://victoriametrics:8428")
    _run("push-metrics")
    res = _last_json(capsys.readouterr().out)
    assert res["samples"] >= 2  # at least the two jobs-pending gauges
    assert res["rollups"] == "sent"
    sent.clear()
    _run("push-metrics")  # by hand the rollups go even when unchanged (#124)
    assert _last_json(capsys.readouterr().out)["rollups"] == "sent"
    assert any(u.endswith("/internal/force_flush") for u in sent)
    assert sent and all(u.startswith("http://victoriametrics:8428/") for u in sent)


@pytest.mark.parametrize("argv, expected", [([], None), (["--out", "/tmp/tg"], Path("/tmp/tg"))])
def test_telegram_login_hands_over_the_folder(monkeypatch, argv, expected):
    from tealeaves.importers import telegram_api
    got = []

    async def fake_login(out):
        got.append(out)

    monkeypatch.setattr(telegram_api, "interactive_login", fake_login)
    _run("telegram-login", *argv)
    assert got == [expected]


def test_telegram_login_says_why_it_stopped(monkeypatch):
    from tealeaves import telegram_account
    from tealeaves.importers import telegram_api

    async def busy(out):
        raise telegram_account.LoginError(telegram_account.BUSY)

    monkeypatch.setattr(telegram_api, "interactive_login", busy)
    with pytest.raises(SystemExit) as stopped:
        _run("telegram-login")
    assert stopped.value.code == telegram_account.BUSY


@pytest.fixture
def testset(tmp_path):
    p = tmp_path / "set.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in [
        {"text": "my number is +44 20 7946 0958, whatsapp me", "must_remove": ["+44 20 7946 0958"]},
        {"text": "mail me at zed.example@example.com", "must_remove": ["zed.example@example.com"]},
        {"text": "Zorblax Quint is coming over", "must_remove": ["Zorblax Quint"]},
    ]) + "\n\n")
    return p


def test_anonymiser_eval_reports_recall_and_misses(conn, secrets, no_presidio, testset, capsys):
    from tealeaves import config as cfg
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", str(testset), "--no-sweep", "--min", "0.5")
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "recall 66.7% on 3 identifying strings" in out
    assert "missed 'Zorblax Quint'" in out and "+44 20 7946 0958'" not in out.split("missed", 1)[1]
    state = cfg.get_state(conn, "anonymiser_recall")
    assert state["file"] == "set.jsonl" and state["sweep"] is False and abs(state["recall"] - 2 / 3) < 1e-9
    # the test set's stand-ins are not kept
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0


def test_anonymiser_eval_fails_below_the_minimum(conn, secrets, no_presidio, testset, capsys):
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", str(testset), "--no-sweep", "--min", "0.9")
    assert e.value.code == 1


def _archive_with_names(conn):
    """You, a contact whose first name and nickname turn up in messages, and a placeholder person."""
    from tealeaves import config as cfg
    me = conn.execute("INSERT INTO persons (display_name) VALUES ('Ah Boy') RETURNING id").fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    pid = conn.execute("INSERT INTO persons (display_name, nicknames) VALUES ('Esperanza Villalobos', %s) "
                       "RETURNING id", (["Espie", "Joy"],)).fetchone()[0]
    conn.execute("INSERT INTO persons (display_name) VALUES ('Unknown 4242')")
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id) "
                        "VALUES ('telegram', 'e', 'direct', %s) RETURNING id", (pid,)).fetchone()[0]
    for k, body in enumerate(["Esperanza is here", "see you later, espie and Espie", "nothing to see",
                              "Joy to the world", "ping @espie"]):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body, "
                     "word_count) VALUES (%s, %s, %s, false, now(), %s, 3)", (chat, str(k), pid, body))
    conn.commit()


def test_anonymiser_eval_on_the_archive_counts_misses_of_names_treated_as_unknown(conn, secrets, no_presidio, capsys):
    """#60: contacts' first names and nicknames stand in for unknown names; only counts are printed or kept."""
    from tealeaves import config as cfg
    _archive_with_names(conn)
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--archive", "--no-sweep", "--min", "0.5")
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "3 mentions of 2 contacts' first names and nicknames in 2 messages, treated as unknown names",
        "  Presidio and the sweep: 0 caught (0.0%), 3 missed (2 of them capitalised)",
        "  with the capitalised-word pass: 3 caught (100.0%), 0 missed"]   # "espie" too, beside "Espie"
    assert "sperant" not in out.lower() and "espie" not in out.lower()
    state = cfg.get_state(conn, "anonymiser_archive_recall")
    assert (state["mentions"], state["missed"], state["missed_with_caps"], state["sweep"]) == (3, 3, 0, False)
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0
    conn.execute("UPDATE messages SET body = 'see you later, espie' WHERE body LIKE 'see you later%'")   # in lower case alone
    conn.commit()
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--archive", "--no-sweep", "--min", "0.9")
    assert e.value.code == 1


def test_anonymiser_eval_on_the_archive_keeps_contacts_unknown_after_a_sweep_find(conn, secrets, no_presidio,
                                                                                 monkeypatch, capsys):
    """A sweep that saves a find resets the anonymiser's name list; contacts must still not be matched after it."""
    import tealeaves.llm
    from tealeaves import config as cfg
    _archive_with_names(conn)

    class SweepModel:
        def __init__(self, c, conn=None):
            pass

        def complete_json(self, job_type, messages, schema=None, route=None, with_names=True):
            text = messages[-1]["content"]
            return {"items": [{"text": "Esperanza", "kind": "person"}] if "Esperanza is" in text else []}

    chat = conn.execute("SELECT id FROM chats").fetchone()[0]
    for k in range(3):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count) "
                     "VALUES (%s, %s, true, now(), 'espie says hi', 3)", (chat, f"x{k}"))
    conn.commit()
    monkeypatch.setattr(tealeaves.llm, "LLM", SweepModel)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive")
    state = cfg.get_state(conn, "anonymiser_archive_recall")
    # the sweep catches the one "Esperanza"; every other mention, before or after it, is still missed
    assert (state["mentions"], state["missed"], state["sweep"]) == (6, 5, True)
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0


def test_anonymiser_eval_on_an_archive_with_no_names_says_so(conn, secrets, capsys):
    from tealeaves import config as cfg
    me = conn.execute("INSERT INTO persons (display_name) VALUES ('Ah Boy') RETURNING id").fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    conn.commit()
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--archive", "--no-sweep")
    assert e.value.code == 0
    assert capsys.readouterr().out == "no message mentions any of 0 contacts' first names or nicknames\n"


class _NameModel:
    """A name-detection model (#67) that finds each of words, in any case."""
    kind = "gliner"
    name = "test/gliner"

    def __init__(self, words, meta=None):
        self.words, self.meta = words, meta

    def find(self, texts):
        out = []
        for t in texts:
            low, spans = t.lower(), []
            for w in self.words:
                i = low.find(w)
                while i >= 0:
                    spans.append((i, i + len(w), 0.9))
                    i = low.find(w, i + 1)
            out.append(spans)
        return out


def test_anonymiser_eval_on_the_archive_measures_a_name_model(conn, secrets, monkeypatch, capsys):
    """#67: the model on its own and with the other passes, by lower case, on people a trained model never saw, and
    by the ordinary words it replaces in random messages; counts only."""
    from tealeaves import config as cfg
    from tealeaves.privacy import names, names_train
    _archive_with_names(conn)
    chat = conn.execute("SELECT id FROM chats").fetchone()[0]
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count) "
                 "VALUES (%s, 'h', true, now(), 'the house is big', 4)", (chat,))
    conn.commit()
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Esperanza Villalobos'").fetchone()[0]
    model = _NameModel(["espie", "house"])
    asked = []
    monkeypatch.setattr(names, "load", lambda c, kind: asked.append(kind) or model)
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "gliner", "--min", "0.6")
    assert e.value.code == 0 and asked == ["gliner"]
    out = capsys.readouterr().out
    held = names_train.held_out(pid, 7, 0.2)
    assert out.splitlines()[3:] == [
        "  the name model alone (gliner, test/gliner): 2 caught (66.7%); written in lower case 1 of 1 (100.0%)",
        "  with the name model, Presidio and the sweep: 2 caught (66.7%), 1 missed (1 of them capitalised)",
        "  with the name model and the capitalised-word pass, as everything that leaves with text in it: 3 caught (100.0%); written in "
        "lower case 1 of 1 (100.0%)",
        f"  people a trained model never saw: {'3 of 3 (100.0%)' if held else 'none'} mentions caught by everything "
        f"together",
        "  in 6 random messages the name model replaced 1 ordinary English words (45.5 per 1,000 words)"]
    assert "espie" not in out.lower() and "house" not in out.lower()
    state = cfg.get_state(conn, "anonymiser_archive_recall")
    assert state["model"] == {"kind": "gliner", "model": "test/gliner", "threshold": None}
    assert state["model_caught"] == 2
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0  # nothing found here is kept
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "gliner", "--min", "1.01")
    assert e.value.code == 1


TRAINED_AT = "2026-12-20T00:00:00+00:00"


def test_anonymiser_eval_uses_the_names_a_trained_model_never_saw_and_waits_for_the_gpu(conn, secrets, monkeypatch, capsys):
    from tealeaves import config as cfg
    from tealeaves.privacy import names, names_train
    _archive_with_names(conn)
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.name_model.device', '\"cuda\"', 'ui')")
    conn.commit()
    model = _NameModel(["espie"], meta={"settings": {"seed": 7, "test_share": 0.5}, "trained_at": TRAINED_AT,
                                        "archive_id": cfg.archive_id(conn)})
    names_train.keep_unseen(conn, names_train.forgotten_key(), TRAINED_AT, {"esperanza", "espie"})
    conn.commit()
    model.kind, model.name = "trained", "v1"
    from tealeaves import jobs
    held = []
    monkeypatch.setattr(names, "load", lambda c, kind: held.append(jobs.gpu_hold(conn)) or model)
    waited = []
    monkeypatch.setattr(names_train, "gpu_free", lambda conn, wait, *rest: waited.append(wait))
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained", "--no-wait")
    assert waited == [False] and held[0]["by"] == "name model check" and jobs.gpu_hold(conn) is None
    assert "  people a trained model never saw: 3 of 3 (100.0%) mentions caught by everything together" in \
        capsys.readouterr().out


@pytest.mark.parametrize("fails_at", ["one message", "the random messages"])
def test_anonymiser_eval_stops_without_saving_when_the_name_model_fails_once(conn, secrets, monkeypatch, fails_at):
    """#338: every message after it counted as missed, and the low figure replaced a good one."""
    from tealeaves import config as cfg
    from tealeaves.privacy import names
    _archive_with_names(conn)
    cfg.set_state(conn, "anonymiser_archive_recall", {"mentions": 1})
    conn.commit()

    class Fails(_NameModel):
        def find(self, texts):
            if (len(texts) > 1) == (fails_at == "the random messages"):
                raise names.NameModelUnavailable("the name model at http://names:8082 didn't answer (ReadTimeout)")
            return super().find(texts)

    monkeypatch.setattr(names, "load", lambda c, kind: Fails(["espie"]))
    with pytest.raises(SystemExit, match=r"nothing was saved: the name model at .* didn't answer \(ReadTimeout\)"):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "gliner")
    assert cfg.get_state(conn, "anonymiser_archive_recall") == {"mentions": 1}

    class Broken(_NameModel):
        def find(self, texts):
            raise RuntimeError("the text of a message")

    if fails_at == "one message":  # a model loaded here
        monkeypatch.setattr(names, "load", lambda c, kind: Broken([]))
        with pytest.raises(SystemExit, match=r"nothing was saved: the name model failed \(RuntimeError\)\."):
            _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "gliner")


@pytest.mark.parametrize("model", [False, True])
def test_anonymiser_eval_says_when_the_extra_check_didnt_answer(conn, secrets, no_presidio, monkeypatch, capsys, model):
    import tealeaves.llm
    from tealeaves import config as cfg
    from tealeaves.privacy import anonymiser, gate, names
    _archive_with_names(conn)
    monkeypatch.setattr(gate, "reader_model", lambda c: {"model": "ollama/reader", "revision": None})

    class Sweep:
        def __init__(self, c, conn=None):
            pass

        def complete_json(self, job_type, messages, schema=None, route=None, with_names=True):
            if "is here" in messages[-1]["content"]:
                raise RuntimeError("down")
            return {"items": []}

    anonymiser._sweep_cache_clear()
    monkeypatch.setattr(tealeaves.llm, "LLM", Sweep)
    monkeypatch.setattr(names, "load", lambda c, kind: _NameModel(["espie"]))
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--name-model", "gliner" if model else "none")
    assert capsys.readouterr().out.splitlines()[1] == (
        "  1 messages were measured without the extra check, as your model didn't answer or isn't known to be on your "
        "network; the shares caught may be higher than these")
    assert cfg.get_state(conn, "anonymiser_archive_recall")["without_extra_check"] == 1


def test_anonymiser_eval_pushes_its_gpu_hold_on(conn, secrets, monkeypatch):
    from tealeaves import __main__, config as cfg
    _archive_with_names(conn)
    chat = conn.execute("SELECT id FROM chats").fetchone()[0]
    for k in range(60):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count) "
                     "VALUES (%s, %s, true, now(), 'espie says hi', 3)", (chat, f"k{k}"))
    conn.commit()
    kept = []
    __main__._archive_recall(conn, cfg.Config.load(conn), None, 100, detector=_NameModel(["espie"]),
                             keep=lambda: kept.append(1))
    assert len(kept) == 3  # 62 messages, every 50, and before the random ones


def test_docker_stop_ends_a_one_off_job_as_an_error_would(conn, secrets, monkeypatch):
    """#338: the signal ended the process at once, so the GPU stayed held and half-written weights stayed behind."""
    import signal
    from tealeaves import jobs
    from tealeaves.privacy import names, names_train
    _archive_with_names(conn)
    before, ended = signal.getsignal(signal.SIGTERM), []

    def run(conn, c, st, out, replace, gpu):
        with gpu:
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
            finally:
                os.kill(os.getpid(), signal.SIGTERM)  # a second one doesn't end the cleaning up
                ended.append(jobs.gpu_hold(conn)["by"])

    monkeypatch.setattr(names_train, "run", run)
    with pytest.raises(SystemExit) as e:
        _run("names-train")
    assert e.value.code == 143 and ended == ["name model training"] and jobs.gpu_hold(conn) is None
    conn.rollback()
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.name_model.device', '\"cuda\"', 'ui')")
    conn.commit()

    def load(c, kind):
        ended.append(jobs.gpu_hold(conn)["by"])
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)

    monkeypatch.setattr(names, "load", load)
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--archive", "--name-model", "gliner")
    assert e.value.code == 143 and ended[-1] == "name model check" and jobs.gpu_hold(conn) is None
    assert signal.getsignal(signal.SIGTERM) == before


def test_only_names_nobody_in_training_had_count_as_unseen(conn, secrets, monkeypatch, capsys):
    """#337: a held-out contact who comes later with a name the model learned doesn't make it an unseen one, and
    another training run's names say nothing about this model."""
    from tealeaves import config as cfg
    from tealeaves.privacy import names, names_train
    _archive_with_names(conn)
    model = _NameModel(["espie"], meta={"settings": {"seed": 0, "test_share": 0.5}, "trained_at": TRAINED_AT,
                                        "archive_id": cfg.archive_id(conn)})
    model.kind, model.name = "trained", "v1"
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    names_train.keep_unseen(conn, names_train.forgotten_key(), TRAINED_AT, {"espie"})
    held = next(i for i in range(9000, 9100) if names_train.held_out(i, 0, 0.5))
    conn.execute("INSERT INTO persons (id, display_name) OVERRIDING SYSTEM VALUE VALUES (%s, 'Esperanza Quill')",
                 (held,))
    conn.commit()
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained")
    state = cfg.get_state(conn, "anonymiser_archive_recall")
    assert (state["mentions"], state["held_out_mentions"], state["held_out_missed"]) == (3, 2, 0)
    assert "espie" not in str(cfg.get_state(conn, names_train.UNSEEN_KEY))  # kept as keyed hashes only
    capsys.readouterr()
    cfg.clear_state(conn, names_train.UNSEEN_KEY)
    names_train.keep_unseen(conn, names_train.forgotten_key(), "2026-12-21T00:00:00+00:00", {"espie"})  # another run's
    conn.commit()
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained")
    assert "not measured, as it isn't known here which names those are" in capsys.readouterr().out
    assert cfg.get_state(conn, "anonymiser_archive_recall")["held_out_mentions"] is None
    # the record of a model still served stays when another one is trained, for the last few runs
    names_train.keep_unseen(conn, names_train.forgotten_key(), TRAINED_AT, {"espie"})
    assert names_train.load_unseen(conn, "2026-12-21T00:00:00+00:00")("espie")
    assert names_train.load_unseen(conn, TRAINED_AT)("espie") and not names_train.load_unseen(conn, TRAINED_AT)("joy")
    for day in range(22, 27):
        names_train.keep_unseen(conn, names_train.forgotten_key(), f"2026-12-{day}T00:00:00+00:00", set())
    assert names_train.load_unseen(conn, TRAINED_AT) is None
    latest = "2026-12-26T00:00:00+00:00"
    assert names_train.load_unseen(conn, latest)
    for key in (None, b"another key"):  # it can't be read, or was changed since
        monkeypatch.setattr(names_train, "forgotten_key", lambda key=key: key)
        assert names_train.load_unseen(conn, latest) is None


def test_the_measurement_reads_what_training_reads_and_keeps_the_other_passes(conn, secrets, monkeypatch):
    """#337: service lines hold full names that are easy to catch, and kept-out and skipped chats aren't analysed."""
    from tealeaves import config as cfg
    from tealeaves.privacy import gate, names, names_train
    _archive_with_names(conn)
    before = set(names_train.random_messages(conn, 100, 1))
    chats = [conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, excluded, skipped_reason) "
                          "VALUES ('telegram', %s, 'group', %s, %s) RETURNING id", row).fetchone()[0]
             for row in (("out", True, None), ("big", False, "too_large"))]
    direct = conn.execute("SELECT id FROM chats WHERE platform_chat_id = 'e'").fetchone()[0]
    for chat, media in ((direct, "service"), (chats[0], None), (chats[1], None)):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count, media_type) "
                     "VALUES (%s, 's1', true, now(), 'Esperanza joined with Espie', 4, %s)", (chat, media))
    conn.commit()
    assert len(names_train.measured_messages(conn, ["esperanza", "espie"], 100, 7)) == 2  # not "ping @espie" (#338)
    assert set(names_train.random_messages(conn, 100, 1)) == before
    model = _NameModel(["espie"])
    model.kind, model.name = "gliner", "test/gliner"
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "gliner")
    state = cfg.get_state(conn, "anonymiser_archive_recall")
    assert state["mentions"] == 3 and state["passes"] == gate.passes(cfg.Config.load(conn))


def test_a_measurement_is_dropped_when_another_model_was_put_behind_the_name_meanwhile(conn, secrets, monkeypatch, capsys):
    """#457: half of the figure would be the old model's."""
    from tealeaves import config as cfg
    from tealeaves import llm
    from tealeaves.privacy import gate, names

    class Quiet:
        def complete_json(self, *a, **k):
            return {"items": []}

    _archive_with_names(conn)
    model = _NameModel(["espie"])
    model.kind, model.name = "gliner", "test/gliner"
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    monkeypatch.setattr(llm, "LLM", lambda c, conn=None: Quiet())
    behind = {"now": iter([])}
    monkeypatch.setattr(gate, "reader_model", lambda c: next(behind["now"], None))

    def measure(*models):
        behind["now"] = iter([m and {"model": m, "revision": None} for m in models])
        with pytest.raises(SystemExit) as e:
            _run("anonymiser-eval", "--archive", "--name-model", "gliner")
        return e.value.code

    assert "another model was put behind" in measure("a", "b")
    assert cfg.get_state(conn, "anonymiser_archive_recall") is None
    assert "another model was put behind" in measure("a", None)
    assert cfg.get_state(conn, "anonymiser_archive_recall") is None
    measure("a", "a")
    assert cfg.get_state(conn, "anonymiser_archive_recall")["made_with"]["reader"] == {"model": "a", "revision": None}
    assert gate.UNKNOWN_READER not in capsys.readouterr().out
    measure(None, None)   # the counts are still worth reading
    assert gate.UNKNOWN_READER in capsys.readouterr().out
    conn.rollback()
    assert cfg.get_state(conn, "anonymiser_archive_recall")["made_with"]["reader"] is None


def test_a_hyphenated_name_half_replaced_counts_as_missed_on_the_archive(conn, secrets):
    """#321: what is left of it isn't a name on its own, so it counted as caught."""
    from tealeaves import __main__, config as cfg
    _archive_with_names(conn)
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Esperanza Villalobos'").fetchone()[0]
    conn.execute("UPDATE persons SET display_name = 'Zor-Blax Vey', nicknames = '{}' WHERE id = %s", (pid,))
    conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count) "
                 "SELECT id, 'h1', true, now(), 'see zor-blax later', 3 FROM chats")
    conn.commit()
    r = __main__._archive_recall(conn, cfg.Config.load(conn), None, 100, detector=_NameModel(["zor"]), split=lambda *_: True)
    assert (r["mentions"], r["missed_with_model_caps"], r["held_out_missed"]) == (1, 1, 1)


@pytest.mark.parametrize("trained_on,why", [
    ({"archive_id": "another"}, "the model was trained on another archive"),
    ({}, "it isn't known which archive the model was trained on"),
])
def test_anonymiser_eval_keeps_no_held_out_figure_for_weights_of_another_archive(conn, secrets, monkeypatch, capsys,
                                                                               trained_on, why):
    """#231: ids mean other people in another archive, so who the model held out can't be told here."""
    from tealeaves import config as cfg
    from tealeaves.privacy import names, names_train
    _archive_with_names(conn)
    cfg.archive_id(conn)
    conn.commit()
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Esperanza Villalobos'").fetchone()[0]
    seed = next(s for s in range(100) if names_train.held_out(pid, s, 0.5))
    model = _NameModel(["espie"], meta={"settings": {"seed": seed, "test_share": 0.5}, **trained_on})
    model.kind, model.name = "trained", "v1"
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained")
    assert f"  people a trained model never saw: not measured, as {why}" in capsys.readouterr().out.splitlines()
    state = cfg.get_state(conn, "anonymiser_archive_recall")
    assert state["held_out_mentions"] is None and state["held_out_missed"] is None and state["mentions"] == 3
    assert state["model"]["archive_id"] == trained_on.get("archive_id")


def test_anonymiser_eval_counts_nobody_as_held_out_of_weights_measured_in_groups(conn, secrets, monkeypatch, capsys):
    """#316: such a model learned everyone's names, so what it catches of them says nothing about unknown names."""
    from tealeaves import config as cfg
    from tealeaves.privacy import names, names_train
    _archive_with_names(conn)
    settings = {"seed": 7, "test_share": 0.0, "groups": 3}
    names_train.keep_unseen(conn, names_train.forgotten_key(), TRAINED_AT, set())
    model = _NameModel(["espie"], meta={"settings": settings, "trained_at": TRAINED_AT, "archive_id": cfg.archive_id(conn)})
    conn.commit()
    model.kind, model.name = "trained", "v1"
    monkeypatch.setattr(names, "load", lambda c, kind: model)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained")
    assert "measured in 3 groups when it was trained" in capsys.readouterr().out
    assert cfg.get_state(conn, "anonymiser_archive_recall")["held_out_mentions"] is None
    del settings["groups"]  # nobody was held out, so no name is unseen
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained")
    assert cfg.get_state(conn, "anonymiser_archive_recall")["held_out_mentions"] == 0


def test_anonymiser_eval_asks_the_names_service_when_it_is_switched_on(conn, secrets, monkeypatch, capsys):
    from tealeaves.privacy import names
    _archive_with_names(conn)
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.name_model.enabled', 'true', 'ui')")
    conn.commit()
    urls = []

    from tealeaves import config as cfg
    from tealeaves.privacy import names_train
    names_train.keep_unseen(conn, names_train.forgotten_key(), TRAINED_AT, {"esperanza", "espie"})
    serving = {"kind": "trained", "model": "v1", "threshold": 0.5, "trained_at": TRAINED_AT,
               "seed": 7, "test_share": 0.5, "archive_id": cfg.archive_id(conn)}
    conn.commit()
    answer = {"ok": True, **serving}

    class Remote(_NameModel):
        kind = "service"

        def __init__(self, url, timeout):
            urls.append((url, timeout))
            super().__init__(["espie"])
            self.name = self.url = url

        def health(self):
            return answer

    monkeypatch.setattr(names, "RemoteDetector", Remote)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep")
    assert ("http://names:8082", 60.0) in urls
    out = capsys.readouterr().out
    assert "the name model alone (service, http://names:8082)" in out
    # the names the served model never saw count as held out, not the default split
    assert "  people a trained model never saw: 3 of 3 (100.0%) mentions caught by everything together" in out
    assert cfg.get_state(conn, "anonymiser_archive_recall")["model"] == serving  # what the service said it serves
    answer = {"ok": False}
    with pytest.raises(SystemExit, match="the names service at http://names:8082 isn't answering"):
        _run("anonymiser-eval", "--archive", "--no-sweep")
    # --name-model none measures without it, as before
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "none")
    assert len(capsys.readouterr().out.splitlines()) == 3


def test_anonymiser_eval_without_the_libraries_or_the_weights_says_so(conn, secrets, monkeypatch):
    from tealeaves.privacy import names
    _archive_with_names(conn)

    def no_torch(c, kind):
        raise ImportError("torch")

    monkeypatch.setattr(names, "load", no_torch)
    with pytest.raises(SystemExit, match="needs the GPU image"):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "gliner")
    monkeypatch.undo()
    with pytest.raises(SystemExit, match="no trained name model at /models/names/v1"):
        _run("anonymiser-eval", "--archive", "--no-sweep", "--name-model", "trained")


def test_names_train_waits_for_the_gpu_then_trains_into_the_configured_folder(conn, secrets, monkeypatch):
    from tealeaves.privacy import names_train
    from tealeaves import jobs
    runs, waited, held = [], [], []
    monkeypatch.setattr(names_train, "gpu_free", lambda conn, wait, *rest: waited.append(wait))

    def run(conn, c, st, out, replace, gpu):
        held.append(jobs.gpu_hold(conn))  # not held while the data is built
        if gpu is not None:
            with gpu as keep:
                held.append(jobs.gpu_hold(conn))
                keep()  # pushes the hold on
        runs.append((st, out, replace))

    monkeypatch.setattr(names_train, "run", run)
    _run("names-train", "--epochs", "2", "--seed", "3", "--test-share", "0.25", "--max-messages", "500")
    st, out, replace = runs[-1]
    assert waited == [True] and out == "/models/names/v1" and replace is False
    assert held[-2] is None and held[-1]["by"] == "name model training"  # the GPU queue is held while it trains
    assert jobs.gpu_hold(conn) is None  # and let go after
    assert (st.epochs, st.seed, st.test_share, st.max_messages, st.base, st.device) == (2, 3, 0.25, 500,
                                                                                        "xlm-roberta-base", "auto")
    _run("names-train", "--device", "cpu", "--out", "/models/names/v2", "--replace", "--no-wait")
    assert waited == [True] and runs[-1][1:] == ("/models/names/v2", True)  # on the CPU it doesn't wait
    assert held[-1] is None  # or hold the GPU
    _run("names-train", "--no-wait", "--flag-with-gliner")
    assert waited == [True, False, False]  # checked before the data is built, and again before the hold
    assert runs[-1][0].flag_with_gliner and not runs[0][0].flag_with_gliner
    for args, groups in (([], 0), (["--groups"], 5), (["--groups", "3"], 3)):
        _run("names-train", "--device", "cpu", *args)
        assert runs.pop()[0].groups == groups
    with pytest.raises(SystemExit):
        _run("names-train", "--device", "cpu", "--groups", "1")
    jobs.hold_gpu(conn, "other", "name model check", 1)
    conn.commit()
    with pytest.raises(SystemExit, match="name model check holds the GPU"):
        _run("names-train", "--no-wait")
    assert len(runs) == 3  # stopped before building anything
    jobs.release_gpu(conn)
    conn.commit()

    def no_torch(conn, c, st, out, replace, gpu):
        raise ImportError("torch")

    monkeypatch.setattr(names_train, "run", no_torch)
    with pytest.raises(SystemExit, match="needs the GPU image"):
        _run("names-train", "--device", "cpu")


def test_anonymiser_eval_with_the_model_sweep(conn, secrets, testset, monkeypatch, capsys):
    import tealeaves.llm
    from tealeaves import config as cfg

    class SweepModel:
        def __init__(self, c, conn=None):
            pass

        def complete_json(self, job_type, messages, schema=None, route=None, with_names=True):
            text = messages[-1]["content"]
            return {"items": [{"text": "Zorblax Quint", "kind": "person"}] if "Zorblax Quint" in text else []}

    monkeypatch.setattr(tealeaves.llm, "LLM", SweepModel)
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", str(testset), "--min", "1")
    assert e.value.code == 0
    assert "recall 100.0%" in capsys.readouterr().out
    assert cfg.get_state(conn, "anonymiser_recall")["sweep"] is True


def test_anonymiser_eval_default_test_set(conn, secrets, capsys):
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--no-sweep")
    out = capsys.readouterr().out
    n = sum(len(json.loads(line)["must_remove"])
            for line in (Path(__file__).parent / "anonymiser_testset.jsonl").read_text().splitlines() if line.strip())
    assert f"on {n} identifying strings" in out


def _seed_sessions(conn, n_sessions=2, per_session=6):
    from tealeaves import config as cfg
    me = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Test Owner', true) RETURNING id").fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    ana = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana Example', true) RETURNING id").fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'd1', 'direct', %s) RETURNING id""", (ana,)).fetchone()[0]
    short = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                            VALUES ('telegram', 'd2', 'direct', %s) RETURNING id""", (ana,)).fetchone()[0]
    t0 = datetime(2026, 11, 1, 10, tzinfo=timezone.utc)
    sids = []
    for s in range(n_sessions):
        start = t0 + timedelta(days=s)
        ids = []
        for i in range(per_session):
            ids.append(conn.execute(
                """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                (chat, f"{s}-{i}", me if i % 2 else ana, bool(i % 2), start + timedelta(minutes=i),
                 f"line {s}.{i}")).fetchone()[0])
        sids.append(conn.execute(
            """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                     gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, %s, 1, 'h') RETURNING id""",
            (chat, start, start + timedelta(minutes=per_session), ids[0], ids[-1], per_session)).fetchone()[0])
    # too short for the bake-off
    m = conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                        VALUES (%s, 'x', %s, false, %s, 'hi') RETURNING id""", (short, ana, t0)).fetchone()[0]
    conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                          message_count, gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, 1, 1, 'h')""",
                 (short, t0, t0, m, m))
    conn.commit()
    return sids


@pytest.mark.usefixtures("models_here")
def test_model_bakeoff_puts_both_models_on_the_checks_page(conn, secrets, monkeypatch, capsys):
    import tealeaves.llm
    from tealeaves import checks
    from tealeaves import config as cfg
    sids = _seed_sessions(conn, n_sessions=3)
    for job in cfg.CHECK_JOB_TYPES:  # Claude's ratings and picks switched on, so Claude takes the pairs (#41)
        cfg.set_ui_setting(conn, f"analysis.routes.{job}", "mcp")
    conn.commit()
    seen = []

    class TwoModels:
        requests = ()

        def __init__(self, c, conn=None):
            pass

        def unload_models(self):
            pass

        def chat(self, model, messages, schema=None, max_tokens=None):
            seen.append((model, messages))
            if model == "model-b" and len(seen) == 4:  # model-b's first conversation, after model-a's three
                return "not json at all", {}
            return '```json\n{"summary": "they planned dinner", "mood": "warm", "topics": ["dinner"]}\n```', {}

    monkeypatch.setattr(tealeaves.llm, "LLM", TwoModels)
    _run("model-bakeoff", "--model-a", "model-a", "--model-b", "model-b", "-n", "5")
    out = capsys.readouterr().out
    assert "Model comparison ready on the Checks page (/checks/" in out and ": 2 pairs, which the reviewing model judges next." in out
    assert "model-b: " in out and "1 of 3 failed or not valid, no agreement figure" in out
    assert "No labelled conversations yet" in out
    (batch,) = [b for b in checks.batches(conn) if b["purpose"] == "model"]  # Claude's label batches start too (#176)
    assert (batch["purpose"], batch["kind"], batch["total"], batch["title"]) == \
        ("model", "pairs", 2, "Model comparison: 2 conversations (the reviewing model's labels)")
    assert batch["sides"]["a"]["label"] == "model-a" and batch["sides"]["b"]["failed"] == 1
    rows = conn.execute("SELECT session_id, text_a, text_b, subject FROM check_items WHERE batch_id = %s ORDER BY position",
                        (batch["id"],)).fetchall()
    assert {r[0] for r in rows} < set(sids) and len(rows) == 2  # the one-message session is left out
    assert rows[0][1] == "they planned dinner Mood: warm. Topics: dinner." and rows[0][3].startswith("a conversation with Ana")
    assert len(seen) == 6 and "Test Owner" in seen[0][1][0]["content"]
    assert seen[0][1][1]["content"].count("Ana Example") == 3


@pytest.mark.usefixtures("models_here")
def test_model_bakeoff_with_nothing_valid_says_so(conn, secrets, monkeypatch):
    import tealeaves.llm
    from tealeaves import config as cfg
    from tealeaves.privacy import gate
    _seed_sessions(conn)

    class Broken:
        requests = ()

        def __init__(self, c, conn=None):
            pass

        def unload_models(self):
            pass

        def chat(self, model, messages, schema=None, max_tokens=None):
            return "nope", {}

    monkeypatch.setattr(tealeaves.llm, "LLM", Broken)
    with pytest.raises(SystemExit, match="no conversation got a valid summary from both models"):
        _run("model-bakeoff", "-n", "2")
    assert cfg.get_state(conn, gate.READ_BY_HAND_KEY)  # they did read, though no batch says so (#296)
    assert conn.execute("SELECT count(*) FROM check_batches WHERE purpose = 'model'").fetchone()[0] == 0


def test_python_dash_m_runs_main(tmp_path, monkeypatch, capsys):
    import runpy
    import sys
    monkeypatch.setattr(sys, "argv", ["tealeaves", "synth", "--out", str(tmp_path / "s.json")])
    monkeypatch.delitem(sys.modules, "tealeaves.__main__", raising=False)  # run it fresh, as python -m does
    runpy.run_module("tealeaves", run_name="__main__")
    assert _last_json(capsys.readouterr().out)["chats"] == 18


@pytest.mark.usefixtures("models_here")
def test_slots_check_compares_one_at_a_time_with_several_at_once(conn, secrets, monkeypatch, capsys):
    import tealeaves.__main__ as cli
    import tealeaves.llm
    from tealeaves import config as cfg
    from tealeaves.privacy import gate
    _seed_sessions(conn, n_sessions=3)
    calls = []

    class Steady:
        local_alias, requests = "local-reader", ()

        def __init__(self, c, conn=None):
            self.drift = False

        def chat(self, model, messages, temperature=None, schema=None, max_tokens=None):
            assert max_tokens == 1024  # capped at the summary's answer room (#200)
            calls.append((model, temperature, schema is not None))
            n = len(calls)
            return ('{"summary": "same"}' if not (Steady.drift and n == 5) else '{"summary": "other"}'), {}

    Steady.drift = False
    monkeypatch.setattr(tealeaves.llm, "LLM", Steady)
    monkeypatch.setattr(cli, "_gpu_memory", lambda: "1000 MiB, 16000 MiB")
    _run("slots-check", "-n", "5")
    out = capsys.readouterr().out
    assert "3 conversations, summarised at temperature 0 by local-reader." in out  # the short one is left out
    assert "Answers identical one at a time and 2 at once: 3 of 3." in out
    assert "GPU memory in use (used, total): before 1000 MiB, 16000 MiB" in out
    assert "set analysis.model_slots: 2 with llama-server --parallel 2." in out
    assert calls[0] == ("local-reader", 0, True) and cfg.get_state(conn, gate.READ_BY_HAND_KEY)
    Steady.drift = True
    calls.clear()
    with pytest.raises(SystemExit) as e:
        _run("slots-check", "--slots", "3")
    assert e.value.code == 1 and "Some answers changed: keep analysis.model_slots at 1." in capsys.readouterr().out


@pytest.mark.usefixtures("models_here")
def test_slots_check_needs_conversations_and_reads_no_gpu_quietly(conn, secrets, monkeypatch):
    import subprocess
    import tealeaves.__main__ as cli
    from tealeaves import config as cfg
    from tealeaves.privacy import gate
    me = conn.execute("INSERT INTO persons (display_name) VALUES ('Me') RETURNING id").fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    conn.commit()
    with pytest.raises(SystemExit, match="no conversation of six messages or more"):
        _run("slots-check")
    assert not cfg.get_state(conn, gate.READ_BY_HAND_KEY)

    def missing(*a, **kw):
        raise FileNotFoundError("nvidia-smi")
    monkeypatch.setattr(subprocess, "run", missing)
    assert cli._gpu_memory() is None
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "1 MiB, 2 MiB\n3 MiB, 4 MiB\n"})())
    assert cli._gpu_memory() == "1 MiB, 2 MiB; 3 MiB, 4 MiB"
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 9, "stdout": ""})())
    assert cli._gpu_memory() is None


def test_every_module_loads_on_its_own():
    """Two that need each other can load in one order and not in the other, and each command starts with a different one."""
    code = """
import importlib, pkgutil, sys, tealeaves
names = [m.name for m in pkgutil.walk_packages(tealeaves.__path__, "tealeaves.") if not m.name.endswith("__main__")]
for name in names:
    for old in [m for m in sys.modules if m.split(".")[0] == "tealeaves"]:
        del sys.modules[old]
    try:
        importlib.import_module(name)
    except ImportError as e:
        print(name, e)
print(len(names) > 50)
"""
    import subprocess
    import sys
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert ran.stdout == "True\n", ran.stdout + ran.stderr
