"""The `@` word at the cursor, and the list of files and folders that completes it."""

from __future__ import annotations

import re
from typing import Callable

from .editor import Draft
from .slash_views import choice_list
from .state import Conversation

# The `@` word that ends at the cursor. As in Hermes's own pattern, a letter or a slash before the `@`
# makes it an address or a path; a value may be quoted, and then holds spaces.
WORD = re.compile(
    r"(?<![\w/@.+-])@(?:[A-Za-z]+:(?:`[^`\n]*(?:`\S*)?|\"[^\"\n]*(?:\"\S*)?|'[^'\n]*(?:'\S*)?)|[^\s@]*)$"
)
CONTINUES = re.compile(r"[\w./:`\"'-]")
NEEDS_QUOTING = re.compile(r"""[\s()\[\]{}<>"'`]""")  # what cuts a bare value short in Hermes
CHANGES = (("@diff", "your uncommitted changes"), ("@staged", "your staged changes"))


def path_word(text: str, cursor: int) -> tuple[int, str] | None:
    """Where the `@` word at the cursor starts, and its text. None when there is none, when the cursor
    is inside it, or when it names something other than a file."""
    if text[cursor : cursor + 1] and CONTINUES.match(text[cursor]):
        return None
    found = WORD.search(text[:cursor])
    if found is None:
        return None
    word = found.group()
    if word in dict(CHANGES) or word.startswith(("@url:", "@git:")):
        return None
    return found.start(), word


def unquoted(word: str) -> str:
    """The word without the quotes around its value: `@file:"my no` is asked for as `@file:my no`."""
    kind, colon, value = word.partition(":")
    if colon and value[:1] in ("`", '"', "'"):
        value = value[1:].replace(value[0], "", 1)
    return kind + colon + value


def quoted(text: str) -> str:
    """`@kind:value` as Hermes reads it back whole (its `format_reference_value`)."""
    kind, _, value = text.partition(":")
    if NEEDS_QUOTING.search(value):
        mark = next((mark for mark in ("`", '"', "'") if mark not in value), "")
        value = f"{mark}{value}{mark}"
    return f"{kind}:{value}"


def path_query(word: str) -> str:
    """What to ask Hermes: a bare `@` lists the project, and a folder is asked for without its kind,
    since `@folder:docs/` would list only the folders in it."""
    plain = unquoted(word)
    if plain == "@":
        return "@./"
    if plain.startswith("@folder:") and "/" in plain:
        return "@" + plain.removeprefix("@folder:")
    return plain


def split(word: str) -> tuple[str, str]:
    """The folder a word looks in, and the part of a name typed after it."""
    value = path_query(word)[1:]
    folder, slash, name = value.rpartition("/")
    if folder == ".":
        folder = ""
    return (folder, name) if slash else ("", name.partition(":")[2] or name)


def path_rows(state: Conversation, draft: Draft) -> list[dict]:
    """The files and folders for the word at the cursor. Until Hermes answers it, the last answer
    stands, narrowed to what is typed, if it was about the same folder."""
    at = path_word(draft.text, draft.cursor)
    if at is None:
        return []
    word = at[1]
    folder, name = split(word)
    paths = state.paths
    rows = []
    if paths.answered == word or (paths.answered and split(paths.answered)[0] == folder):
        for item in paths.items:
            text, shown = str(item.get("text") or ""), str(item.get("display") or "")
            if not text.partition(":")[2] or (paths.answered != word and name.lower() not in shown.lower()):
                continue
            insert = quoted(text)
            if insert == word and not text.endswith("/"):
                return []  # the word already names this file
            meta = str(item.get("meta") or "")
            inside = text.startswith("@folder:") and text.endswith("/")
            rows.append(
                {
                    "name": shown or text,
                    "detail": "folder" if meta == "dir" else meta,
                    "insert": insert,
                    "opens": inside,
                }
            )
    plain = unquoted(word)
    if plain.startswith("@folder:") and plain.endswith("/"):
        rows.insert(
            0, {"name": plain.removeprefix("@folder:"), "detail": "use the whole folder", "insert": word}
        )
    if paths.answered:
        rows += [
            {"name": name, "detail": detail, "insert": name}
            for name, detail in CHANGES
            if name.startswith(plain)
        ]
    return rows


def path_open(state: Conversation, draft: Draft) -> bool:
    """Whether the list shows: there is an `@` word to complete, and Escape has not put it away."""
    if state.secret() or state.clarify() or state.sheet or state.watch:
        return False
    at = path_word(draft.text, draft.cursor)
    return at is not None and state.paths.put_away != at[1] and bool(path_rows(state, draft))


def path_list(state: Conversation, draft: Draft, pick: Callable | None):
    if not path_open(state, draft):
        return None
    return choice_list(path_rows(state, draft), state.paths.cursor, pick, key="paths")
