"""LLM jobs: session summaries (map), then open loops, topics and labels per person (reduce), and the
Self profile. Each job has a versioned prompt file, a JSON schema, the window and the ids it read, and
stores its route, model and prompt version with every result. A new prompt version supersedes, never deletes.

Route per job type comes from config (analysis.routes). The outside route sends only pseudonymised text
through privacy.outbound.send_to_outside, and the answer is turned back into real names before it is stored.
"""
from __future__ import annotations

import functools
import json
import logging
import random
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from importlib import resources

from psycopg.types.json import Jsonb

from .. import config as cfg
from .. import ask as ask_store
from .. import app_index, app_messages, db, eligible, embedding, follow_ups, health, jobs, logs, model_switch, passage_vectors, rebuild
from ..llm import LLMError, ModelChanged, ModelMissing, ModelServerDown, ModelTooSlow, NamesUnchecked, NotOnYourNetwork, OddAnswer, PlaceUnknown, PlaceUnsaid
from ..privacy import gate, level, outbound
from ..privacy.anonymiser import (SELF_TOKEN, Anonymiser, CleanPayload, ExtraCheckUnavailable, ForgottenUnknown, PresidioFailed,
                                  PresidioUnavailable, composed, no_headers)
from ..privacy.as_written import AsWritten
from ..privacy.names import NO_ANSWER_RE, NameModelUnavailable
from . import budget as tb
from . import retrieval
from . import tiny
from . import topic_groups
from .sessions import ends, in_part, read_counts, read_totals, session_messages

log = logging.getLogger(__name__)

STAND_INS_MARK = "+stand-ins"  # appended to the local model's name on findings written from stand-ins

R_SCHEMA = {"type": "object", "properties": {"score": {"type": "number"}, "confidence": {"type": "number"},
                                             "evidence": {"type": "array", "items": {"type": "string"}}},
            "required": ["score"]}
SCHEMAS = {
    "session_summary": {
        "type": "object", "required": ["summary", "topics", "mood"],
        "properties": {"summary": {"type": "string"}, "topics": {"type": "array", "items": {"type": "string"}},
                       "mood": {"type": "string"}, "disagreement": {"type": "boolean"},
                       "counts": {"type": "object"}}},
    "open_loops": {"type": "object", "required": ["loops"], "properties": {"loops": {"type": "array", "items": {
        "type": "object", "required": ["text", "owner"],
        "properties": {"text": {"type": "string"}, "owner": {"type": "string"}, "kind": {"type": "string"},
                       "session_ref": {"type": "string"}, "status": {"type": "string"},
                       # loose, as a slip in what it adds to a loop is dropped, not a reason to lose every loop
                       "messages": {"type": ["array", "null"], "items": {"type": ["integer", "string"]}},
                       "due": {"type": ["string", "null"]}}}}}},
    # Whether later messages may have settled the follow-ups the owner saved (#289).
    "follow_up_check": {"type": "object", "required": ["found"], "properties": {"found": {"type": "array", "items": {
        "type": "object", "required": ["ref", "says", "session_ref", "message"],
        "properties": {"ref": {"type": "string"}, "says": {"type": "string"}, "session_ref": {"type": "string"},
                       "message": {"type": ["integer", "string"]}}}}}},
    # Topics are named once and each session lists at most 3 of them by position, so the server's grammar bounds
    # the answer (#59); topics_schema() adds the batch size as the most sessions.
    "topics": {"type": "object", "required": ["topics", "sessions"], "properties": {
        "topics": {"type": "array", "maxItems": 15, "items": {"type": "string", "maxLength": 40}},
        "sessions": {"type": "array", "items": {
            "type": "object", "required": ["ref", "topics"],
            "properties": {"ref": {"type": "string"},
                           "topics": {"type": "array", "maxItems": 3,
                                      "items": {"type": "integer", "minimum": 0, "maximum": 14}}}}}}},
    # One name for a group of similar topics (#69), as long as a topic name may be.
    "topic_group": {"type": "object", "required": ["name"],
                    "properties": {"name": {"type": "string", "maxLength": 40}}},
    # An answer from the conversation summaries, citing the S-refs it used (#68).
    "ask": {"type": "object", "required": ["answer", "refs"], "properties": {
        "answer": {"type": "string", "maxLength": 1500},
        "refs": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 8}}}},
    "person_labels": {"type": "object", "required": ["big_five"], "properties": {"big_five": {"type": "object"}}},
    "self_profile": {"type": "object", "required": ["big_five"], "properties": {"big_five": {"type": "object"}}},
    "period_notes": {"type": "object", "required": ["notes"], "properties": {"notes": {"type": "array", "items": {
        "type": "object", "required": ["text"],
        "properties": {"text": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}}}}}},
}


def load_prompt(name: str) -> tuple[str, str]:
    text = resources.files("tealeaves.prompts").joinpath(f"{name}.md").read_text()
    head, body = text.split("---", 1)
    version = head.split(":", 1)[1].strip()
    return f"{name}.v{version}", body.strip()


@functools.lru_cache(maxsize=None)
def _prompt_words() -> frozenset[str]:
    """Capitalised words of the app's own prompts that could be a name ("Mark each loop ..."): they stay as they are in
    the instructions to a model outside your network, where the only names are known ones, yours and the contact's."""
    from ..privacy.anonymiser import caps_spans

    texts = [p.read_text() for p in resources.files("tealeaves.prompts").iterdir() if p.name.endswith(".md")]
    return frozenset(t[s:e] for t in texts for s, e, *_ in caps_spans(t))


class Filled(str):
    """A prompt's instructions with the names in it that they need. It keeps both apart, as only the template is the app's own text:
    a contact can be called after someone you keep out (#595)."""
    template: str
    told: dict[str, str]


def fill(template: str, **kw) -> Filled:
    """owner, other and subject are names. Anything else is the app's own, and goes into the template."""
    told = {k: str(v) for k, v in kw.items() if k in ("owner", "other", "subject")}
    for k, v in kw.items():
        if k not in told:
            template = template.replace("{" + k + "}", str(v))
    text = template
    for k, v in told.items():
        text = text.replace("{" + k + "}", v)
    out = Filled(text)
    out.template, out.told = template, told
    return out


class NoOwner(RuntimeError):
    """No owner in the database yet, so nothing can be told apart as yours."""


def _number(value, default: float) -> float | None:
    """A model's number as a float: default when missing, None when it isn't a number."""
    if value is None:
        return default
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class PackedForHome(tb.PromptTooLong):
    """A prompt that was packed for your own model on your network, and is too long with the stand-ins it gets now that the
    model isn't known to be there (#575). It fits once it is packed anew."""


ODD_ANSWERS = 2   # and how many in a row that aren't in a model's shape: whatever answers isn't one (#568)
SLOW_ANSWERS = 2  # how many slow answers one try of a job of many calls waits for (#334)


