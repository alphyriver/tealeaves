"""The Requests page says what really happens with the settings in force (#101): what your own model
reads, and whether requests to an outside model wait for your OK. Needs DATABASE_URL (see conftest.py) except the
template check."""
import os
import pathlib
import re

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "tealeaves" / "api" / "templates"


@pytest.fixture
def key(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


def _page(path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = TestClient(app).get(path).text.split("<main", 1)[1]
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


@needs_db
def test_with_sending_off_only_the_reviewing_models_checks_can_ask(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", False)
    conn.commit()
    assert "Sending to an outside model is off, so only checks by the reviewing model can ask." in _page("/requests")


@needs_db
def test_with_sending_on_requests_wait_for_approval(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "always")
    conn.commit()
    page = _page("/requests")
    assert "Nothing goes until you approve it. Preview shows exactly what would be sent. Nothing is waiting for your OK." in page
    assert "Approved for 30 days" not in page  # every request asks, so no kind can be let through


@needs_db
def test_send_without_asking_and_stand_ins_are_said_plainly(conn, key):
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "analysis.outside.enabled", True)
    cfg.set_ui_setting(conn, "analysis.outside.require_preview", "never")
    cfg.set_ui_setting(conn, "analysis.own_model_reads", "stand_ins")
    conn.commit()
    page = _page("/requests")
    assert ("Requests go without asking, so nothing waits here. To be asked first, set "
            "TEALEAVES__ANALYSIS__OUTSIDE__REQUIRE_PREVIEW=per_job_type in .env and run docker compose up -d .") in page
    assert "until you approve it" not in page


HOME_ASK = "It also answers your questions on Ask, which never go to an outside model."
AWAY = "so it reads your chats, and your questions on Ask, with stand-ins for the names the app finds."
WAITS = ("Text for your own model doesn't wait for every check, only for the name finder and the name model to work where they "
         "are switched on. A name that the app doesn't know can be missed.")


@needs_db
@pytest.mark.parametrize("reads", ["names", "stand_ins"])
@pytest.mark.parametrize("place", ["lan", "outside", "unknown"])
def test_the_checks_page_says_what_your_own_model_reads_and_where(conn, key, monkeypatch, place, reads):
    """Outside, or at a place that isn't known, it reads stand-ins whatever Settings says, and not on your network (#481)."""
    from tealeaves import config as cfg
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    cfg.set_ui_setting(conn, "analysis.own_model_reads", reads)
    conn.commit()
    says = {"lan": "Your own model reads your chats on your network, with "
                   + {"names": "real names. ", "stand_ins": "stand-ins for the names the app finds, as chosen in Settings. "}[reads] + HOME_ASK,
            "outside": "Your own model counts as outside your network, " + AWAY,
            "unknown": "The app can't tell where your own model runs, " + AWAY}
    page = _page("/requests/checks").replace("&#39;", "'")
    assert [p for p, words in says.items() if words in page] == [place]
    assert ("on your network, with" in page) == ("never go to an outside model" in page) == (place == "lan")
    assert (WAITS in page) == (place != "lan")
    assert "Anything sent to an outside model or a connected app first goes through these checks" in page


@needs_db
@pytest.mark.parametrize("place, says", [
    ("lan", "Your own model answers on your network from the conversation summaries, and names the conversations it used. "
            "Nothing is sent to an outside model."),
    ("outside", "Your own model answers from the conversation summaries, and names the conversations it used. It counts as "
                "outside your network, so it reads your question and the summaries with stand-ins for the names the "
                "app finds, but a name can be missed."),
    ("unknown", "Your own model answers from the conversation summaries, and names the conversations it used. The app can't "
                "tell where it runs, so it reads your question and the summaries with stand-ins for the names the "
                "app finds, but a name can be missed.")])
def test_the_ask_page_says_where_a_question_goes(conn, key, monkeypatch, place, says):
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    page = _page("/ask").replace("&#39;", "'")
    assert says in page and ("Nothing is sent to an outside model" in page) == (place == "lan")


@needs_db
@pytest.mark.parametrize("place, says", [
    ("lan", None), ("outside", "your own model counts as outside it."), ("unknown", "the app can't tell where your own model runs.")])
def test_sharing_says_when_no_doesnt_keep_text_on_your_network(conn, key, monkeypatch, place, says):
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    page = _page("/settings/sharing").replace("&#39;", "'")
    assert "What may be sent to an outside model or a connected app. Anything sent there uses stand-ins" in page
    assert ("No doesn't keep text on your network now" in page) == bool(says)
    assert not says or f"No doesn't keep text on your network now: {says} It still reads your chats, with stand-ins" in page


@needs_db
def test_the_demo_says_that_no_model_reads(conn, key, monkeypatch):
    from tealeaves.privacy import gate
    monkeypatch.setattr(gate, "reader_place", lambda c: "unknown")
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    page = _page("/requests/checks").replace("&#39;", "'")
    assert "The demo runs no model: its invented chats were read beforehand." in page
    assert AWAY not in page and WAITS not in page and HOME_ASK not in page
    assert "Nothing is sent to an outside model." in _page("/ask")
    assert "No doesn't keep text" not in _page("/settings/sharing").replace("&#39;", "'")


def test_the_mcp_link_says_it_reloads():
    page = (TEMPLATES / "apps.html").read_text()
    assert ">Reload to check again</a>" in page and "Check again now" not in page


# ---------- no promise that the checks can't keep (#643) ----------

def test_nothing_says_that_no_name_ever_goes_out():
    """The checks can miss a name, so no text of the app or the docs says that an outside model or an app never gets one."""
    app = pathlib.Path(__file__).parents[1]
    texts = [*(app / "tealeaves").rglob("*.html"), *(app / "tealeaves").rglob("*.py"), app.parent / "README.md",
             *(p for p in (app.parent / "docs").rglob("*.md") if "history" not in p.parts)]
    promise = re.compile(r"stand-ins[^.]{0,30},?\s+(?:and\s+)?never\s+(?:real\s+)?names\b|stand-ins[^.]{0,20}\s+in\s+place\s+of\s+(?:(?:every|all|the|real)\s+)*names?\b")
    says = {p.name for p in texts if promise.search(re.sub(r'"\s*\n\s*f?"', "", p.read_text()))}
    assert not says


@needs_db
@pytest.mark.parametrize("path", ["/apps", "/requests/checks"])
def test_the_short_line_links_to_what_can_be_missed(conn, key, path):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    assert "/docs/reference/privacy.md#known-limits" in TestClient(app).get(path).text
    docs = pathlib.Path(__file__).parents[2] / "docs" / "reference" / "privacy.md"
    assert "\n### Known limits\n" in docs.read_text()
