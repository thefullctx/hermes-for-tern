"""What the keyboard, the queue and a turn's own numbers promise the person typing."""

import pytest
from tern_sdk import Key, View

from hermes_for_tern.editor import Draft
from hermes_for_tern.messages import ImageRef
from hermes_for_tern.state import Conversation
from hermes_for_tern.views import sheet_cursor, sheet_rows
from test_app import CATALOG, answer, app, pending_approval, ready, ready_app
from test_reliability import build, event, prompts


def sent(instance):
    return [params["text"] for params in prompts(instance)]


# --- approvals -------------------------------------------------------------------------------


@pytest.mark.parametrize("key", [Key(name="3", text="3"), Key(name="enter"), Key(name="enter", shift=True)])
def test_typing_a_message_never_answers_a_pending_approval(key):
    instance = ready_app()
    instance.state.busy = True
    instance.draft = Draft("please also run step ", 21)
    pending_approval(instance)
    instance.input(key)
    assert not instance.backend.answers and instance.state.approval()


def test_enter_holds_the_typed_message_while_an_approval_waits():
    instance = ready_app()
    instance.state.busy = True
    instance.draft = Draft("also update the docs", 20)
    pending_approval(instance)
    instance.input(Key(name="enter"))
    assert [message.text for message in instance.state.queued] == ["also update the docs"]


def test_attached_images_count_as_a_started_message():
    instance = ready_app()
    instance.state.busy = True
    instance.state.draft_images = (ImageRef("a" * 64, "a.png", "image/png", 1, 1, 1),)
    pending_approval(instance)
    instance.input(Key(name="3", text="3"))
    assert not instance.backend.answers


def test_shift_enter_never_allows_a_command():
    instance = ready_app()
    pending_approval(instance)
    instance.input(Key(name="enter", shift=True))
    assert not instance.backend.answers


def test_enter_never_grants_more_than_once():
    instance = ready_app()
    pending_approval(instance, choices=("session", "always", "deny"))
    instance.input(Key(name="enter"))
    assert not instance.backend.answers and instance.state.approval()


def test_escape_never_grants_when_deny_is_not_offered():
    instance = ready_app()
    pending_approval(instance, choices=("once", "always"))
    instance.input(Key(name="escape"))
    assert not instance.backend.answers


def test_a_password_digit_does_not_answer_the_approval_beside_it():
    instance = ready_app()
    pending_approval(instance)
    instance.server_request({"id": "s", "method": "sudo", "params": {"session_id": "live"}})
    instance.input(Key(name="3", text="3"))
    assert not instance.backend.answers and instance.secret.text == "3"


def test_an_answer_to_a_backend_that_just_died_does_not_crash():
    instance = ready_app()
    pending_approval(instance)

    def gone(*args, **kwargs):
        raise BrokenPipeError("Hermes backend has exited")

    instance.backend.answer = gone
    instance.input(Key(name="enter"))
    # Nothing was granted, so nothing may say that it was.
    assert "Permission granted" not in [row.text for row in instance.state.rows]


def test_enter_continues_a_multi_select_question():
    instance = ready_app()
    question = {"qid": "a", "question": "Sizes?", "multi_select": True, "choices": ["S", "M"]}
    instance.server_request(
        {"id": "q", "method": "clarify", "params": {"session_id": "live", "questions": [question]}}
    )
    instance.input(Key(name="enter"))
    assert not instance.backend.answers  # nothing picked yet
    instance.input(Key(name="1", text="1"))
    instance.input(Key(name="enter"))
    assert instance.backend.answers == [("q", {"answers": {"a": "S"}}, {})]


# --- the queue -------------------------------------------------------------------------------


def idle_escape(instance):
    instance.input(Key(name="escape"))


def stopped_turn(instance):
    instance.submit("zero")
    event(instance, "message.start", {})
    instance.stop()
    event(instance, "message.complete", {"status": "interrupted"})


def switched_session(instance):
    instance.resume_session("other")
    answer(
        instance,
        "session.resume",
        {"session_id": "live-2", "session_key": "other", "info": {}, "messages": []},
    )


@pytest.mark.parametrize("before", [idle_escape, stopped_turn, switched_session])
def test_an_old_pause_with_nothing_held_does_not_hold_the_next_follow_up(before):
    instance = ready_app()
    before(instance)
    instance.submit("one")
    event(instance, "message.start", {})
    instance.submit("two")
    event(instance, "message.complete", {"text": "ok", "status": "complete"})
    assert sent(instance)[-2:] == ["one", "two"] and not instance.state.queued


# --- typed text is never lost -----------------------------------------------------------------


def test_a_rejected_prompt_returns_to_the_composer():
    instance = ready_app()
    instance.submit("a long careful prompt")
    answer(instance, "prompt.submit", error={"code": 1, "message": "busy"})
    assert instance.draft.text == "a long careful prompt" and not instance.state.busy


