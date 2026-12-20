"""The chat look: who speaks where, what folds when a turn ends, the message box and the lettering."""

import re
from pathlib import Path

from tern_sdk.reconcile import View

from hermes_for_tern.design import ASSETS, CSS
from hermes_for_tern.editor import Draft
from hermes_for_tern.lettering import WORDS, letter
from hermes_for_tern.state import Conversation, Question
from hermes_for_tern.views import arrange, row_id, view


def noop(*_):
    pass


def build(state, draft=None, assets=None, **handlers):
    return View.build(
        view(
            state,
            draft or Draft(),
            Draft(),
            Path("/work/tern"),
            noop,
            noop,
            noop,
            noop,
            noop,
            assets=assets,
            **handlers,
        )
    ).nodes()


def prop(nodes, key, name):
    return nodes[key].wire()["p"].get(name)


def tool(state, tid, name="terminal", error=False):
    state.event("tool.start", {"tool_id": tid, "name": name, "args": {"command": "ls"}})
    result = {"output": "ok", "exit_code": 1 if error else 0}
    state.event("tool.complete", {"tool_id": tid, "name": name, "result": result, "duration_s": 0.2})


def turn(state, *, finish=True):
    state.begin("fix it")
    state.event("message.start", {})
    state.event("message.delta", {"text": "Looking first."})
    tool(state, "a")
    state.event("message.delta", {"text": "Now the fix."})
    tool(state, "b")
    if finish:
        state.event("message.complete", {"text": "Fixed."})
        state.settle()


def texts(rows):
    return [row.text if row.kind == "assistant" else row.kind for row in rows]


# --- folding ------------------------------------------------------------------------------------


def test_steps_stay_open_and_in_order_while_the_turn_runs():
    state = Conversation()
    turn(state, finish=False)
    parts = arrange(state.rows, live=True)
    assert [part.steps for part in parts] == [False, False, True, False, True]
    assert not any(part.folds for part in parts)


def test_a_finished_turn_folds_everything_between_its_first_and_last_step():
    state = Conversation()
    turn(state)
    parts = arrange(state.rows, live=False)
    folded = [part for part in parts if part.folds]
    assert len(folded) == 1
    assert texts(folded[0].rows) == ["tool", "Now the fix.", "tool"]
    shown = [row for part in parts if not part.folds for row in part.rows]
    assert texts(shown) == ["user", "Looking first.", "Fixed.", "delivered"]


def test_the_last_reply_is_never_folded_away_even_with_a_step_after_it():
    state = Conversation()
    state.begin("go")
    tool(state, "a")
    state.event("message.delta", {"text": "The answer."})
    tool(state, "b")
    state.event("message.complete", {"text": ""})
    state.settle()
    parts = arrange(state.rows, live=False)
    assert "The answer." in texts(row for part in parts if not part.folds for row in part.rows)


def test_a_turn_hermes_starts_itself_does_not_fold_the_reply_before_it():
    state = Conversation()
    turn(state)
    state.event("message.start", {})
    tool(state, "c")
    state.event("message.complete", {"text": "Also done."})
    state.settle()
    parts = arrange(state.rows, live=False)
    assert sum(part.folds for part in parts) == 2
    shown = texts(row for part in parts if not part.folds for row in part.rows)
    assert "Fixed." in shown and "Also done." in shown


def test_errors_notices_and_command_answers_are_never_folded():
    state = Conversation()
    state.begin("go")
    tool(state, "a")
    state.add("notice", "Heads up")
    state.add("command", "answer", name="/usage")
    tool(state, "b")
    state.event("message.complete", {"text": "Done."})
    state.settle()
    shown = texts(row for part in arrange(state.rows, live=False) if not part.folds for row in part.rows)
    assert "notice" in shown and "command" in shown


def test_the_fold_says_how_long_and_how_many_steps_and_opens():
    state = Conversation()
    turn(state)
    next(row for row in state.rows if row.kind == "delivered").duration = 23
    nodes = build(state)
    [fold] = [key for key, node in nodes.items() if node.wire().get("p", {}).get("role") == "steps-done"]
    assert "".join(span["t"] for span in prop(nodes, fold, "head")) == "Worked for 23s · 2 steps"
    assert prop(nodes, fold, "collapsed") is True
    state.unfolded.add(next(row.key for row in state.rows if row.kind == "tool"))
    assert prop(build(state), fold, "collapsed") is False


def test_a_row_inside_a_fold_is_found_at_its_own_node():
    state = Conversation()
    turn(state)
    for row in state.rows:
        row.shown = None
    nodes = build(state)
    for row in state.rows:
        if row.kind != "delivered":
            assert row_id(state, row.key) in nodes


# --- who is speaking ----------------------------------------------------------------------------


def test_hermes_is_named_once_per_turn_and_only_when_it_speaks():
    state = Conversation()
    state.add("notice", "Session resumed")
    nodes = build(state)
    assert not [key for key in nodes if key.endswith(".speaker")]
    turn(state)
    nodes = build(state)
    assert len([key for key in nodes if key.endswith(".speaker")]) == 1


