"""What can stay after a chat is deleted or a person is forgotten (#403), for the page that asks and for the message
afterwards. The delete itself is in chats.delete and privacy/forget.py; docs/reference/privacy.md has the whole account.

Only what applies to this install is listed: a kind of copy is named once there is a sign that one was made. Each item
is worked out before the delete, as it needs the messages that go.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .run_export import MANIFEST


@dataclass(frozen=True)
class Left:
    """text: one line of "This can stay". todo: what is left to do about it afterwards, if anything."""
    key: str
    text: str
    todo: str = ""


def _any(conn, sql: str, *args) -> bool:
    return conn.execute(f"SELECT EXISTS ({sql})", args).fetchone()[0]


def _holds(folder, pattern: str = "*") -> bool:
    """Whether a folder has something in it; False for one that isn't there or can't be read."""
    try:
        return next(Path(folder).glob(pattern), None) is not None
    except OSError:
        return False


def can_stay(conn, c, chat_id: int | None = None, person: int | None = None) -> list[Left]:
    """What stays after chat_id is deleted, or after person is forgotten."""
    out = []
    if _any(conn, "SELECT 1 FROM backups WHERE status = 'done'"):
        out.append(Left("backups", "Backups made before now. Restoring one brings all of this back.",
                        "If you restore a backup made before now, do this again."))
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox") / "done"
    theirs = """SELECT 1 FROM messages m JOIN imports i ON i.id = m.import_id
                WHERE i.source <> 'api' AND (m.chat_id = %s OR m.sender_person_id = %s OR m.chat_id IN (
                      SELECT id FROM chats WHERE counterpart_person_id = %s))"""
    if _holds(inbox) and _any(conn, theirs, chat_id, person, person):
        out.append(Left("uploads", f"The export files you uploaded. Each stays in {inbox} once it is imported.",
                        f"Delete the export files you no longer need from {inbox}."))
    runs_dir = c.get("exports.runs_dir") or "/data/runs"
    if _holds(runs_dir, f"*/{MANIFEST}"):
        out.append(Left("exports", f"Results you exported to files, in {runs_dir}.",
                        f"Delete the exported results you no longer need from {runs_dir}."))
    if _any(conn, "SELECT 1 FROM outbound_log WHERE destination = 'outside'"):
        out.append(Left("outside", "What was already sent to an outside model, with stand-ins in place of names. It "
                                   "can't be called back from here."))
    if _any(conn, "SELECT 1 FROM outbound_log WHERE destination = 'mcp'"):
        out.append(Left("apps", "What a connected AI client already read, with stand-ins in place of names. It can't be "
                                "called back from here."))
    if person is not None:
        out.append(Left("mentions", "Other people's messages that mention them, and what was made from those messages."))
    if _trained(conn, c):
        out.append(Left("name_model", "What the name-detection model learned from names in your chats, until it is trained "
                                      "again.", "Train the name-detection model again: docker compose --profile train run --rm names-job "
                        "names-train --replace"))
    return out


def _trained(conn, c) -> bool:
    """Whether a name model was trained on these chats: a training run left its record, or one is in use."""
    from . import config as cfg
    from .privacy import gate, names_train
    return bool(cfg.get_state(conn, names_train.UNSEEN_KEY) or cfg.get_state(conn, gate.GROUPS_KEY)) or bool(
        c.get("anonymiser.name_model.enabled") and (c.get("anonymiser.name_model.kind") or "trained") == "trained")


def words(left: list[Left]) -> str:
    """What to add to the message after the delete: what is left for you to do, or nothing."""
    todo = [x.todo for x in left if x.todo]
    return " Left for you to do: " + " ".join(todo) if todo else ""