def test_a_rejected_prompt_is_retained_beside_a_newer_draft():
    instance = ready_app()
    instance.submit("first")
    instance.draft = Draft("newer", 5)
    answer(instance, "prompt.submit", error={"code": 1, "message": "busy"})
    assert instance.draft.text == "newer"
    assert instance.state.held_message.text == "first" and not instance.state.held_uncertain


def test_a_prompt_hermes_never_acknowledged_is_retained_as_uncertain_on_disconnect():
    instance = ready_app()
    instance.submit("a long careful prompt")
    instance.fail("gone")
    assert instance.state.held_message.text == "a long careful prompt" and instance.state.held_uncertain


def test_a_prompt_whose_pipe_broke_is_uncertain_not_rejected():
    instance = ready_app()
    instance.submit("maybe sent")
    instance.backend.requests[-1][2].set_exception(BrokenPipeError("Hermes backend disconnected"))
    instance.check_requests()
    assert not instance.draft.text
    assert instance.state.held_message.text == "maybe sent" and instance.state.held_uncertain


def test_an_acknowledged_prompt_is_not_offered_again_on_disconnect():
    instance = ready_app()
    instance.submit("hello")
    answer(instance, "prompt.submit", {})
    instance.fail("gone")
    assert instance.state.held_message is None


def test_a_late_acknowledgement_does_not_forget_the_next_prompt():
    instance = ready_app()
    instance.submit("one")
    first = instance.backend.requests[-1][2]
    instance.submit("two")
    event(instance, "message.complete", {"text": "ok", "status": "complete"})  # sends "two"
    first.set_result({})
    instance.check_requests()
    answer(instance, "prompt.submit", error={"code": 1, "message": "busy"})
    assert instance.draft.text == "two"


def test_reconnecting_by_hand_keeps_a_prompt_that_was_still_being_sent(monkeypatch):
    from test_app import FakeBackend

    instance = ready_app()
    instance.state.stored_session_id, instance.state.connection = "stored", "ready"
    instance.submit("maybe sent")
    monkeypatch.setattr("hermes_for_tern.app.Backend", lambda *args: FakeBackend())
    instance.submit("/reconnect")
    assert instance.state.held_message.text == "maybe sent" and instance.state.held_uncertain


def test_a_message_that_starts_with_a_path_is_a_message():
    instance = ready_app()
    instance.submit("/Users/neo/app.py explain this file")
    assert sent(instance) == ["/Users/neo/app.py explain this file"]


def test_a_refused_command_returns_to_the_composer():
    instance = ready_app()
    instance.submit("/compres the long history")
    answer(instance, "slash.exec", error={"code": 5, "message": "unknown command"})
    assert instance.draft.text == "/compres the long history"


def test_a_skill_refused_mid_turn_returns_to_the_composer():
    instance = ready_app()
    instance.state.begin("working")
    instance.submit("/work fix the leak")
    answer(instance, "slash.exec", error={"code": 4018, "message": "skill"})
    answer(instance, "command.dispatch", {"type": "skill", "message": "SKILL BODY"})
    assert instance.draft.text == "/work fix the leak"


def test_a_refused_command_never_overwrites_a_newer_draft():
    instance = ready_app()
    instance.submit("/compres")
    instance.draft = Draft("newer", 5)
    answer(instance, "slash.exec", error={"code": 5, "message": "unknown command"})
    assert instance.draft.text == "newer"


# --- the model sheet and the effort ring --------------------------------------------------------


def test_a_typed_expensive_model_can_be_confirmed():
    instance = ready_app()
    instance.submit("/model pricey")
    answer(instance, "config.set", {"confirm_required": True, "confirm_message": "Costly?"})
    assert instance.state.sheet.confirming
    build(instance)
    instance.input(Key(name="enter"))
    method, params, _ = instance.backend.requests[-1]
    assert method == "config.set"
    assert params["value"] == "pricey" and params["confirm_expensive_model"] is True


def test_filtering_while_confirming_starts_a_new_choice():
    instance = app()
    ready(instance)
    instance.state.open_sheet()
    instance.state.sheet.chosen, instance.state.sheet.confirming = "pricey", True
    instance.input(Key(name="x", text="x"))
    assert not instance.state.sheet.confirming


def test_the_effort_ring_leaves_an_open_sheet_alone():
    instance = ready_app()
    instance.state.open_sheet()
    instance.cycle_effort()
    answer(instance, "config.set", {})
    assert instance.state.sheet


# --- a turn's own numbers -----------------------------------------------------------------------


def test_a_turn_hermes_starts_itself_is_timed_from_its_own_start():
    state = Conversation()
    state.begin("a")
    state.event("message.complete", {"text": "Done."})
    state.turn_started -= 3000
    state.event("message.start", {})
    state.event("message.complete", {"text": "Done."})
    assert state.rows[-1].kind == "delivered" and state.rows[-1].duration < 60
    # The same words in a new turn are a new reply, not a repeat of the last one.
    assert [row.text for row in state.rows if row.kind == "assistant"] == ["Done.", "Done."]