class Ctx:
    def __init__(self, conn, c: cfg.Config, llm, job_id: int, run_id: int | None = None, goes_first=None):
        self.conn, self.c, self.llm, self.job_id, self.run_id = conn, c, llm, job_id, run_id
        self.goes_first = goes_first or (lambda: None)  # the job to stop for between two calls (jobs.goes_first), if any
        self.tz = cfg.tz(c)
        self.me = db.me_person_id(conn)
        row = conn.execute("SELECT display_name FROM persons WHERE id = %s", (self.me,)).fetchone()
        if row is None:
            raise NoOwner("you aren't known yet: import a chat, or set me.names or me.telegram_user_id, first")
        self.me_name = row[0]
        self._anon = None
        self.slow: list[ModelTooSlow] = []  # the slow answers of this try, for a job that carries on after one
        self.odd = 0  # the last calls in a row whose answer had another shape than a model's
        self.slow_before = 0  # and those from before the job gave way to another
        self._counts: dict[str, dict[str, int]] = {}  # by route: the tokens of each text this job has counted
        self.moved: str | None = None  # where your own model is, once it refused a prompt of this job (#480)
        self.packed_for: str | None = None  # where it was when the job last packed a prompt for it
        self.asked_at: str | None = None  # and in the last call of run()
        self.group_later = False  # topics stay ungrouped for now, and the worker is to see to them again (#408, #472)

    @property
    def anon(self) -> Anonymiser:
        if self._anon is None:
            self._anon = Anonymiser(self.conn, self.c, llm=self.llm)
        return self._anon

    def none_worked(self, why: str) -> LLMError:
        """The error for a job when none of its calls worked: a slow model when any answer was slow."""
        return ModelTooSlow(why, server_up=self.slow[-1].server_up) if self.slow else LLMError(why)

    def route(self, job_type: str) -> str:
        return cfg.route(self.c, job_type)

    @property
    def stand_ins(self) -> bool:
        """Your own model reads stand-ins too (analysis.own_model_reads), and always unless it is known to be on your
        network (#3, #464)."""
        return _reads_stand_ins(self.c, not gate.reader_on_network(self.c))

    def owner(self, route: str) -> str:
        """What a prompt on this route calls you. While your display name is only the placeholder, it isn't a name that the
        anonymiser replaces (#548), so a prompt with stand-ins says Self from the start."""
        return SELF_TOKEN if db.unnamed(self.me_name) and self._with_stand_ins(route) else self.me_name

    def _with_stand_ins(self, route: str) -> bool:
        return bool(route == "outside" or self.moved or self.stand_ins)

    def by_a_model(self, route: str, text: str) -> str:
        """A summary, note or follow-up as a prompt on this route has it: one with stand-ins says Self for you there too, as
        its instructions do, also where it was written while you were called Me (#548)."""
        if db.NO_NAME not in text or not self._with_stand_ins(route) or (said := self.anon.owner_as_self(text)) == text:
            return text
        if route == "outside" and not db.unnamed(self.me_name) and level.now(self.conn, "outside") >= level.AS_WRITTEN:
            return text  # you have a name by now, and it goes as it is
        return said

    def model_for(self, route: str) -> str:
        """The model a finding would record now, for a job's key and for what is still to do; a finding records the one
        that run() returns. Local runs on stand-ins are marked, so switching reruns every summary."""
        if route == "outside":
            return self.llm.outside_alias
        return _marked(self.llm.local_alias, self.stand_ins)

    def current_models(self, route: str) -> list[str]:
        """The models whose findings aren't made again (_current)."""
        return [self.llm.outside_alias] if route == "outside" else _current(self.c, self.llm.local_alias)

    def budget(self, job_type: str, system: str, kind: str | None = None, place: str | None = None) -> tb.Budget:
        """The token budget of one call of this job on its route (#81); kind names the call when it isn't the
        job's main one (period notes). place: where your own model is, when that was asked for this call already."""
        route = self.route(job_type)
        at = None if route == "outside" else place or self.moved or gate.reader_place(self.c)
        if at and not place:
            self.packed_for = at
        away = at not in (None, "lan")
        return tb.Budget(self.llm, route, kind or job_type, system, counts=self._counts.setdefault(route, {}),
                         as_sent=self._with_numbers if away else None)

    def _with_numbers(self, text: str) -> str:
        """text about as long as your own model gets it outside your network, with a [NAME_12] for each word that the check for
        capitals replaces. A language that writes every noun with a capital has a lot of them, and one that isn't an English word
        goes in small letters too."""
        from ..privacy.anonymiser import ORDINARY_ENGLISH, caps_spans
        out, at, words = [], 0, set()
        for s, e, *_ in sorted(caps_spans(text, self.anon.loc)):
            out += [text[at:s], "[NAME_12]"]
            at = e
            words.add(re.split("['’]", text[s:e])[0].lower())
        text = "".join(out) + text[at:]
        words = {w for w in words if len(w) > 2 and w not in ORDINARY_ENGLISH}
        return _WORD_RE.sub(lambda m: "[NAME_12]" if m[0].lower() in words else m[0], text) if words else text

    def carry_on(self, e: LLMError) -> None:
        """For a job that keeps what its other calls gave when one fails: raises when the model server is down, which
        holds the job, and notes a slow answer and one of another shape."""
        if isinstance(e, ModelServerDown):
            raise e
        if isinstance(e, ModelTooSlow):
            self.slow.append(e)
        self.odd = self.odd + 1 if isinstance(e, OddAnswer) else 0

    @property
    def stop_asking(self) -> bool:
        """Whether this try has had its share of slow answers (#334): each waits the whole Model timeout, and the jobs
        behind this one wait with it. Or two answers in a row weren't a model's, so the next ones won't be."""
        return self.slow_answers >= SLOW_ANSWERS or self.odd >= ODD_ANSWERS

    @property
    def stopped_after(self) -> str:
        """What made it stop asking, for a job's result."""
        return f"{self.odd} answers that weren't a model's" if self.odd >= ODD_ANSWERS else f"{self.slow_answers} slow answers"

    @property
    def slow_answers(self) -> int:
        return self.slow_before + len(self.slow)

    def run(self, *args, **kw) -> tuple[dict, str, str]:
        """One call, as _run has it. PackedForHome in place of PromptTooLong when your own model moved since the job packed
        the prompt, whoever noticed it: this call, or the model client that refused it."""
        self.asked_at = None
        try:
            return self._run(*args, **kw)
        except tb.PromptTooLong as e:
            if self.packed_for == "lan" and self.asked_at not in (None, "lan"):
                raise PackedForHome(*e.args, status=e.status) from e
            raise

    def _run(self, job_type: str, system: str, user: str, person_ids: list[int],
             schema: str | None = None, answer_schema: dict | None = None,
             session_ids=(), optional: bool = False, holds: dict[str, int] | None = None,
             transcripts: bool = False, saved: str = "", small: bool = False, wanted=None) -> tuple[dict, str, str]:
        """Run one LLM call on the configured route. Returns (result, route, model). A prompt over the token
        budget is never sent: PromptTooLong. schema names a call other than the job's main one (period notes),
        which still runs on the job's route. answer_schema replaces the named schema for this one call (topics
        sets the batch size in it, #59). session_ids: the conversations the prompt was made from, so that deleting
        one deletes a request held from it (#275). optional: the job goes on without this call when you decline it.
        holds: how much the prompt holds, for the Requests page (#451). transcripts: user is made of transcript()s, whose
        line headers stay. saved: what stands after the instructions and isn't the app's own text, as the follow-ups you saved.
        small: user is what the app wrote in small letters itself, as the names of topics are. wanted: as in send_to_outside."""
        instructions, system = system, system + ("\n\n" + saved if saved else "")
        route = self.route(job_type)
        headed = frozenset({"user"} if transcripts else ())
        # Read once: your own model can move while it reads, and what was replaced for it has to be put back (#488).
        place = self.asked_at = None if route == "outside" else self.moved or gate.reader_place(self.c)
        away = place not in (None, "lan")
        self.budget(job_type, system, kind := schema, place).check(user, into_margin=away)
        schema = answer_schema or SCHEMAS[schema or job_type]
        if route == "outside":
            outbound.check_gate(self.conn, self.c)  # before the work of replacing names; send_to_outside checks again
            prompt = {"system": instructions, "user": user, **({"saved": saved} if saved else {})}
            on = level.now(self.conn, "outside")
            try:
                if on >= level.AS_WRITTEN:
                    # The names in the instructions are read as text, and the app's own words aren't. Others than fill()'s are text
                    if own := isinstance(instructions, Filled):
                        prompt |= {"system": instructions.template, "told": instructions.told}
                    clean = self.anon.as_written(prompt, purpose=f"outside:{job_type}", way="outside", own=frozenset({"system"} if own else ()),
                                                 transcripts=headed)
                else:
                    clean = self.anon.pseudonymise(prompt, purpose=f"outside:{job_type}", every_check=True, own={"system": _prompt_words()},
                                                   numbered=True, transcripts=headed, own_decision="outside" if on >= level.OWN_DECISION else None)
            except level.Changed as e:
                raise outbound.GateShut(f"waits for a moment: {e}") from e
            except PresidioUnavailable as e:  # the gate is shut by now, and it isn't a failed try
                raise outbound.GateShut(f"waits until the privacy checks pass: {e}") from e
            except PresidioFailed as e:  # this text alone: it fails as one the model can't answer does
                raise LLMError(f"nothing was sent to the outside model: {e}") from e
            if "told" in clean.payload:
                clean.payload["system"] = str(fill(clean.payload["system"], **clean.payload.pop("told")))
            if saved:  # read as what it is, not as the app's own words, and then one text with those
                clean.payload["system"] += "\n\n" + clean.payload.pop("saved")
            msgs = [{"role": "system", "content": clean.payload["system"]},
                    {"role": "user", "content": clean.payload["user"]}]
            res = outbound.send_to_outside(self.conn, self.c, self.llm, self.job_id, job_type, clean, msgs, schema,
                                          person_ids, session_ids, optional=optional, holds=holds, wanted=wanted)
            self.odd = 0
            if isinstance(clean, AsWritten):  # it had no stand-ins, so "Self care" and a Person_001 in it are somebody's words
                if db.unnamed(self.me_name):  # but for yours, while you have no name
                    res = _map_strings(res, lambda s: self.anon.detokenise(s, only_self=True))
                return res, route, self.llm.outside_alias
            res = _map_strings(res, lambda s: clean.put_back(self.anon.detokenise(s)))
            return res, route, self.llm.outside_alias
        # pseudonymise() asks again where it is, and is stricter when it isn't known to be on your network any more. So does the
        # model client, right before each request, for a text that may hold names (#480).
        # Once one of a job's prompts was refused, the others for the same finding read stand-ins too: it names one model.
        clean = None
        if _reads_stand_ins(self.c, place != "lan"):
            clean = self._cleaned(job_type, instructions, user, place, headed, saved, small)
        try:
            res = self._ask_your_own(job_type, clean, system, user, schema, place)
        except (NotOnYourNetwork, PlaceUnknown) as e:
            if place != "lan":
                raise
            log.info("%s: your own model isn't known to be on your network any more, so it is asked with stand-ins", job_type)
            place = self.moved = self.asked_at = "unknown" if isinstance(e, PlaceUnknown) else "outside"
            self.budget(job_type, system, kind, place).check(user, into_margin=True)  # it was packed to go as it is
            clean = self._cleaned(job_type, instructions, user, place, headed, saved, small)
            res = self._ask_your_own(job_type, clean, system, user, schema, place)
        self.odd = 0
        if clean:
            res = _map_strings(res, lambda s: clean.put_back(self.anon.detokenise(s)))
        return res, route, _marked(self.llm.local_alias, clean is not None)

    def _cleaned(self, job_type: str, system: str, user: str, place: str, headed: frozenset[str], saved: str,
                 small: bool) -> CleanPayload:
        """A prompt for your own model with stand-ins: the same replacements as for the reviewing model, but with no
        preview, log or extra check. Unless place is lan, capitalised words that could be a name are replaced too (#575), and
        nothing is made when what finds names can't read the text."""
        self.anon.new_request()  # a job reads many conversations: each comes out as it would on its own
        if small and place != "lan":
            user = _with_capitals(user, self.anon.loc)
        try:
            return self.anon.pseudonymise({"system": system, "saved": saved, "user": user}, purpose=f"local:{job_type}",
                                          sweep=False, caps=place != "lan", own={"system": _prompt_words()}, numbered=True,
                                          leaves=place != "lan", transcripts=headed)
        except NameModelUnavailable as e:  # only for one that isn't known to be on your network
            unsent = _unsent(place, e)
            if NO_ANSWER_RE.search(str(e)) and jobs.waited_for_names(self.conn, self.job_id):
                # Slow, as the service may still be busy with it: a job of many texts then stops after two.
                raise ModelTooSlow(unsent) from e
            if gate.names_ready(self.conn, self.c):  # so it is this text: it fails as one the model can't answer does
                raise LLMError(unsent) from e
            raise NamesUnchecked(unsent) from e
        except ForgottenUnknown as e:  # until the key that those names need is back (#598)
            raise NamesUnchecked(_unsent(place, e)) from e
        except PresidioUnavailable as e:  # the same, for the other name finder (#454)
            raise NamesUnchecked(_unsent(place, e)) from e
        except PresidioFailed as e:  # this text alone
            raise LLMError(_unsent(place, e)) from e

    def _ask_your_own(self, job_type: str, clean: CleanPayload | None, system: str, user: str, schema: dict,
                      place: str) -> dict:
        """One call of your own model. place: the one the text was made for. Stand-ins for a model at home, which the
        setting asks for, are cleaned less strictly, so names may be left in them."""
        if clean:
            system, user = clean.payload["system"], clean.payload["user"]
            system += "\n\n" + clean.payload["saved"] if clean.payload["saved"] else ""
        return self.llm.complete_json(job_type, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                                      schema, route="local", with_names=place == "lan")


_WORD_RE = re.compile(r"[^\W\d_]+")


def _with_capitals(text: str, loc) -> str:
    """text with a capital for each word that could be a name, so that the check for capitalised words replaces it: a topic's
    name lost its capitals when the app stored it. The other words stay small, also an everyday one that is a surname too."""
    from ..privacy.anonymiser import EVERYDAY_NAMES, caps_spans
    raised = _WORD_RE.sub(lambda m: m[0] if m[0].lower() in EVERYDAY_NAMES or len(m[0][0].upper()) > 1 else m[0][0].upper() + m[0][1:], text)
    out = list(text)
    for start, *_ in caps_spans(raised, loc):
        out[start] = raised[start]
    return "".join(out)


def _unsent(place: str, e: Exception) -> str:
    """The error of a job whose text couldn't be checked. place: your own model's when the call began."""
    why = "as the app can't tell where it runs" if place == "unknown" else "which counts as outside your network"
    return f"nothing was sent to your own model, {why}: {e}"


def _reads_stand_ins(c: cfg.Config, away: bool) -> bool:
    """Whether your own model reads stand-ins. away: it isn't known to be on your network."""
    return away or c.get("analysis.own_model_reads") == "stand_ins"


def _marked(alias: str, stand_ins: bool) -> str:
    return alias + (STAND_INS_MARK if stand_ins else "")


def from_stand_ins(alias: str) -> str:
    """The name under which your own model's findings from stand-ins are stored."""
    return _marked(alias, True)


def _current(c: cfg.Config, alias: str) -> list[str]:
    """The names under which your own model's findings aren't made again. While its place isn't known, or it is only
    treated as outside, both what it wrote from names and what it wrote from stand-ins count: a gateway that doesn't say
    for a moment, or never does, has no summary made again (#464). This never decides what a model reads."""
    if c.get("analysis.own_model_reads") == "stand_ins" or gate.reader_surely_outside(c):
        return [_marked(alias, True)]
    return [alias] if gate.reader_on_network(c) else [alias, _marked(alias, True)]


def current_models(c: cfg.Config, job_type: str) -> list[str]:
    """Ctx.current_models without a model client: findings that record another model are from before a change and are
    being, or will be, written again."""
    if cfg.route(c, job_type) == "outside":
        return [c.get("analysis.models.outside") or "outside-reader"]
    return _current(c, c.get("analysis.models.local") or "local-reader")


def _map_strings(v, fn):
    if isinstance(v, str):
        return fn(v)
    if isinstance(v, dict):
        return {k: _map_strings(x, fn) for k, x in v.items()}
    if isinstance(v, list):
        return [_map_strings(x, fn) for x in v]
    return v


def _fmt_time(ts: datetime, ctx: Ctx, relative_to: datetime | None) -> str:
    local = ts.astimezone(ctx.tz)
    if relative_to is not None and ctx.c.get("anonymiser.dates") == "relative":
        day = (local.date() - relative_to.astimezone(ctx.tz).date()).days
        return f"Day {day} {local:%a %H:%M}"
    return f"{local:%Y-%m-%d %a %H:%M}"


def transcript(ctx: Ctx, rows, relative_to: datetime | None, numbers: dict[int, int] | None = None,
               owner: str | None = None) -> str:
    """The messages as a model reads them, a line each. numbers ({message id: n}) puts "#n" before a line, so that an
    answer can name the message (#289). owner: what your lines are labelled with (Ctx.owner). Only the app's own headers
    start a line in it, whatever a message holds (no_headers): the checks for names go by that."""
    lines = []
    for mid, sent_at, sender, is_me, body, name, media in rows:
        who = (owner or ctx.me_name) if is_me else (name or "Unknown")
        text = body if body else f"<{media or 'media'}>"
        n = f"#{numbers[mid]} " if numbers else ""
        lines.append(f"{n}[{_fmt_time(sent_at, ctx, relative_to)}] " + no_headers(f"{who}: {text}"))
    return "\n".join(lines)


def _job_key(job_type: str, scope: str, window: str, model: str, version: str) -> str:
    return f"{job_type}|{scope}|{window}|{model}|{version}"


