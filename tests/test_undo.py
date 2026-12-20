"""Taking back the last turn, and then looking at and restoring the files it changed."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_app import answer, ready_app, type_text
from tern_sdk import Key
from tern_sdk.reconcile import View

from hermes_for_tern.editor import Draft
from hermes_for_tern.messages import ImageRef, Message
from hermes_for_tern.state import Question
from hermes_for_tern.undo_views import DIFF_LIMIT
from hermes_for_tern.views import view

IMAGE = ImageRef("a" * 64, "shot.png", "image/png", 10, 10, 100)
HINT = {"files": ["a.txt", "b.txt"], "text": ""}
CHECKPOINTS = [
    {"hash": "c" * 40, "timestamp": "2026-12-20T12:05:00+00:00", "message": "before patch"},
    {"hash": "b" * 40, "timestamp": "2026-12-20T12:00:01+00:00", "message": "before write_file"},
    {"hash": "a" * 40, "timestamp": "2026-12-20T11:00:00+00:00", "message": "before write_file"},
]
UNDONE_AT = 1797768000.4  # 2026-12-20T12:00:00.4Z


def nodes(instance):
    noop = lambda *_: None  # noqa: E731
    return View.build(
        view(
            instance.state,
            instance.draft,
            Draft(),
            Path("/p"),
            *[noop] * 5,
            unqueue=noop,
            action=noop,
            copy=noop,
        )
    ).nodes()


def texts(instance, start=""):
    return " ".join(
        f"{node.wire()['p'].get('text', '')} {node.wire()['p'].get('head', '')}"
        for key, node in nodes(instance).items()
        if key.startswith(start)
    )


def notices(instance):
    return [row.text for row in instance.state.rows if row.kind == "notice"]


def after_a_turn(text="fix it", images=()):
    """A session with one earlier turn, and a finished turn that edited files."""
    instance = ready_app()
    state = instance.state
    state.add("user", "earlier")
    state.add("assistant", "earlier reply")
    state.add("delivered", "1s", duration=1.0)
    state.add("user", text, images=images)
    state.recall = Message(text, images)
    state.last_message, state.last_prompt = Message(text, images), text
    state.add("tool", name="write_file")
    state.add("assistant", "done")
    state.add("delivered", "1s", duration=1.0)
    return instance


def undone(result=None, **kwargs):
    instance = after_a_turn(**kwargs)
    instance.submit("/undo")
    answer(instance, "session.undo", {"removed": 3, "undone_at": UNDONE_AT, **(result or {})})
    return instance


def reviewing(result=None):
    instance = undone({"checkpoints": True, "undo_hint": HINT})
    instance.local_action("review-files")
    answer(instance, "rollback.list", {"enabled": True, "checkpoints": CHECKPOINTS})
    instance.local_action("file-diff " + "b" * 40)
    answer(
        instance,
        "rollback.diff",
        {
            "stat": " a.txt | 2 +-",
            "diff": "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n",
            **(result or {}),
        },
    )
    return instance


def test_undo_returns_the_prompt_and_its_images_to_an_empty_composer():
    instance = undone(images=(IMAGE,))
    assert instance.backend.requests[-1][:2] == ("session.undo", {"session_id": "live"})
    assert instance.draft.text == "fix it" and instance.state.draft_images == (IMAGE,)
    assert [row.kind for row in instance.state.rows] == ["user", "assistant", "delivered", "undone"]
    assert "Files were not changed" in instance.state.rows[-1].text


def test_undo_twice_reaches_the_turn_before():
    instance = undone()
    instance.draft = Draft()
    instance.submit("/undo")
    answer(instance, "session.undo", {"removed": 2})
    assert instance.draft.text == "earlier"
    assert [row.kind for row in instance.state.rows] == ["undone"]


def test_a_draft_started_meanwhile_is_kept_and_the_prompt_is_one_up_away():
    instance = after_a_turn()
    instance.submit("/undo")
    type_text(instance, "new")
    answer(instance, "session.undo", {"removed": 3})
    assert instance.draft.text == "new" and instance.state.recall.text == "fix it"
    assert "press ↑" in instance.state.rows[-1].text


def test_text_sent_into_the_undone_turn_comes_back_too():
    instance = after_a_turn()
    instance.state.add("steer", "use pytest")
    instance.submit("/undo")
    answer(instance, "session.undo", {"removed": 3})
    assert instance.draft.text == "fix it\n\nuse pytest"


@pytest.mark.parametrize("message", ["session_changed", "revision_conflict", "stale_generation"])
def test_undo_is_refused_when_the_session_changed_elsewhere(message):
    instance = after_a_turn()
    before = [row.key for row in instance.state.rows]
    instance.submit("/undo")
    answer(instance, "session.undo", error={"code": 4001, "message": message})
    assert [row.key for row in instance.state.rows][: len(before)] == before
    assert instance.draft.text == ""
    assert "nothing was undone" in notices(instance)[-1] and "/reconnect" in notices(instance)[-1]


@pytest.mark.parametrize(
    ("error", "says"),
    [
        ({"code": -32601, "message": "unknown method"}, "cannot undo from here"),
        ({"code": 4009, "message": "session_busy"}, "still working"),
        ({"code": 5008, "message": "undo: disk full"}, "disk full"),
    ],
)
def test_other_refusals_change_nothing(error, says):
    instance = after_a_turn()
    count = len(instance.state.rows)
    instance.submit("/undo")
    answer(instance, "session.undo", error=error)
    assert len(instance.state.rows) == count + 1 and says in notices(instance)[-1]


def test_an_undo_without_an_answer_is_never_claimed_or_repeated():
    instance = after_a_turn()
    instance.submit("/undo")
    count = len(instance.backend.requests)
    instance.pending = [(method, future, 0.0) for method, future, _ in instance.pending]
    instance.check_requests()
    assert "may or may not" in notices(instance)[-1]
    assert len(instance.backend.requests) == count and instance.draft.text == ""


def test_undo_is_refused_while_hermes_works_or_a_draft_is_open():
    def blocked(change):
        instance = after_a_turn()
        change(instance)
        instance.local_action("undo")
        assert "session.undo" not in [method for method, *_ in instance.backend.requests]
        assert notices(instance)

    blocked(lambda i: setattr(i.state, "busy", True))
    blocked(lambda i: setattr(i, "draft", Draft("half a thought", 3)))
    blocked(lambda i: setattr(i.state, "draft_images", (IMAGE,)))
    blocked(lambda i: i.state.queued.append(Message("next")))
    blocked(lambda i: setattr(i.state, "held_message", Message("held")))
    blocked(lambda i: i.state.questions.update(q=Question("q", "approval", {})))
    blocked(lambda i: i.state.rows.clear())


def test_undo_takes_one_turn_at_a_time():
    instance = after_a_turn()
    instance.submit("/undo 3")
    assert not instance.backend.requests and "one turn at a time" in notices(instance)[-1]


def test_nothing_is_sent_and_no_second_undo_starts_while_one_runs():
    instance = after_a_turn()
    instance.submit("/undo")
    instance.local_action("undo")
    type_text(instance, "go")
    instance.submit()
    assert [method for method, *_ in instance.backend.requests].count("session.undo") == 1
    assert "prompt.submit" not in [method for method, *_ in instance.backend.requests]
    assert instance.draft.text == "go"


def test_the_undo_button_sits_on_the_latest_finished_turn_only():
    instance = after_a_turn()
    assert len([key for key in nodes(instance) if key.endswith("-signed.undo")]) == 1
    instance.state.busy = True
    assert not [key for key in nodes(instance) if key.endswith("-signed.undo")]


def test_changed_files_are_named_and_can_be_reviewed():
    instance = undone({"checkpoints": True, "undo_hint": HINT})
    assert "a.txt, b.txt" in instance.state.rows[-1].text
    assert [key for key in nodes(instance) if key.endswith(".review")]


def test_the_review_is_withdrawn_once_a_new_turn_starts():
    # Hermes would take that new turn back along with the files.
    instance = reviewing()
    instance.state.add("user", "next")
    assert not [key for key in nodes(instance) if key.endswith(".review")]
    instance.local_action("review-files")
    instance.local_action("restore-files")
    assert "rollback.restore" not in [method for method, *_ in instance.backend.requests]


def test_checkpoints_off_explains_how_to_turn_them_on():
    instance = undone({"checkpoints": False})
    assert "checkpoints" in instance.state.rows[-1].text and "enabled: true" in instance.state.rows[-1].text


def test_checkpoints_are_not_mentioned_when_the_turn_wrote_no_files():
    instance = after_a_turn()
    instance.state.rows = [row for row in instance.state.rows if row.kind != "tool"]
    instance.submit("/undo")
    answer(instance, "session.undo", {"removed": 2, "checkpoints": False})
    assert "enabled: true" not in instance.state.rows[-1].text


def test_the_list_starts_on_the_first_checkpoint_of_the_undone_turn():
    instance = undone({"checkpoints": True, "undo_hint": HINT})
    instance.local_action("review-files")
    assert "Asking Hermes" in texts(instance, "dock.files")
    answer(instance, "rollback.list", {"enabled": True, "checkpoints": CHECKPOINTS})
    assert instance.state.review.cursor == 1
    instance.input(Key(name="up"))
    instance.input(Key(name="enter"))
    assert instance.backend.requests[-1][:2] == (
        "rollback.diff",
        {"session_id": "live", "hash": "c" * 40},
    )


def test_restore_is_only_offered_after_its_diff_was_shown():
    instance = undone({"checkpoints": True, "undo_hint": HINT})
    instance.local_action("review-files")
    answer(instance, "rollback.list", {"enabled": True, "checkpoints": CHECKPOINTS})
    instance.local_action("restore-files")
    assert "dock.files.actions.restore" not in nodes(instance)
    instance.local_action("file-diff " + "b" * 40)
    instance.local_action("restore-files")
    assert "dock.files.actions.restore" not in nodes(instance)
    assert "rollback.restore" not in [method for method, *_ in instance.backend.requests]
    answer(instance, "rollback.diff", {"stat": "a.txt | 1 +", "diff": "+b"})
    assert "dock.files.actions.restore" in nodes(instance)


def test_restore_keeps_hand_edits_and_names_one_checkpoint():
    instance = reviewing()
    instance.local_action("restore-files")
    instance.local_action("restore-files")
    sent = [params for method, params, _ in instance.backend.requests if method == "rollback.restore"]
    assert sent == [{"session_id": "live", "hash": "b" * 40}]


def test_enter_never_restores():
    instance = reviewing()
    instance.input(Key(name="enter"))
    assert "rollback.restore" not in [method for method, *_ in instance.backend.requests]


def test_nothing_changed_offers_no_restore():
    instance = reviewing({"stat": "", "diff": ""})
    assert "dock.files.actions.restore" not in nodes(instance)
    assert "Nothing has changed" in texts(instance, "dock.files")


def test_a_cut_diff_says_so():
    assert "only the beginning" in texts(reviewing({"diff": "+" * DIFF_LIMIT}), "dock.files")
    assert "only the beginning" not in texts(reviewing(), "dock.files")


def test_restore_names_files_it_skipped():
    instance = reviewing()
    instance.local_action("restore-files")
    answer(
        instance,
        "rollback.restore",
        {
            "success": True,
            "restored_files": ["a.txt"],
            "skipped_user_edits": ["b.txt"],
            "skipped_oversize": ["big.bin"],
            "failed_deletes": ["c.txt"],
            "history_removed": 0,
        },
    )
    said = notices(instance)[-1]
    assert "Restored a.txt" in said and "b.txt" in said and "big.bin" in said and "c.txt" in said
    assert instance.state.sheet is None


def test_restoring_nothing_is_not_called_a_restore():
    instance = reviewing()
    instance.local_action("restore-files")
    answer(instance, "rollback.restore", {"success": True, "skipped_user_edits": ["b.txt"]})
    assert "No files were restored" in notices(instance)[-1] and "b.txt" in notices(instance)[-1]


def test_a_failed_restore_says_why():
    instance = reviewing()
    instance.local_action("restore-files")
    answer(instance, "rollback.restore", {"success": False, "error": "store locked"})
    assert "store locked" in notices(instance)[-1] and "Restored" not in notices(instance)[-1]


def test_history_a_restore_also_removed_is_reported():
    instance = reviewing()
    instance.local_action("restore-files")
    answer(
        instance,
        "rollback.restore",
        {"success": True, "restored_files": ["a.txt"], "history_removed": 2},
    )
    assert "/reconnect" in notices(instance)[-1]


def test_an_unconfirmed_restore_is_not_claimed():
    instance = reviewing()
    instance.local_action("restore-files")
    instance.pending = [(method, future, 0.0) for method, future, _ in instance.pending]
    instance.check_requests()
    assert "may or may not" in notices(instance)[-1] and instance.state.sheet is None


@pytest.mark.parametrize("method", ["rollback.list", "rollback.diff"])
def test_an_unreadable_checkpoint_closes_the_sheet_with_a_notice(method):
    instance = undone({"checkpoints": True, "undo_hint": HINT})
    instance.local_action("review-files")
    if method == "rollback.diff":
        answer(instance, "rollback.list", {"enabled": True, "checkpoints": CHECKPOINTS})
        instance.local_action("file-diff " + "b" * 40)
    answer(instance, method, error={"code": 5, "message": "boom"})
    assert instance.state.sheet is None and "boom" in notices(instance)[-1]


def test_typing_closes_the_review_and_is_kept():
    instance = reviewing()
    instance.draft = Draft()
    instance.input(Key(name="h", text="h"))
    assert instance.state.sheet is None and instance.draft.text == "h"


def test_each_changed_file_is_named_above_its_changes():
    diff = "".join(
        f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-a\n+b\n"
        for name in ("a.txt", "dir/my file.txt")
    )
    said = texts(reviewing({"diff": diff}), "dock.files.path")
    assert "a.txt" in said and "dir/my file.txt" in said


def test_a_failed_turn_is_not_sent_again_while_it_is_being_undone():
    instance = after_a_turn()
    instance.state.add("error", "failed", retryable=True)
    assert instance.state.can_retry
    instance.submit("/undo")
    instance.retry()
    assert "prompt.submit" not in [method for method, *_ in instance.backend.requests]


def test_a_late_diff_of_another_checkpoint_never_unlocks_restore():
    instance = undone({"checkpoints": True, "undo_hint": HINT})
    instance.local_action("review-files")
    answer(instance, "rollback.list", {"enabled": True, "checkpoints": CHECKPOINTS})
    instance.local_action("file-diff " + "a" * 40)
    late = instance.backend.requests[-1][2]
    instance.local_action("review-files")
    answer(instance, "rollback.list", {"enabled": True, "checkpoints": CHECKPOINTS})
    instance.local_action("file-diff " + "b" * 40)
    late.set_result({"stat": "a.txt | 1 +", "diff": "+old"})
    instance.check_requests()
    instance.local_action("restore-files")
    assert "dock.files.actions.restore" not in nodes(instance)
    assert "rollback.restore" not in [method for method, *_ in instance.backend.requests]


def test_undo_after_a_message_hermes_refused_takes_back_the_turn_hermes_has():
    instance = after_a_turn()
    type_text(instance, "refused")
    instance.submit()
    answer(instance, "prompt.submit", error={"code": 4009, "message": "no"})
    assert instance.draft.text == "refused"
    instance.draft = Draft()
    instance.submit("/undo")
    answer(instance, "session.undo", {"removed": 3})
    assert instance.draft.text == "fix it"
    assert [row.text for row in instance.state.rows if row.kind == "user"] == ["earlier"]


def test_undo_after_images_that_never_arrived_takes_back_the_turn_hermes_has():
    instance = after_a_turn()
    instance.state.begin("look")
    instance.delivery = SimpleNamespace(
        tick=lambda: None,
        done=True,
        accepted=False,
        tainted=False,
        error="no",
        message=Message("look", (IMAGE,)),
    )
    instance.poll_images()
    assert instance.state.last_turn()[0].text == "fix it"
