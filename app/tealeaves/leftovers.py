"""What can stay after a chat is deleted or a person is forgotten (#403), for the page that asks and for the message
afterwards. The delete itself is in chats.delete and privacy/forget.py; docs/reference/forgetting.md has the whole account.

Only what applies to this install is listed: a kind of copy is named once there is a sign that one was made here.
Whether this chat or person is in it isn't recorded, so the page says that it can stay, not that it does.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import config as cfg, schedules
from .privacy import gate, level, names_train


@dataclass(frozen=True)
class Left:
    """text: one line of "This can stay". todo: what is left to do about it afterwards, if anything."""
    key: str
    text: str
    todo: str = ""


def _may_have_read(models: list[str]) -> str:
    """own, search or both, as gate.may_have_read says them."""
    who, they, run = {("search",): ("the search model", "that model", "runs. If it is"), ("own", "search"): (
        "your own model and the search model", "those models", "run. If one is")}.get(
        tuple(models), ("your own model", "that model", "runs. If it is"))
    return (f"What {who} may have read at an outside address, which can include names. The app can't tell where {they} {run} "
            f"outside your network, what it read can't be called back from here.")


def _models_that_may(conn, c) -> list[str]:
    """gate.may_have_read, without your own reading model where .env leaves it out and nothing says that one ever read here (#296): a
    name that the gateway doesn't list counts as outside."""
    found = gate.may_have_read(conn, c)
    return [which for which in found if which != "own"] if cfg.reader_left_out() and not _read_here(conn) else found


def _read_here(conn) -> bool:
    """Whether anything says that a reading model of yours ever read here: what it used or wrote, two that were compared, a command
    that had one read, or the note that it may have been outside your network."""
    return any(cfg.get_state(conn, key) for key in (gate.MAYBE_OUTSIDE_KEY, gate.READ_BY_HAND_KEY)) or _any(
        conn, """SELECT 1 FROM llm_usage WHERE route = 'local' AND job_type IS DISTINCT FROM 'embed'
                 UNION ALL SELECT 1 FROM findings WHERE route = 'local'
                 UNION ALL SELECT 1 FROM check_batches WHERE purpose = 'model'""")


def _any(conn, sql: str, *args) -> bool:
    return conn.execute(f"SELECT EXISTS ({sql})", args).fetchone()[0]


def _holds(folder, pattern: str = "*") -> bool:
    """Whether a folder has something in it, not counting the importer's own notes on why a file failed. One that can't be
    read counts, since nobody can say that it is empty; one that isn't there doesn't."""
    try:
        return any(p.match(pattern) and p.suffix != ".error" for p in Path(folder).iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _in_inbox(inbox: Path) -> bool:
    """Whether the inbox itself can hold an export: one that waits or is being read, an upload that is arriving or was cut
    short, or any folder, as one may be closed to this app further down. The app's own folder for unpacking
    counts while something is in it, as after a crash, and the disk's lost+found doesn't."""
    try:
        return any(p.name.endswith(".part") or p.suffix.lower() in (".json", ".zip")
                   or p.is_dir() and (p.name != ".extract" or _holds(p))
                   for p in inbox.iterdir() if p.name not in ("done", "failed", "lost+found"))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def can_stay(conn, c, person: bool = False, people: bool = False, asked: list[str] = (),
             files: list[str] = ()) -> list[Left]:
    """What can stay after a chat is deleted, with people if some are found only there, or after a person is forgotten. asked:
    the names deleted with it that may be yours. files: forget.file_names_kept."""
    out = []
    if asked:
        out.append(Left("asked", f"{' and '.join(asked)}, as {'a name' if len(asked) == 1 else 'names'} replaced before text goes out. Import "
                                 "still asks whether that is you, so answer there first: after a no, the name goes too. Once this chat "
                                 "is deleted, uploading the same file again may not bring the question back."))
    if _any(conn, f"SELECT 1 FROM backups WHERE status = 'running' OR {schedules.BACKED_UP}"):  # one being made has it already
        out.append(Left("backups", "Backups made before now. Restoring one brings all of this back.",
                        "If you restore a backup made before now, do this again."))
    inbox = Path(c.get("import.inbox_dir") or "/data/inbox")
    kept = [str(inbox / x) for x in ("done", "failed") if _holds(inbox / x)]
    here = _in_inbox(inbox)
    if here:  # it goes to one of the two once it is read, and stays in the inbox when it can't be moved
        kept = [str(inbox / "done"), str(inbox / "failed"), str(inbox)]
    if kept:  # which chats a file has isn't recorded: a message counts for the import that stored it first
        out.append(Left("uploads", f"Export files you uploaded. Each stays in {' or '.join(kept)} afterwards, with "
                                   "every message in it.",
                        f"Delete the export files you no longer need. docker compose exec importer ls -A {' '.join(kept)} "
                        "lists them, and " + ", and ".join(f"docker compose exec importer rm -r {folder}/NAME deletes the "
                                                           f"one called NAME in {Path(folder).name}" for folder in kept) + "."
                        + (" One may still be arriving or being read, so look again after that. What can't be deleted this "
                           "way belongs to another user: delete it on the server itself." if here else "")))
    if files:
        more = f" and {len(files) - 3} more" if len(files) > 3 else ""
        out.append(Left("file_names", f"{'A file name' if len(files) == 1 else 'File names'} in the list of imports, with a name that "
                                      f"can also be someone else's or an ordinary word: {', '.join(files[:3])}{more}."))
    runs_dir = c.get("exports.runs_dir") or "/data/runs"
    if _holds(runs_dir, "*-run-*"):  # one that stopped partway has files in it too
        out.append(Left("exports", f"Results you exported to files, in {runs_dir}.",
                        f"Delete the exported results you no longer need. docker compose exec api ls {runs_dir} lists "
                        f"them, and docker compose exec api rm -r {runs_dir}/NAME deletes the one called NAME."))
    read = _models_that_may(conn, c)
    if (been := gate.were_outside(conn, c)) and (been == "did" or read):  # the outbound log doesn't list what these read
        out.append(Left("own_outside", "What your own models read at an outside address, which can include names. It can't "
                                       "be called back from here." if been == "did" else
                        _may_have_read(read)))
    for to, who in (("outside", "What was already sent to an outside model"), ("mcp", "What a connected AI client already read")):
        if _any(conn, f"SELECT 1 FROM outbound_log WHERE destination = '{to}' AND level >= {level.AS_WRITTEN}"):
            out.append(Left(f"as_written_{to}", f"{who} as written, with the real names and messages. It can't be called back from here."))
    if _any(conn, f"SELECT 1 FROM outbound_log WHERE destination = 'outside' AND coalesce(level, 1) < {level.AS_WRITTEN}"):
        out.append(Left("outside", "What was already sent to an outside model, with stand-ins for the names the app found. It "
                                   "can't be called back from here."))
    if _any(conn, f"SELECT 1 FROM outbound_log WHERE destination = 'mcp' AND coalesce(level, 1) < {level.AS_WRITTEN}"):
        out.append(Left("apps", "What a connected AI client already read, with stand-ins for the names the app found. It "
                                "can't be called back from here."))
    if person or people:
        who = "them" if person else "the people deleted with this chat"
        # What a name there becomes from then on (#598)
        then = ("Their name is still looked for there when text leaves, but one that is also an everyday word or has two letters can stay." if person else
                "tealeaves no longer knows their names, so it treats them there like a stranger's.")
        out.append(Left("mentions", f"Other people's messages that mention {who}, and what was made from those messages. {then}"))
    if names_train.trained_here(conn, c):
        todo = ("Train the name-detection model again: docker compose --profile train run --rm names-job names-train "
                f"--replace{' --groups' if _in_groups(conn) else ''}.")
        if names_train.in_use(c):
            todo += " Then restart it, as it keeps the old one until then: docker compose --profile names restart names."
        out.append(Left("name_model", "What the name-detection model learned from names in your chats, until it is trained "
                                      "again.", todo))
    return out


def _in_groups(conn) -> bool:
    """Whether the newest training was one in groups (#316), which has to be done again the same way: the privacy gate
    counts no other figure for a small archive."""
    groups = ((cfg.get_state(conn, gate.GROUPS_KEY) or {}).get("model") or {}).get("trained_at")
    return bool(groups) and str(groups) > max(cfg.get_state(conn, names_train.UNSEEN_KEY) or {}, default="")


def words(left: list[Left]) -> str:
    """What to add to the message after the delete: what is left for you to do, or nothing."""
    todo = [x.todo for x in left if x.todo]
    return " Left for you to do: " + " ".join(todo) if todo else ""
