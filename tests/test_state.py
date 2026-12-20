import math

import pytest

from hermes_for_tern.state import (
    EFFORTS,
    FOLD,
    MUSING,
    Conversation,
    Question,
    hermes_effort,
    ring_effort,
)

# Hermes's own vocabulary: VALID_REASONING_EFFORTS plus the "none" that disables thinking.
# Anything the ring sends must be one of these.
VALID = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}


def test_image_only_queue_keeps_immutable_attachments_and_destination():
    from hermes_for_tern.messages import ImageRef, Message

    image = ImageRef("a" * 64, "example.png", "image/png", 10, 10, 20)
    message = Message("", (image,), "destination")
    state = Conversation()
    assert state.queue(message)
    assert state.take_queued() == message
    assert state.take_queued() is None
    assert not state.queue("")


def assistant_texts(state):
    return [row.text for row in state.rows if row.kind == "assistant"]


def test_streamed_final_is_replaced_not_appended():
    state = Conversation()
    state.begin("hello")
    state.event("message.delta", {"text": "Hello"})
    state.event("message.complete", {"text": "Hello!", "status": "complete"})
    assert assistant_texts(state) == ["Hello!"]
    assert not state.busy


def test_interim_tool_final_preserves_order_and_does_not_repeat_commentary():
    state = Conversation()
    state.begin("inspect")
    state.event("message.delta", {"text": "I'll inspect the project."})
    state.event("message.interim", {"text": "I'll inspect the project.", "already_streamed": True})
    state.event("tool.start", {"tool_id": "t1", "name": "terminal", "args": {"command": "pwd"}})
    state.event("tool.complete", {"tool_id": "t1", "result": {"output": "/project"}, "duration_s": 0.2})
    state.event("message.delta", {"text": "This is a Python project."})
    state.event("message.complete", {"text": "This is a Python project.", "status": "complete"})
    assert [row.kind for row in state.rows] == ["user", "assistant", "tool", "assistant", "delivered"]
    assert assistant_texts(state) == ["I'll inspect the project.", "This is a Python project."]
    assert state.tools["t1"].status == "done"


def test_reused_completion_and_next_turn_do_not_duplicate_text():
    state = Conversation()
    state.begin("first")
    state.event("message.interim", {"text": "Already delivered.", "already_streamed": False})
    state.event("message.complete", {"text": "Already delivered.", "response_reused": True})
    state.begin("second")
    state.event("message.complete", {"text": "New reply."})
    assert assistant_texts(state) == ["Already delivered.", "New reply."]


def test_interrupted_tool_turn_can_be_followed_by_a_successful_turn():
    state = Conversation()
    state.begin("long job")
    state.event("tool.start", {"tool_id": "t", "name": "terminal"})
    state.event("message.complete", {"status": "interrupted"})
    assert state.tools["t"].status == "cancelled"
    assert not state.busy
    state.begin("try again")
    state.event("message.complete", {"text": "OK", "status": "complete"})
    assert assistant_texts(state) == ["OK"]


def test_tool_failure_is_visible():
    state = Conversation()
    state.event("tool.start", {"tool_id": "t", "name": "read_file"})
    state.event("tool.complete", {"tool_id": "t", "result": {"error": "File missing"}})
    assert state.tools["t"].status == "error"
    assert "File missing" in state.tools["t"].text


def test_streamed_text_is_released_evenly_and_completely():
    state = Conversation()
    state.begin("hello")
    state.event("message.delta", {"text": "x" * 300})
    row = state.rows[-1]
    shown, now = [], state._paced_at
    for _ in range(60):
        now += 1 / 30
        state.pace(now)
        shown.append(row.shown)
    assert 0 < shown[0] < 300
    assert shown == sorted(shown)
    assert max(b - a for a, b in zip(shown, shown[1:])) < 60
    assert row.visible == row.text


