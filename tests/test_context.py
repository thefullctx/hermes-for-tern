"""What fills the context window: the sheet behind "22% context" and /context."""

from pathlib import Path

import pytest
from test_app import answer, ready_app
from tern_sdk import Key
from tern_sdk.reconcile import View

from hermes_for_tern.context_views import context_rows
from hermes_for_tern.editor import Draft
from hermes_for_tern.gateway_bridge import READ_ONLY_METHODS
from hermes_for_tern.state import Question
from hermes_for_tern.views import view


def category(label, tokens):
    return {"id": label.lower(), "label": label, "tokens": tokens, "color": "red"}


def breakdown(percent=4, *, estimated=False, categories=None):
    if categories is None:
        categories = [category("Tools", 2000), category("Empty", 0), category("Conversation", 6000)]
    return {
        "categories": categories,
        "context_max": 200_000,
        "context_used": percent * 2000,
        "context_percent": percent,
        "context_estimated": estimated,
    }


def nodes(instance):
    noop = lambda *_: None  # noqa: E731
    return View.build(
        view(instance.state, instance.draft, Draft(), Path("/p"), *[noop] * 5, unqueue=noop, model=noop)
    ).nodes()


def drawn(instance):
    """Everything the sheet says, as one text."""
    return " ".join(
        str(node.wire()["p"].get("text", "")) + " " + str(node.wire()["p"].get("head", ""))
        for key, node in nodes(instance).items()
        if key.startswith("dock.context")
    )


def opened(payload=None):
    instance = ready_app()
    instance.submit("/context")
    if payload is not None:
        answer(instance, "session.context_breakdown", payload)
    return instance


def test_slash_context_opens_the_sheet_and_asks_hermes():
    instance = opened()
    assert instance.backend.requests[-1][:2] == ("session.context_breakdown", {"session_id": "live"})
    assert instance.state.sheet.kind == "context" and "Asking Hermes" in drawn(instance)


def test_the_meter_opens_it_too():
    instance = ready_app()
    instance.state.usage = {"context_percent": 22}
    assert nodes(instance)["dock.bar.fuel"].handlers
    instance.model_event("context")
    assert instance.state.sheet.kind == "context"


def test_more_than_a_bare_context_goes_to_hermes():
    instance = ready_app()
    instance.submit("/context all")
    assert instance.backend.requests[-1][0] == "slash.exec" and instance.state.sheet is None


def test_the_context_sheet_lists_the_largest_first():
    instance = opened(breakdown())
    assert [(row["label"], row["share"]) for row in context_rows(instance.state.context)] == [
        ("Conversation", "3%"),
        ("Tools", "1%"),
    ]
    text = drawn(instance)
    assert text.index("Conversation") < text.index("Tools") and "6.0K" in text
    assert "8.0K of 200.0K tokens" in text and "about" not in text


def test_a_small_part_is_not_called_nothing():
    rows = context_rows(breakdown(categories=[category("Memory", 300)]))
    assert rows[0]["share"] == "<1%"


def test_an_unknown_window_shows_no_shares():
    rows = context_rows({**breakdown(), "context_max": 0})
    assert [row["share"] for row in rows] == ["", ""]


def test_an_estimate_is_labelled_about():
    assert "about 8.0K of 200.0K tokens" in drawn(opened(breakdown(estimated=True)))


def test_an_empty_breakdown_says_send_a_message_first():
    instance = opened(breakdown(0, categories=[]))
    assert "Send a message first" in drawn(instance)


@pytest.mark.parametrize(("percent", "offered"), [(79, False), (80, True)])
def test_compress_is_offered_from_eighty_percent(percent, offered):
    instance = opened(breakdown(percent))
    assert ("dock.context.actions.compress" in nodes(instance)) is offered


def test_compress_runs_hermess_own_command_and_closes_the_sheet():
    instance = opened(breakdown(90))
    instance.model_event("compress")
    assert instance.backend.requests[-1][:2] == ("slash.exec", {"session_id": "live", "command": "compress"})
    assert instance.state.sheet is None


@pytest.mark.parametrize("key", ["escape", "enter"])
def test_escape_and_enter_only_close_it(key):
    instance = opened(breakdown(90))
    count = len(instance.backend.requests)
    instance.input(Key(name=key))
    assert instance.state.sheet is None and len(instance.backend.requests) == count


def test_typing_closes_it_and_is_kept():
    instance = opened(breakdown())
    instance.input(Key(name="h", text="h"))
    assert instance.state.sheet is None and instance.draft.text == "h"


def test_a_hermes_without_it_says_so_plainly():
    instance = opened()
    answer(instance, "session.context_breakdown", error={"code": -32601, "message": "unknown method"})
    assert instance.state.sheet is None
    assert [row.kind for row in instance.state.rows] == ["notice"]


@pytest.mark.parametrize("failure", ["error", "late"])
def test_a_failed_reading_closes_the_sheet_with_a_notice(failure):
    instance = opened()
    if failure == "error":
        answer(instance, "session.context_breakdown", error={"code": 5000, "message": "boom"})
    else:
        instance.pending = [(method, future, 0.0) for method, future, _ in instance.pending]
        instance.check_requests()
    assert instance.state.sheet is None
    assert [row.kind for row in instance.state.rows] == ["notice"]


def test_a_late_answer_does_not_reopen_a_closed_sheet():
    instance = opened()
    instance.input(Key(name="escape"))
    answer(instance, "session.context_breakdown", breakdown())
    assert instance.state.sheet is None


def test_opening_it_again_does_not_show_the_old_numbers():
    instance = opened(breakdown())
    instance.model_event("cancel")
    instance.model_event("context")
    assert "Asking Hermes" in drawn(instance)


def test_a_question_keeps_the_keyboard():
    instance = opened(breakdown())
    instance.state.questions["q"] = Question("q", "sudo", {})
    instance.input(Key(name="x", text="x"))
    assert instance.secret.text == "x"


def test_a_slow_reading_does_not_drop_the_gateway():
    assert "session.context_breakdown" in READ_ONLY_METHODS


def test_a_question_takes_the_sheets_place():
    instance = opened(breakdown())
    assert "dock.context" in nodes(instance)
    instance.state.questions["q"] = Question("q", "sudo", {})
    assert "dock.context" not in nodes(instance)


def test_the_start_screen_steps_back_for_it():
    instance = opened(breakdown())
    assert "hft-tucked" in str(nodes(instance)["layer.stage"].wire())


def test_it_can_be_closed_after_hermes_goes_down():
    instance = opened(breakdown())
    instance.state.failed = True
    instance.model_event("cancel")
    assert instance.state.sheet is None
