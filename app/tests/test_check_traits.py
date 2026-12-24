"""#37: Claude rates the traits too, as a second rater, through the MCP work queue, from the same pseudonymised
summaries the local model's label finding was made from; and the local model rates closeness (#39). The privacy
test uses test_check_jobs' person with a distinctive name and a nickname, written into the summaries too."""
import json
import os

import pytest

pytest.importorskip("psycopg")

from test_check_jobs import NAME, NICK, SECRETS, _archive, _as, _caller, _cfg  # noqa: E402

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TRAITS_ON = {"check_traits": "mcp"}


@pytest.fixture(autouse=True)
def _gate(gate_open):
    """Tasks go out only while the privacy gate is open (#3)."""


@pytest.fixture()
def keys(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from test_check_jobs import BASE_YAML, _routes
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text(BASE_YAML + "analysis:\n" + _routes(check_traits="mcp")
                                          + "  claude:\n    require_preview: never\n")
    return tmp_path


def _label(conn, pid, sessions, scores: dict, closeness=None):
    """The local model's label finding for pid, made from `sessions`' summaries."""
    payload = {"big_five": {k: {"score": v, "confidence": 0.6, "evidence": sessions[:1]} for k, v in scores.items()}}
    if closeness is not None:
        payload["closeness"] = {"score": closeness, "confidence": 0.5, "evidence": sessions[:1]}
    return conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload, input_ref)
           VALUES ('label', %s, %s, 'local', 'local-reader-alt', 'person_labels.v4', %s, %s) RETURNING id""",
        (f"person_labels|person:{pid}|{len(scores)}", pid, json.dumps(payload),
         json.dumps({"session_ids": sessions}))).fetchone()[0]


def _summaries(conn, arch):
    for k, sid in enumerate(arch["sessions"]):
        conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version,
                                     payload) VALUES ('summary', %s, %s, %s, %s, 'local', 'm', 'v1', %s)""",
            (f"summary|{sid}", arch["pid"], arch["chat"], sid,
             json.dumps({"summary": f"{NICK} told Self about the trip with the {NAME.split()[1]} family, part {k}."})))


def _answer(top_open=3, closeness=5):
    from tealeaves import checks
    out = {k: {"score": 3, "confidence": 0.4} for k, _n, _t in checks.TRAIT_FIELDS}
    out["openness"] = {"score": top_open, "confidence": 0.6}
    out["closeness"] = {"score": closeness, "confidence": 0.3}
    return out


def test_closeness_is_kept_on_its_own_scale_of_seven():
    from tealeaves.analysis import llm_jobs
    res = {"big_five": {}, "closeness": {"score": 6, "confidence": 0.5, "evidence": ["S1"]},
           "politeness": {"score": 6, "confidence": 0.5, "evidence": ["S1"]}}
    labels, _conf = llm_jobs._clean_labels(res, {"S1": 11}, False)
    assert labels["closeness"]["score"] == 6.0 and labels["politeness"]["score"] == 5.0  # 1 to 7 against 1 to 5
    labels, _conf = llm_jobs._clean_labels({"closeness": {"score": 9, "evidence": ["S1"]}}, {"S1": 11}, False)
    assert labels["closeness"]["score"] == 7.0
    version, template = llm_jobs.load_prompt("person_labels")
    assert version.endswith("v4") and '"closeness": C' in template


def test_the_answer_schema_holds_every_rating_on_its_own_scale():
    import jsonschema
    from tealeaves import check_jobs, checks
    schema = check_jobs.KINDS["check_traits"].schema
    jsonschema.validate(_answer(), schema)
    bad = _answer()
    bad["openness"]["score"] = 6  # past 5
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)
    jsonschema.validate(_answer(closeness=7), schema)
    assert len(schema["required"]) == len(checks.TRAIT_FIELDS) == 15
    assert check_jobs.KINDS["check_traits"].value(_answer())["closeness"] == {"score": 5, "confidence": 0.3}


@needs_db
def test_a_batch_has_one_item_per_tracked_person_and_new_labels_get_a_new_batch(conn):
    from tealeaves import check_jobs, checks
    arch = _archive(conn)
    with pytest.raises(checks.CheckError):
        checks.create_traits_batch(conn)  # nobody described yet
    old = _label(conn, arch["pid"], arch["sessions"], {"openness": 4})
    out = check_jobs.start(conn, _cfg(analysis__routes=TRAITS_ON))
    assert out["check_traits"].startswith("batch ")
    (batch,) = [b for b in checks.batches(conn) if b["kind"] == "traits"]
    assert batch["claude"] and batch["total"] == 1 and batch["title"] == "Claude's labels: traits of 1 people"
    assert check_jobs.start(conn, _cfg(analysis__routes=TRAITS_ON))["check_traits"] == "nothing to do"
    assert check_jobs.drop_unsendable(conn, batch["id"]) == 0  # a person's item has no conversation, and stays
    new = _label(conn, arch["pid"], arch["sessions"], {"openness": 2, "extraversion": 3})
    conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (new, old))
    assert check_jobs.start(conn, _cfg(analysis__routes=TRAITS_ON))["check_traits"].startswith("batch ")
    assert check_jobs.start(conn, _cfg())["check_traits"] == "off"  # off until switched on


