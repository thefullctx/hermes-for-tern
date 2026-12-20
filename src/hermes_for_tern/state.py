"""A transcript reducer independent of transport and rendering."""

from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .messages import ImageRef, Message

# Streamed text is released at an even pace: a backlog drains in about DRAIN seconds,
# never slower than MIN_RATE characters per second.
DRAIN = 0.35
MIN_RATE = 120.0
# Newly revealed text is written in gold ink that dries: each FADE age ends one stage.
# Timers compare absolute deadlines; subtracting timestamps can round an exact boundary backwards.
FADE = (0.12, 0.32, 0.6)
# A finished thought stays readable, then fades; after FOLD seconds it folds to one line.
FOLD = 5.5
# Tools whose work is drawn elsewhere (the todo tool's list is the turn's errands).
# Hermes names that tool `todo_list`; `todo` is its legacy alias.
QUIET_TOOLS = {"todo_list", "todo"}
# Seconds a first Ctrl+C waits for the second that leaves.
EXIT_WINDOW = 2.0
COPIED = 2.0  # seconds a copied reply says so
# Seconds of silence while thinking after which Hermes is musing and the pen writes its working mark.
MUSING = 4.0
# Seconds a dispatch stays; the last LEAVE of them it fades out.
DISPATCH = 6.0
LEAVE = 0.6
# How many follow-ups can be held; overflow stays in the composer.
QUEUE = 8


# Thinking effort, in the order the button steps: a ring fills as it rises.
EFFORTS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
# How long the level's name floats after a press before it goes away.
EFFORT_NOTICE = 1.6
# Hermes's server requests that take one typed answer, masked while it is typed. An empty answer
# is Hermes's own word for "skipped".
SECRET_METHODS = ("sudo", "secret", "vault.unlock_prompt", "vault.code")
# Seconds between `subagent.tail` reads while a child is watched.
TAIL = 1.5


def supported_efforts(model: Any) -> tuple[str, ...]:
    """The levels the ring steps through: Tern draws seven, and Hermes has no way to ask which
    of them a given model honours -- it clamps silently instead. Hermes's own `ultra` sits above
    `max` and has no ring level, so it is unreachable from here."""
    return EFFORTS


def hermes_effort(level: str) -> str:
    """A ring level as Hermes words it. Hermes reads `off` as a *display* word (`hide`) rather
    than an effort level, so the ring's off must be sent as `none` or thinking stays switched on
    with its reasoning merely hidden."""
    return "none" if level == "off" else level


def ring_effort(value: str) -> str:
    """What Hermes reports as one of the seven levels the ring can draw."""
    if value in ("none", "false", "disabled"):
        return "off"
    return value if value in EFFORTS else "max"


def delivered(seconds: float, tokens: int | None = None, pace: float | None = None) -> str:
    """The quiet line that closes a turn: how long it took, the tokens it used, and how fast Hermes
    measured the model writing."""
    took = f"{seconds:.1f}s" if seconds < 60 else f"{int(seconds // 60)}m {int(seconds % 60):02d}s"
    if tokens:
        count = f"{tokens / 1000:.1f}K tokens" if tokens >= 1000 else f"{tokens} tokens"
        # Hermes times its own model calls; tokens over the whole turn would count tool time.
        rate = f" · {pace:.0f} tok/s" if pace else ""
        return f"delivered · {took} · {count}{rate}"
    return f"delivered · {took}"


def readable(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2) if value is not None else ""