def test_message_start_does_not_restart_the_clock_of_a_turn_you_began():
    state = Conversation()
    state.begin("a")
    state.turn_started -= 30
    state.event("message.start", {})
    state.event("message.complete", {"text": "ok"})
    assert state.rows[-1].duration >= 30


def test_finished_errands_leave_with_their_turn_but_open_ones_stay():
    state = Conversation()
    state.begin("a")
    state.event("todo.updated", {"revision": 1, "todos": [{"content": "x", "status": "completed"}]})
    state.event("message.complete", {"text": "ok"})
    state.begin("b")
    assert not state.todos
    state.event("todo.updated", {"revision": 2, "todos": [{"content": "y", "status": "pending"}]})
    state.event("message.complete", {"text": "ok"})
    state.begin("c")
    assert [item["content"] for item in state.todos] == ["y"]


def test_a_turn_counts_only_its_own_tokens():
    state = Conversation()
    state.begin("a")
    state.event("message.complete", {"text": "1", "usage": {"total": 100000}})
    state.clear()  # Hermes's running total carries on
    state.begin("b")
    state.event("session.usage", {"usage": {"total": 100200}})
    state.event("message.complete", {"text": "2", "usage": {"total": 100500}})
    assert state.rows[-1].text.endswith("· 500 tokens")


def test_a_resumed_sessions_first_turn_does_not_claim_its_whole_history():
    state = Conversation()
    state.restore([], {})
    state.begin("a")
    state.event("message.complete", {"text": "1", "usage": {"total": 100000}})
    assert "tokens" not in state.rows[-1].text


def test_the_writing_pace_is_hermes_measurement():
    state = Conversation()
    state.begin("a")
    state.turn_started -= 10
    state.event("message.complete", {"text": "1", "usage": {"total": 5000, "avg_tps": 41.6}})
    assert state.rows[-1].text == "delivered · 10.0s · 5.0K tokens · 42 tok/s"


def test_cost_reads_the_field_hermes_sends():
    state = Conversation()
    state.usage = {"cost_usd": 0.125, "total": 900}
    assert state.cost() == "$0.125 · 900 tokens"


# --- search and reconnect -------------------------------------------------------------------------


class Surface:
    def __init__(self):
        self.calls = []

    def render(self, tree):
        self.nodes = View.build(tree).nodes()
        self.calls.append("render")

    def reveal(self, node, at="nearest"):
        assert node in self.nodes and at in ("start", "end", "nearest")  # Tern refuses others
        self.calls.append(node)

    def focus(self, node):
        pass


def test_find_scrolls_to_each_match_once_it_is_drawn():
    instance = ready_app()
    for text in ("needle one", "other", "needle two"):
        instance.state.add("user", text)
        instance.state.add("assistant", "reply")
    instance.surface = Surface()
    instance.run_command("/find needle")
    instance.render()
    instance.render()
    instance.local_action("find-next")
    instance.render()
    first, _, _, _, second, _ = instance.state.rows
    assert instance.surface.calls == [
        "render",
        f"main.canvas.{first.key}.{first.key}",
        "render",
        "render",
        f"main.canvas.{second.key}.{second.key}",
    ]


@pytest.mark.parametrize("resume", ["wanted", None])
def test_reconnect_after_a_failed_first_launch_tries_the_launch_again(monkeypatch, resume):
    from test_app import FakeBackend

    instance = app()
    instance.resume = resume
    instance.fail("could not connect")
    monkeypatch.setattr("hermes_for_tern.app.Backend", lambda *args: FakeBackend())
    instance.reconnect()
    assert not instance.state.failed
    instance.request("client.capabilities", {})
    answer(instance, "client.capabilities", {})
    method, params, _ = instance.backend.requests[-1]
    assert method == ("session.resume" if resume else "session.create")
    if resume:
        assert params["session_id"] == "wanted"


def test_reconnect_still_refuses_to_replace_a_live_session_it_cannot_resume():
    instance = ready_app()
    instance.state.stored_session_id = None
    instance.state.add("user", "hello")
    instance.fail("gone")
    instance.reconnect()
    assert instance.state.failed and "no stored session" in instance.state.rows[-1].text


def test_the_sheet_names_a_typed_model_it_does_not_list_while_asking_about_it():
    instance = ready_app()
    instance.state.models = CATALOG
    instance.submit("/model pricey")
    answer(instance, "config.set", {"confirm_required": True, "confirm_message": "Costly?"})
    # The cursor must sit on what Enter will switch to, never on some other model.
    assert sheet_cursor(instance.state) == "pricey"
    assert [row["label"] for row in sheet_rows(instance.state)] == ["pricey"]
    build(instance)
    instance.input(Key(name="x", text="x"))
    assert "pricey" not in [row["id"] for row in sheet_rows(instance.state)]
