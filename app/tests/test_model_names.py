"""What a connected client gives as its model: kept only when it looks like the name of one (checks.model_name). Names of people are made
up."""
import os

import pytest

from tealeaves import checks


@pytest.mark.parametrize("said", [
    "claude-opus-5-5", "Claude Opus 5.5", "anthropic/claude-sonnet-4-20250514", "us.anthropic.claude-haiku-4-5", "gpt-5", "GPT-4o mini", "gpt5", "qwen3:14b",
    "gemini-2.5-pro", "llama3.1:8b-instruct-q4_k", "deepseek-r1", "mistral-small-2506", "example-reviewer-1",
    "o3-mini", "o3", "o4-mini-high", "sonar-pro", "sonar-reasoning-pro", "command r+", "command-r-plus", "command-r7b", "gpt-4.1", "gpt-oss:120b", "claude-3-5-sonnet-20241022",
    "deepseek-r1-0528", "mixtral:8x7b", "llama-3.3-70b-versatile", "kimi-k2", "glm-4.6", "gemma-3n-e4b-it", "qwen3-235b-a22b-2507", "qwen2.5-coder:32b"])
def test_the_name_of_a_model_stays(said):
    assert checks.model_name(said) == checks.model_name(f"  {said}\n") == said


@pytest.mark.parametrize("said", [
    "Zorbina", "Zorbina Vexmar", "Zorbina-1", "claude zorbina", "claude-opus-5 for Zorbina", "gpt-5 81234567", "gpt 812 345 67", "gpt-5 1990-04-01",
    "gpt-19900401", "claude", "opus sonnet " * 9, "claude-5 克莱", "5",
    "gpt-zo1-rb1-in1-a1", "gpt z1 o2 r3", "gpt-s-m-l-k", "gpt 8 1 2 3", "gpt 81 23 45", "gpt-5-5-5", "gpt q4 q5 q6", "command a r k", "command", "claude mini mini", "gpt-123", "gpt５", {"zorbina": 1}, "-"])
def test_anything_else_is_another_model(said):
    assert checks.model_name(said) == checks.OTHER_MODEL


def test_an_unknown_provider_goes_and_its_model_stays():
    assert checks.model_name("zorbina/vexmar/gpt-5") == "gpt-5" and checks.model_name("gpt-5/zorbina") == checks.model_name("zorbina/") == checks.OTHER_MODEL


def test_no_model():
    assert checks.model_name(None) == checks.model_name(" ") == checks.NO_MODEL


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
@pytest.mark.parametrize("how", ["forget", "delete the chat"])
def test_what_was_kept_before_goes_with_a_person(conn, how):
    from test_cov_mcp_server import _person

    from tealeaves import chats
    from tealeaves.privacy import forget
    pid = _person(conn, "Zorbina Vexmar", tracked=True)
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'd1', 'direct', %s) RETURNING id""", (pid,)).fetchone()[0]
    batch = conn.execute("INSERT INTO check_batches (kind, title, purpose) VALUES ('traits', 't', 'p') RETURNING id").fetchone()[0]
    for n, said in enumerate(("Zorbina Vexmar", "claude-opus-5", None)):
        conn.execute("INSERT INTO check_items (batch_id, position, subject, label_model) VALUES (%s, %s, 'x', %s)", (batch, n, said))
    conn.commit()
    if how == "forget":
        forget.forget(conn, pid)
    else:
        chats.delete(conn, chat, keep_out=False)
    assert [m for m, in conn.execute("SELECT label_model FROM check_items ORDER BY position")] == [checks.OTHER_MODEL, "claude-opus-5", None]
