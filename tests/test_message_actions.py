"""Copy a reply, and bring back the last prompt."""

import sys
from pathlib import Path

import pytest
from test_app import answer, ready_app
from tern_sdk import Key
from tern_sdk.reconcile import View

from hermes_for_tern import clipboard
from hermes_for_tern.editor import Draft
from hermes_for_tern.messages import ImageRef, Message
from hermes_for_tern.state import Question
from hermes_for_tern.views import view

IMAGE = ImageRef("a" * 64, "shot.png", "image/png", 1, 1, 1)
UP, DOWN = Key(name="up"), Key(name="down")


def replied():
    """A finished turn: something said, a tool, then the reply."""
    instance = ready_app()
    instance.state.begin("fix it")
    instance.state.add("assistant", "Looking first.")
    instance.state.add("tool", "lots of output", name="terminal")
    instance.state.add("assistant", "## Fixed\n\n`x = 1`")
    instance.state.add("delivered", "delivered · 2s", duration=2.0)
    instance.state.busy = False
    return instance


def nodes(instance):
    noop = lambda *_: None  # noqa: E731
    return View.build(
        view(instance.state, instance.draft, Draft(), Path("/p"), *[noop] * 5, unqueue=noop, copy=noop)
    ).nodes()


def copied(instance, key):
    instance.copy_reply(key)
    next(future for method, future, _ in instance.pending if method == "local.copy").result(timeout=5)
    instance.check_requests()


def buttons(instance):
    return [key for key in nodes(instance) if key.endswith(".copy")]


def test_copy_takes_the_replys_markdown_not_its_tools(monkeypatch):
    taken = []
    monkeypatch.setattr("hermes_for_tern.message_app.copy_text", lambda text: taken.append(text) or True)
    instance = replied()
    assert len(buttons(instance)) == 1
    copied(instance, instance.state.rows[-1].key)
    assert taken == ["## Fixed\n\n`x = 1`"]
    assert instance.state.copied == instance.state.rows[-1].key
    assert not [row for row in instance.state.rows if row.kind == "notice"]
    instance.state.pace(instance.state.copied_at + 10)
    assert instance.state.copied is None


def test_each_reply_is_copied_by_its_own_button(monkeypatch):
    taken = []
    monkeypatch.setattr("hermes_for_tern.message_app.copy_text", lambda text: taken.append(text) or True)
    instance = replied()
    first = instance.state.rows[-1].key
    instance.state.begin("again")
    instance.state.add("assistant", "Second reply")
    instance.state.add("delivered", "delivered · 1s", duration=1.0)
    instance.state.busy = False
    assert len(buttons(instance)) == 2
    copied(instance, first)
    assert taken == ["## Fixed\n\n`x = 1`"]


def test_copying_leaves_the_composer_ready_to_type(monkeypatch):
    monkeypatch.setattr("hermes_for_tern.message_app.copy_text", lambda text: True)
    instance, focused = replied(), []
    instance.surface = type("Surface", (), {"focus": lambda _, key: focused.append(key)})()
    copied(instance, instance.state.rows[-1].key)
    assert focused == ["dock.composer"]


def test_a_turn_without_a_reply_has_nothing_to_copy():
    instance = replied()
    instance.state.begin("again")
    instance.state.add("tool", "output", name="terminal")
    last = instance.state.add("delivered", "delivered · 1s", duration=1.0)
    instance.state.busy = False
    assert len(buttons(instance)) == 1
    instance.copy_reply(last.key)
    assert not instance.pending


def test_copy_says_so_when_no_clipboard_tool_exists(monkeypatch):
    for name in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(clipboard.shutil, "which", lambda _: None)
    instance = replied()
    copied(instance, instance.state.rows[-1].key)
    assert "Select the text" in instance.state.rows[-1].text
    assert instance.state.copied is None


