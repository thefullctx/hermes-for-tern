"""`@` in the composer: pick a file or folder, and insert it the way Hermes reads it back."""

import pytest
from test_app import answer, ready_app, type_text
from tern_sdk import Key, SendEvent

from hermes_for_tern.editor import Draft
from hermes_for_tern.path_views import path_open, path_rows, path_word
from hermes_for_tern.state import Question


def item(text, display, meta=""):
    return {"text": text, "display": display, "meta": meta}


README = item("@file:README.md", "README.md")
DOCS = item("@folder:docs/", "docs/", "dir")


def at(text, cursor=None):
    """The app with this draft, after Hermes has been asked about its `@` word."""
    instance = ready_app()
    instance.draft = Draft(text, len(text) if cursor is None else cursor)
    instance.ask_paths()
    return instance


def offered(instance):
    return [row["name"] for row in path_rows(instance.state, instance.draft)]


def asked(instance):
    return [params["word"] for method, params, _ in instance.backend.requests if method == "complete.path"]


@pytest.mark.parametrize(
    ("text", "cursor", "word"),
    [
        ("see @src/ap", 11, (4, "@src/ap")),
        ("@", 1, (0, "@")),
        ("(@src", 5, (1, "@src")),
        ("a@b.com", 7, None),
        ("me.x+tag@b.com", 14, None),
        ("see @src", 3, None),
        ("see @src/app", 8, None),  # inside a word: moving through it opens nothing
        ("see @src now", 12, None),
        ("@file:`my no", 12, (0, "@file:`my no")),
        ("@file:`my notes.txt` then", 25, None),
        ("@diff", 5, None),  # already complete
        ("@url:https://x.y", 16, None),
    ],
)
def test_path_word(text, cursor, word):
    assert path_word(text, cursor) == word


def test_choosing_a_file_replaces_only_its_word():
    instance = at("compare @RE with it", 11)
    assert asked(instance) == ["@RE"]
    answer(instance, "complete.path", {"items": [README]})
    instance.input(Key(name="tab"))
    assert instance.draft.text == "compare @file:README.md with it"
    assert instance.draft.cursor == len("compare @file:README.md")
    assert not path_open(instance.state, instance.draft)
    instance.draft.undo()
    assert instance.draft.text == "compare @RE with it"


def test_a_bare_at_lists_the_project_and_the_changes():
    instance = at("@")
    assert asked(instance) == ["@./"]
    answer(instance, "complete.path", {"items": [DOCS, README]})
    assert offered(instance) == ["docs/", "README.md", "@diff", "@staged"]


def test_arrows_enter_and_escape_belong_to_the_list():
    instance = at("@")
    answer(instance, "complete.path", {"items": [DOCS, README]})
    instance.input(Key(name="down"))
    instance.input(Key(name="enter"))
    assert instance.draft.text == "@file:README.md"
    assert not instance.state.rows
    instance.input(Key(name="enter"))  # the list is gone, so this one sends
    assert instance.backend.requests[-1][0] == "prompt.submit"

    instance = at("@")
    answer(instance, "complete.path", {"items": [README]})
    instance.input(Key(name="escape"))
    assert instance.draft.text == "@" and not path_open(instance.state, instance.draft)
    type_text(instance, "R")
    assert path_open(instance.state, instance.draft)


def test_terns_own_send_key_picks_too():
    instance = at("@")
    answer(instance, "complete.path", {"items": [README]})
    instance.surface = type("Surface", (), {"id": "s", "focus": lambda *_: None})()
    instance.input(SendEvent(raw={}, ev="send", sf="s", id="dock.composer", text="@"))
    assert instance.draft.text == "@file:README.md"


def test_choosing_a_folder_goes_inside_it_and_shows_its_files():
    instance = at("@do")
    answer(instance, "complete.path", {"items": [DOCS]})
    instance.input(Key(name="enter"))
    assert instance.draft.text == "@folder:docs/"
    assert asked(instance)[-1] == "@docs/"  # "@folder:docs/" would leave its files out
    answer(instance, "complete.path", {"items": [item("@file:docs/design.md", "design.md")]})
    assert offered(instance) == ["docs/", "design.md"]
    instance.input(Key(name="enter"))  # the folder itself
    assert instance.draft.text == "@folder:docs/" and not path_open(instance.state, instance.draft)