def test_replaced_text_keeps_only_the_agreeing_revealed_prefix():
    state = Conversation()
    state.begin("hello")
    state.event("message.delta", {"text": "Hello wrld"})
    row = state.rows[-1]
    row.shown = 10
    state.event("message.complete", {"text": "Hello world!"})
    assert row.text == "Hello world!"
    assert row.shown == 7


def test_fresh_text_fades_and_then_settles():
    state = Conversation()
    state.begin("hello")
    state.event("message.delta", {"text": "Smooth words arrive gently."})
    row, now = state.rows[-1], state._paced_at
    for _ in range(3):
        now += 1 / 30
        state.pace(now)
    *_, newest = row.fresh(now)
    assert newest and row.visible.endswith(newest)
    assert "".join(row.fresh(now)) == row.visible
    assert row.fresh(now + 1) == ("", "", "")


def subagent(kind, aid, **extra):
    return f"subagent.{kind}", {"subagent_id": aid, "goal": f"goal {aid}", "task_index": 0, **extra}


def test_subagents_join_their_delegation_and_settle():
    state = Conversation()
    state.begin("audit")
    state.event("tool.start", {"tool_id": "d", "name": "delegate_task", "args": {}})
    state.event(*subagent("spawn_requested", "a"))
    assert state.tools["d"].agents[0].status == "pending"
    state.event(*subagent("start", "a", model="haiku"))
    state.event(*subagent("tool", "a", tool_name="read_file", tool_preview="x.py"))
    agent = state.tools["d"].agents[0]
    assert (agent.status, agent.model, agent.tool, agent.tools) == ("running", "haiku", "read_file", 1)
    state.event(*subagent("complete", "a", status="timeout", summary="Too slow", duration_seconds=2))
    assert (agent.status, agent.summary, agent.tool) == ("failed", "Too slow", "")
    state.event(*subagent("tool", "a", tool_name="late"))
    assert agent.status == "failed"
    assert not state.tools["d"].collapsed


def test_subagents_without_a_delegate_call_get_their_own_row():
    state = Conversation()
    state.begin("audit")
    state.event(*subagent("start", "a"))
    state.event(*subagent("start", "b", parent_id="a", depth=2))
    row = state.rows[-1]
    assert row.name == "delegate_task" and row.status == "running" and len(row.agents) == 2
    state.event(*subagent("complete", "b", status="completed"))
    assert row.status == "running"
    state.event(*subagent("complete", "a", status="completed"))
    assert row.status == "done"


def test_unknown_or_idle_subagent_events_are_ignored_and_interrupt_aborts():
    state = Conversation()
    state.event(*subagent("start", "a"))
    assert not state.agents
    state.begin("audit")
    state.event(*subagent("tool", "ghost"))
    assert not state.agents
    state.event(*subagent("start", "a"))
    state.event("message.complete", {"status": "interrupted"})
    assert state.agents["a"].status == "aborted"


def test_a_completed_turn_is_signed_with_its_time_and_tokens_but_a_stopped_one_is_not():
    state = Conversation()
    state.begin("hello")
    state.turn_started -= 75
    state.event("message.complete", {"text": "Hi", "usage": {"total": 12480, "avg_tps": 41.6}})
    assert state.rows[-1].kind == "delivered"
    assert state.rows[-1].text == "delivered · 1m 15s · 12.5K tokens · 42 tok/s"
    state.begin("again")
    state.event("message.complete", {"status": "interrupted"})
    assert state.rows[-1].kind == "notice"


def test_reasoning_streams_into_a_thought_that_settles_when_the_answer_starts():
    state = Conversation()
    state.begin("why?")
    state.event("reasoning.delta", {"text": "Timing "})
    state.event("reasoning.delta", {"text": "or environment."})
    thought = state.rows[-1]
    assert thought.kind == "thought" and thought.text == "Timing or environment." and thought.ended is None
    state.event("session.usage", {"usage": {"context_percent": 4}})
    assert thought.ended is None
    state.event("message.delta", {"text": "Let me check."})
    assert thought.ended is not None and thought.duration is not None
    assert thought.folding(thought.ended) and not thought.folding(thought.ended + FOLD)
    assert state.rows[-1].kind == "assistant"