def test_copy_never_fills_a_remote_machines_clipboard(monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "1")
    monkeypatch.setattr(clipboard.subprocess, "run", lambda *_, **__: pytest.fail("ran a tool"))
    assert clipboard.copy_text("x") is False


def test_a_stuck_clipboard_tool_is_given_up_on(monkeypatch):
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.setattr(clipboard, "commands", lambda: [[sys.executable, "-c", "import time; time.sleep(9)"]])
    monkeypatch.setattr(clipboard, "LIMIT", 0.2)
    assert clipboard.copy_text("x") is False


def test_the_text_reaches_the_tool_as_utf8(monkeypatch, tmp_path):
    for name in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT"):
        monkeypatch.delenv(name, raising=False)
    out = tmp_path / "out"
    script = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"
    monkeypatch.setattr(clipboard, "commands", lambda: [[sys.executable, "-c", script, str(out)]])
    assert clipboard.copy_text("café 🌊\n") is True
    assert out.read_text(encoding="utf-8") == "café 🌊\n"


def test_up_in_an_empty_composer_restores_the_last_prompt():
    instance = ready_app()
    instance.state.recall = Message("look at this", (IMAGE,))
    instance.input(UP)
    assert (instance.draft.text, instance.draft.cursor) == ("look at this", 12)
    assert instance.state.draft_images == (IMAGE,)


def test_a_sent_prompt_is_the_one_up_brings_back():
    instance = ready_app()
    instance.submit("first")
    instance.input(UP)
    assert instance.draft.text == "first"


def test_up_brings_back_a_command_as_it_was_typed():
    instance = ready_app()
    instance.submit("/plan the move")
    answer(instance, "slash.exec", {"type": "skill", "message": "A long expanded skill text"})
    instance.input(UP)
    assert instance.draft.text == "/plan the move"


def test_up_after_resuming_brings_back_the_sessions_last_message():
    instance = ready_app()
    instance.state.restore(
        [
            {"role": "user", "text": "one"},
            {"role": "user", "text": "two"},
            {"role": "assistant", "text": "ok"},
        ],
        {},
    )
    instance.input(UP)
    assert instance.draft.text == "two"


def test_up_with_nothing_sent_or_an_image_waiting_changes_nothing():
    instance = ready_app()
    instance.input(UP)
    assert instance.draft.text == ""
    instance.state.recall = Message("old")
    instance.state.draft_images = (IMAGE,)
    instance.input(UP)
    assert instance.draft.text == "" and instance.state.draft_images == (IMAGE,)


def test_up_in_a_started_draft_moves_the_cursor_and_keeps_the_text():
    instance = ready_app()
    instance.state.recall = Message("old")
    instance.draft = Draft("first line\nab\nthird", 19)  # after "third"
    places = []
    for key in (UP, UP, UP, DOWN, DOWN, DOWN):
        instance.input(key)
        places.append(instance.draft.cursor)
    assert places == [13, 2, 0, 11, 14, 19]
    assert instance.draft.text == "first line\nab\nthird"


def test_up_still_moves_through_an_open_list_or_sheet():
    instance = ready_app()
    instance.state.recall = Message("old")
    instance.input(Key(name="/", text="/"))
    instance.input(UP)
    assert instance.draft.text == "/" and instance.state.slash.cursor > 0
    instance.draft = Draft()
    instance.state.models = {"providers": [{"slug": "n", "models": ["a", "b"], "authenticated": True}]}
    instance.state.open_sheet("model")
    instance.input(UP)
    assert instance.draft.text == ""


@pytest.mark.parametrize("method", ["approval", "sudo", "clarify"])
def test_up_leaves_a_waiting_question_alone(method):
    instance = ready_app()
    instance.state.recall = Message("old")
    instance.state.questions["q"] = Question("q", method, {"choices": ["once", "deny"], "questions": [{}]})
    instance.input(UP)
    assert instance.draft.text == instance.secret.text == instance.answer_draft.text == ""
