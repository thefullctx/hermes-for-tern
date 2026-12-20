"""What you can do with a message already in the conversation: copy a reply, reuse your last prompt."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future

from .clipboard import copy_text
from .editor import Draft
from .transcript import reply_before


class Messages:
    def copy_reply(self, key: str) -> None:
        """Copy the reply that a "Delivered" line closes, as the Markdown Hermes wrote."""
        row = next((row for row in self.state.rows if row.key == key), None)
        reply = reply_before(self.state, row) if row else None
        if reply is None:
            return
        future: Future = Future()

        def run(text=reply.text):
            try:
                future.set_result({"key": key, "copied": copy_text(text)})
            except Exception as exc:
                future.set_exception(exc)

        threading.Thread(target=run, daemon=True).start()
        self.pending.append(("local.copy", future, time.monotonic() + 60))
        if self.surface:
            self.surface.focus("dock.composer")

    def copy_result(self, result: dict) -> None:
        if result["copied"]:
            self.state.copied, self.state.copied_at = result["key"], time.monotonic()
        else:
            self.state.add("notice", "No clipboard is reachable from here. Select the text to copy it.")
        self.state.touch()

    def recall_key(self, item) -> bool:
        """Up in an empty composer brings back your last message, to change it or send it again."""
        state = self.state
        if item.name != "up" or item.ctrl or item.alt or item.meta or item.shift:
            return False
        if self.draft.text or state.draft_images or state.image_loading or state.questions:
            return False
        if state.recall is None:
            return False
        text = state.recall.text
        self.draft = Draft(text, len(text))
        state.draft_images = state.recall.images
        # It is there to be changed, not to open the list of commands or files.
        state.slash.put_away = text
        state.touch()
        return True