def test_a_settled_thought_folds_away_on_the_frame_its_fade_ends():
    state = Conversation()
    state.begin("why?")
    state.event("reasoning.delta", {"text": "Thinking."})
    state.event("message.delta", {"text": "Answer."})
    ended = state.rows[1].ended
    assert ended is not None
    state.pace(ended + 2.0)  # everything revealed; the fold's fade still running
    base = state.revision
    state.pace(ended + FOLD + 0.01)
    assert state.revision == base + 1  # folds away on this frame, not at the next event
    state.pace(ended + FOLD + 0.02)
    assert state.revision == base + 1  # and only once


def test_reasoning_available_is_ignored_because_hermes_fills_it_with_the_reply():
    state = Conversation()
    state.begin("why?")
    state.event("reasoning.delta", {"text": "Real thinking."})
    state.event("message.delta", {"text": "The answer."})
    state.event("reasoning.available", {"text": "The answer."})
    state.event("message.complete", {"text": "The answer."})
    assert [row.kind for row in state.rows] == ["user", "thought", "assistant", "delivered"]
    assert state.rows[1].text == "Real thinking."


def todos(*statuses):
    return {"todos": [{"id": str(i), "content": f"t{i}", "status": s} for i, s in enumerate(statuses)]}


def test_errands_follow_the_newest_todo_snapshot_and_hide_the_todo_tool():
    state = Conversation()
    state.begin("work")
    state.event("tool.start", {"tool_id": "t", "name": "todo", "args": {}})
    state.event("todo.updated", {**todos("in_progress", "pending"), "revision": 2})
    state.event("tool.complete", {"tool_id": "t", "name": "todo", "result": {"output": "ok"}})
    state.event("todo.updated", {**todos("completed", "completed"), "revision": 1})
    errands = [row for row in state.rows if row.kind == "errands"]
    assert len(errands) == 1 and [i["status"] for i in errands[0].items] == ["in_progress", "pending"]
    assert not any(row.kind == "tool" for row in state.rows)
    state.event("todo.updated", {**todos("completed", "in_progress"), "revision": 3})
    assert [i["status"] for i in errands[0].items] == ["completed", "in_progress"]


def test_errands_do_not_split_a_streaming_reply():
    state = Conversation()
    state.begin("work")
    state.event("message.delta", {"text": "First half, "})
    state.event("todo.updated", {**todos("pending"), "revision": 1})
    state.event("message.delta", {"text": "second half."})
    assert [row.text for row in state.rows if row.kind == "assistant"] == ["First half, second half."]


def test_the_todo_tool_is_quiet_under_both_the_current_and_legacy_name():
    # Hermes names the tool `todo_list`; its snapshot is the errands row, so the tool must not
    # also print the whole list as JSON beside it.
    snapshot = {"todos": [{"id": "0", "content": "t0", "status": "in_progress"}], "revision": 1}
    for name in ("todo_list", "todo"):
        state = Conversation()
        state.begin("work")
        state.event("tool.start", {"tool_id": "t", "name": name, "args": {}})
        state.event("todo.updated", snapshot)
        state.event("tool.complete", {"tool_id": "t", "name": name, "result": snapshot, "duration_s": 0.1})
        assert [row.kind for row in state.rows] == ["user", "errands"], name
        assert [i["status"] for i in state.rows[1].items] == ["in_progress"]


def test_late_reasoning_is_placed_above_the_reply_it_belongs_to():
    state = Conversation()
    state.begin("why?")
    state.event("message.delta", {"text": "The answer"})
    state.event("reasoning.delta", {"text": "Thinking that arrived late."})
    assert [row.kind for row in state.rows] == ["user", "thought", "assistant"]
    state.event("message.delta", {"text": " continues."})
    assert [row.text for row in state.rows if row.kind == "assistant"] == ["The answer continues."]
    state.event("tool.start", {"tool_id": "t", "name": "terminal", "args": {}})
    state.event("reasoning.delta", {"text": "After a tool."})
    assert [row.kind for row in state.rows] == ["user", "thought", "assistant", "tool", "thought"]


