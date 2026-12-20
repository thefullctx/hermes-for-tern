"""`@file` completion: Hermes lists the files of the session's own folder (`complete.path`)."""

from __future__ import annotations

from concurrent.futures import Future

from .path_views import path_open, path_query, path_rows, path_word
from .rpc import unsupported
from .slash_views import slash_open


class Paths:
    def init_paths(self) -> None:
        self.listing: Future | None = None  # the newest question; an older answer is moot
        self.listing_word = ""
        self.no_listing = False  # this Hermes cannot list files, and has said so

    def path_key(self, item) -> bool:
        """The file list answers the keyboard while it shows: arrows move, Tab and Enter insert the
        highlighted name, Escape puts the list away until the word changes."""
        if item.ctrl or item.alt or item.meta or slash_open(self.state, self.draft):
            return False
        if not path_open(self.state, self.draft):
            return False
        paths = self.state.paths
        count = len(path_rows(self.state, self.draft))
        at = min(paths.cursor, count - 1)
        if item.name in ("up", "down"):
            paths.cursor = (at + (1 if item.name == "down" else -1)) % count
        elif item.name == "tab" or (item.name == "enter" and not item.shift):
            self.pick_path(at)
        elif item.name == "escape":
            paths.put_away = path_word(self.draft.text, self.draft.cursor)[1]
        else:
            return False
        self.state.touch()
        return True

    def pick_path(self, index: int) -> None:
        """Put one name in place of the word. A folder keeps the list open, inside it."""
        rows = path_rows(self.state, self.draft)
        at = path_word(self.draft.text, self.draft.cursor)
        if at is None or not 0 <= index < len(rows):
            return
        row = rows[index]
        self.draft.replace(at[0], self.draft.cursor, row["insert"])
        self.state.paths.cursor = 0
        self.state.paths.put_away = None if row.get("opens") else row["insert"]
        if self.surface:
            self.surface.focus("dock.composer")
        self.ask_paths()
        self.state.touch()

    def ask_paths(self) -> None:
        """Ask Hermes what completes the `@` word, once per word."""
        paths = self.state.paths
        at = path_word(self.draft.text, self.draft.cursor)
        word = at[1] if at else ""
        if word != paths.word:
            paths.word, paths.cursor = word, 0
            if paths.put_away != word:
                paths.put_away = None
        if (
            not word
            or paths.put_away == word
            or paths.answered == word
            or (self.listing is not None and self.listing_word == word)
            or self.no_listing
            or not self.backend
            or not self.state.session_id
            or not self.state.ready
            or self.state.failed
            or self.switching
            or self.state.secret()
            or self.state.clarify()
        ):
            return
        self.listing_word = word
        self.listing = self.request("complete.path", self.scoped(word=path_query(word)))

    def listed(self, future: Future, result: dict | None = None, error: Exception | None = None) -> None:
        if future is not self.listing:
            return
        self.listing = None
        if error is not None:
            if unsupported(error):
                self.no_listing = True
                self.state.add(
                    "notice", "This Hermes cannot list files. You can still type @file: and a path."
                )
            return
        if result is None:
            return  # dropped or too late: the next keystroke asks again
        items = result.get("items") if isinstance(result, dict) else None
        self.state.paths.answered = self.listing_word
        self.state.paths.items = (
            [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        )
        self.state.touch()
