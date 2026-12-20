"""Session transition ownership and bounded inbound frame ordering."""

from __future__ import annotations

import queue
from dataclasses import dataclass, field

from .editor import Draft
from .messages import Message

# Events and server requests are only buffered until a transition resolves. A flood beyond
# this bound is treated as an unreliable connection rather than growing without limit.
TRANSITION_FRAMES = 512


@dataclass
class TransitionBuffer:
    limit: int = TRANSITION_FRAMES
    frames: list[dict] = field(default_factory=list)

    def add(self, frame: dict) -> bool:
        if len(self.frames) >= self.limit:
            return False
        self.frames.append(frame)
        return True

    def clear(self) -> list[dict]:
        frames, self.frames = self.frames, []
        return frames

    def __bool__(self) -> bool:
        return bool(self.frames)


class Lifecycle:
    """Owns unresolved session transition state and the ordering boundary around it.

    ``switching``, ``held_switch``, ``recovering``, ``restoring`` and ``resume`` describe a
    session change that has not settled. The main loop reads backend frames before resolving
    requests, so frames addressed to another session are held in ``transition_frames`` until
    the replacement session is authoritative. Other mix-ins use the begin/finish/failure
    helpers here instead of clearing transition markers independently.
    """

    def init_lifecycle(self, resume: str | None) -> None:
        self.resume = resume
        self.switching: str | None = None
        self.held_switch: list[Message] = []
        self.recovering = False
        self.restoring: dict | None = None
        self.transition_frames = TransitionBuffer()

    def begin_switch(self, target: str) -> None:
        """Start an interactive switch; frames held for an older destination are rejected."""
        self.discard_transition_frames(reject=True)
        self.switching = target
        self.state.switching = True
        self.state.queue_paused = True
        self.state.touch()

    def finish_switch(self) -> None:
        self.switching = None
        self.state.switching = False

    def begin_reconnect(self, *, fresh: bool) -> None:
        """Detach transition bookkeeping before a replacement backend connects."""
        self.discard_transition_frames()
        stored = self.state.stored_session_id
        # Without a stored session the launch itself is retried, with the session it asked for.
        self.resume = None if fresh else stored or self.resume
        self.recovering = not fresh and bool(stored)
        self.recovery_error = False

    def finish_reconnect(self) -> None:
        self.recovering = False

    def clear_transition_after_failure(self) -> None:
        """A disconnect abandons any transition; held switch messages keep their recovery path."""
        self.recovering = False
        if self.switching:
            self.switch_failed()
        self.switching = None
        self.state.switching = False

    def switch_failed(self) -> None:
        self.discard_transition_frames(reject=True)
        self.switching = None
        self.state.switching = False
        self.state.queue_paused = True
        if self.held_switch:
            if any(message.images for message in self.held_switch):
                self.state.add(
                    "notice",
                    "Session switch failed. Image messages remain paused for their destination; retry that switch or discard the queue.",
                )
                for message in self.held_switch:
                    self.state.queue(message)
            else:
                self.state.add(
                    "notice", "Session switch failed. Held messages were kept in your draft; none were sent."
                )
                text = "\n\n".join(
                    [message.text for message in self.held_switch]
                    + ([self.draft.text] if self.draft.text else [])
                )
                self.draft = Draft(text, len(text))
            self.held_switch.clear()
        self.restoring = None
        self.state.touch()
        self.save_drafts(force=True)

    def transition_pending(self) -> bool:
        """True while a session is being opened, switched to or reconnected."""
        return bool(
            self.switching
            or self.state.switching
            or self.recovering
            or (not self.state.ready and not self.state.failed)
        )

    def buffer_for_transition(self, frame: dict) -> bool:
        """Frames for another session may belong to the transition's destination."""
        if not self.transition_pending():
            return False
        params = frame.get("params")
        if not isinstance(params, dict):
            return False
        if frame.get("method") == "event" and params.get("type") == "gateway.ready":
            return False  # connection-level handshake, even when tagged with a session id
        session_id = params.get("session_id")
        return bool(session_id and session_id != self.state.session_id)

    def discard_transition_frames(self, *, reject: bool = False) -> None:
        frames = self.transition_frames.clear()
        if not reject or not self.backend:
            return
        for frame in frames:
            if "method" not in frame or "id" not in frame or frame.get("method") == "event":
                continue
            try:
                self.backend.answer(
                    str(frame["id"]),
                    error={"code": -32601, "message": "Session is not displayed here"},
                )
            except (OSError, ValueError):
                pass

    def process_backend_frame(self, frame: dict) -> None:
        if frame.get("method") == "event":
            params = frame.get("params") or {}
            if self.state.failed:
                return
            if (
                params.get("session_id")
                and self.state.session_id
                and params["session_id"] != self.state.session_id
            ):
                return
            kind = params.get("type", "")
            if kind == "gateway.ready":
                self.gateway = params.get("payload") or {}
                self.request("client.capabilities", {"server_requests": True})
            else:
                old_question = self.state.clarify()
                old_secret = self.state.secret()
                busy = self.state.busy
                self.state.event(kind, params.get("payload") or {})
                if old_question and old_question is not self.state.clarify():
                    self.answer_draft = Draft()
                if old_secret and old_secret is not self.state.secret():
                    self.secret = Draft()
                if kind == "message.complete" and self.delivery is None:
                    self.inflight = None
                if busy and not self.state.busy:
                    self.send_queued()
        elif "method" in frame and "id" in frame and not self.state.failed:
            self.server_request(frame)

    def flush_transition_frames(self) -> None:
        for frame in self.transition_frames.clear():
            if "local_error" in frame:
                self.fail(frame["local_error"])
            else:
                self.process_backend_frame(frame)

    def read_backend(self) -> None:
        if not self.backend:
            return
        # Bounded draining keeps a flood of tool events from starving the keyboard.
        for _ in range(200):
            try:
                frame = self.backend.events.get_nowait()
            except queue.Empty:
                break
            if "local_error" in frame:
                self.fail(frame["local_error"])
            elif self.buffer_for_transition(frame):
                if not self.transition_frames.add(frame):
                    self.discard_transition_frames(reject=True)
                    self.fail(
                        "Hermes sent too many updates before the session finished opening. Reconnect and review; nothing was resent."
                    )
            else:
                self.process_backend_frame(frame)