def _store(ctx: Ctx, *, kind: str, job_key: str, supersede_prefix: str, rows: list[dict]) -> list[int]:
    """Replace this job's own rows; mark older versions' rows (same type and scope) superseded.
    Rows written by a pinned run are kept as a baseline (#55): marked superseded, not deleted.

    With no rows (a rerun that found no open loops, say), the older rows are retired all the same: superseded_by
    points at the row itself, meaning nothing newer replaced it (#238), so every "superseded_by IS NULL" reader
    stops showing it. Rows that pointed at this job's old rows are pointed on before those are deleted, since the
    column's ON DELETE SET NULL would otherwise make them current again."""
    conn = ctx.conn
    old = [r[0] for r in conn.execute(
        """SELECT id FROM findings WHERE job_key = %s
             AND (run_id IS NULL OR run_id NOT IN (SELECT id FROM analysis_runs WHERE pinned))""", (job_key,))]
    ids = []
    for r in rows:
        ids.append(conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, window_start, window_end,
                                     route, model, prompt_version, input_ref, payload, confidence, run_id, created_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, clock_timestamp()) RETURNING id""",
            # now() would be when the transaction began, before the model was asked (#430)
            (kind, job_key, r.get("person_id"), r.get("chat_id"), r.get("session_id"), r.get("window_start"),
             r.get("window_end"), r["route"], r["model"], r["prompt_version"], Jsonb(r.get("input_ref")),
             Jsonb(r["payload"]), r.get("confidence"), ctx.run_id),
        ).fetchone()[0])
    by = ids[0] if ids else None  # None: each row retires itself
    if old:
        conn.execute("UPDATE findings SET superseded_by = coalesce(%s::bigint, id) "
                     "WHERE superseded_by = ANY(%s) AND NOT id = ANY(%s)", (by, old, old))
        conn.execute("DELETE FROM findings WHERE id = ANY(%s)", (old,))
    conn.execute(
        """UPDATE findings SET superseded_by = coalesce(%s::bigint, id)
           WHERE job_key LIKE %s AND job_key <> %s AND superseded_by IS NULL AND kind = %s""",
        (by, supersede_prefix + "%", job_key, kind),
    )
    conn.execute(  # a pinned run's rows for this very job
        """UPDATE findings SET superseded_by = coalesce(%s::bigint, id)
           WHERE job_key = %s AND superseded_by IS NULL AND NOT id = ANY(%s)""",
        (by, job_key, ids),
    )
    return ids


# ---------------------------------------------------------------- session summaries (map)

def sessions_needing_summary(conn, chat_id: int, version: str, models: list[str], skipped: str = "false") -> list[tuple]:
    """Sessions of a chat without a current summary: (id, start, content hash, whether the model couldn't summarise it
    last time), oldest first with those that failed last (#341). skipped is tiny.skipped_sql: sessions it is true for
    get none."""
    return conn.execute(
        f"""SELECT s.id, s.started_at, s.content_hash, s.summary_failed_at IS NOT NULL FROM sessions s
           WHERE s.chat_id = %s AND NOT {skipped} AND NOT EXISTS (
               SELECT 1 FROM findings f WHERE f.session_id = s.id AND f.kind = 'summary'
                 AND f.superseded_by IS NULL AND f.prompt_version = %s AND f.model = ANY(%s)
                 AND f.input_ref->>'content_hash' = s.content_hash)
           ORDER BY s.summary_failed_at NULLS FIRST, s.started_at""",
        (chat_id, version, models),
    ).fetchall()


def _summarised_before(ctx: Ctx, scope: dict) -> bool:
    """Whether the later steps still wait for summaries made before this run: by the job whose rest this is, or by an
    earlier run of this job that was held or stopped part way."""
    return bool(scope.get("rest")) or ctx.conn.execute(
        """SELECT EXISTS (SELECT 1 FROM findings f JOIN analysis_runs r ON r.id = f.run_id
                          WHERE f.kind = 'summary' AND r.job_id = %s)""", (ctx.job_id,)).fetchone()[0]


def _progress(ctx: Ctx) -> dict:
    """How far this job got before it gave way to another, or nothing."""
    row = ctx.conn.execute("SELECT progress FROM jobs WHERE id = %s", (ctx.job_id,)).fetchone()
    return (row[0] if row else None) or {}


def _add_up(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + n for k, n in b.items()}


def _kind(e: LLMError) -> str:
    """What kept a conversation from being summarised, in our own words: the gateway's text may quote the prompt."""
    if isinstance(e, ModelTooSlow):
        return "the model was too slow"
    if isinstance(e, tb.PromptTooLong):
        return "too long for the model"
    if isinstance(e.__cause__, (PresidioFailed, PresidioUnavailable, NameModelUnavailable)):
        return "it couldn't be checked for names, so it wasn't sent"
    return f"the model gateway answered {e.status}" if e.status else "the model gave no usable answer"


def _last_try(ctx: Ctx) -> bool:
    row = ctx.conn.execute("SELECT attempts FROM jobs WHERE id = %s", (ctx.job_id,)).fetchone()
    return row is None or row[0] >= jobs.MAX_TRIES


def job_session_summary(ctx: Ctx, scope: dict) -> dict:
    """_summarise, and what it means for a switch to real names (rebuild.write_from_names): whether this job took the
    summaries from stand-ins as missing, and wrote none itself, as it does when the model's place changes meanwhile."""
    stand_ins, current = from_stand_ins(ctx.llm.local_alias), ctx.current_models(ctx.route("session_summary"))
    from_names = stand_ins not in current
    rebuild.note_read(ctx.conn, scope["chat_id"], rebuild.TRIED if from_names else rebuild.AWAY)
    ctx.conn.commit()
    out, wrote, goes_on = _summarise(ctx, scope, current)
    if from_names and stand_ins not in wrote and not goes_on:  # what isn't read yet has a job of its own
        rebuild.note_read(ctx.conn, scope["chat_id"], rebuild.SETTLED)
    return out


def _one_summary(ctx: Ctx, template: str, sid: int, started, whole: list, rows: list, person_ids: list[int]) -> tuple:
    """(the summary, its route and model, the messages that were sent, what was read of the conversation in counts)."""
    system = fill(template, owner=ctx.owner(ctx.route("session_summary")))
    bud = ctx.budget("session_summary", system)
    sent, user = tb.keep_ends(rows, lambda rs: transcript(ctx, rs, started, owner=ctx.owner(bud.route)), bud)
    fitted = tb.shorten(user, bud)  # one message longer than the whole window
    read = read_counts(len(whole), len(rows), len(sent), cut=fitted != user)
    return *ctx.run("session_summary", system, fitted, person_ids, session_ids=[sid], holds={"messages": len(sent)},
                    transcripts=True), sent, read


def _summarise(ctx: Ctx, scope: dict, current: list[str]) -> tuple[dict, set[str], bool]:
    """What the job did, the models it wrote as, and whether the rest goes on in another job. Summarise a chat's conversations, then queue what reads the summaries. A conversation the model can't summarise
    is counted and passed over (#341); the job fails only when none could be. After two slow answers the conversations
    not read yet get a job of their own (scope "rest"), and the later steps wait for the last of those. Between two
    conversations the job gives way to a waiting question, or to indexing that is due (#429): each time at least one more
    was asked about, and none is asked about twice, so it ends. What it then reports is for all of it."""
    chat_id = scope["chat_id"]
    version, template = load_prompt("session_summary")
    chat = ctx.conn.execute("SELECT kind, counterpart_person_id, excluded, skipped_reason FROM chats WHERE id = %s",
                            (chat_id,)).fetchone()
    if not chat or chat[2] or chat[3]:
        return {"skipped": "chat excluded or skipped"}, set(), False
    if chat[0] == "direct" and chat[1] and not _allowed_person(ctx, chat[1]):
        return {"skipped": "not tracked or excluded"}, set(), False  # untracked or excluded after this job was queued
    person_ids = [chat[1]] if chat[1] else []
    todo = sessions_needing_summary(ctx.conn, chat_id, version, current, tiny.skipped_sql(ctx.c))
    again = {"again": scope["again"]} if scope.get("again") else {}
    if again:  # and those by an earlier model, which you asked for (#411)
        more = model_switch.with_earlier(ctx.conn, ctx.c, ctx.run_id, scope, todo)
        if more is None and not todo and not _summarised_before(ctx, scope):
            return {"skipped": "another model is in place than the one this was asked for"}, set(), False
        todo, again = (todo, {}) if more is None else (more, again)
    if scope.get("rest"):
        todo = [t for t in todo if not t[3]]  # those that failed already wait for the chat's next summary job
    before = _progress(ctx)
    before = before if "pending_before" in before else {}  # what a job that only waited keeps isn't about conversations
    failures: dict[str, str] = before.get("failed", {})  # {conversation: what kind of error}, as kept with the job
    why = dict(failures)  # and this run's own errors in full, for its result
    todo = [t for t in todo if not (t[3] and str(t[0]) in failures)]
    ctx.slow_before = before.get("slow", 0)
    pending_before = before.get("pending_before", len(todo))
    limit = int(ctx.c.get("analysis.max_session_messages") or 200)
    done, wrote = before.get("done", 0), set(before.get("wrote", []))
    read_before, reads = before.get("read", {}), []
    not_asked, unread, asked = 0, False, 0

    def progress() -> dict:
        return {"done": done, "read": _add_up(read_before, read_totals(reads)), "wrote": sorted(wrote), "failed": failures,
                "slow": ctx.slow_answers, "pending_before": pending_before}

    def checkpoint() -> None:
        """A crash loses at most one conversation, also of the counts of a job that gave way before."""
        if before:
            ctx.conn.execute("UPDATE jobs SET progress = %s WHERE id = %s", (Jsonb(progress()), ctx.job_id))
        ctx.conn.commit()

    for n, (sid, started, chash, failed_before) in enumerate(todo):
        if ctx.stop_asking:
            not_asked, unread = len(todo) - n, not failed_before  # the ones never asked about come first
            break
        if asked and (first := ctx.goes_first()):
            raise jobs.GaveWay(first, progress())
        whole = session_messages(ctx.conn, sid)
        rows = ends(whole, limit)
        if not any(r[4] for r in rows):
            continue
        asked += 1
        ctx.moved = None  # each summary is a finding of its own, so a refusal holds for that one only
        try:
            try:
                res, route, model, sent, read = _one_summary(ctx, template, sid, started, whole, rows, person_ids)
            except PackedForHome:  # now it is packed with stand-ins
                res, route, model, sent, read = _one_summary(ctx, template, sid, started, whole, rows, person_ids)
        except LLMError as e:
            ctx.carry_on(e)
            failures[str(sid)], why[str(sid)] = _kind(e), str(e)
            ctx.conn.execute("UPDATE sessions SET summary_failed_at = now() WHERE id = %s", (sid,))
            checkpoint()
            continue
        ref = {"message_ids": [r[0] for r in sent], "content_hash": chash, "read": read}
        _store(ctx, kind="summary",
               job_key=_job_key("session_summary", f"session:{sid}", chash, model, version),
               supersede_prefix=f"session_summary|session:{sid}|",
               rows=[{"person_id": chat[1], "chat_id": chat_id, "session_id": sid, "window_start": started,
                      "window_end": rows[-1][1], "route": route, "model": model, "prompt_version": version,
                      "input_ref": ref, "payload": res}])
        ctx.conn.execute("UPDATE sessions SET summary_failed_at = NULL WHERE id = %s AND summary_failed_at IS NOT NULL",
                         (sid,))
        if ctx.c.get("analysis.embeddings", True):
            # A new summary has no vector yet, and one written again has lost its own (#278). Queued with each one, so
            # a job that fails later leaves none behind. With retrieval on, the reduce steps below choose by them, so
            # they come first; otherwise indexing waits a few minutes for more of them (jobs.index_soon).
            jobs.enqueue(ctx.conn, "embed_sessions", {}, priority=55 if retrieval.on(ctx.c) else 95)
        done += 1
        reads.append(read)
        wrote.add(model)
        failures.pop(str(sid), None)  # it changed since it failed, and was asked about again
        why.pop(str(sid), None)
        checkpoint()
    failed = Counter(why.values())  # in counts only
    errors = [f"{n} conversation{'s' if n != 1 else ''}: {why}" for why, n in failed.items()]
    if not_asked:
        errors.append(f"{not_asked} conversation{'s' if not_asked != 1 else ''} not read after {ctx.stopped_after}")
    if failed and not done:
        # Nothing new. With summaries from before, another try is only worth it for conversations not read yet, and
        # the last one goes on to the reduce steps, which those summaries still wait for.
        if not _summarised_before(ctx, scope) or (unread and not _last_try(ctx)):
            raise ctx.none_worked("session_summary: no conversation could be summarised; " + "; ".join(errors))
    goes_on = unread and done > 0  # only while conversations are summarised, so it ends
    if goes_on:
        jobs.enqueue(ctx.conn, "session_summary", {"chat_id": chat_id, "rest": True, **again},
                     priority=model_switch.PRIORITY if again else 55)
    # Reduce steps for this person, and the Self profile, once the map step is done.
    if not goes_on:
        jobs.enqueue(ctx.conn, "rollups", {}, priority=50, delay_seconds=60)  # first, as whoever keeps a chat out does
        if chat[0] == "direct" and chat[1]:
            for t in ("open_loops", "topics", "person_labels"):
                jobs.enqueue(ctx.conn, t, {"person_id": chat[1]}, priority=model_switch.READ_PRIORITY if again else 60)
        jobs.enqueue(ctx.conn, "self_profile", {}, priority=model_switch.PROFILE_PRIORITY if again else 80, delay_seconds=300)
    out = {"chat_id": chat_id, "summarised": done, "pending_before": pending_before,
           "read": _add_up(read_before, read_totals(reads))}
    if out["read"]["in_part"]:
        out["fit"] = f"{out['read']['in_part']} of {done} conversations read in part"
    if errors:
        out |= {"not_summarised": failed.total() + not_asked, "errors": errors}
    return out, wrote, goes_on


# ---------------------------------------------------------------- reduce helpers

def _window(ctx: Ctx, days: int) -> tuple[datetime, datetime]:
    end = datetime.now(timezone.utc)
    return end - timedelta(days=days), end


def _person_sessions(ctx: Ctx, person_id: int, start: datetime | None, end: datetime | None):
    """Summarised sessions of the direct chat with this person: (session id, started, payload). An excluded, deleted
    or skipped chat is left out, even though its summaries stay stored (#237)."""
    return ctx.conn.execute(
        """SELECT s.id, s.started_at, f.payload FROM sessions s
           JOIN chats ch ON ch.id = s.chat_id AND ch.kind = 'direct' AND ch.counterpart_person_id = %s
                AND NOT ch.excluded AND ch.deleted_at IS NULL AND ch.skipped_reason IS NULL
           JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
           WHERE (%s::timestamptz IS NULL OR s.started_at >= %s) AND (%s::timestamptz IS NULL OR s.started_at <= %s)
           ORDER BY s.started_at""",
        (person_id, start, start, end, end),
    ).fetchall()


def _pick(ctx: Ctx, job_type: str, sessions: list, newest: int | None) -> tuple[list, dict | None]:
    """The sessions a job reads: with retrieval on (#87), those closest to what it looks for plus a spread over
    the window; otherwise the newest `newest` (all when None)."""
    if retrieval.on(ctx.c):
        n = retrieval.limit(ctx.c)
        try:
            return retrieval.choose(ctx.conn, ctx.llm, job_type, sessions, n)
        except PlaceUnknown:  # back in a moment, most often: a reading is worth the wait, but not worth going without
            if not jobs.waited_for_address(ctx.conn, ctx.job_id):
                raise
            return retrieval.choose(ctx.conn, ctx.llm, job_type, sessions, n, match=False)
    return (sessions[-newest:] if newest else sessions), None


def _refs(sessions) -> tuple[dict[str, int], list[str]]:
    ref_map, lines = {}, []
    for i, (sid, started, payload) in enumerate(sessions, 1):
        ref_map[f"S{i}"] = sid
        lines.append((f"S{i}", started, payload))
    return ref_map, lines


def _name(ctx: Ctx, person_id: int) -> str:
    return ctx.conn.execute("SELECT display_name FROM persons WHERE id = %s", (person_id,)).fetchone()[0]


def _allowed_person(ctx: Ctx, person_id: int) -> bool:
    row = ctx.conn.execute("SELECT tracked, excluded FROM persons WHERE id = %s", (person_id,)).fetchone()
    if not row or row[1]:
        return False
    return row[0] or not ctx.c.get("analysis.tracked_only_llm", True)


# ---------------------------------------------------------------- open loops

OPEN_LOOPS_MESSAGES = 120  # most messages of a conversation read for open loops, its start and end kept


def _numbered(ctx: Ctx, sessions, start: datetime | None, bud: tb.Budget) -> tuple[dict, list, dict, dict]:
    """The conversations as numbered transcripts that each fit the model's context (#81): a session too long for one
    call alone keeps its first and last messages. Returns ({S-ref: session id}, the blocks, how much of each session
    they hold, {S-ref: {number: message id}} for the messages sent)."""
    ref_map, lines = _refs(sessions)
    owner = ctx.owner(bud.route)
    blocks, reads, messages = [], {}, {}
    for ref, started, _p in lines:
        whole = session_messages(ctx.conn, ref_map[ref])
        rows = ends(whole, OPEN_LOOPS_MESSAGES)
        numbers = {r[0]: n for n, r in enumerate(whole, 1)}
        head = f"=== {ref} ({_fmt_time(started, ctx, start)}) ===\n"
        kept, block = tb.keep_ends(rows, lambda rs, head=head, numbers=numbers: head + transcript(ctx, rs, start, numbers, owner), bud)
        blocks.append(tb.shorten(block, bud))
        reads[ref_map[ref]] = read_counts(len(whole), len(rows), len(kept), cut=blocks[-1] != block)
        messages[ref] = {numbers[r[0]]: r[0] for r in kept}
    return ref_map, blocks, reads, messages


def job_open_loops(ctx: Ctx, scope: dict) -> dict:
    """What is open with a person, made again from the last days' conversations, and for the follow-ups the owner saved,
    whether they are among those found and whether later messages may have settled them (#289). A row written here is
    locked until it is committed, and the owner's Keep or Done would wait for it, so nothing written waits for a call.
    With "check" in the scope it only goes on with the messages an earlier run left for the saved ones."""
    pid = scope["person_id"]
    if not _allowed_person(ctx, pid):
        return {"skipped": "not tracked or excluded"}
    before = _first_unread(ctx, pid)
    # A run of its own that waits for your OK holds the same messages: asking for them here would ask you twice.
    held = not scope.get("check") and ctx.conn.execute(
        "SELECT 1 FROM jobs WHERE type = 'open_loops' AND scope = %s AND status = 'awaiting_approval'",
        (Jsonb({"person_id": pid, "check": True}),)).fetchone()
    later = {} if held else _check_saved(ctx, pid, alone=bool(scope.get("check")))
    out, known = {}, 0
    if not scope.get("check"):
        out = _find_open_loops(ctx, pid)
        known = follow_ups.match(ctx.conn, pid)
    elif not later:
        return {"skipped": "nothing left to check"}
    if later.get("still_reading") and "not_checked" not in later and _first_unread(ctx, pid) != before:
        jobs.enqueue(ctx.conn, "open_loops", {"person_id": pid, "check": True}, priority=90)
    return out | ({"known": known} if known else {}) | later


def _message_no(value) -> int | None:
    """The number of a message in an answer: 12, "12" or "#12"."""
    if isinstance(value, bool) or not re.fullmatch(r"#?\d{1,9}", str(value).strip()):
        return None
    return int(str(value).strip().lstrip("#"))


def _due(ctx: Ctx, value, start: datetime) -> date | None:
    """The day a loop is due, written as the days in the transcript are: "Day 14" counts from start, the first day the job
    reads. A date is taken only where the transcript has dates, since a model that saw none can only have made it up."""
    if ctx.c.get("anonymiser.dates") != "relative":
        m = re.match(r"\d{4}-\d\d-\d\d(?!\d)", value) if isinstance(value, str) else None   # "2026-12-25 Fri 18:00"
        return follow_ups.day(m[0]) if m else None
    m = re.match(r"Day (-?\d{1,4})\b", value) if isinstance(value, str) else None
    return start.astimezone(ctx.tz).date() + timedelta(days=int(m[1])) if m else None


def _find_open_loops(ctx: Ctx, pid: int) -> dict:
    version, template = load_prompt("open_loops")
    start, end = _window(ctx, int(ctx.c.get("analysis.open_loops_window_days") or 90))
    sessions = _person_sessions(ctx, pid, start, end)
    if not sessions:  # none in the window: earlier loops are retired, not left showing (#238)
        _store(ctx, kind="open_loop",
               job_key=_job_key("open_loops", f"person:{pid}", "rolling", ctx.model_for(ctx.route("open_loops")),
                                version),
               supersede_prefix=f"open_loops|person:{pid}|", rows=[])
        return {"person_id": pid, "loops": 0}
    sessions, chosen = _pick(ctx, "open_loops", sessions, None)
    system = fill(template, owner=ctx.owner(ctx.route("open_loops")), other=_name(ctx, pid),
                  day="Day 14" if ctx.c.get("anonymiser.dates") == "relative" else "2026-05-09")
    bud = ctx.budget("open_loops", system)
    ref_map, blocks, reads, messages = _numbered(ctx, sessions, start, bud)
    sent = [len(numbers) for numbers in messages.values()]  # by block
    shortened = sum(map(in_part, reads.values()))
    chunks = tb.pack(blocks, bud)
    loops, route, model = [], "local", ctx.llm.local_alias
    for idx in chunks:
        res, route, model = ctx.run("open_loops", system, "\n\n".join(blocks[i] for i in idx), [pid],
                                    session_ids=ref_map.values(),
                                    holds={"conversations": len(idx), "messages": sum(sent[i] for i in idx)}, transcripts=True)
        loops += res.get("loops", [])
    fit = {"chunks": len(chunks), "sessions_shortened": shortened}
    if chosen:
        fit["chosen"] = chosen
    rows = []
    for lp in loops:
        ref = str(lp.get("session_ref", "")).strip()
        sid = ref_map.get(ref)
        if sid is None:
            continue  # no evidence, dropped
        owner = "me" if str(lp.get("owner")).lower() in ("me", "self", ctx.me_name.lower()) else "them"
        named = [messages[ref][n] for n in map(_message_no, lp.get("messages") or []) if n in messages[ref]][:3]
        due = _due(ctx, lp.get("due"), start)
        rows.append({"person_id": pid, "session_id": sid, "window_start": start, "window_end": end,
                     "route": route, "model": model, "prompt_version": version,
                     "input_ref": {"session_ids": list(ref_map.values()), "fit": fit, "read": reads[sid]},
                     "payload": {"text": lp.get("text"), "owner": owner, "kind": lp.get("kind", "promise"),
                                 "status": lp.get("status", "open") if lp.get("status") in ("open", "done", "dropped") else "open",
                                 **({"messages": named} if named else {}), **({"due": due.isoformat()} if due else {})}})
    _still_there(ctx, ref_map.values())
    _store(ctx, kind="open_loop", job_key=_job_key("open_loops", f"person:{pid}", "rolling", model, version),
           supersede_prefix=f"open_loops|person:{pid}|", rows=rows)
    return {"person_id": pid, "loops": len(rows), "read": read_totals(list(reads.values())),
            "fit": f"{len(chunks)} call{'s' if len(chunks) != 1 else ''}"
            + (f", {shortened} long conversation{'s' if shortened != 1 else ''} read in part" if shortened else "")}


CHECK_BEFORE = 10  # messages read before the first new one of a conversation, for what it answers
CHECK_AT_ONCE = 12  # saved follow-ups named in one prompt, so that a long list of them leaves room for the messages
CHECK_MESSAGES = 2000  # new messages one run reads for what settles a saved follow-up; the next run goes on from there


def _sessions_with(ctx: Ctx, messages: list[int]) -> list[tuple]:
    """The conversations these messages are in, as _person_sessions gives them, but those without a summary too: a short
    "done, paid you" may never get one, and it is what settles a follow-up."""
    return ctx.conn.execute(
        """SELECT DISTINCT s.id, s.started_at, NULL FROM messages m
           JOIN sessions s ON s.chat_id = m.chat_id AND m.sent_at BETWEEN s.started_at AND s.ended_at
           WHERE m.id = ANY(%s) ORDER BY s.started_at, s.id""", (messages,)).fetchall()


def _new_messages(ctx: Ctx, sessions, new: set[int], bud: tb.Budget) -> tuple[dict, list, dict, set[int]]:
    """The new messages of these conversations, all of them, each with the CHECK_BEFORE before it: a long conversation is
    read in pieces, as what settles a follow-up can be anywhere in it. Returns ({S-ref: session id}, [(the messages, the
    block)], {S-ref: {number: message id}}, the new messages in them)."""
    ref_map, lines = _refs(sessions)
    owner = ctx.owner(bud.route)
    blocks, messages, seen = [], {}, set()
    for ref, started, _p in lines:
        whole = session_messages(ctx.conn, ref_map[ref])
        numbers = {r[0]: n for n, r in enumerate(whole, 1)}
        at = [i for i, r in enumerate(whole) if r[0] in new]
        rows = [whole[i] for i in sorted({k for i in at for k in range(max(0, i - CHECK_BEFORE), i + 1)})]
        seen |= {whole[i][0] for i in at}
        if not any(r[4] for r in rows):
            continue  # stickers and photos only: nothing to read
        head = f"=== {ref} ({_fmt_time(started, ctx, sessions[0][1])}) ===\n"
        blocks += tb.pieces(rows, lambda rs, head=head, numbers=numbers: head + transcript(ctx, rs, sessions[0][1], numbers, owner),
                            bud, OPEN_LOOPS_MESSAGES)
        messages[ref] = {numbers[r[0]]: r[0] for r in rows}
    return ref_map, blocks, messages, seen


def _first_unread(ctx: Ctx, pid: int) -> dict[int, tuple[datetime, int]]:
    return follow_ups.first_unread(ctx.conn, [u["id"] for u in follow_ups.to_check(ctx.conn, pid)])


def _in_groups(ctx: Ctx, pid: int) -> list[list[dict]]:
    """The saved follow-ups with something to read, those that can be asked about with the same messages together, and the
    ones that were read furthest first: one written from an old message has a lot to catch up on, and the others mustn't
    wait."""
    first = _first_unread(ctx, pid)
    groups: list[list[dict]] = []
    to = None
    for u in sorted((u for u in follow_ups.to_check(ctx.conn, pid) if u["id"] in first), key=lambda u: (first[u["id"]], u["id"])):
        if groups and first[u["id"]] <= to and len(groups[-1]) < CHECK_AT_ONCE:
            groups[-1].append(u)
        else:
            groups.append([u])
            window, _more = follow_ups.unread(ctx.conn, [u["id"]], CHECK_MESSAGES)
            to = window[-1] if window else first[u["id"]]   # none left when its chat was kept out just now
    return sorted(groups, key=lambda g: first[g[0]["id"]], reverse=True)


def _check_saved(ctx: Ctx, pid: int, alone: bool = False) -> dict:
    """Read what wasn't read yet for each saved follow-up of this person, for a message that may have settled it, which
    itself stays as the owner left it. What was found, and what was read, is kept after every group, so a job that is
    held or fails later doesn't read it again. A model server that is down holds the job, and so does the month's budget
    where this is all the job does (alone), since nothing would start it again.

    One run starts no more groups once it has read CHECK_MESSAGES of them. A group's own share doesn't depend on the others,
    so that a request you approved is still the same one when the job goes on. Returns, for the job's result, how many were
    looked at and how many may be settled, for how many the check stopped and why, and how many aren't read up to now yet."""
    checked, settled, stopped, behind, error, left = 0, set(), 0, 0, None, CHECK_MESSAGES
    for saved in _in_groups(ctx, pid):
        if ctx.stop_asking:
            stopped, error = stopped + len(saved), error or f"not asked after {ctx.stopped_after}"
            continue
        if left <= 0:
            behind += len(saved)
            continue
        a = _ask_about(ctx, pid, saved)
        if not a:
            continue
        left -= 0 if a["failed"] else a["count"]   # one that fails every time mustn't use up what the others have
        _still_there(ctx, a["read"])
        settled |= {uid for uid, mid, says in a["found"]
                    if follow_ups.possibly(ctx.conn, uid, mid, says, *a["by"], ctx.run_id)}
        follow_ups.was_read(ctx.conn, a["asked"], a["seen"])   # only those: more can have come in since
        ctx.conn.commit()
        if alone and a["over"]:
            raise a["over"]
        if a["failed"]:
            stopped, error = stopped + len(saved), a["failed"]
        elif a["behind"]:
            behind += len(saved)
        else:
            checked += len(saved)
    return {**({"checked": checked, "possibly_settled": len(settled)} if checked or settled else {}),
            **({"not_checked": stopped, "check_error": error} if stopped else {}),
            **({"still_reading": behind} if behind else {})}


def _ask_about(ctx: Ctx, pid: int, saved: list[dict]) -> dict:
    """One prompt's worth of them, over the next CHECK_MESSAGES messages. When a call fails, is declined or is over the
    month's budget, what the calls before it read still counts, and the next run reads the others. Writes nothing."""
    new, behind = follow_ups.unread(ctx.conn, [u["id"] for u in saved], CHECK_MESSAGES)
    sessions = _sessions_with(ctx, [mid for _at, mid in new])
    if not sessions:
        return {}
    version, template = load_prompt("follow_up_check")
    listing = "Follow-ups:\n" + "\n".join(
        f"F{n} ({'me' if u['mine'] else 'them'}, {_fmt_time(u['from'] or u['checked_to'], ctx, sessions[0][1])}): "
        f"{ctx.by_a_model(ctx.route('open_loops'), u['text'])}"
        for n, u in enumerate(saved, 1)).rstrip()
    system = fill(template, owner=ctx.owner(ctx.route("open_loops")), other=_name(ctx, pid))
    bud = ctx.budget("open_loops", system + "\n\n" + listing, "follow_up_check")
    ref_map, blocks, messages, seen = _new_messages(ctx, sessions, {mid for _at, mid in new}, bud)
    # The prompt holds the follow-ups' own words too, so it was made from the conversations they are from as well: when one
    # of those is deleted, a request held from this goes with it.
    read = sorted({*ref_map.values(), *(sid for u in saved for sid in u["sids"])})
    found: list[tuple] = []
    model, failed, over = ctx.llm.local_alias, None, None
    for idx in tb.pack([text for _rows, text in blocks], bud):
        try:
            res, _route, model = ctx.run("open_loops", system, "\n\n".join(blocks[i][1] for i in idx), [pid],
                                         schema="follow_up_check", session_ids=read, optional=True,
                                         holds={"follow-ups": len(saved), "messages": sum(len(blocks[i][0]) for i in idx)},
                                         transcripts=True, saved=listing)
        except (LLMError, tb.PromptTooLong, outbound.Declined, outbound.OverBudget) as e:
            if isinstance(e, LLMError):
                ctx.carry_on(e)
            seen -= {r[0] for rows, _text in blocks[idx[0]:] for r in rows}
            over = e if isinstance(e, outbound.OverBudget) else None
            failed = "you declined the request" if isinstance(e, outbound.Declined) else str(e)
            break
        for f in res.get("found", []):
            ref = str(f.get("ref", "")).strip()
            mid = messages.get(str(f.get("session_ref", "")).strip(), {}).get(_message_no(f.get("message")))
            if mid is not None and ref[:1] == "F" and ref[1:].isdigit() and 1 <= int(ref[1:]) <= len(saved):
                found.append((saved[int(ref[1:]) - 1]["id"], mid, str(f.get("says"))))
    return {"asked": [u["id"] for u in saved], "found": found, "read": read, "seen": sorted(seen), "by": (model, version),
            "failed": failed, "over": over, "count": len(new), "behind": behind}


# ---------------------------------------------------------------- topics

TOPICS_PER_SESSION = 3   # the schema's limit on how many topics one session lists (#48, #59)
MAX_TOPICS = 15          # the schema's limit on topics per answer
TOPIC_NAME_CHARS = 40    # the schema's limit on a topic name's length


def topics_schema(batch: int) -> dict:
    """The topics schema for a call that reads `batch` summaries: at most that many sessions, each with at most
    TOPICS_PER_SESSION topic positions. With llm.json_schema on the model server enforces it as a grammar, so the
    answer can't grow past what topics_per_call sized the batch for (#59)."""
    s = json.loads(json.dumps(SCHEMAS["topics"]))
    s["properties"]["sessions"]["maxItems"] = batch
    return s


def topics_per_call(bud: tb.Budget, last_ref: str) -> int:
    """How many summaries one topics call may read so that its largest valid answer fits the answer room (#48).
    The answer names at most MAX_TOPICS topics of TOPIC_NAME_CHARS each, then one entry a session with at most
    TOPICS_PER_SESSION positions (#59). An entry costs its tokens counted with the model, and at least one token a
    character of its compact form, which also covers tokenizers that split numbers into single digits and a model
    that indents its JSON; where tokens are only estimated, the indented form can count for more than that."""
    entry = {"ref": last_ref, "topics": [MAX_TOPICS - 1] * TOPICS_PER_SESSION}
    compact = json.dumps(entry) + ", "
    cost = max(bud.count(compact), len(compact), bud.count(json.dumps([entry], indent=2)))
    names = bud.count(json.dumps({"topics": ["x" * TOPIC_NAME_CHARS] * MAX_TOPICS, "sessions": []}))
    return max(1, (bud.answer - names) // cost)


_NAMES_RE = re.compile(r'"topics"\s*:\s*\[(.*?)\]', re.S)   # the first topics array: the names
_QUOTED_RE = re.compile(r'"(?:[^"\\]|\\.)*"')
_REF_RE = re.compile(r'"ref"\s*:\s*"([^"]*)"')


def _answer_shape(llm) -> str:
    """Counts that say why a topics answer failed, from the last answer the client kept: how many topics it named,
    and how many session entries (and distinct refs) it listed. Counts only: nothing of the answer's text goes into
    the error (#59). The answer's tokens and why it stopped are in the client's own error (#63)."""
    text = getattr(llm, "last_text", None) or ""
    parts = []
    if text:
        names = _NAMES_RE.search(text)
        if names:
            parts.append(f"{len(_QUOTED_RE.findall(names.group(1)))} topics")
        refs = _REF_RE.findall(text)
        parts.append(f"{len(refs)} sessions listed, {len(set(refs))} distinct")
    return f" ({', '.join(parts)})" if parts else ""


def job_topics(ctx: Ctx, scope: dict) -> dict:
    pid = scope["person_id"]
    if not _allowed_person(ctx, pid):
        return {"skipped": "not tracked or excluded"}
    if scope.get("group"):
        return _group_stored(ctx, pid)
    version, template = load_prompt("topics")
    sessions = _person_sessions(ctx, pid, None, None)  # whole history, from summaries only
    if not sessions:  # nothing left to read (a chat excluded, say): earlier topics are retired (#238)
        _store(ctx, kind="topic",
               job_key=_job_key("topics", f"person:{pid}", "all", ctx.model_for(ctx.route("topics")), version),
               supersede_prefix=f"topics|person:{pid}|", rows=[])
        return {"topics": 0}
    ref_map, lines = _refs(sessions)
    other = _name(ctx, pid)
    # Long histories: merge in batches that fit the model's context (#81), then merge names across batches by
    # exact match.
    merged: dict[str, set[int]] = {}
    route, model = "local", ctx.llm.local_alias
    system = fill(template, owner=ctx.owner(ctx.route("topics")), other=other)
    bud = ctx.budget("topics", system)
    texts = [tb.shorten(ctx.by_a_model(bud.route, f"{ref} ({started.astimezone(ctx.tz):%Y-%m}): {p.get('summary', '')} "
                                       f"[topics: {', '.join(p.get('topics', []))}]"), bud) for ref, started, p in lines]
    batches = tb.pack(texts, bud, sep="\n", max_blocks=topics_per_call(bud, lines[-1][0]))
    failed: list[str] = []
    not_made = 0
    for n, idx in enumerate(batches, 1):
        if ctx.stop_asking:
            not_made = len(batches) - n + 1
            break
        body = "\n".join(texts[i] for i in idx)
        try:
            res, route, model = ctx.run("topics", system, body, [pid], answer_schema=topics_schema(len(idx)),
                                        session_ids=ref_map.values(), holds={"summaries": len(idx)})
        except PackedForHome:  # and so are the batches after it: the job's next try packs them all anew
            raise
        except LLMError as e:
            ctx.carry_on(e)
            # The batches that worked are kept (#59); this one is counted and said why, in counts only.
            shape = "" if isinstance(e, tb.PromptTooLong) else _answer_shape(ctx.llm)  # else the last answer is another call's
            failed.append(f"call {n} of {len(batches)}: {e}{shape}")
            continue
        names = [str(t).strip().lower() for t in res.get("topics", [])][:MAX_TOPICS]
        for entry in res.get("sessions", []):
            sid = ref_map.get(entry.get("ref")) if isinstance(entry, dict) else None
            if sid is None:
                continue
            for i in entry.get("topics", [])[:TOPICS_PER_SESSION]:
                if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(names) and names[i]:
                    merged.setdefault(names[i], set()).add(sid)
    failed_calls = len(failed) + not_made
    if not_made:
        failed.append(f"{not_made} call{'s' if not_made != 1 else ''} not made after {ctx.stopped_after}")
    if failed and not merged:
        raise ctx.none_worked("topics: no call gave topics; " + "; ".join(failed))
    fit: dict = {"batches": len(batches), **({"failed": failed_calls} if failed else {})}
    grouped: dict = {}
    not_grouped, stopped = "", None
    if len(merged) > topic_groups.max_topics(ctx.c):
        try:
            merged, grouped, not_grouped = _group_topics(ctx, merged, pid)
        except NOT_NOW as e:
            if ctx.route("topics") != "outside" and not _only_search_waits(ctx, e):
                raise
            # The outside model was paid for these, so they are kept, and a job of their own groups them (#472). So are
            # those of your own model while only the search model waits: it goes on with other jobs (#533, #565).
            grouped, not_grouped, stopped = {"grouping_failed": len(merged)}, f"that waits ({e})", e
        fit |= grouped
    started_of = {sid: started for sid, started, _ in sessions}
    rows = _topic_rows(pid, merged, started_of, fit, route=route, model=model, version=version)
    _still_there(ctx, ref_map.values())
    _one_at_a_time(ctx, pid)
    _store(ctx, kind="topic", job_key=_job_key("topics", f"person:{pid}", "all", model, version),
           supersede_prefix=f"topics|person:{pid}|", rows=rows)
    # Every job locks these in the same order: a person's topics, the note, the model server.
    if stopped or ctx.group_later:
        gate.note_skipped(ctx.conn)
    if isinstance(stopped, PlaceUnsaid):
        health.only_slow(ctx.conn, ctx.llm.answered)
    elif isinstance(stopped, ModelServerDown):
        health.mark_down(ctx.conn, str(stopped), stopped.gateway, stopped.alias)
    out = {"person_id": pid, "topics": len(rows), "fit": f"{len(batches)} call{'s' if len(batches) != 1 else ''}"}
    if not_grouped:
        out["grouped"] = f"{len(rows)} topics left ungrouped: {not_grouped}"
    elif grouped:
        out["grouped"] = f"{grouped['grouped_from']} topics grouped into {len(rows)}"
    if failed:
        out |= {"failed_calls": failed_calls, "errors": failed}
    if stopped:
        out["model_server"] = "not sure"  # so that this job doesn't mark it up
    return out


# What an outage does to the call that names a group. The gate shuts too when the gateway doesn't say where a model runs.
# A request that waits for your approval, or for the next month's budget, holds the whole job as before.
NOT_NOW = (ModelServerDown, outbound.GateShut, ExtraCheckUnavailable, NameModelUnavailable)


def _only_search_waits(ctx: Ctx, e: Exception) -> bool:
    """Whether what stopped the grouping holds the search model alone: the gateway is too slow to say where that one runs,
    or its server is down, and your reading model runs on another one."""
    return isinstance(e, ModelServerDown) and not e.gateway and e.alias == ctx.llm.embed_alias and (
        isinstance(e, PlaceUnsaid) or health.server_of(ctx.conn, e.alias) != health.server_of(ctx.conn, ctx.llm.local_alias))


def _topic_rows(pid: int, topics: dict[str, set[int]], started_of: dict, fit: dict, *, route, model, version) -> list[dict]:
    if fit.get("group_prompt"):
        version = f"{version}+{fit['group_prompt']}"
    rows = []
    for name, sids in topics.items():
        times = sorted(started_of[s] for s in sids)
        rows.append({"person_id": pid, "route": route, "model": model, "prompt_version": version,
                     "window_start": times[0], "window_end": times[-1],
                     "input_ref": {"session_ids": sorted(sids), "fit": fit},
                     "payload": {"name": name, "session_ids": sorted(sids), "count": len(sids),
                                 "first_seen": times[0].isoformat(), "last_seen": times[-1].isoformat()}})
    return rows


def _group_stored(ctx: Ctx, pid: int) -> dict:
    """Group topics that were stored ungrouped while their names couldn't be embedded (#408). It reads the stored topics
    and no summaries, so the model that found them, which may be the outside one, isn't asked for them again."""
    stored = ctx.conn.execute(
        """SELECT id, payload->>'name', input_ref->'session_ids', input_ref->'fit', route, model, prompt_version, job_key
           FROM findings WHERE kind = 'topic' AND person_id = %s AND superseded_by IS NULL
             AND input_ref->'fit' ? 'grouping_failed' ORDER BY id""", (pid,)).fetchall()
    if not stored or stored[0][4] != ctx.route("topics"):
        return {"person_id": pid, "skipped": "no topics to group: they were made again meanwhile, or are about to be"}
    _id, _name, _sids, fit, route, model, version, job_key = stored[0]
    started_of = {sid: started for sid, started, _ in _person_sessions(ctx, pid, None, None)}
    topics = {name: left for _id, name, sids, *_ in stored if (left := {s for s in sids if s in started_of})}
    fit = {k: v for k, v in fit.items() if k != "grouping_failed"}
    out = {"person_id": pid}
    if len(topics) > topic_groups.max_topics(ctx.c):
        try:
            topics, grouped, not_grouped = _group_topics(ctx, topics, pid, wait=True)
        except (ExtraCheckUnavailable, NameModelUnavailable) as e:
            if level.status(ctx.conn, ctx.c, "outside")["open"]:  # one text it can't read: a try like any other, or it never ends
                raise
            raise outbound.GateShut(str(e)) from e  # it waits for the privacy checks, however long
        if not_grouped:
            gate.note_skipped(ctx.conn)
            return out | {"skipped": f"{len(topics)} topics left ungrouped: {not_grouped}"}
        fit |= grouped
        out["grouped"] = f"{len(stored)} topics grouped into {len(topics)}"
    else:
        out["skipped"] = "few enough to need no grouping now"  # so no model was asked
    _still_there(ctx, set().union(*topics.values()))
    _one_at_a_time(ctx, pid)
    if len(ctx.conn.execute("SELECT id FROM findings WHERE id = ANY(%s) AND superseded_by IS NULL",
                            ([r[0] for r in stored],)).fetchall()) < len(stored):  # another job slot was faster
        return {"person_id": pid, "skipped": "the topics were made again meanwhile"}
    _store(ctx, kind="topic", job_key=job_key, supersede_prefix=f"topics|person:{pid}|",
           rows=_topic_rows(pid, topics, started_of, fit, route=route, model=model, version=version))
    return out | {"topics": len(topics)}


def _one_at_a_time(ctx: Ctx, pid: int) -> None:
    """Until this commits, no other job slot stores topics for this person: each sees what the one before it stored."""
    ctx.conn.execute("SELECT pg_advisory_xact_lock(hashtext('topics'), %s)", (pid,))


def _group_topics(ctx: Ctx, merged: dict[str, set[int]], pid: int, wait: bool = False) -> tuple[dict[str, set[int]], dict, str]:
    """Group a person's topics when there are more than analysis.topics_max (#69): embed the names, cluster them
    (topic_groups.cluster), and name each group of two or more with one call that reads only the group's topic
    names: no one's name is in the prompt. Each conversation keeps at most TOPICS_PER_SESSION groups, the largest.
    Returns the grouped topics and what to record in the fit note: how many topics there were, and how many group
    names the model couldn't give (those groups take their largest topic's name), and why the topics weren't grouped,
    if they weren't: when the names can't be embedded the topics stay as they were, and the fit note says so in
    counts only. When the address of the embedding model can't be looked up, or it isn't downloaded yet, they are stored like that too and grouped
    later (_group_stored), as a job that waited would have every summary read again; with wait, for a job that read none,
    the job waits, or is tried again when the embedding call fails."""
    names = sorted(merged, key=lambda n: (-len(merged[n]), n))  # largest first, then by name: the same order each time
    try:
        vectors, made_by = [], set()
        for i in range(0, len(names), 32):
            model, some = embedding.vectors(ctx.conn, ctx.llm, names[i:i + 32], for_index=False)
            vectors += some
            made_by.add(model)
        if len(made_by) > 1:  # two models' vectors can't be compared (#390)
            raise ModelChanged("the embedding model changed between two calls")
    except (NotOnYourNetwork, PlaceUnknown, ModelMissing) as e:
        if wait and not isinstance(e, NotOnYourNetwork):
            raise
        ctx.group_later = True  # the caller notes it once they are stored, and the worker groups them once it may (#408)
        return merged, {"grouping_failed": len(merged)}, f"the topic names couldn't be embedded ({e})"
    except LLMError as e:
        ctx.carry_on(e)
        may_pass = isinstance(e, (ModelTooSlow, ModelChanged, OddAnswer)) or e.status and (e.status in (408, 429) or e.status >= 500)
        if wait:  # tried again like any job, and shown as failed after the last try
            raise
        ctx.group_later = bool(may_pass)
        # Only the gateway's status goes into the result, never its reply, which can repeat what it was sent (#64).
        return merged, {"grouping_failed": len(merged)}, "the topic names couldn't be embedded (" + (
            f"the model gateway answered {e.status})" if e.status else "the embedding call failed)")
    cap = topic_groups.max_topics(ctx.c)
    groups = topic_groups.cluster(vectors, topic_groups.max_distance(ctx.c), cap)
    version, template = load_prompt("topic_group")
    system = fill(template)
    bud = ctx.budget("topics", system, "topic_group")
    named: dict[str, set[int]] = {}
    unnamed, named_by = 0, ""
    for group in groups:
        members = [names[i] for i in group]  # already largest first
        name = members[0]
        if len(members) > 1 and ctx.stop_asking:
            unnamed += 1
        elif len(members) > 1:
            listed = [members[0]]  # every topic name is already within TOPIC_NAME_CHARS
            for m in members[1:]:  # as many of the group's names as fit, largest first
                if not bud.fits("\n".join(listed + [m])):
                    break
                listed.append(m)
            try:
                res, _route, by = ctx.run("topics", system, "\n".join(listed), [pid], schema="topic_group", small=True,
                                          session_ids=set().union(*(merged[m] for m in listed)),
                                          holds={"topics": len(listed)})
                given = str(res.get("name", "")).strip().lower()[:TOPIC_NAME_CHARS]
            except PackedForHome:
                raise
            except LLMError as e:
                ctx.carry_on(e)
                given = ""
            if given:
                name, named_by = given, by
            else:
                unnamed += 1
        named.setdefault(name, set()).update(*(merged[m] for m in members))
    # A conversation that now sits in more groups than one session may list keeps the largest ones.
    size = {name: len(sids) for name, sids in named.items()}
    by_session: dict[int, list[str]] = {}
    for name, sids in named.items():
        for sid in sids:
            by_session.setdefault(sid, []).append(name)
    out: dict[str, set[int]] = {}
    for sid, in_groups in by_session.items():
        for name in sorted(in_groups, key=lambda n: (-size[n], n))[:TOPICS_PER_SESSION]:
            out.setdefault(name, set()).add(sid)
    note = {"grouped_from": len(merged), "group_prompt": version, **({"group_model": named_by} if named_by else {})}
    if unnamed:
        note["names_failed"] = unnamed
    return out, note, ""


# ---------------------------------------------------------------- labels

# Confidence a rating can keep, by how many sessions back it. A model's own confidence is often far higher
# than two or three words of evidence can carry (issue #33).
CONF_CAP_BY_EVIDENCE = {1: 0.5, 2: 0.7}
CONF_CAP_MAX = 0.9
CONF_CAP_BAD_QUOTE = 0.4
MIN_QUOTE_WORDS = 4
# The answers person_labels.md and self_profile.md allow; anything else a model writes is dropped.
VALUES = frozenset({"self-direction", "stimulation", "hedonism", "achievement", "power", "security", "conformity",
                    "tradition", "benevolence", "universalism"})
CONFLICT_STYLES = frozenset({"collaborating", "compromising", "accommodating", "avoiding", "competing"})
INTEREST_CHARS = 60
STYLE_NOTE_CHARS = 300
MAX_STYLE_CONTACTS = 30


def _share(value) -> float | None:
    """A model's 0-1 share, clamped; None when it isn't a number."""
    n = _number(value, 0.0) if value is not None else None
    return None if n is None else max(0.0, min(1.0, n))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", composed(text).lower())).strip()


def _clean_labels(res: dict, ref_map: dict[str, int], min_disagreements_ok: bool,
                  sample: str = "") -> tuple[dict, float]:
    """Drop every rating without valid evidence; map S-refs to session ids; cap confidence by evidence.

    A quote is kept only when it has at least MIN_QUOTE_WORDS words, really appears in the messages the model
    was given, and no other rating already used it. A rating whose quote fails keeps its score but its
    confidence drops to CONF_CAP_BAD_QUOTE."""
    confs = []
    seen_quotes: set[str] = set()
    haystack = _norm(sample)

    def fix_r(r, top: float = 5.0):
        if not isinstance(r, dict):
            return None
        ev = list(dict.fromkeys(ref_map[e] for e in r.get("evidence", []) if e in ref_map))
        if not ev or not isinstance(r.get("score"), (int, float)):
            return None
        score = max(1.0, min(top, float(r["score"])))
        conf = _number(r.get("confidence"), 0.5)
        if conf is None:  # a confidence that isn't a number ("high"): this one rating is dropped, not the job
            return None
        conf = max(0.0, min(1.0, conf))
        conf = min(conf, CONF_CAP_BY_EVIDENCE.get(len(ev), CONF_CAP_MAX))
        quote = str(r.get("quote", ""))[:200].strip()
        q = _norm(quote)
        ok = len(q.split()) >= MIN_QUOTE_WORDS and q not in seen_quotes and (not haystack or q in haystack)
        if ok:
            seen_quotes.add(q)
        else:
            quote, conf = "", min(conf, CONF_CAP_BAD_QUOTE)
        confs.append(conf)
        out = {"score": score, "confidence": round(conf, 2), "evidence": ev}
        if quote:
            out["quote"] = quote
        return out

    out: dict = {}
    for group in ("big_five", "communication_style"):
        g = {k: fix_r(v) for k, v in (res.get(group) or {}).items()}
        out[group] = {k: v for k, v in g.items() if v}
    for k in ("responsiveness", "politeness", "self_disclosure"):
        v = fix_r(res.get(k))
        if v:
            out[k] = v
    closeness = fix_r(res.get("closeness"), top=7.0)  # 1 to 7, as the circles scale (#39)
    if closeness:
        out["closeness"] = closeness
    vals = []
    for v in res.get("values") or []:
        if isinstance(v, dict) and str(v.get("value", "")).strip().lower() in VALUES:
            v = {**v, "value": str(v["value"]).strip().lower()}
            ev = [ref_map[e] for e in v.get("evidence", []) if e in ref_map]
            conf = _number(v.get("confidence"), 0.3)
            if ev and conf is not None:
                vals.append({"value": v.get("value"), "confidence": max(0.0, min(conf, 0.5)),
                             "evidence": ev, "support": "weak"})
    if vals:
        out["values"] = vals[:3]
    hs = res.get("humour_styles")
    if isinstance(hs, dict):
        ev = [ref_map[e] for e in hs.get("evidence", []) if e in ref_map]
        if ev:
            out["humour_styles"] = {k: _share(hs[k]) for k in ("affiliative", "self_enhancing", "teasing",
                                                               "self_deprecating")
                                    if isinstance(hs.get(k), (int, float)) and not isinstance(hs.get(k), bool)}
            out["humour_styles"].update({"evidence": ev, "support": "experimental"})
    ch = res.get("conflict_handling")
    if min_disagreements_ok and isinstance(ch, dict) and str(ch.get("style", "")).strip().lower() in CONFLICT_STYLES:
        ev = list(dict.fromkeys(ref_map[e] for e in ch.get("evidence", []) if e in ref_map))
        conf = _share(ch.get("confidence", 0.3))
        if ev and conf is not None:
            conf = min(conf, CONF_CAP_BY_EVIDENCE.get(len(ev), CONF_CAP_MAX))
            out["conflict_handling"] = {"style": str(ch["style"]).strip().lower(), "confidence": round(conf, 2),
                                        "evidence": ev, "support": "weak"}
    raw = res.get("interests")
    interests = [str(x).strip()[:INTEREST_CHARS] for x in (raw if isinstance(raw, list) else [])
                 if str(x).strip()][:8]
    if interests:
        out["interests"] = interests
    contacts = res.get("style_by_contact")
    if isinstance(contacts, list):
        kept = [{"person": str(x.get("person", "")).strip()[:80], "note": str(x.get("note", "")).strip()[:STYLE_NOTE_CHARS]}
                for x in contacts if isinstance(x, dict) and str(x.get("note", "")).strip()][:MAX_STYLE_CONTACTS]
        if kept:
            out["style_by_contact"] = kept
    return out, (sum(confs) / len(confs) if confs else 0.0)


def _sample_messages(ctx: Ctx, where_sql: str, params: tuple, ref_by_session: dict[int, str], n: int = 150):
    rows = ctx.conn.execute(
        f"""SELECT m.body, s.id FROM messages m JOIN sessions s ON s.chat_id = m.chat_id
                AND m.sent_at BETWEEN s.started_at AND s.ended_at
            WHERE {where_sql} AND m.body IS NOT NULL AND coalesce(m.media_type,'') <> 'service'
              AND s.id = ANY(%s)""",
        params + (list(ref_by_session.keys()),),
    ).fetchall()
    random.Random(42).shuffle(rows)
    return [f"({ref_by_session[sid]}) {body[:300]}" for body, sid in rows[:n]]


SAMPLE_FLOOR = 40      # sample messages a profile keeps before it drops any summaries (#81)
SUMMARY_SHARE = 0.5    # share of the summaries a profile keeps before it reads period notes instead


def _period_notes(ctx: Ctx, job_type: str, other: str, lines: list[str], person_ids: list[int],
                  session_ids=()) -> list[str]:
    """Summaries too many for one call, read in chunks that fit and turned into shorter notes that keep their
    session references (map); the profile then reads the notes (reduce)."""
    _version, template = load_prompt("period_notes")
    system = fill(template, owner=ctx.owner(ctx.route(job_type)), other=other)
    bud = ctx.budget(job_type, system, "period_notes")
    texts = [tb.shorten(line, bud) for line in lines]
    notes = []
    for idx in tb.pack(texts, bud, sep="\n"):
        res, _route, _model = ctx.run(job_type, system, "\n".join(texts[i] for i in idx), person_ids,
                                      schema="period_notes", session_ids=session_ids, holds={"summaries": len(idx)})
        for n in res.get("notes", []):
            refs = [str(r) for r in n.get("refs", []) if str(r).strip()]
            if str(n.get("text", "")).strip():
                notes.append(f"- {ctx.by_a_model(bud.route, str(n['text']).strip())}" + (f" ({', '.join(refs)})" if refs else ""))
    return notes


def _fit_profile(ctx: Ctx, job_type: str, system: str, other: str, summaries: list[str], sample_head: str,
                 samples: list[str], extra: str, person_ids: list[int],
                 session_ids=()) -> tuple[str, str, dict]:
    """The profile prompt, fitted to the model's context (#81): all of it if it fits; else fewer sample messages,
    down to SAMPLE_FLOOR; else fewer of the oldest summaries, down to SUMMARY_SHARE of them; else period notes
    made from all the summaries, with as many sample messages as then fit. Returns (body, the sample text sent,
    what was kept as counts)."""
    bud = ctx.budget(job_type, system)

    def body(sum_part: str, sams: list[str]) -> str:
        return sum_part + f"\n\n{sample_head}\n" + "\n".join(sams) + extra

    def sums(lines: list[str], head: str = "Session summaries:") -> str:
        return head + "\n" + "\n".join(lines)

    fit = {"summaries": [len(summaries), len(summaries)], "samples": [len(samples), len(samples)],
           "period_notes": 0, "budget": bud.tokens}

    def done(sum_part: str, sams: list[str]) -> tuple[str, str, dict]:
        fit["samples"][0] = len(sams)
        text = body(sum_part, sams)
        fit["prompt_tokens"] = bud.count(text)
        return text, "\n".join(sams), fit

    def most_samples(sum_part: str, floor: int) -> list[str] | None:
        """The most sample messages, at least floor, that fit beside sum_part."""
        if not bud.fits(body(sum_part, samples[:floor])):
            return None
        lo, hi = floor, len(samples)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if bud.fits(body(sum_part, samples[:mid])):
                lo = mid
            else:
                hi = mid - 1
        return samples[:lo]

    floor = min(SAMPLE_FLOOR, len(samples))
    if (sams := most_samples(sums(summaries), floor)) is not None:
        return done(sums(summaries), sams)
    keep = max(1, int(len(summaries) * SUMMARY_SHARE + 0.5))
    kept = tb.keep_newest(summaries, lambda ls: body(sums(ls), samples[:floor]), bud, floor=keep)
    if kept is not None:
        fit["summaries"][0] = len(kept[0])
        return done(sums(kept[0]), samples[:floor])
    notes = _period_notes(ctx, job_type, other, summaries, person_ids, session_ids)
    fit["period_notes"] = len(notes)
    head = "Notes on the conversations, each with the sessions that show it:"
    kept = tb.keep_newest(notes, lambda ls: body(sums(ls, head), []), bud, floor=0)
    fit["notes_kept"] = len(kept[0])
    sams = most_samples(sums(kept[0], head), 0) or []
    return done(sums(kept[0], head), sams)


def _fit_holds(fit: dict) -> dict[str, int]:
    """What a profile's prompt holds, from what _fit_profile kept."""
    read = {"notes": fit["notes_kept"]} if "notes_kept" in fit else {"summaries": fit["summaries"][0]}
    return {**read, "messages": fit["samples"][0]}


def _fit_words(fit: dict) -> str:
    """'150 of 200 summaries, 60 of 150 samples' for the run's result."""
    parts = []
    if fit.get("period_notes"):
        parts.append(f"{fit.get('notes_kept', fit['period_notes'])} notes made from {fit['summaries'][1]} summaries")
    else:
        parts.append(f"{fit['summaries'][0]} of {fit['summaries'][1]} summaries")
    parts.append(f"{fit['samples'][0]} of {fit['samples'][1]} sample messages")
    if fit.get("chosen"):
        parts.insert(0, retrieval.words(fit["chosen"]))
    return ", ".join(parts)


def _still_there(ctx: Ctx, session_ids) -> None:
    """Stop before storing a reading when a conversation it read was deleted during the model call: nothing would
    delete the reading after that (#307). The job then runs again, on what is left. Kept until this commits, so a
    delete starting now waits and then finds the reading."""
    if not outbound.lock_sources(ctx.conn, session_ids):
        raise outbound.SourceGone("a conversation this read was deleted meanwhile; it is made again from what is left")


def _retire_left_out(ctx: Ctx, kind: str, pid: int, job_key: str, prefix: str) -> None:
    """Retire a reading that isn't made again now, when it read a conversation in a chat kept out since (#307). Your
    own profile only when that is known: one of its conversations grouped again says nothing about which chat."""
    read = eligible.session_ids("f.input_ref")
    left_out = eligible.rests_on_left_out(read, "f.person_id") if kind == "label" else eligible.read_left_out(read)
    if ctx.conn.execute(
            f"""SELECT EXISTS (SELECT 1 FROM findings f WHERE f.kind = %s AND f.person_id = %s
                                AND f.superseded_by IS NULL AND {left_out})""", (kind, pid)).fetchone()[0]:
        _store(ctx, kind=kind, job_key=job_key, supersede_prefix=prefix, rows=[])


def job_person_labels(ctx: Ctx, scope: dict) -> dict:
    pid = scope["person_id"]
    if not _allowed_person(ctx, pid):
        return {"skipped": "not tracked or excluded"}
    version, template = load_prompt("person_labels")
    days = int(ctx.c.get("analysis.label_window_days") or 180)
    start, end = _window(ctx, days)
    words = ctx.conn.execute(
        f"""SELECT coalesce(sum(word_count), 0) FROM messages m JOIN chats ch ON ch.id = m.chat_id
           WHERE m.sender_person_id = %s AND ch.kind = 'direct' AND m.sent_at >= %s AND {eligible.CHAT}""",
        (pid, start)).fetchone()[0]
    prefix = f"person_labels|person:{pid}|"
    planned = _job_key("person_labels", f"person:{pid}", f"{days}d", ctx.model_for(ctx.route("person_labels")), version)
    min_words = int(ctx.c.get("analysis.label_min_words") or 2000)
    if words < min_words:
        _retire_left_out(ctx, "label", pid, planned, prefix)
        return {"skipped": f"only {words} words in the window (minimum {min_words})"}
    sessions = _person_sessions(ctx, pid, start, end)
    if not sessions:
        _retire_left_out(ctx, "label", pid, planned, prefix)
        return {"skipped": "no summaries yet"}
    sessions, chosen = _pick(ctx, "person_labels", sessions, 200)
    ref_map, lines = _refs(sessions)
    ref_by_session = {v: k for k, v in ref_map.items()}
    disagreements = sum(1 for _r, _s, p in lines if p.get("disagreement"))
    other = _name(ctx, pid)
    system = fill(template, owner=ctx.owner(ctx.route("person_labels")), subject=other, disagreements=5, disagreement_count=disagreements)
    body, sample, fit = _fit_profile(
        ctx, "person_labels", system, other,
        [ctx.by_a_model(ctx.route("person_labels"), f"{ref}: {p.get('summary', '')}") for ref, _s, p in lines],
        f"Messages written by {other}:", _sample_messages(ctx, "m.sender_person_id = %s", (pid,), ref_by_session),
        "", [pid], ref_map.values())
    if chosen:
        fit["chosen"] = chosen
    res, route, model = ctx.run("person_labels", system, body, [pid], session_ids=ref_map.values(), holds=_fit_holds(fit))
    labels, conf = _clean_labels(res, ref_map, disagreements >= 5, sample)
    labels["words_in_window"] = words
    _still_there(ctx, ref_map.values())
    _store(ctx, kind="label", job_key=_job_key("person_labels", f"person:{pid}", f"{days}d", model, version),
           supersede_prefix=prefix,
           rows=[{"person_id": pid, "window_start": start, "window_end": end, "route": route, "model": model,
                  "prompt_version": version, "input_ref": {"session_ids": list(ref_map.values()), "fit": fit},
                  "payload": labels, "confidence": conf}])
    if cfg.check_route(ctx.c, "check_traits") == "mcp":  # The reviewing model rates the new labels too (#37), where that is on
        jobs.enqueue(ctx.conn, "check_start", {}, priority=60)
    return {"person_id": pid, "traits": len(labels.get("big_five", {})), "confidence": round(conf, 2),
            "fit": _fit_words(fit)}


def job_self_profile(ctx: Ctx, scope: dict) -> dict:
    version, template = load_prompt("self_profile")
    days = int(ctx.c.get("analysis.label_window_days") or 180)
    start, end = _window(ctx, days)
    tracked_only = bool(ctx.c.get("analysis.tracked_only_llm", True))
    # Your words in the chats the profile reads: direct chats that count, with people it may read.
    words = ctx.conn.execute(
        """SELECT coalesce(sum(m.word_count), 0) FROM messages m
           JOIN chats ch ON ch.id = m.chat_id AND ch.kind = 'direct' AND NOT ch.excluded
                AND ch.deleted_at IS NULL AND ch.skipped_reason IS NULL
           JOIN persons p ON p.id = ch.counterpart_person_id AND NOT p.excluded AND (p.tracked OR NOT %s)
           WHERE m.is_me AND m.sent_at >= %s""", (tracked_only, start)).fetchone()[0]
    planned = _job_key("self_profile", "self", f"{days}d", ctx.model_for(ctx.route("self_profile")), version)
    if words < int(ctx.c.get("analysis.label_min_words") or 2000):
        _retire_left_out(ctx, "self_profile", ctx.me, planned, "self_profile|self|")
        return {"skipped": f"only {words} of your words in the window"}
    sessions = ctx.conn.execute(
        """SELECT s.id, s.started_at, f.payload, p.display_name FROM sessions s
           JOIN chats ch ON ch.id = s.chat_id AND ch.kind = 'direct' AND NOT ch.excluded
                AND ch.deleted_at IS NULL AND ch.skipped_reason IS NULL
           JOIN persons p ON p.id = ch.counterpart_person_id AND NOT p.excluded AND (p.tracked OR NOT %s)
           JOIN findings f ON f.session_id = s.id AND f.kind = 'summary' AND f.superseded_by IS NULL
           WHERE s.started_at >= %s ORDER BY s.started_at DESC LIMIT %s""",
        (tracked_only, start, None if retrieval.on(ctx.c) else 200)).fetchall()
    if not sessions:
        _retire_left_out(ctx, "self_profile", ctx.me, planned, "self_profile|self|")
        return {"skipped": "no summaries yet"}
    sessions, chosen = _pick(ctx, "self_profile", sessions[::-1], None)
    ref_map = {f"S{i}": r[0] for i, r in enumerate(sessions, 1)}
    ref_by_session = {v: k for k, v in ref_map.items()}
    disagreements = sum(1 for r in sessions if r[2].get("disagreement"))
    style = ctx.conn.execute(
        """SELECT p.display_name, r.metric, round(r.value::numeric, 2) FROM metric_rollups r
           JOIN persons p ON p.id = r.person_id
           WHERE r.scope = 'self_by_person' AND r.period = 'all' AND r.metric LIKE '%%_diff' AND NOT p.excluded
             AND (p.tracked OR NOT %s)
           ORDER BY 1, 2""", (tracked_only,)).fetchall()
    extra = ("\n\nStyle by contact (difference from your average):\n" + "\n".join(
        f"{n}: {m} {v}" for n, m, v in style)) if style else ""
    system = fill(template, subject=ctx.owner(ctx.route("self_profile")))
    body, sample, fit = _fit_profile(
        ctx, "self_profile", system, "the people they talk to",
        [ctx.by_a_model(ctx.route("self_profile"), f"S{i} (with {r[3]}): {r[2].get('summary', '')}")
         for i, r in enumerate(sessions, 1)],
        f"Messages written by {ctx.owner(ctx.route('self_profile'))}:", _sample_messages(ctx, "m.is_me", (), ref_by_session, 200), extra, [],
        ref_map.values())
    if chosen:
        fit["chosen"] = chosen
    res, route, model = ctx.run("self_profile", system, body, [], session_ids=ref_map.values(),
                                holds={**_fit_holds(fit), "style_measures": len(style)})
    labels, conf = _clean_labels(res, ref_map, disagreements >= 5, sample)
    labels["words_in_window"] = words
    _still_there(ctx, ref_map.values())
    _store(ctx, kind="self_profile", job_key=_job_key("self_profile", "self", f"{days}d", model, version),
           supersede_prefix="self_profile|self|",
           rows=[{"person_id": ctx.me, "window_start": start, "window_end": end, "route": route, "model": model,
                  "prompt_version": version, "input_ref": {"session_ids": list(ref_map.values()), "fit": fit},
                  "payload": labels, "confidence": conf}])
    return {"traits": len(labels.get("big_five", {})), "confidence": round(conf, 2), "fit": _fit_words(fit)}


# ---------------------------------------------------------------- embeddings

INDEX_AT_ONCE = 500  # conversations one indexing job takes; the next one carries on


def job_embed_sessions(ctx: Ctx, scope: dict) -> dict:
    """Embed each current summary that has no vector made from it (#278) by the embedding model in place (#390): new
    ones, those written again since their vector was made, by another reader model or prompt, and all of them once
    another embedding model is in place. A vector records the summary and the model it was made from, and replaces
    the conversation's older one; a summary deleted meanwhile gets none. With the embedding model outside your
    network, or its address not to be looked up, nothing is sent, and the job ends there: the worker queues it again
    once the model is on your network (#408)."""
    try:
        model = embedding.resolve(ctx.conn, ctx.llm, queue=False)
    except (NotOnYourNetwork, PlaceUnknown) as e:
        gate.note_skipped(ctx.conn)
        return {"embedded": 0, "skipped": str(e)}
    rows = _unindexed(ctx, model, INDEX_AT_ONCE)
    n = 0
    for i in range(0, len(rows), 32):
        try:
            n += _index(ctx, rows[i:i + 32])
        except (NotOnYourNetwork, PlaceUnknown) as e:
            gate.note_skipped(ctx.conn)
            return {"embedded": n, "skipped": str(e)}
    if len(rows) == INDEX_AT_ONCE:
        # The rest keeps this one's place, before the jobs that rank by the vectors when it was put there (#390), and
        # takes that place when this one is what found another model. Not a place it got for having waited (#429): one
        # part at a time, so that the summaries go on in between.
        own = ctx.conn.execute("SELECT priority FROM jobs WHERE id = %s", (ctx.job_id,)).fetchone()
        ranks = retrieval.on(ctx.c) or embedding.being_replaced(ctx.conn, ctx.llm.embed_alias)
        jobs.enqueue(ctx.conn, "embed_sessions", {}, priority=min(
            own[0] if own and own[0] > jobs.INDEX_PRIORITY else 95, embedding.PRIORITY if ranks else 95))
        return {"embedded": n}
    app_index.queue(ctx.conn, ctx.c)
    return {"embedded": n}


def job_prepare_for_apps(ctx: Ctx, scope: dict) -> dict:
    """Make what the search of connected apps compares with (app_index.py), some at a time."""
    n, more = app_index.prepare(ctx.conn, ctx.c, ctx.llm, ctx.goes_first)
    if more:
        app_index.queue(ctx.conn, ctx.c)
    return {"prepared": n}


def job_app_messages_read(ctx: Ctx, scope: dict) -> dict:
    """Make the texts that connected apps search messages in, where your own model reads them too (app_messages.py)."""
    if app_messages.work(ctx.conn, ctx.c, ctx.llm, ctx.goes_first, with_model=True):
        app_messages.queue_reading(ctx.conn, ctx.c)
    return {}


def _unindexed(ctx: Ctx, model: int, limit: int, newest: bool = False) -> list[tuple[int, int, str]]:
    """(summary id, conversation, text) of current summaries that have no vector made from them by this model."""
    return ctx.conn.execute(
        f"""SELECT f.id, f.session_id, f.payload->>'summary' FROM findings f
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND NOT EXISTS (
             SELECT 1 FROM embeddings e WHERE e.scope = 'session' AND e.ref_id = f.session_id AND e.model = %s
               AND e.finding_id = f.id AND e.embedding_model_id = %s)
           ORDER BY f.id {'DESC' if newest else ''} LIMIT %s""", (ctx.llm.embed_alias, model, limit)).fetchall()


def _index(ctx: Ctx, batch: list[tuple[int, int, str]]) -> int:
    """Store a vector for each of these summaries that is still there, and commit. Returns how many. Always in the order of
    the conversations: a question may index the same ones at that moment, and each waits for the other's rows."""
    batch = sorted(batch, key=lambda b: b[1])
    made_by, vecs = embedding.vectors(ctx.conn, ctx.llm, [t or "" for _f, _s, t in batch])
    n = 0
    for (fid, sid, _t), v in zip(batch, vecs):
        n += ctx.conn.execute(
            """INSERT INTO embeddings (scope, ref_id, model, vector, finding_id, embedding_model_id)
               SELECT 'session', %s, %s, %s::vector, f.id, %s FROM findings f WHERE f.id = %s
               ON CONFLICT (scope, ref_id, model) DO UPDATE SET vector = EXCLUDED.vector,
                   finding_id = EXCLUDED.finding_id, embedding_model_id = EXCLUDED.embedding_model_id,
                   created_at = now()""",
            (sid, ctx.llm.embed_alias, json.dumps(v), made_by, fid)).rowcount
    ctx.conn.commit()
    return n


# ---------------------------------------------------------------- questions (#68)

ASK_SESSIONS = 12  # conversations an answer reads at most (analysis.ask_sessions); fewer when the budget is smaller


def ask_sessions(c) -> int:
    try:
        return min(50, max(1, int(c.get("analysis.ask_sessions") or ASK_SESSIONS)))
    except (TypeError, ValueError):
        return ASK_SESSIONS


def _closest(ctx: Ctx, vector: list[float], model: int, person_id: int | None, start, end, limit: int) -> list[tuple]:
    """The summarised conversations closest to the question, closest first: (session id, started, chat name,
    payload, summary id, the person it is with). Conversations that may not be analysed (eligible.py) and superseded summaries are left out,
    and so is a vector made from an earlier version of a summary (#278), or by another embedding model than the
    question's (#390), until the indexer makes it again. With a
    person, only their direct chat and group chats they are in; with dates, only conversations started in them.

    The distances are worked out for every conversation that passes the filters, and only then sorted (an exact
    search). Through the HNSW index, pgvector would take its few dozen nearest candidates overall and filter them
    afterwards, so a question narrowed to one person or a few weeks would read only the handful of those that are
    theirs. The table holds one vector per conversation, so the exact search stays quick."""
    return ctx.conn.execute(
        f"""WITH candidates AS MATERIALIZED (
               SELECT s.id, s.started_at, coalesce(p.display_name, ch.title, 'a chat') AS who, f.payload,
                      f.id AS summary_id, p.id AS person_id, e.vector <=> %(v)s::vector AS distance
               FROM embeddings e
               JOIN sessions s ON s.id = e.ref_id
               JOIN chats ch ON ch.id = s.chat_id
               LEFT JOIN persons p ON p.id = ch.counterpart_person_id
               JOIN findings f ON f.id = e.finding_id AND f.session_id = s.id AND f.kind = 'summary'
                    AND f.superseded_by IS NULL
               WHERE e.scope = 'session' AND e.model = %(alias)s AND e.embedding_model_id = %(model)s AND {eligible.CONVERSATION}
                 AND {ask_store.FILTERS})
           SELECT id, started_at, who, payload, summary_id, person_id FROM candidates ORDER BY distance, id LIMIT %(n)s""",
        {"alias": ctx.llm.embed_alias, "model": model, "pid": person_id, "start": start, "end": end, "tz": str(ctx.tz),
         "v": json.dumps(vector), "n": limit}).fetchall()


ASK_INDEXES = 64  # summaries a question indexes before it looks


def _index_newest(ctx: Ctx, model: int) -> None:
    """Index the newest summaries, so that a question finds what was written up to now, also while a summary job waits for
    it (#429). The search model is loaded for the question already. A summary that can't be indexed doesn't stop it."""
    try:
        rows = _unindexed(ctx, model, ASK_INDEXES, newest=True)
        for i in range(0, len(rows), 32):
            _index(ctx, rows[i:i + 32])
    except (ModelServerDown, NotOnYourNetwork):
        raise
    except LLMError as e:
        log.warning("a question goes on without the newest summaries: %s", logs.what(e))


def job_ask(ctx: Ctx, scope: dict) -> dict:
    """Answer one question from the conversation summaries closest to it (#68), with your own model, or with the outside
    one where that is chosen and you have none (#8). The
    question is embedded, the closest summaries that fit the budget are read in date order, and the answer cites
    the ones it used; a reference the model made up is dropped. The answer is stored as a finding of kind 'answer',
    and the question records every conversation it read."""
    q = ctx.conn.execute("SELECT question, person_id, date_from, date_to FROM questions WHERE id = %s",
                         (scope["question_id"],)).fetchone()
    if q is None:
        return {"skipped": "the question was deleted"}
    question, pid, start, end = q
    version, template = load_prompt("ask")
    route = ctx.route("ask")
    system = fill(template, owner=ctx.owner(route))
    bud = ctx.budget("ask", system)
    model, (vector,) = embedding.vectors(ctx.conn, ctx.llm, [question])
    if ctx.c.get("analysis.embeddings", True):
        _index_newest(ctx, model)
    not_indexed = ask_store.not_indexed(ctx.conn, ctx.llm.embed_alias, model, pid, start, end, str(ctx.tz))
    found = _closest(ctx, vector, model, pid, start, end, ask_sessions(ctx.c))
    allowed = ask_store.allowed(ctx.conn, pid, start, end, str(ctx.tz))  # after the look, so that what it found is among them
    head = f"Question: {question}\n\nConversations:\n"
    kept = []
    for row in found:  # closest first, as many as fit
        trial = kept + [row]
        trial.sort(key=lambda r: (r[1], r[0]))
        if not bud.fits(head + _ask_lines(ctx, trial)):
            break
        kept = trial
    model = ctx.model_for(route)
    payload: dict = {"answer": None, "cited": []}
    if kept:
        about = sorted({p for p in (pid, *(r[5] for r in kept)) if p})
        res, route, model = ctx.run("ask", system, head + _ask_lines(ctx, kept), about, session_ids=[r[0] for r in kept],
                                    holds={"summaries": len(kept)}, wanted=lambda: ask_store.still_asked(ctx.conn, scope["question_id"]))
        ref_map = {f"S{i}": r[0] for i, r in enumerate(kept, 1)}
        cited = list(dict.fromkeys(ref_map[r] for r in res.get("refs", []) if r in ref_map))
        said = "\n".join([question, *(f"{who} {p.get('summary', '')} {p.get('topics', '')}" for _s, _at, who, p, *_ in kept)])
        answer = ask_store.without_references(
            str(res.get("answer", "")).strip(), {f"S{i}": r[1].astimezone(ctx.tz) for i, r in enumerate(kept, 1)}, said)
        payload = {"answer": answer, "cited": cited,
                   "made_up_refs": sum(1 for r in res.get("refs", []) if r not in ref_map)}
    read = [r[0] for r in kept]
    summary_ids = [r[4] for r in kept]
    # The model took a while. Store nothing if, meanwhile, the question was deleted, or a summary it read stopped
    # being the current one or became one it may not read: its conversation deleted or summarised again (by another
    # reader model or prompt too, #278), its chat excluded or deleted, its person excluded or forgotten. The answer
    # could repeat what is gone, or cite text it never read. The question row and the summaries are locked until this
    # commits, so a delete that starts now waits and then sees the conversations this answer read.
    asked = ctx.conn.execute("SELECT person_id FROM questions WHERE id = %s FOR UPDATE", (scope["question_id"],)).fetchone()
    if asked is None:
        return {"skipped": "the question was deleted while it was being answered"}
    pid = asked[0]  # someone else, if they were merged meanwhile (#673)
    still = ctx.conn.execute(
        f"""SELECT f.id FROM findings f JOIN sessions s ON s.id = f.session_id
           JOIN chats ch ON ch.id = s.chat_id
           LEFT JOIN persons p ON p.id = ch.counterpart_person_id
           WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND f.id = ANY(%s) AND {eligible.CONVERSATION}
           FOR SHARE OF f""",
        (summary_ids,)).fetchall()
    if len({r[0] for r in still}) < len(summary_ids):
        job = jobs.enqueue(ctx.conn, "ask", {"question_id": scope["question_id"]}, priority=ask_store.PRIORITY,
                           delay_seconds=5)
        ctx.conn.execute("UPDATE questions SET job_id = %s WHERE id = %s", (job, scope["question_id"]))
        return {"skipped": "a conversation it read changed while it was being answered; asked again"}
    fit = {"closest": len(found), "read": len(read), "not_indexed": not_indexed, **allowed}
    ids = _store(ctx, kind="answer", job_key=_job_key("ask", f"question:{scope['question_id']}", "once", model,
                                                       version),
                 supersede_prefix=f"ask|question:{scope['question_id']}|",
                 rows=[{"person_id": pid, "window_start": min((r[1] for r in kept), default=None),
                        "window_end": max((r[1] for r in kept), default=None), "route": route, "model": model,
                        "prompt_version": version, "payload": payload,
                        "input_ref": {"question_id": scope["question_id"], "session_ids": read,
                                      "summary_ids": summary_ids, "fit": fit}}])
    ctx.conn.execute("UPDATE questions SET finding_id = %s, read_session_ids = %s WHERE id = %s",
                     (ids[0], read, scope["question_id"]))
    return {"question_id": scope["question_id"], "read": len(read), "cited": len(payload["cited"])}


def _ask_lines(ctx: Ctx, rows) -> str:
    return "\n".join(ctx.by_a_model(ctx.route("ask"), f"S{i} ({started.astimezone(ctx.tz):%Y-%m-%d}, with {who}): {p.get('summary', '')}"
                                    + (f" [topics: {', '.join(map(str, p.get('topics', [])))}]" if p.get("topics") else ""))
                     for i, (_sid, started, who, p, *_rest) in enumerate(rows, 1))


HANDLERS = {
    "session_summary": job_session_summary,
    "open_loops": job_open_loops,
    "topics": job_topics,
    "person_labels": job_person_labels,
    "self_profile": job_self_profile,
    "embed_sessions": job_embed_sessions,
    "prepare_for_apps": job_prepare_for_apps,
    app_messages.READ_JOB: job_app_messages_read,
    passage_vectors.JOB: passage_vectors.job,
    "ask": job_ask,
}