@dataclass
class Row:
    key: str
    kind: str
    text: str = ""
    images: tuple[ImageRef, ...] = ()
    name: str = ""
    target: str = ""
    status: str = "done"
    started: float = field(default_factory=lambda: time.time())
    duration: float | None = None
    collapsed: bool = True
    diff: str = ""
    exit_code: int | None = None
    shown: int | None = None  # characters revealed so far; None shows all of `text`
    carry: float = 0.0
    reveals: deque[tuple[float, int]] = field(default_factory=deque)  # (time, shown) steps
    agents: list[Agent] = field(default_factory=list)  # subagents a delegate_task call spawned
    items: list[dict] = field(default_factory=list)  # a turn's errands (Hermes's todo list)
    args: dict = field(default_factory=dict)  # a tool's arguments
    result: dict | None = None  # a tool's structured result, or a failed turn's error surface
    retryable: bool = False  # a failed turn that can be sent again
    began: float = 0.0  # monotonic start of a thought
    ended: float | None = None  # monotonic end of a thought; None while it streams
    folded_out: bool = False  # the fold-away frame after folding expires has rendered

    def folding(self, now: float) -> bool:
        return self.ended is not None and now < self.ended + FOLD

    @property
    def visible(self) -> str:
        return self.text if self.shown is None else self.text[: self.shown]

    @property
    def pending(self) -> bool:
        return self.shown is not None and self.shown < len(self.text)

    def replace(self, text: str) -> None:
        """New text keeps what is already shown only where it still agrees."""
        if self.shown is not None:
            pairs = enumerate(zip(self.text[: self.shown], text))
            self.shown = next((i for i, (old, new) in pairs if old != new), min(self.shown, len(text)))
            self.reveals.clear()
        self.text = text

    def reveal(self, count: int, now: float) -> None:
        if not self.reveals:
            self.reveals.append((float("-inf"), self.shown))
        self.shown = min(len(self.text), self.shown + count)
        self.reveals.append((now, self.shown))
        while len(self.reveals) > 1 and now > self.reveals[1][0] + FADE[-1]:
            self.reveals.popleft()

    def fading(self, now: float) -> bool:
        return bool(self.reveals) and now < self.reveals[-1][0] + FADE[-1]

    def fresh(self, now: float) -> tuple[str, ...]:
        """The text revealed within each FADE stage, the driest first and the newest last."""
        if self.shown is None or not self.fading(now):
            return ("",) * len(FADE)

        def shown_at(age: float) -> int:
            return ([count for at, count in self.reveals if at + age <= now] or [self.reveals[0][1]])[-1]

        bounds = [shown_at(age) for age in reversed(FADE)] + [self.shown]
        return tuple(self.text[a:b] for a, b in zip(bounds, bounds[1:]))


# Hermes's terminal states for a delegated child, as Tern's agent states.
AGENT_STATUS = {
    "queued": "pending",
    "running": "running",
    "completed": "done",
    "failed": "failed",
    "error": "failed",
    "timeout": "failed",
    "interrupted": "aborted",
}


@dataclass
class Agent:
    """A delegated child, from Hermes's `subagent.*` events."""

    id: str
    goal: str
    index: int = 0
    depth: int = 0
    parent: str | None = None
    model: str = ""
    status: str = "pending"
    tool: str = ""
    tool_preview: str = ""
    tool_started: float = 0.0
    tools: int = 0
    tokens: int = 0
    started: float = field(default_factory=lambda: time.time())
    duration: float | None = None
    summary: str = ""

    def update(self, kind: str, payload: dict) -> None:
        if payload.get("model"):
            self.model = str(payload["model"])
        tokens = sum(int(payload.get(k) or 0) for k in ("input_tokens", "output_tokens"))
        self.tokens = max(self.tokens, tokens)
        self.tools = max(self.tools, int(payload.get("tool_count") or 0))
        finished = self.status in ("done", "failed", "aborted")
        if kind == "subagent.spawn_requested" and not finished:
            self.status = "pending"
        elif kind == "subagent.complete":
            self.status = AGENT_STATUS.get(str(payload.get("status") or "completed"), "done")
            self.duration = payload.get("duration_seconds") or self.duration
            self.summary = str(payload.get("summary") or payload.get("text") or self.summary)
            self.tool = ""
        elif not finished:
            self.status = "running"
            if kind == "subagent.tool":
                self.tool = str(payload.get("tool_name") or "tool")
                self.tool_preview = str(payload.get("tool_preview") or payload.get("text") or "")
                self.tool_started = time.time()
                self.tools = max(self.tools, int(payload.get("tool_count") or 0) or self.tools + 1)


@dataclass
class Dispatch:
    """A short note above the composer: Hermes's notices and news from while you were away."""

    key: str
    text: str
    sub: str = ""
    tone: str = "info"
    ttl: float | None = DISPATCH  # None stays until Hermes clears it
    born: float = 0.0

    def leaving(self, now: float) -> bool:
        return self.ttl is not None and now > self.born + (self.ttl - LEAVE)

    def gone(self, now: float) -> bool:
        return self.ttl is not None and now > self.born + self.ttl


@dataclass
class Question:
    rid: str
    method: str
    params: dict
    index: int = 0
    answers: dict[str, str | None] = field(default_factory=dict)
    selected: set[str] = field(default_factory=set)

    @property
    def current(self) -> dict:
        questions = self.params.get("questions", [])
        return questions[self.index] if self.index < len(questions) else {}


@dataclass
class Sheet:
    """A sheet over the dock — the model sheet, or the sessions sheet `/resume` opens: what has
    been typed to filter it, and the row the cursor sits on. `chosen` is the row's id — the model
    a switch sends, or the session a resume picks up."""

    kind: str = "model"  # "model", "sessions", "context" or "files"
    query: str = ""
    chosen: str = ""
    confirming: bool = False  # Hermes asked whether the expensive pick is worth it