def test_a_failed_turn_is_undelivered_once_and_can_be_retried():
    state = Conversation()
    state.ready = True
    state.begin("hello")
    surface = {"layer": "provider", "code": "rate_limit", "retryable": True}
    state.event(
        "message.complete", {"status": "error", "text": "Rate limited (429).", "error_surface": surface}
    )
    assert [row.kind for row in state.rows] == ["user", "error"]
    assert state.rows[-1].name == "turn" and state.rows[-1].result == surface
    assert state.can_retry and state.last_prompt == "hello"
    state.begin("hello")
    assert not state.can_retry
    state.event("message.complete", {"status": "error", "text": "No.", "error_surface": {"retryable": False}})
    assert not state.can_retry


def test_a_failure_hermes_did_not_mark_retryable_earns_no_retry():
    state = Conversation()
    state.ready = True
    state.begin("hello")
    state.event("message.complete", {"status": "error", "text": "Boom.", "error_surface": {}})
    assert state.rows[-1].retryable is False
    assert not state.can_retry


def test_a_withdrawn_approval_leaves_the_card_and_says_why():
    state = Conversation()
    state.session_id = "live"
    state.questions["srq-1"] = Question(
        "srq-1", "approval", {"session_id": "live", "request_id": "rq-1", "choices": ["once", "deny"]}
    )
    state.event(
        "approval.cancelled",
        {"session_id": "live", "reason": "interrupt", "cancelled_count": 1, "request_ids": ["rq-1"]},
    )
    assert not state.questions
    assert state.rows[-1].kind == "notice" and "interrupt" in state.rows[-1].text


def test_a_withdrawal_naming_other_requests_leaves_pending_cards_alone():
    state = Conversation()
    state.session_id = "live"
    state.questions["srq-1"] = Question(
        "srq-1", "approval", {"session_id": "live", "request_id": "rq-1", "choices": ["deny"]}
    )
    state.questions["srq-2"] = Question("srq-2", "clarify", {"questions": [{"qid": "a", "question": "?"}]})
    state.event(
        "approval.cancelled",
        {"session_id": "live", "reason": "lru_evict", "request_ids": ["rq-9"]},
    )
    assert list(state.questions) == ["srq-1", "srq-2"]
    assert not state.rows  # nothing was withdrawn, so nothing was said


def test_dispatches_expire_and_turn_news_waits_until_the_pane_is_seen():
    from hermes_for_tern.state import DISPATCH, LEAVE

    state = Conversation()
    state.event(
        "notification.show", {"text": "Credits low", "level": "warn", "kind": "ttl", "key": "credits"}
    )
    note = state.dispatches[0]
    assert (note.text, note.tone, note.key) == ("Credits low", "warn", "credits")
    state.pace(note.born + DISPATCH - LEAVE / 2)
    assert note.leaving(note.born + DISPATCH - LEAVE / 2) and state.dispatches
    state.pace(note.born + DISPATCH + 1)
    assert not state.dispatches
    state.event("notification.show", {"text": "Sticky", "level": "info", "kind": "sticky", "key": "s"})
    state.event("notification.clear", {"key": "s"})
    assert not state.dispatches

    state.begin("work")
    state.event("message.complete", {"text": "Done."})
    assert not state.dispatches  # watching: the delivered line says it all
    state.begin("more")
    state.show(False)
    state.event("message.complete", {"text": "Done again."})
    assert not state.dispatches
    state.show(True)
    assert state.dispatches[0].text == "reply delivered"


def test_background_completion_is_dispatched():
    state = Conversation()
    state.event("background.complete", {"task_id": "b1", "text": "\nAll 3 files indexed.\nmore"})
    assert (state.dispatches[0].text, state.dispatches[0].sub) == (
        "background task came back",
        "All 3 files indexed.",
    )


