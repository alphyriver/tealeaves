"""The reviewing model's checks (#41): the reviewing model checks the local model's work through the tealeaves MCP server, so the model switch and the
short-conversation threshold need no hand work. No outside model API key is needed: the reviewing model is the MCP client, on the
owner's own account, and reaches tealeaves only through the MCP server's check tools (check_list, check_next and
check_submit in mcp_server/server.py). The app never calls out: someone starts an MCP client session and asks it.

The queue is the reviewing model's batches on the Checks page (#50): each item belongs to a batch, which is the run it was made
in, and is of one kind of check (KINDS), with its prompt, its prompt version and the JSON schema its answer must
follow. Each kind has a switch on the Settings page (analysis.routes.<kind>, off until switched on). Five kinds so
far:
- check_labels: the 50 conversations (follow-up questions and sharing on each side, and disagreement);
- check_short: the 100 short conversations (#89: a plan, something personal, a disagreement);
- check_pairs: the bake-off's blind pairs (#82), each served twice with the summaries swapped, because a model judge
  tends to favour one position; two different picks count as About the same.
- check_traits: trait ratings (#37), one per tracked person, from the same summaries the local model's label
  finding was made from (never its raw messages), so the two raters can be compared trait by trait.
- check_politeness: politeness ratings (#38), 1 to 5 for each side of an English conversation, set against the
  politeness word list's score for the same side.

What is served, and how:
- Each task is built from a fixed list: the instructions, the conversation's transcript and, for a pair, the two
  summaries; for trait ratings, the instructions and the person's summaries. It never reads an item's subject line ("a conversation with <name>, <date>"), its person ids or any
  display name.
- The task goes through Anonymiser.pseudonymise with every check that the privacy gate counts, then
  a last check that no display name of the people in it, or yours, is left; an item that fails it is left out.
- The first task of each kind waits for your approval on the Requests page (outbound.hold_for_mcp), and the tool's
  whole answer passes through the MCP server's _respond: pseudonymised again and written to the outbound log.
- Answers come back as numbers, yes or no, or a pick, checked against the kind's schema and stored in check_items with
  the model as the client reported it, the prompt version and the MCP token.

A new kind adds an entry to KINDS, its prompt and how its answer is stored.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

import jsonschema
from psycopg.types.json import Jsonb

from . import checks, db, eligible, models
from . import config as cfg
from .analysis import budget as tb
from .analysis import llm_jobs
from .analysis.sessions import session_messages
from .privacy import gate, level, outbound
from .privacy.anonymiser import LINE_HEADER_RE, SELF_TOKEN, PresidioFailed, names_in, structure_kept

# A task's and the answer's fields that are the app's own fixed text, with no names: they go out exactly as written,
# so a saved find that is an everyday word ("number", "integer") can't alter the instructions or make the schema
# invalid (#56). Only the conversation and the summaries are pseudonymised; the name check still reads it all.
FIXED_FIELDS = frozenset({"task", "kind", "instructions", "answer_schema", "notes"})
TRANSCRIPTS = frozenset({"conversation"})  # a task's field that holds a transcript, with the app's own line headers

TRANSCRIPT_MESSAGES = 200  # most messages of a conversation read, start and end kept, as for a summary
MAX_TASKS = 5
MODEL_MAX = 80
COUNT = {"type": "integer", "minimum": 0, "maximum": 99}


def _rating(top: int) -> dict:
    return {"type": "object", "required": ["score", "confidence"],
            "properties": {"score": {"type": "integer", "minimum": 1, "maximum": top},
                           "confidence": {"type": "number", "minimum": 0, "maximum": 1}}}


@dataclass(frozen=True)
class Kind:
    """A kind of check on the queue: its key (the switch analysis.routes.<job>, its prompt, and the job type of a
    request held for your approval), the Checks batches it labels, what the tools call it, the schema an answer
    must match, and whether each item is served once (looks (None,)) or twice with the summaries swapped."""
    job: str
    batch_kind: str
    words: str
    schema: dict
    looks: tuple = (None,)

    def value(self, answer: dict) -> dict:
        """An answer, already checked against the schema, as it is stored (a pair's two looks are combined first)."""
        if self.job == "check_short":
            return {k: bool(answer[k]) for k, _ in checks.SHORT_FIELDS}
        if self.job == "check_traits":
            return {**{k: {"score": int(answer[k]["score"]), "confidence": round(float(answer[k]["confidence"]), 2)}
                       for k, _n, _t in checks.TRAIT_FIELDS},
                    "conflict_handling": str(answer["conflict_handling"])}
        if self.job == "check_politeness":
            return {k: int(answer[k]) for k, _ in checks.POLITENESS_FIELDS}
        out = {k: int(answer[k]) for k, _ in checks.SESSION_FIELDS}
        out["disagreement"] = bool(answer["disagreement"])
        return out


KINDS = {k.job: k for k in (
    Kind("check_labels", "session_labels", "conversation labels",
         {"type": "object", "required": [k for k, _ in checks.SESSION_FIELDS] + ["disagreement"],
          "properties": {**{k: COUNT for k, _ in checks.SESSION_FIELDS}, "disagreement": {"type": "boolean"}}}),
    Kind("check_short", "short_sessions", "short conversation",
         {"type": "object", "required": [k for k, _ in checks.SHORT_FIELDS],
          "properties": {k: {"type": "boolean"} for k, _ in checks.SHORT_FIELDS}}),
    Kind("check_pairs", "pairs", "summary pair",
         {"type": "object", "required": ["pick"],
          "properties": {"pick": {"type": "string", "enum": ["first", "second", "same"]}}}, looks=(1, 2)),
    Kind("check_traits", "traits", "trait rating",
         {"type": "object", "required": [k for k, _n, _t in checks.TRAIT_FIELDS] + ["conflict_handling"],
          "properties": {**{k: _rating(top) for k, _n, top in checks.TRAIT_FIELDS},
                         "conflict_handling": {"type": "string",
                                               "enum": [*checks.CONFLICT_STYLES, checks.CONFLICT_UNCLEAR]}}}),
    Kind("check_politeness", "politeness", "politeness rating",
         {"type": "object", "required": [k for k, _ in checks.POLITENESS_FIELDS],
          "properties": {k: {"type": "integer", "minimum": 1, "maximum": 5} for k, _ in checks.POLITENESS_FIELDS}}),
)}
assert {k.job: k.batch_kind for k in KINDS.values()} == cfg.CHECK_JOB_TYPES
JOB_FOR_KIND = {k.batch_kind: k.job for k in KINDS.values()}
KIND_WORDS = {k.job: k.words for k in KINDS.values()}
SCHEMAS = {k.job: k.schema for k in KINDS.values()}
# What the Checks page offers to paste into the reviewing model: the app never starts an MCP client session itself.
PASTE_PROMPT = ("Use the tealeaves MCP server's check tools to do the checks waiting in tealeaves: call "
                "check_list, then check_next for tasks and check_submit for each answer, following each task's "
                "instructions and answer_schema exactly, until check_next has nothing left. Give the model you are "
                "as model.")
TASK_RE = re.compile(r"C(\d+)(?:\.([12]))?")


class TaskError(ValueError):
    """A task that can't be served or saved: unknown, already answered, or an answer that isn't one of the choices."""


def kind_for(value: str | None) -> Kind | None:
    """The kind a tool's kind argument names, by its key (check_labels) or its words (conversation labels); None for
    no kind. Raises TaskError for one it doesn't know."""
    v = " ".join(str(value or "").split()).lower()
    if not v:
        return None
    for k in KINDS.values():
        if v in (k.job, k.words, k.words + "s"):
            return k
    raise TaskError("unknown kind: use one from check_list (" + ", ".join(k.words for k in KINDS.values()) + ")")


# ---------------------------------------------------------------- starting

def on(c: cfg.Config) -> bool:
    return any(cfg.check_route(c, job) == "mcp" for job in cfg.CHECK_JOB_TYPES)


def start(conn, c: cfg.Config) -> dict:
    """Make one batch for each kind of labels the reviewing model has no batch of, where its labelling is on. Safe to
    run again. Returns what it did, by kind of labelling."""
    out: dict[str, str] = {}
    for job, kind in cfg.CHECK_JOB_TYPES.items():
        if cfg.check_route(c, job) != "mcp":
            out[job] = "off"
            continue
        note = "nothing to do"
        if kind == "traits":
            try:
                bid = checks.create_traits_batch(conn)
                note = f"batch {bid} made" if bid else "nothing to do"
            except checks.CheckError as e:
                note = f"not yet: {e}"
        elif kind != "pairs" and not conn.execute(
                "SELECT 1 FROM check_batches WHERE kind = %s AND purpose = 'labels' LIMIT 1", (kind,)).fetchone():
            make = {"session_labels": checks.create_session_batch, "short_sessions": checks.create_short_batch,
                    "politeness": checks.create_politeness_batch}[kind]
            try:
                note = f"batch {make(conn)} made"
            except checks.CheckError as e:
                note = f"not yet: {e}"
        out[job] = note
    return out


def unfinished(conn) -> list[dict]:
    """reviewing model batches still being labelled, for a command that should wait for them (model-bakeoff)."""
    return [b for b in checks.batches(conn) if not b["finished"]]


def open_batches(conn, c: cfg.Config, kind: Kind | None = None) -> list[dict]:
    """The reviewing model's unfinished batches whose kind of check is switched on (only of `kind` if given), oldest first, with
    what each kind is called."""
    out = []
    for b in sorted(unfinished(conn), key=lambda b: b["id"]):
        job = JOB_FOR_KIND[b["kind"]]
        if cfg.check_route(c, job) == "mcp" and (kind is None or kind.job == job):
            out.append({**b, "job": job})
    return out


# ---------------------------------------------------------------- building a task

def drop_unsendable(conn, bid: int) -> int:
    """Unanswered items that may not or can't go out any more: someone excluded or forgotten since the batch was
    made, a chat excluded, skipped or deleted (for a reading, any chat it read, #307), or no conversation to read.
    Removed, so the batch can finish."""
    return conn.execute(
        f"""DELETE FROM check_items i WHERE i.batch_id = %s AND i.answered_at IS NULL AND (
               (i.session_id IS NULL AND i.finding_id IS NULL)
               OR EXISTS (SELECT 1 FROM persons p WHERE p.id = ANY(i.person_ids)
                            AND (p.excluded OR p.forgotten_at IS NOT NULL))
               OR EXISTS (SELECT 1 FROM findings f WHERE f.id = i.finding_id AND {eligible.rests_on_left_out(
                            eligible.session_ids("f.input_ref"),
                            "(CASE WHEN f.kind = 'self_profile' THEN NULL ELSE f.person_id END)")})
               OR EXISTS (SELECT 1 FROM sessions s JOIN chats ch ON ch.id = s.chat_id WHERE s.id = i.session_id
                            AND (ch.excluded OR ch.skipped_reason IS NOT NULL OR ch.deleted_at IS NOT NULL)))""",
        (bid,)).rowcount


def still_open(conn, tasks: list[dict]) -> bool:
    """Whether each task from next_tasks may still go out: its item is there, and nobody and no chat in it has been
    left out since."""
    ids = sorted({int(TASK_RE.fullmatch(t["task"]).group(1)) for t in tasks})
    rows = conn.execute("SELECT id, batch_id, person_ids FROM check_items WHERE id = ANY(%s)", (ids,)).fetchall()
    # Locked until this commits, so that a Forget starting now waits
    conn.execute("SELECT 1 FROM persons WHERE id = ANY(%s) ORDER BY id FOR SHARE",
                 (sorted({p for r in rows for p in r[2] or ()}),))
    for bid in {r[1] for r in rows}:
        drop_unsendable(conn, bid)
    return conn.execute("SELECT count(*) FROM check_items WHERE id = ANY(%s)", (ids,)).fetchone()[0] == len(ids)


def _names(conn, person_ids: list[int], me: int) -> list[str]:
    """Display names that must not be in a task: the people in it and you. The importer's "Unknown 123", your own "Me" and
    what Forget leaves are placeholders and no names."""
    rows = conn.execute("SELECT id, display_name, forgotten_at FROM persons WHERE id = ANY(%s)", (list(person_ids) + [me],)).fetchall()
    return [n.strip() for pid, n, forgotten_at in rows
            if n and n.strip() and not (pid == me and db.unnamed(n)) and not db.name_gone(n, forgotten_at)
            and not re.fullmatch(r"unknown(?:\s+\S+)?", n.strip(), re.IGNORECASE)]


def _strings(v) -> list[str]:
    """Every string in a payload, at any depth."""
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [s for x in v.values() for s in _strings(x)]
    if isinstance(v, list):
        return [s for x in v for s in _strings(x)]
    return []


def name_left(text: str, names: list[str]) -> bool:
    """Whether any of names is still in text, matched as the anonymiser matches a known name."""
    return names_in(text, names)


def _own_headers(text: str, messages: list[str]) -> dict[int, str]:
    """{line number: header} for the headers that the app wrote in text: messages, each with its header, a line break between
    them, and perhaps cut at the end. A line inside a message that only looks like a header is none (#562)."""
    lines, at, out = text.split("\n"), 0, {}
    for message in messages:
        header = LINE_HEADER_RE.match(message)
        if header and at < len(lines) and lines[at].startswith(header.group(0)):
            out[at] = header.group(0)
        at += message.count("\n") + 1
    return out


def _without_headers(text: str, headers: dict[int, str]) -> str:
    """text without the _own_headers of what it was made from, for the last check: "Sun" in "[Day 3 Sun 18:00]" is a day and
    never a contact's name. Signs take a header's place, so that no words come together that were apart."""
    lines = text.split("\n")
    for at, header in headers.items():
        if at < len(lines) and lines[at].startswith(header):
            lines[at] = "[]" + lines[at][len(header):]
    return "\n".join(lines)


def _transcript(ctx, job: str, fixed: str, sid: int) -> tuple[str, dict[int, str]]:
    """The conversation, start and end kept when it is long, packed so the task (with `fixed`: the instructions and
    any summaries) fits an outside model's window; and its _own_headers."""
    rows = session_messages(ctx.conn, sid, TRANSCRIPT_MESSAGES)
    started = rows[0][1] if rows else None
    bud = tb.Budget(None, "outside", job, fixed)
    owner = ctx.owner("outside")
    kept, text = tb.keep_ends(rows, lambda rs: llm_jobs.transcript(ctx, rs, started, owner=owner), bud)
    text = tb.shorten(text, bud)
    return text, _own_headers(text, [llm_jobs.transcript(ctx, [row], started, owner=owner) for row in kept])


def _summaries(ctx, job: str, fixed: str, finding_id: int) -> str:
    """The summaries the local model's label finding was made from (#37), as they read now, oldest first, each
    under its reference S1, S2...: the same material the local model rated, without its sample of raw messages."""
    row = ctx.conn.execute("SELECT input_ref FROM findings WHERE id = %s", (finding_id,)).fetchone()
    sids = [int(s) for s in ((row[0] or {}).get("session_ids") or [])] if row else []
    rows = ctx.conn.execute(
        """SELECT f.payload FROM sessions s
           JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
           WHERE s.id = ANY(%s) ORDER BY s.started_at, s.id""", (sids,)).fetchall()
    lines = [ctx.anon.owner_as_self(f"S{i}: {' '.join(str((p or {}).get('summary', '')).split())}") for i, (p,) in enumerate(rows, 1)]
    return tb.shorten("\n".join(lines), tb.Budget(None, "outside", job, fixed))


def _sources(conn, item: tuple) -> list[int]:
    """The conversations a task is made from: the item's own, or for traits those its label finding read that are
    still there."""
    sid, finding_id = item[1], item[6]
    if sid is not None:
        return [sid]
    return [r[0] for r in conn.execute(
        """SELECT id FROM sessions WHERE id IN (
             SELECT x::bigint FROM findings f, jsonb_array_elements_text(f.input_ref->'session_ids') x
              WHERE f.id = %s)""", (finding_id,)).fetchall()]


def _raw_task(ctx, job: str, item: tuple, look: int | None) -> tuple[dict, dict[int, str]]:
    """One task from the fixed list, never the subject line, the person ids or a name; and the _own_headers in its
    conversation."""
    iid, sid, _person_ids, text_a, text_b, a_first, finding_id = item
    _version, template = llm_jobs.load_prompt(job)
    instructions = llm_jobs.fill(template, owner=SELF_TOKEN)  # fixed text: never your name, never pseudonymised
    task = {"task": f"C{iid}" + (f".{look}" if look else ""), "kind": KINDS[job].words,
            "instructions": instructions, "answer_schema": KINDS[job].schema}
    headers: dict[int, str] = {}
    if job == "check_traits":
        task["summaries"] = _summaries(ctx, job, instructions, finding_id)
    elif job == "check_pairs":
        shown = ctx.anon.owner_as_self([text_a, text_b] if a_first else [text_b, text_a])
        first, second = shown if look == 1 else shown[::-1]
        task["conversation"], headers = _transcript(ctx, job, "\n\n".join((instructions, first, second)), sid)
        task["summary_1"], task["summary_2"] = first, second
    else:
        task["conversation"], headers = _transcript(ctx, job, instructions, sid)
    return task, headers


def _open_items(conn, bid: int, job: str) -> list[tuple[tuple, int | None]]:
    """(item, look) still to serve, in order: one per item, or for a pair each look not yet answered."""
    rows = conn.execute(
        """SELECT id, session_id, person_ids, text_a, text_b, a_first, finding_id, answer FROM check_items
           WHERE batch_id = %s AND answered_at IS NULL ORDER BY position""", (bid,)).fetchall()
    out = []
    for row in rows:
        item, answer = row[:7], row[7] or {}
        looks = answer.get("looks") or {}
        out += [(item, look) for look in KINDS[job].looks if look is None or str(look) not in looks]
    return out


def next_tasks(ctx, batch_id: int | None = None, limit: int = 3, kind: Kind | None = None, made: list | None = None) -> dict:
    """Up to `limit` tasks from the reviewing model's open batches (or one batch, or one kind), each pseudonymised and checked for
    names. Stops at a task whose kind waits for your approval. ctx is an llm_jobs.Ctx; its anonymiser does the
    stand-ins. made gets each task as it was made ready, for the door (outbound.log_mcp)."""
    limit = max(1, min(int(limit), MAX_TASKS))
    # A conversation is free text: it goes out only while the privacy gate is open (#3).
    # They always get stand-ins, on whichever level: the checks compare two models on the same text (#595).
    st = level.status(ctx.conn, ctx.c, "apps", most=level.OWN_DECISION)
    if not st["open"]:
        return {"tasks": [], "notes": ["Label tasks wait until the privacy checks in tealeaves pass: "
                                       + "; ".join(gate.reasons(st, models.set_up(ctx.conn, ctx.c))) + ". The Requests page in tealeaves lists them."]}
    tasks: list[dict] = []
    notes: list[str] = []
    caps = 0  # capitalised words replaced with [NAME] in the tasks sent (#60)
    gone: set[int] = set()  # items left out on this call: a pair's other look goes with its first (#134)
    for batch in open_batches(ctx.conn, ctx.c, kind):
        if batch_id is not None and batch["id"] != batch_id:
            continue
        job = batch["job"]
        bid = batch["id"]
        drop_unsendable(ctx.conn, bid)
        if not ctx.conn.execute("SELECT 1 FROM check_items WHERE batch_id = %s LIMIT 1", (bid,)).fetchone():
            ctx.conn.execute("DELETE FROM check_batches WHERE id = %s", (bid,))
            continue
        checks.finish_if_done(ctx.conn, bid)
        for item, look in _open_items(ctx.conn, bid, job):
            if len(tasks) >= limit:
                return {"tasks": tasks, "notes": notes + ([_caps_note(caps)] if caps else [])}
            if item[0] in gone:
                continue
            sources = _sources(ctx.conn, item)
            raw, headers = _raw_task(ctx, job, item, look)
            ctx.anon.new_request()  # a task you approved must come out the same whichever came before it
            try:
                clean = ctx.anon.pseudonymise(raw, purpose="mcp:check_next", keep=FIXED_FIELDS, every_check=True,
                                              transcripts=TRANSCRIPTS, own_decision="apps" if st["level"] >= level.OWN_DECISION else None)
            except PresidioFailed:  # on this text alone (#454): left here, or it would hold up every other task
                gone.add(item[0])
                if _unread(ctx.conn, bid, item[0]) < UNREAD_TRIES:  # a long text can fail for want of memory just now
                    notes.append("A task was skipped for now: the name finder couldn't read it.")
                    continue
                _leave_out(ctx.conn, bid, item[0], "unread")
                tasks = [t for t in tasks if not t["task"].startswith(f"C{item[0]}.")]
                notes.append("A task was left out: the name finder couldn't read it.")
                continue
            # The conversation's layout must come through as it was (#132): a stand-in that ate a line header, a
            # speaker's colon or a line break is a damaged task, and the task stays here.
            body = "summaries" if job == "check_traits" else "conversation"
            if not structure_kept(raw[body], clean.payload[body]):
                _leave_out(ctx.conn, bid, item[0], "structure")
                gone.add(item[0])
                tasks = [t for t in tasks if not t["task"].startswith(f"C{item[0]}.")]
                notes.append(f"A task was left out: the stand-ins changed the {body}' layout."
                             if body == "summaries" else "A task was left out: the stand-ins changed the "
                             "conversation's layout.")
                continue
            # The last check: no name of the people in it or yours, and no name the app knows at all in the
            # conversation and summaries (#60); the fixed text is the app's own and may hold ordinary words that are
            # also part of someone's name.
            # Each string on its own, so a name at the start of a line isn't hidden behind JSON's "\n".
            names = _names(ctx.conn, item[2], ctx.me) + [n.strip() for n in (ctx.c.get("me.names") or [])
                                                          if n and n.strip()]
            # The layout is as it was, so the app's own line headers are where it wrote them; nothing else is passed over.
            read = {k: _without_headers(v, headers) if k == "conversation" else v for k, v in clean.payload.items()}
            said = [s for k, v in read.items() if k not in FIXED_FIELDS for s in _strings(v)]
            if any(name_left(s, names) for s in _strings(read)) or any(map(ctx.anon.known_left, said)):
                _leave_out(ctx.conn, bid, item[0], "name_left")
                gone.add(item[0])
                tasks = [t for t in tasks if not t["task"].startswith(f"C{item[0]}.")]
                notes.append("A task was left out: a name was still in it after the stand-ins.")
                continue
            try:
                held = outbound.hold_for_mcp(ctx.conn, ctx.c, job, clean, check_item_id=item[0], person_ids=item[2] or (),
                                             session_ids=sources)
            except level.Changed:  # the ones before it were made for what holds no more either
                return {"tasks": [], "notes": ["The privacy level or a check was changed in tealeaves while the tasks were made "
                                               "ready. Ask again."]}
            if held in ("rejected", "gone"):  # gone: the item or a conversation in it was deleted meanwhile (#275)
                if held == "rejected":
                    _leave_out(ctx.conn, bid, item[0], "declined")
                gone.add(item[0])
                tasks = [t for t in tasks if not t["task"].startswith(f"C{item[0]}.")]
                continue
            if held == "held":
                notes.append(f"The next {KIND_WORDS[job]} task waits for approval in tealeaves. Ask again once it "
                             "is approved.")
                return {"tasks": tasks, "notes": notes + ([_caps_note(caps)] if caps else [])}
            tasks.append(clean.payload)
            if made is not None:
                made.append(clean)
            caps += sum(1 for r in clean.replacements if r.get("source") == "caps")
    if caps:
        notes.append(_caps_note(caps))
    if not tasks and not notes:
        notes.append("Nothing to do right now.")
    return {"tasks": tasks, "notes": notes}


def _caps_note(n: int) -> str:
    words = "word that isn't" if n == 1 else "words that aren't"
    return (f"{n} capitalised {words} a known ordinary word became [NAME] before sending, in case it was the name of "
            "someone who isn't a contact.")


UNREAD_TRIES = 3  # how often the name finder may fail on an item's text before the item is left out for good (#454)


def _unread(conn, bid: int, iid: int) -> int:
    """Count one more failure to read this item, and return how many there are now."""
    return conn.execute(
        """UPDATE check_batches SET rule = jsonb_set(rule, '{unread_tries}', coalesce(rule->'unread_tries', '{}')
                  || jsonb_build_object(%s::text, coalesce((rule->'unread_tries'->>%s)::int, 0) + 1))
           WHERE id = %s RETURNING (rule->'unread_tries'->>%s)::int""", (str(iid), str(iid), bid, str(iid))).fetchone()[0]


def _leave_out(conn, bid: int, iid: int, why: str) -> None:
    """Remove an item that must not go, and count it on its batch (rule.left_out), so the batch can finish."""
    conn.execute("DELETE FROM check_items WHERE id = %s AND batch_id = %s", (iid, bid))
    conn.execute(
        """UPDATE check_batches SET rule = jsonb_set(rule, %s, to_jsonb(coalesce((rule #>> %s)::int, 0) + 1))
           WHERE id = %s""", ([f"left_out_{why}"], [f"left_out_{why}"], bid))
    checks.finish_if_done(conn, bid)


# ---------------------------------------------------------------- saving an answer

NO_MATCH = "the answer doesn't match answer_schema"


def _mismatch(e: jsonschema.ValidationError) -> str:
    """The field and the rule, both from the schema, and nothing the reviewing model wrote: it is recorded with the call
    and shown on the Apps page. jsonschema's own message repeats the answer."""
    field, rule = ".".join(str(p) for p in e.absolute_path) or "the answer", e.validator_value
    if e.validator == "required":
        rule = [k for k in rule if k not in e.instance]
    return f"{NO_MATCH} at {field}: {e.validator} {json.dumps(rule)}"


def submit(conn, c: cfg.Config, task: str, answer: dict, model: str, token_id: int | None) -> dict:
    """Save the reviewing model's answer to one task. Returns what was saved and how many tasks its batch has left."""
    m = TASK_RE.fullmatch(str(task or "").strip())
    if not m:
        raise TaskError("unknown task: use the task value from check_next")
    iid, look = int(m.group(1)), int(m.group(2)) if m.group(2) else None
    row = conn.execute(
        """SELECT b.id, b.kind, i.answered_at, i.a_first, i.answer FROM check_items i
           JOIN check_batches b ON b.id = i.batch_id WHERE i.id = %s""", (iid,)).fetchone()
    if row is None:
        raise TaskError("unknown task: use the task value from check_next")
    bid, kind, answered, a_first, stored = row
    job = JOB_FOR_KIND[kind]
    work = KINDS[job]
    if cfg.check_route(c, job) != "mcp":
        raise TaskError("this kind of check is switched off in tealeaves")
    if answered is not None:
        raise TaskError("this task is already answered")
    if look not in work.looks:
        raise TaskError("unknown task: use the task value from check_next")
    if drop_unsendable(conn, bid):
        if not conn.execute("SELECT 1 FROM check_items WHERE id = %s", (iid,)).fetchone():
            raise TaskError("this task is no longer available")
    try:
        jsonschema.validate(answer, work.schema)
    except jsonschema.ValidationError as e:
        raise TaskError(_mismatch(e)) from None
    version = llm_jobs.load_prompt(job)[0]
    model = " ".join(str(model or "").split())[:MODEL_MAX] or "not given"
    if work.looks != (None,):
        looks = dict((stored or {}).get("looks") or {})
        if str(look) in looks:
            raise TaskError("this task is already answered")
        looks[str(look)] = checks.pick_for(answer["pick"], a_first if look == 1 else not a_first)
        if len(looks) < 2:
            conn.execute("UPDATE check_items SET answer = %s WHERE id = %s", (Jsonb({"looks": looks}), iid))
            return {"saved": task, "left": _left(conn, bid)}
        value = {"pick": looks["1"] if looks["1"] == looks["2"] else "same", "orders": [looks["1"], looks["2"]]}
    else:
        value = work.value(answer)
    checks.record_reviewer(conn, bid, iid, value, model, version, token_id)
    return {"saved": task, "left": _left(conn, bid)}


def _left(conn, bid: int) -> int:
    row = conn.execute(
        """SELECT b.kind, count(i.id) FROM check_batches b LEFT JOIN check_items i
             ON i.batch_id = b.id AND i.answered_at IS NULL WHERE b.id = %s GROUP BY b.kind""", (bid,)).fetchone()
    return row[1] if row else 0


# ---------------------------------------------------------------- for the page and check_list

def listing(conn, c: cfg.Config, kind: Kind | None = None) -> list[dict]:
    """The reviewing model's open batches as check_list shows them: no subject lines, no names."""
    return [{"batch": b["id"], "kind": KINDS[b["job"]].words, "title": b["title"], "labelled": b["done"],
             "to_label": b["total"] - b["done"]} for b in open_batches(conn, c, kind)]


def waiting(conn, c: cfg.Config) -> int:
    """Tasks the reviewing model has still to answer in its open batches whose kind is switched on, for the Checks page: a pair
    not yet judged counts twice, once for each look."""
    return sum(len(_open_items(conn, b["id"], b["job"])) for b in open_batches(conn, c))


def state(conn, c: cfg.Config, batch: dict) -> str | None:
    """Where an unfinished batch stands: off, held (a task waits for your approval) or waiting (for the reviewing model
    to ask for tasks). None once it is finished."""
    if batch["finished"]:
        return None
    job = JOB_FOR_KIND[batch["kind"]]
    if cfg.check_route(c, job) != "mcp":
        return "off"
    if conn.execute("""SELECT 1 FROM outbound_pending WHERE job_id IS NULL AND job_type = %s AND status = 'pending'
                       LIMIT 1""", (job,)).fetchone():
        return "held"
    return "waiting"