@dataclass
class Review:
    """What changed on disk since a checkpoint, looked at before any of it is put back."""

    since: float = 0.0  # when the undone message was sent
    checkpoints: list[dict] | None = None  # newest first; None until Hermes answers
    cursor: int = 0
    chosen: str = ""  # the checkpoint being compared
    diff: dict | None = None  # its answer, once shown
    restoring: bool = False

    @property
    def restorable(self) -> bool:
        return bool(self.diff and (self.diff.get("diff") or self.diff.get("stat")))

    def fill(self, rows) -> None:
        """Start on the first checkpoint taken since the undone message: the likely one, though
        Hermes cannot say for certain, so nothing is compared or restored until you pick."""
        self.checkpoints = [
            {key: str(row.get(key) or "") for key in ("hash", "timestamp", "message")}
            for row in (rows if isinstance(rows, list) else ())
            if isinstance(row, dict) and row.get("hash")
        ]
        for index, row in enumerate(self.checkpoints):
            try:
                at = datetime.fromisoformat(row["timestamp"]).timestamp()
            except ValueError:
                continue
            if at >= int(self.since):
                self.cursor = index


@dataclass
class Slash:
    """The composer's live command list. It shows while the draft is a `/command` being typed; Hermes's
    completions (`complete.slash`) arrive a moment after each keystroke and answer `answered`."""

    answered: str = ""  # the draft Hermes's `items` complete
    items: list[dict] = field(default_factory=list)
    replace_from: int = 1  # where an argument completion replaces the draft from
    cursor: int = 0  # the highlighted row
    put_away: str | None = None  # Escape hides the list for this draft, until it changes


@dataclass
class Paths:
    """The composer's list of files, for the `@` word at the cursor (see path_views)."""

    word: str = ""  # the word the highlighted row was placed for
    answered: str = ""  # the word Hermes's `items` complete
    items: list[dict] = field(default_factory=list)
    cursor: int = 0
    put_away: str | None = None  # the word Escape, or a finished choice, hid the list for


@dataclass
class Watch:
    """One delegated child, watched: its live transcript, and the line being steered to it."""

    id: str
    tail: str = ""
    available: bool = True
    truncated: bool = False
    steer: str = ""