def test_the_working_line_sits_in_the_reply_not_above_the_message_box():
    state = Conversation()
    state.ready = True
    state.begin("go")
    nodes = build(state)
    assert "main.canvas.r1.working" in nodes and "main.canvas.r1.speaker" in nodes
    assert "dock.working" not in nodes


def test_delivered_is_one_short_line_with_the_numbers_on_hover():
    state = Conversation()
    state.begin("go")
    state.event("message.complete", {"text": "ok", "usage": {"total": 1200, "avg_tps": 40}})
    state.settle()
    row = next(row for row in state.rows if row.kind == "delivered")
    row.duration = 23
    node = next(
        node.wire()["p"]
        for node in build(state).values()
        if node.wire().get("p", {}).get("role") == "delivered"
    )
    assert node["text"] == "Delivered in 23s"
    assert "tok" in node["title"]


# --- permission ---------------------------------------------------------------------------------


def test_permission_asks_in_plain_words():
    state = Conversation()
    state.begin("push")
    state.questions["q"] = Question("q", "approval", {"command": "git push", "choices": ["once", "deny"]})
    card = next(
        node.wire()["p"]
        for node in build(state).values()
        if node.wire().get("p", {}).get("role") == "approval"
    )
    assert "Allow Hermes to run this command?" in str(card["head"])


# --- the message box ----------------------------------------------------------------------------


def test_the_message_box_carries_model_effort_context_and_one_round_key():
    state = Conversation()
    state.ready = True
    state.effort = "high"
    state.info["model"] = "hermes-4-405b"
    state.usage = {"context_percent": 22}
    pressed = []
    nodes = build(
        state,
        Draft("hi"),
        model=pressed.append,
        effort=lambda: pressed.append("effort"),
        action=pressed.append,
        submit=lambda: pressed.append("send"),
    )
    assert prop(nodes, "dock.bar.model.label", "text") == "hermes-4-405b"
    assert prop(nodes, "dock.bar.effort.label", "text") == "High effort"
    assert prop(nodes, "dock.bar.fuel", "text") == "22% context"
    for key in ("attach", "model", "effort", "action"):
        nodes[f"dock.bar.{key}"].handlers["action:click"](None)
    assert pressed == ["image-path", "open", "effort", "send"]


def test_the_round_key_stops_while_hermes_works_and_send_is_off_without_text():
    state = Conversation()
    state.ready = True
    nodes = build(state)
    assert prop(nodes, "dock.bar.action", "role") == "send-off"
    assert not nodes["dock.bar.action"].handlers
    state.begin("go")
    assert prop(build(state), "dock.bar.action", "role") == "stop"


def test_the_line_below_names_the_project_and_what_enter_does():
    state = Conversation()
    state.ready = True
    assert prop(build(state), "dock.meta.project", "text") == "tern"
    assert prop(build(state), "dock.meta.hint", "text") == "Shift+Enter for a new line"
    state.begin("go")
    assert prop(build(state), "dock.meta.hint", "text") == "Enter queues your message"


# --- start screen lettering ---------------------------------------------------------------------


def test_every_fixed_word_on_the_start_screen_can_be_drawn():
    for text, size, weight, ink in WORDS.values():
        svg, width, height = letter(text, size, weight, ink)
        assert svg.startswith(b"<svg") and width > 60 and height >= size
    assert "SIL Open Font License" in ASSETS.joinpath("lettering-OFL.txt").read_text()


def test_lettering_gives_way_to_plain_text_for_letters_it_does_not_have():
    assert letter("Café Größe", 15, 600, "gold")
    assert letter("修正 CI", 15, 600, "gold") is None
    assert letter("", 15, 600, "gold") is None


def test_the_start_screen_draws_its_words_and_keeps_them_readable():
    state = Conversation()
    state.earlier = {"id": "s1", "title": "修正 CI"}
    resumed = []
    assets = {f"word-{name}": f"blob-{name}" for name in WORDS}
    nodes = build(state, assets=assets, resume=resumed.append)
    stage = "layer.stage.welcome"
    assert prop(nodes, f"{stage}.heading", "alt") == "What would you like to work on?"
    assert prop(nodes, f"{stage}.suggestions.explore.title", "blob") == "blob-explore"
    # No drawing for this title: it is written in the pane's own font instead.
    assert prop(nodes, f"{stage}.continue.label", "text") == "Continue “修正 CI”"
    nodes[f"{stage}.continue"].handlers["action:click"](None)
    assert resumed == ["s1"]
    assert prop(build(state), f"{stage}.heading", "text") == "What would you like to work on?"


# --- stylesheet ---------------------------------------------------------------------------------


def test_the_stylesheet_avoids_values_tern_rejects_and_names_only_keyframes_it_defines():
    assert "fit-content" not in CSS and "@font-face" not in CSS
    defined = set(re.findall(r"@keyframes ([\w-]+)", CSS))
    used = set(re.findall(r"animation(?:-name)?:\s*(hft-[\w-]+)", CSS))
    assert used <= defined and defined <= used
    assert CSS.count("{") == CSS.count("}")


def test_the_search_box_shows_the_line_that_matched_not_the_start_of_the_row():
    state = Conversation()
    state.add("user", "first line\nthe needle is here\nlast line")
    state.search_query = "NEEDLE"
    assert prop(build(state), "dock.search.preview", "text") == "the needle is here"