def test_a_click_goes_inside_a_folder_too():
    instance = at("@do")
    answer(instance, "complete.path", {"items": [DOCS]})
    instance.pick_path(0)
    assert instance.draft.text == "@folder:docs/" and asked(instance)[-1] == "@docs/"


@pytest.mark.parametrize(
    ("given", "inserted"),
    [
        ("@file:my notes 🌊.txt", "@file:`my notes 🌊.txt`"),
        ("@file:🌊.txt", "@file:🌊.txt"),
        ("@file:a `b`.txt", '@file:"a `b`.txt"'),
        ("@file:it's.txt", "@file:`it's.txt`"),
    ],
)
def test_a_name_is_inserted_the_way_hermes_reads_it(given, inserted):
    instance = at("@x")
    answer(instance, "complete.path", {"items": [item(given, "x")]})
    instance.input(Key(name="tab"))
    assert instance.draft.text == inserted


def test_a_folder_with_spaces_can_be_looked_into():
    instance = at("@my")
    answer(instance, "complete.path", {"items": [item("@folder:my docs/", "my docs/", "dir")]})
    instance.input(Key(name="tab"))
    assert instance.draft.text == "@folder:`my docs/`"
    assert asked(instance)[-1] == "@my docs/"


def test_a_late_answer_for_an_older_word_is_ignored():
    instance = at("@a")
    late = instance.backend.requests[-1][2]
    type_text(instance, "b")
    answer(instance, "complete.path", {"items": [item("@file:ab", "ab")]})
    late.set_result({"items": [item("@file:abacus", "abacus")]})
    instance.check_requests()
    assert offered(instance) == ["ab"]


def test_the_last_answer_is_narrowed_until_hermes_answers():
    instance = at("@")
    answer(instance, "complete.path", {"items": [DOCS, README]})
    type_text(instance, "r")
    assert offered(instance) == ["README.md"]
    instance.draft = Draft("@docs/", 6)
    assert offered(instance) == []  # another folder: the old names say nothing about it


@pytest.mark.parametrize("method", ["sudo", "clarify"])
def test_no_list_opens_in_a_password_or_question_answer(method):
    instance = at("@")
    answer(instance, "complete.path", {"items": [README]})
    instance.state.questions["q"] = Question(
        "q", method, {"questions": [{"qid": "a", "question": "Which?", "choices": []}]}
    )
    assert not path_open(instance.state, instance.draft)
    count = len(asked(instance))
    type_text(instance, "@")
    assert len(asked(instance)) == count


def test_a_hermes_that_cannot_list_files_says_so_once():
    instance = at("@")
    answer(instance, "complete.path", error={"code": -32601, "message": "unknown method"})
    type_text(instance, "src")
    assert len(asked(instance)) == 1
    assert [row.kind for row in instance.state.rows] == ["notice"]


def test_a_failed_listing_is_quiet():
    instance = at("@")
    answer(instance, "complete.path", error={"code": 5021, "message": "boom"})
    assert not instance.state.rows and instance.draft.text == "@"


def test_files_of_one_name_in_two_folders_are_both_drawn():
    from tern_sdk.reconcile import View

    from hermes_for_tern.views import view

    instance = at("@in")
    answer(
        instance,
        "complete.path",
        {"items": [item("@file:a/init.py", "init.py", "a"), item("@file:b/init.py", "init.py", "b")]},
    )
    noop = lambda *_: None  # noqa: E731
    drawn = View.build(
        view(instance.state, instance.draft, Draft(), instance.cwd, *[noop] * 5, unqueue=noop)
    ).nodes()
    assert len([key for key in drawn if key.startswith("dock.paths.row-") and key.count(".") == 2]) == 2


def test_a_session_switch_does_not_leave_the_list_waiting():
    instance = at("@")
    instance.state.session_id = "other"
    instance.check_requests()
    instance.ask_paths()
    assert asked(instance) == ["@./", "@./"]