def test_hermes_muses_after_a_silence_while_thinking_and_stops_when_it_speaks(monkeypatch):
    # Use an exactly representable origin: adding/subtracting the runner's real uptime
    # can round the exact threshold just below MUSING on some machines.
    now = 100.0
    monkeypatch.setattr("hermes_for_tern.state.time.monotonic", lambda: now)
    state = Conversation()
    state.begin("hello")
    start = state.heard
    now = start + MUSING - 0.1
    state.pace(now)
    assert not state.musing
    now = start + MUSING
    state.pace(now)
    assert state.musing
    state.event("message.start", {})
    now += 0.1
    state.pace(now)
    assert not state.musing


def test_the_rings_off_is_hermes_none_because_hermes_reads_off_as_hide():
    # Hermes routes "off" to its display words: it would hide the reasoning and leave
    # thinking switched on. The ring's off must travel as "none".
    assert hermes_effort("off") == "none"
    assert hermes_effort("minimal") == "minimal"
    assert hermes_effort("max") == "max"
    assert all(hermes_effort(level) in VALID for level in EFFORTS)


def test_hermes_wording_maps_back_onto_the_seven_levels_the_ring_can_draw():
    assert ring_effort("none") == "off"
    assert ring_effort("false") == "off"
    assert ring_effort("high") == "high"
    # Hermes's own "ultra" sits above max and has no ring level.
    assert ring_effort("ultra") == "max"


def test_the_ring_follows_the_level_hermes_reports_rather_than_the_one_asked_for():
    state = Conversation()
    state.effort = "max"
    state.event("session.info", {"reasoning_effort": "high", "reasoning_effort_wire": "high"})
    assert state.effort == "high"
    # An absent or empty report must not knock the ring back to off.
    state.effort = "high"
    state.event("session.info", {"model": "muse-spark-1.3"})
    assert state.effort == "high"


def test_non_success_completion_pauses_queued_work_even_with_an_unfamiliar_status():
    state = Conversation()
    state.ready = True
    state.begin("work")
    state.queue("later")
    state.event("message.complete", {"status": "cancelled"})
    assert not state.busy and state.queue_paused
    assert [message.text for message in state.queued] == ["later"]


@pytest.mark.parametrize("origin", [0.0, 60.371208452, math.nextafter(2**19 - 4, math.inf), 2**30 + 0.1])
def test_animation_deadlines_are_exact_across_clock_origins(origin, monkeypatch):
    from hermes_for_tern.state import DISPATCH, EXIT_WINDOW, FADE, LEAVE, Dispatch, Row

    monkeypatch.setattr("hermes_for_tern.state.time.monotonic", lambda: origin)
    row = Row("thought", "thought", text="x", shown=0, ended=origin)
    row.reveal(1, origin)
    fold_deadline = origin + FOLD
    assert row.folding(math.nextafter(fold_deadline, -math.inf))
    assert not row.folding(fold_deadline)
    fade_deadline = origin + FADE[-1]
    assert row.fading(math.nextafter(fade_deadline, -math.inf))
    assert not row.fading(fade_deadline)
    assert row.fresh(fade_deadline) == ("", "", "")

    state = Conversation()
    state.begin("work")
    musing_deadline = origin + MUSING
    state.pace(math.nextafter(musing_deadline, -math.inf))
    assert not state.musing
    state.pace(musing_deadline)
    assert state.musing
    state = Conversation()
    state.arm_exit(origin)
    exit_deadline = origin + EXIT_WINDOW
    state.pace(math.nextafter(exit_deadline, -math.inf))
    assert state.exit_armed is not None
    state.pace(exit_deadline)
    assert state.exit_armed is None

    note = Dispatch("notice", "text", born=origin)
    leave_deadline = origin + (DISPATCH - LEAVE)
    assert not note.leaving(leave_deadline)
    assert note.leaving(math.nextafter(leave_deadline, math.inf))
    gone_deadline = origin + DISPATCH
    assert not note.gone(gone_deadline)
    assert note.gone(math.nextafter(gone_deadline, math.inf))