class Conversation:
    def __init__(self):
        self.rows: list[Row] = []
        self.tools: dict[str, Row] = {}
        self.questions: dict[str, Question] = {}
        self.session_id: str | None = None
        self.stored_session_id: str | None = None
        self.title: str = ""  # what Hermes named this session, when it has
        self.resumed = False  # picked up from Hermes's store (`--resume`, `-c`) rather than started here
        self.exit_armed: float | None = None  # when a first Ctrl+C asked for a second to leave
        # Hermes's recent sessions (`session.list`) for `/resume`, and the one the welcome offers.
        self.sessions: list[dict] | None = None
        self.earlier: dict | None = None
        self.info: dict = {}
        self.busy = False
        self.ready = False
        self.failed = False
        self.connection = "connecting"
        self.switching = False
        self.queue_paused = False
        self.recovery_available = False
        self.recovery_label = ""
        self.search_query = ""
        self.search_index = 0
        self.unfolded: set[str] = set()  # rows whose finished turn's steps are open
        self.activity = "Connecting to Hermes"
        self.usage: dict = {}  # the session's running totals, as Hermes last reported them
        self._turn_base: int | None = 0  # its token total when this turn began; None when unknown
        self._counter = 0
        self._assistant: Row | None = None
        self._turn_assistants: list[Row] = []
        self.revision = 0
        self.turn_started: float | None = None
        self.agents: dict[str, Agent] = {}
        self.todos: list[dict] = []
        self._todo_revision = -1
        self._errands: Row | None = None
        self._thought: Row | None = None
        self._quiet: set[str] = set()
        self.visible = True
        self.dispatches: list[Dispatch] = []
        self._away: list[Dispatch] = []  # held until the pane is seen again
        self.last_prompt = ""
        self.last_message: Message | None = None
        self.recall: Message | None = None  # your last message as you typed it, for Up
        self.copied: str | None = None  # the turn whose reply was just copied
        self.copied_at = 0.0
        self.held_message: Message | None = None
        self.held_uncertain = False
        self.draft_images: tuple[ImageRef, ...] = ()
        self.image_loading = False
        self.image_preparing = False
        self._paced_at = time.monotonic()
        self.heard = time.monotonic()  # when Hermes last sent anything but usage
        self.musing = False
        # Follow-ups composed while Hermes works, sent the moment the turn ends.
        self.queued: list[Message] = []
        self.steering: Message | None = None  # the queued one on its way into the running turn
        # Thinking effort: the level the ring shows, and when its name last floated.
        self.effort: str = "off"
        self.effort_notice: float | None = None
        self.effort_presses: int = 0
        # The model sheet over the dock, and Hermes's catalog it draws from (`model.options`).
        self.models: dict = {}
        self.sheet: Sheet | None = None
        self.review = Review()
        self.context: dict | None = None  # what fills the window, once Hermes has said
        # The watched delegated child (`subagent.tail`), when one is open.
        self.watch: Watch | None = None
        # The composer's live command list, while a `/command` is being typed.
        self.slash = Slash()
        self.paths = Paths()

    def touch(self) -> None:
        self.revision += 1

    def add(self, kind: str, text: str = "", **kwargs) -> Row:
        self._counter += 1
        row = Row(f"r{self._counter}", kind, text, **kwargs)
        self.rows.append(row)
        self.touch()
        return row

    def arm_exit(self, now: float) -> None:
        self.exit_armed = now
        self.touch()

    def restore(self, messages: list, info: dict) -> None:
        """Redraw a resumed session from what Hermes kept of it: your messages, its replies, and the
        tools it ran, finished and without their output, which Hermes does not keep for display."""
        count = 0
        for message in messages:
            if not isinstance(message, dict):
                continue
            role, text = message.get("role"), str(message.get("text") or "")
            if role in ("user", "assistant") and text.strip():
                self.add(role, text)
                if role == "user":
                    self.recall = Message(text)
                count += 1
            elif role == "tool":
                name = str(message.get("name") or "tool")
                self.add("tool", name=name, target=str(message.get("context") or ""), status="done")
        self.title = str(info.get("title") or self.title)
        self.resumed = True
        named = f" “{self.title}”" if self.title else ""
        self.add("notice", f"Resumed{named} · {count} message{'s' * (count != 1)} before this.")

    def last_turn(self) -> list[Row]:
        """Your last message that Hermes took, and everything after it."""
        at = next(
            (
                i
                for i in reversed(range(len(self.rows)))
                if self.rows[i].kind == "user" and not self.rows[i].args.get("not_taken")
            ),
            None,
        )
        return [] if at is None else self.rows[at:]

    def not_taken(self) -> None:
        """Hermes did not take your newest message, so it is not a turn that undo can take back."""
        row = next((row for row in reversed(self.rows) if row.kind == "user"), None)
        if row is not None:
            row.args = {**row.args, "not_taken": True}

    def drop_last_turn(self) -> Message | None:
        """Hermes forgot your last message and what followed. Returns what you wrote, to use again."""
        turn = self.last_turn()
        if not turn:
            return None
        newest = not any(row.kind == "user" for row in turn[1:])
        typed = (
            self.recall
            if newest and self.recall and self.recall.text
            else Message(turn[0].text, turn[0].images)
        )
        # What you told Hermes while it worked goes with the turn, so it comes back with it too.
        text = "\n\n".join([typed.text, *(row.text for row in turn if row.kind == "steer")])
        images = typed.images or turn[0].images
        del self.rows[len(self.rows) - len(turn) :]
        before = self.last_turn()
        self.recall = Message(before[0].text, before[0].images) if before else None
        self.last_message, self.last_prompt = None, ""
        self._assistant = self._errands = self._thought = None
        self._turn_assistants = []
        self.todos = []
        self.touch()
        return Message(text, images)

    def reviewable(self) -> Row | None:
        """The undo whose files may still be restored: only until another turn begins."""
        for row in reversed(self.rows):
            if row.kind == "undone":
                return row if row.args.get("since") is not None and not self.busy else None
            if row.kind not in ("notice", "command"):
                return None
        return None

    def begin(self, text: str) -> None:
        self.last_prompt = text
        self.add("user", text)
        self.open_turn()
        self.activity = "Thinking"
        self.touch()

    def open_turn(self) -> None:
        """A turn begins, from your prompt or on Hermes's own account: nothing of the last one
        carries into its clock, its replies, its tokens or its errands."""
        self._assistant = None
        self._turn_assistants = []
        self._errands = None
        self._thought = None
        if all(item.get("status") in ("completed", "cancelled") for item in self.todos):
            self.todos = []
        if not self.queued:
            self.queue_paused = False  # a pause protects held messages; with none it is over
        total = self.usage.get("total")
        self._turn_base = total if isinstance(total, int) else (None if self.resumed else 0)
        self.busy = True
        self.turn_started = time.monotonic()
        self.heard = self.turn_started

    def turn_tokens(self) -> int | None:
        """What this turn used: Hermes reports only the session's running total."""
        total = self.usage.get("total")
        if not isinstance(total, int) or self._turn_base is None:
            return None
        return max(0, total - self._turn_base)

    def queue(self, text: str | Message) -> bool:
        """Hold a follow-up to send the moment the turn ends: you think of it while Hermes works."""
        message = Message.read(text)
        message = Message(message.text.strip(), message.images, message.destination)
        if not (message.text or message.images) or len(self.queued) >= QUEUE:
            return False
        self.queued.append(message)
        self.touch()
        return True

    def take_queued(self) -> Message | None:
        return self.queued.pop(0) if self.queued else None

    def unqueue(self, index: int) -> None:
        """Drop one held follow-up: a thought can be taken back before the turn ends."""
        if 0 <= index < len(self.queued) and self.queued[index] is not self.steering:
            del self.queued[index]
            self.touch()

    def clear(self) -> None:
        """Empty the transcript in place; the session and the backend's own history carry on."""
        self.rows.clear()
        self.unfolded.clear()
        self.tools.clear()
        self.agents.clear()
        self.todos.clear()
        self.dispatches.clear()
        self._away.clear()
        self._assistant = None
        self._turn_assistants.clear()
        self._errands = None
        self._thought = None
        self.touch()

    def cost(self) -> str:
        """What the session has spent, as far as Hermes reports it."""
        parts = []
        for key in ("cost_usd", "cost", "total_cost"):
            value = self.usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                parts.append(f"${value:.4f}".rstrip("0").rstrip("."))
                break
        total = self.usage.get("total")
        if isinstance(total, int) and total:
            parts.append(f"{total / 1000:.1f}K tokens" if total >= 1000 else f"{total} tokens")
        fuel = self.usage.get("context_percent")
        if isinstance(fuel, (int, float)) and not isinstance(fuel, bool):
            parts.append(f"{fuel:.0f}% context")
        return " · ".join(parts) or "Hermes has not reported any usage yet."

    def cycle_effort(self) -> str:
        """Step to the next level this model supports and float its name; returns the new level."""
        levels = supported_efforts(self.info.get("model"))
        index = levels.index(self.effort) if self.effort in levels else -1
        self.effort = levels[(index + 1) % len(levels)]
        self.effort_notice = time.monotonic() + EFFORT_NOTICE
        self.effort_presses += 1
        self.touch()
        return self.effort

    def effort_notice_live(self, now: float) -> bool:
        return self.effort_notice is not None and self.effort_notice > now

    def pace(self, now: float) -> None:
        """Reveal streamed text smoothly, however bursty its arrival."""
        dt = min(0.1, max(0.0, now - self._paced_at))
        self._paced_at = now
        if self.exit_armed is not None and now >= self.exit_armed + EXIT_WINDOW:
            self.exit_armed = None
            self.touch()
        if self.copied is not None and now >= self.copied_at + COPIED:
            self.copied = None
            self.touch()
        musing = (
            self.busy and self.activity == "Thinking" and not self.questions and now >= self.heard + MUSING
        )
        if musing != self.musing:
            self.musing = musing
            self.touch()
        for row in self.rows:
            if row.fading(now) or row.folding(now):
                row.folded_out = False
                self.touch()
            elif row.ended is not None and not row.folded_out:
                # the fade is done; fold away on this frame, not the next event
                row.folded_out = True
                self.touch()
            if not row.pending:
                continue
            backlog = len(row.text) - row.shown
            row.carry += max(MIN_RATE, backlog / DRAIN) * dt
            step = int(row.carry)
            if step:
                row.carry -= step
                row.reveal(step, now)
                self.touch()
        before = [(d.key, d.leaving(now)) for d in self.dispatches]
        self.dispatches = [d for d in self.dispatches if not d.gone(now)]
        if [(d.key, d.leaving(now)) for d in self.dispatches] != before:
            self.touch()
        if self.effort_notice is not None and not self.effort_notice_live(now):
            self.effort_notice = None
            self.touch()

    def assistant(self) -> Row:
        if self._assistant is None:
            self._assistant = self.add("assistant", shown=0)
            self._turn_assistants.append(self._assistant)
        return self._assistant

    def settle(self) -> None:
        """Anything but more reasoning ends the current thought, which then fades and folds."""
        if self._thought is not None:
            now = time.monotonic()
            self._thought.duration = now - self._thought.began
            self._thought.ended = now
            self._thought = None

    def think(self, text: str) -> None:
        if not text:
            return
        if self._thought is None:
            self._thought = self.add("thought", shown=0, began=time.monotonic())
            # Thinking reads above the output it leads to, even when it arrives during or just
            # after the reply it belongs to (some providers send reasoning late).
            last = self.rows[-2] if len(self.rows) > 1 else None
            reply = self._assistant or (last if self.busy and last and last.kind == "assistant" else None)
            if reply is not None:
                self.rows.remove(self._thought)
                self.rows.insert(self.rows.index(reply), self._thought)
        self._thought.text += text
        self.activity = "Thinking"

    def errands(self, payload: dict) -> None:
        revision = int(payload.get("revision") or 0)
        if revision < self._todo_revision:
            return
        self._todo_revision = revision
        self.todos = [t for t in payload.get("todos") or [] if isinstance(t, dict)]
        if self.busy and self.todos:
            if self._errands is None:
                self._errands = self.add("errands")
            self._errands.items = [dict(t) for t in self.todos]

    def event(self, kind: str, payload: dict) -> None:
        if kind != "session.usage":
            self.heard = time.monotonic()
        if kind == "reasoning.delta":
            self.think(str(payload.get("text", "")))
            self.touch()
            return
        if kind == "reasoning.available":
            # Despite its name, Hermes relays the reply's own text here (a preview for other
            # displays), so it would repeat the answer as a thought; real reasoning streams as deltas.
            return
        if kind not in (
            "session.usage",
            "status.update",
            "todo.updated",
            "notification.show",
            "thinking.delta",
        ):
            self.settle()
        if kind == "session.info":
            self.info.update(payload)
            # Hermes owns the level: it echoes the accepted effort, so after a clamp the ring
            # shows what was really applied rather than what was asked for.
            reported = payload.get("reasoning_effort")
            if isinstance(reported, str) and reported:
                self.effort = ring_effort(reported)
            self.ready = True
            self.activity = "Ready" if not self.busy else self.activity
        elif kind == "message.start":
            if not self.busy:
                self.open_turn()
            self.activity = "Writing"
        elif kind == "message.delta":
            delta = str(payload.get("text", ""))
            self.assistant().text += delta
            self.activity = "Writing"
        elif kind == "message.interim":
            text = str(payload.get("text", ""))
            if text:
                if self._assistant is not None:
                    self._assistant.replace(text)
                elif not self._turn_assistants or self._turn_assistants[-1].text != text:
                    self.assistant().replace(text)
            self._assistant = None
        elif kind.startswith("subagent."):
            self.subagent(kind, payload)
        elif kind == "todo.updated":
            self.errands(payload)
        elif kind in ("tool.start", "tool.complete") and (
            payload.get("name") in QUIET_TOOLS or str(payload.get("tool_id", "")) in self._quiet
        ):
            self._quiet.add(str(payload.get("tool_id", "")))
        elif kind == "tool.start":
            self._assistant = None
            tid = str(payload.get("tool_id", ""))
            args = payload.get("args") or {}
            target = next(
                (
                    str(args[k])
                    for k in ("command", "pattern", "path", "file_path", "query", "url")
                    if args.get(k)
                ),
                "",
            )
            row = self.add(
                "tool",
                readable(args),
                name=payload.get("name", "Tool"),
                target=target[:240],
                status="running",
                collapsed=payload.get("name") != "delegate_task",  # its children stay in view
                args=args if isinstance(args, dict) else {},
            )
            self.tools[tid] = row
            self.activity = row.name.replace("_", " ")
        elif kind == "tool.complete":
            tid = str(payload.get("tool_id", ""))
            row = self.tools.get(tid)
            if row is None:
                row = self.add("tool", name=payload.get("name", "Tool"))
                self.tools[tid] = row
            result = payload.get("result")
            row.exit_code = result.get("exit_code") if isinstance(result, dict) else None
            is_error = isinstance(result, dict) and (
                result.get("is_error")
                or result.get("error")
                or result.get("success") is False
                or row.exit_code not in (None, 0)
            )
            row.status = "error" if is_error else "done"
            output = result
            if isinstance(result, dict):
                output = next(
                    (result[k] for k in ("output", "stdout", "content", "text") if k in result), result
                )
                if not output and result.get("error"):
                    output = result["error"]
            row.text = readable(output) or payload.get("result_text") or str(payload.get("summary", ""))
            row.duration = payload.get("duration_s")
            row.diff = payload.get("inline_diff") or ""
            row.result = result if isinstance(result, dict) else None
            self.activity = "Thinking"
        elif kind == "message.complete":
            text = readable(payload.get("text", ""))
            status = payload.get("status", "complete")
            failed = status == "error" or bool(payload.get("error"))
            # Final text replaces the streamed segment; reused text adds no new row. A failed turn's
            # text is its error, shown once as the error, not as a reply.
            if text and not failed and not payload.get("response_reused"):
                if self._assistant is not None:
                    self._assistant.replace(text)
                elif not self._turn_assistants or self._turn_assistants[-1].text != text:
                    self.assistant().replace(text)
            if status == "interrupted":
                self.add("notice", "Stopped")
            elif failed:
                error = text or payload.get("error") or payload.get("failure_reason") or "The turn failed."
                surface = (
                    payload.get("error_surface") if isinstance(payload.get("error_surface"), dict) else {}
                )
                self.add(
                    "error",
                    str(error),
                    name="turn",
                    result=surface,
                    # Hermes's surface always says whether a failure is retryable; a surface that
                    # says nothing earns no retry key rather than a promise Hermes never made.
                    retryable=bool(surface.get("retryable", False)) and bool(self.last_prompt),
                )
            for tool in self.tools.values():
                if tool.status == "running":
                    tool.status = "cancelled" if status == "interrupted" else "error"
            for agent in self.agents.values():
                if agent.status in ("pending", "running"):
                    agent.status = "aborted" if status == "interrupted" else "failed"
            self.usage = payload.get("usage") or self.usage
            if status == "complete" and not failed and self.turn_started is not None:
                took = time.monotonic() - self.turn_started
                pace = self.usage.get("avg_tps")
                pace = pace if isinstance(pace, (int, float)) and not isinstance(pace, bool) else None
                self.add("delivered", delivered(took, self.turn_tokens(), pace), duration=took)
                self.dispatch("turn", "reply delivered", delivered(took).split(" · ", 1)[1], away=True)
            elif failed:
                self.dispatch(
                    "turn",
                    "reply undelivered",
                    "the turn failed; retry when you are back",
                    "error",
                    away=True,
                )
            if status != "complete" or failed:
                self.queue_paused = True
            self.busy = False
            self.activity = "Ready"
            self._assistant = None
        elif kind == "session.title":
            self.title = str(payload.get("title") or "")
        elif kind == "session.usage":
            self.usage = payload.get("usage") or {}
        elif kind == "status.update":
            self.activity = str(payload.get("text") or "Working")[:140]
        elif kind == "error":
            self.add("error", str(payload.get("message", "Hermes reported an error")))
            if not self.ready:
                self.failed = True
                self.busy = False
                self.activity = "Could not start Hermes"
        elif kind == "notice":
            self.add("notice", str(payload.get("message", "")))
        elif kind == "notification.show":
            key = str(payload.get("key") or payload.get("id") or payload.get("text", ""))
            ttl = payload.get("ttl_ms")
            sticky = payload.get("kind") == "sticky"
            tone = {"warn": "warn", "error": "error", "success": "success"}.get(
                str(payload.get("level")), "info"
            )
            self.dispatch(
                key,
                str(payload.get("text", "")),
                tone=tone,
                ttl=None
                if sticky
                else (ttl / 1000 if isinstance(ttl, (int, float)) and ttl > 0 else DISPATCH),
            )
        elif kind == "notification.clear":
            key = str(payload.get("key", ""))
            self.dispatches = [d for d in self.dispatches if d.key != key]
            self._away = [d for d in self._away if d.key != key]
        elif kind == "btw.complete":
            question = str(payload.get("question") or "").strip()
            answer = next(
                (line.strip() for line in str(payload.get("text", "")).splitlines() if line.strip()), ""
            )
            self.dispatch(
                f"btw-{payload.get('task_id', '')}",
                question[:120] or "side answer",
                answer[:120],
            )
        elif kind == "background.complete":
            first = next(
                (line.strip() for line in str(payload.get("text", "")).splitlines() if line.strip()), ""
            )
            self.dispatch(
                f"bg-{payload.get('task_id', '')}", "background task came back", first[:120], "success"
            )
        elif kind == "request.cancel":
            self.questions.pop(str(payload.get("id")), None)
        elif kind == "approval.cancelled":
            self.withdraw_approvals(payload)
        self.touch()

    def dispatch(
        self,
        key: str,
        text: str,
        sub: str = "",
        tone: str = "info",
        ttl: float | None = DISPATCH,
        away: bool = False,
    ) -> None:
        """Show a note now, or, for news of a turn (`away`), only if the pane was hidden, on return."""
        note = Dispatch(key, text, sub, tone, ttl, time.monotonic())
        if away and self.visible:
            return
        queue = self._away if not self.visible else self.dispatches
        queue[:] = [d for d in queue if d.key != key] + [note]

    def show(self, visible: bool) -> None:
        """The pane was hidden or shown; held notes appear on return."""
        self.visible = visible
        if visible and self._away:
            now = time.monotonic()
            for note in self._away:
                note.born = now
                self.dispatches = [d for d in self.dispatches if d.key != note.key] + [note]
            self._away = []
        self.touch()

    @property
    def can_retry(self) -> bool:
        last = next((r for r in reversed(self.rows) if r.kind not in ("notice",)), None)
        return bool(last and last.kind == "error" and last.retryable and self.ready and not self.busy)

    def subagent(self, kind: str, payload: dict) -> None:
        """Children join the delegate_task call that spawned them; late events never revive one."""
        aid = str(payload.get("subagent_id") or f"{payload.get('task_index', 0)}:{payload.get('goal', '')}")
        agent = self.agents.get(aid)
        if agent is None:
            if kind not in ("subagent.spawn_requested", "subagent.start") or not self.busy:
                return
            agent = Agent(
                aid,
                str(payload.get("goal") or "Subagent"),
                index=int(payload.get("task_index") or 0),
                depth=int(payload.get("depth") or 0),
                parent=payload.get("parent_id"),
            )
            self.agents[aid] = agent
            self.delegation().agents.append(agent)
        agent.update(kind, payload)
        # A delegation Hermes never announced as a tool settles when its last child does.
        for key, row in self.tools.items():
            if key.startswith("delegation-") and agent in row.agents and row.status == "running":
                if all(a.status in ("done", "failed", "aborted") for a in row.agents):
                    row.status = "error" if any(a.status == "failed" for a in row.agents) else "done"

    def delegation(self) -> Row:
        running = [r for r in self.tools.values() if r.status == "running" and r.name == "delegate_task"]
        if running:
            return running[-1]
        self._assistant = None
        row = self.add("tool", name="delegate_task", status="running", collapsed=False)
        self.tools[f"delegation-{row.key}"] = row
        return row

    def clarify(self) -> Question | None:
        return next((q for q in self.questions.values() if q.method == "clarify"), None)

    def approval(self) -> Question | None:
        return next((q for q in self.questions.values() if q.method == "approval"), None)

    def secret(self) -> Question | None:
        """A pending one-string ask (a password, a key, a code), when Hermes is waiting for one."""
        return next((q for q in self.questions.values() if q.method in SECRET_METHODS), None)

    def completions(self, text: str, result: dict) -> None:
        """Hermes's completions for the draft `text`."""
        items = result.get("items")
        self.slash.answered = text
        self.slash.items = (
            [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        )
        replace_from = result.get("replace_from")
        self.slash.replace_from = replace_from if isinstance(replace_from, int) else 1
        self.touch()

    def open_watch(self, subagent_id: str) -> None:
        if self.watch is None or self.watch.id != subagent_id:
            self.watch = Watch(subagent_id)
        self.touch()

    def close_watch(self) -> None:
        if self.watch is not None:
            self.watch = None
            self.touch()

    def steer_watch(self, text: str) -> None:
        if self.watch:
            self.watch.steer = text
            self.touch()

    def watch_tail(self, payload: dict) -> None:
        """`subagent.tail` answered: the child's last 16 KB, or that it has none yet."""
        watch = self.watch
        if watch is None or str(payload.get("subagent_id")) != watch.id:
            return
        watch.available = bool(payload.get("available"))
        watch.tail = str(payload.get("text") or "")
        watch.truncated = bool(payload.get("truncated"))
        self.touch()

    def withdraw_approvals(self, payload: dict) -> None:
        """Hermes dropped pending approvals (interrupt, reap, teardown) and resolved them as deny;
        without this a card left on screen answers a request that no longer exists. `request_ids`
        carries Hermes's own ids — the same `request_id` the card showed — not this connection's
        frame ids, and it omits entries with none, so a frame nothing matches withdraws nothing."""
        ids = {str(value) for value in payload.get("request_ids") or []}
        dropped = [
            rid
            for rid, question in self.questions.items()
            if question.method == "approval" and str(question.params.get("request_id")) in ids
        ]
        for rid in dropped:
            self.questions.pop(rid, None)
        if dropped:
            reason = str(payload.get("reason") or "Hermes withdrew it")
            self.add("notice", f"Permission request withdrawn ({reason}); it was denied.")

    def open_sheet(self, kind: str = "model") -> None:
        if self.sheet is None or self.sheet.kind != kind:
            self.sheet = Sheet(kind)
        self.touch()

    def listed(self, sessions: list) -> None:
        """Hermes's recent sessions, newest first; the welcome offers the latest other than this one."""
        self.sessions = [row for row in sessions if isinstance(row, dict) and row.get("id")]
        self.earlier = next(
            (
                row
                for row in self.sessions
                if row["id"] != self.stored_session_id and (row.get("message_count") or 0) > 0
            ),
            None,
        )
        self.touch()

    def switched(self) -> None:
        """Leave this session's transcript behind for another one: nothing of it carries over."""
        self.clear()
        self.usage = {}
        self.turn_started = None
        self.questions.clear()
        self.queued.clear()
        self.steering = None
        self.paths = Paths()
        self.search_query = ""
        self.search_index = 0
        self.watch = None
        self.models = {}
        self.info = {}
        self.effort = "off"
        self._quiet.clear()
        self._todo_revision = -1
        self.title = ""
        self.last_prompt = ""
        self.last_message = None
        self.recall = None
        self.resumed = False
        self.busy = False

    def close_sheet(self) -> None:
        if self.sheet is not None:
            self.sheet = None
            self.touch()

    def filter_sheet(self, text: str) -> None:
        """Typing filters the sheet; the cursor follows the top match again."""
        if self.sheet:
            self.sheet.query = text
            self.sheet.chosen = ""
            self.sheet.confirming = False
            self.touch()

    def choose_row(self, value: str) -> None:
        """A row was picked or the cursor moved to it; the value is the row's id."""
        if self.sheet:
            self.sheet.chosen = value
            self.sheet.confirming = False
            self.touch()