@needs_db
def test_claude_rates_over_mcp_from_the_summaries_and_no_real_name_is_served(conn, keys):
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    _summaries(conn, arch)
    fid = _label(conn, arch["pid"], arch["sessions"], {"openness": 4}, closeness=5)
    check_jobs.start(conn, _cfg(analysis__routes={"check_labels": "none", "check_short": "none",
                                                  "check_pairs": "none", **TRAITS_ON}))
    conn.commit()
    caller = _caller(conn)
    listed = _as(caller, server.work_list)["batches"]
    assert [(b["kind"], b["to_label"]) for b in listed] == [("trait rating", 1)]
    out = _as(caller, server.work_next, kind="trait rating")
    (task,) = out["tasks"]
    assert set(task) == {"task", "kind", "instructions", "answer_schema", "summaries"}
    assert task["summaries"].startswith("S1: ") and task["summaries"].count("\nS") == 2  # three summaries
    assert "Self" in task["instructions"] and "closeness" in task["instructions"]
    from tealeaves.analysis import llm_jobs  # the fixed text goes out exactly as written (#56)
    assert task["instructions"] == llm_jobs.fill(llm_jobs.load_prompt("check_traits")[1], owner="Self")
    assert json.dumps(task["answer_schema"], sort_keys=True) == \
        json.dumps(check_jobs.SCHEMAS["check_traits"], sort_keys=True)
    text = json.dumps(out, ensure_ascii=False).lower()
    for secret in SECRETS:
        assert secret.lower() not in text
    assert "person_" in text
    res = _as(caller, server.work_submit, task["task"], _answer(), model="claude-opus-5-5")
    assert res["left"] == 0
    answer, by, model, version, finding = conn.execute(
        "SELECT answer, labelled_by, label_model, prompt_version, finding_id FROM check_items").fetchone()
    assert (by, model, finding) == ("claude", "claude-opus-5-5", fid) and version.endswith("v1")
    assert answer["openness"] == {"score": 3, "confidence": 0.6}
    logged = " ".join(w for (w,) in conn.execute("SELECT what FROM outbound_log").fetchall()).lower()
    assert not any(s.lower() in logged for s in SECRETS)
    assert checks.get_batch(conn, listed[0]["batch"])["finished"]


@needs_db
def test_agreement_per_trait_needs_five_people_and_says_whether_the_two_agree(conn):
    from tealeaves import checks
    from tealeaves import config as cfg
    me = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Test Owner', true) RETURNING id"
                      ).fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    people = [conn.execute("INSERT INTO persons (display_name, tracked) VALUES (%s, true) RETURNING id",
                           (f"P{k}",)).fetchone()[0] for k in range(6)]
    for k, pid in enumerate(people):
        _label(conn, pid, [], {"openness": 1 + k % 5, "extraversion": 5 - k % 5}, closeness=1 + k)
    bid = checks.create_traits_batch(conn)
    items = conn.execute("SELECT id, person_ids[1] FROM check_items WHERE batch_id = %s ORDER BY position",
                         (bid,)).fetchall()
    for n, (iid, pid) in enumerate(items):
        k = people.index(pid)
        answer = _answer(top_open=1 + k % 5, closeness=min(7, 1 + k))
        answer["extraversion"] = {"score": 1 + k % 5, "confidence": 0.5}  # the reverse of the local order
        checks.record_claude(conn, bid, iid, answer, "claude-opus-5-5", "check_traits.v1", None)
        if n == 3:
            early = {t["key"]: t for t in checks.trait_agreement(conn, bid)["traits"]}
            assert early["openness"]["rho"] is None and early["openness"]["people"] == 4  # too few yet
    result = {t["key"]: t for t in checks.trait_agreement(conn, bid)["traits"]}
    assert result["openness"]["agree"] is True and result["openness"]["rho"] > 0.9
    assert result["extraversion"]["agree"] is False and result["extraversion"]["rho"] < 0
    assert result["closeness"]["rho"] == pytest.approx(1.0) and result["closeness"]["top"] == 7
    assert result["warmth"]["people"] == 0 and result["warmth"]["rho"] is None  # the local model gave none
    conn.commit()
    from test_messaging_share import _client
    page = " ".join(_client().get(f"/checks/{bid}").text.split())
    assert "Claude's ratings against the local model's" in page
    assert "<td>Openness</td>" in page and "Agree" in page and "Disagree" in page and "Too few people yet" in page
    assert "consistent, not that they are right" in page
