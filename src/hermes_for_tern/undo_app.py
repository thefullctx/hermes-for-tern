"""Taking back the last turn, and then reviewing and restoring the files it changed.

Undo changes the conversation and no files. Restoring is offered only right after an undo, because
Hermes also removes the newest turn when it restores files from before that turn began."""

from __future__ import annotations

import time

from .editor import Draft
from .rpc import unsupported
from .state import Review

BUSY = ("session_busy", "busy")
CHANGED = ("session_changed", "revision_conflict", "stale_generation")
FILE_TOOLS = ("write_file", "patch")


def names(paths, most: int = 8) -> str:
    paths = [str(path) for path in paths or ()]
    more = len(paths) - most
    return ", ".join(paths[:most]) + (f" and {more} more" if more > 0 else "")


class Undo:
    def waiting(self, *methods: str) -> bool:
        return any(method in methods for method, _, _ in self.pending)

    def undo_blocked(self) -> str:
        """Why the last turn cannot be taken back right now, or nothing."""
        state = self.state
        if not state.session_id or not state.ready or state.failed or self.switching or self.restoring:
            return "Undo needs Hermes, which is not connected to this session yet."
        if state.busy or state.steering:
            return "Hermes is still working. Stop this turn, or let it finish, before undoing it."
        if state.questions:
            return "Answer Hermes's question before undoing."
        if state.queued or state.held_message:
            return "Send or discard your waiting messages before undoing."
        if self.draft.text.strip() or state.draft_images or state.image_loading:
            return "Send or clear your draft first: undo puts your last message back in the message box."
        if not state.last_turn():
            return "There is no message of yours here to undo."
        return ""

    def undo(self) -> None:
        if self.waiting("session.undo", "rollback.restore"):
            return
        problem = self.undo_blocked()
        if problem:
            self.state.add("notice", problem)
            return
        self.state.close_sheet()
        self.request("session.undo", self.scoped())
        if self.surface:
            self.surface.focus("dock.composer")

    def undo_result(self, result: dict | None = None, error: Exception | None = None) -> None:
        state = self.state
        if error is not None or not isinstance(result, dict):
            reason = str(error or "")
            state.add(
                "notice",
                "Hermes did not confirm the undo, so it may or may not have happened. "
                "Type /reconnect to see what it kept."
                if error is None
                else "What Hermes kept no longer matches this pane, so nothing was undone. "
                "Type /reconnect to load the current conversation."
                if reason in CHANGED
                else "Hermes is still working, so nothing was undone."
                if reason in BUSY
                else "This Hermes cannot undo from here. Nothing was undone."
                if unsupported(error)
                else f"Nothing was undone: {reason}",
            )
            return
        if not result.get("removed"):
            state.add("notice", "Hermes has no message of yours to undo.")
            return
        wrote = any(row.kind == "tool" and row.name in FILE_TOOLS for row in state.last_turn())
        started = next((row.started for row in state.last_turn()), time.time())
        message = state.drop_last_turn()
        text = "Took back your last message and the work after it. Files were not changed."
        if message is not None:
            if self.draft.text or state.draft_images:
                state.recall = message
                text += " Your message is kept: press ↑ in an empty message box."
            else:
                self.draft = Draft(message.text, len(message.text))
                state.draft_images = message.images
                # It is there to be changed, not to open the list of commands or files.
                state.slash.put_away = message.text
        hint = result.get("undo_hint")
        files = hint.get("files") if isinstance(hint, dict) else None
        if files:
            text += f" Still different from before: {names(files)}."
        elif wrote and result.get("checkpoints") is False:
            text += (
                " To be able to restore files after an undo, turn on checkpoints in Hermes's config.yaml: "
                "checkpoints: {enabled: true}."
            )
        at = result.get("undone_at")
        at = at if isinstance(at, (int, float)) and not isinstance(at, bool) else started
        state.add("undone", text, args={"since": at} if files else {})
        self.save_drafts(force=True)

    def review_files(self) -> None:
        row = self.state.reviewable()
        if row is None or self.waiting("rollback.restore"):
            return
        self.state.review = Review(since=row.args["since"])
        self.state.open_sheet("files")
        self.request("rollback.list", self.scoped())

    def files_open(self) -> bool:
        return bool(self.state.sheet and self.state.sheet.kind == "files" and self.state.reviewable())

    def checkpoints(self, result: dict) -> None:
        if not self.files_open():
            return
        self.state.review.fill(result.get("checkpoints"))
        self.state.touch()

    def show_diff(self, commit: str) -> None:
        review = self.state.review
        if not self.files_open() or commit not in [row["hash"] for row in review.checkpoints or ()]:
            return
        review.chosen, review.diff = commit, None
        self.state.touch()
        self.asked[self.request("rollback.diff", self.scoped(hash=commit))] = commit

    def diff_result(self, commit: str | None, result: dict) -> None:
        """Only the checkpoint on screen: a late answer for another must not unlock restoring this one."""
        if self.files_open() and commit and commit == self.state.review.chosen:
            self.state.review.diff = result
            self.state.touch()

    def files_failed(self, error: Exception | None = None) -> None:
        if not self.files_open():
            return
        self.state.close_sheet()
        self.state.add(
            "notice",
            "Could not read the file checkpoints: "
            + (str(error) if error else "Hermes did not answer in time."),
        )

    def restore_files(self) -> None:
        """Put the files back to the checkpoint whose changes are on screen. Hermes keeps the files
        you edited yourself: `all` is never sent."""
        review = self.state.review
        if not self.files_open() or self.waiting("rollback.restore") or not review.restorable:
            return
        review.restoring = True
        self.state.touch()
        self.request("rollback.restore", self.scoped(hash=review.chosen))

    def restore_result(self, result: dict | None = None, error: Exception | None = None) -> None:
        if self.state.sheet and self.state.sheet.kind == "files":
            self.state.close_sheet()
        if error is not None:
            self.state.add("notice", f"The files were not restored: {error}")
            return
        if not isinstance(result, dict):
            self.state.add(
                "notice",
                "Hermes did not confirm the restore, so your files may or may not have changed. Check them before going on.",
            )
            return
        if not result.get("success"):
            self.state.add(
                "notice", f"The files were not restored: {result.get('error') or 'Hermes gave no reason'}"
            )
            return
        restored = result.get("restored_files")
        said = [f"Restored {names(restored)}." if restored else "No files were restored."]
        for key, why in (
            ("skipped_user_edits", "Kept, because you edited them yourself"),
            ("skipped_oversize", "Kept, because they are too large for a checkpoint"),
            ("failed_deletes", "Could not be removed"),
        ):
            if result.get(key):
                said.append(f"{why}: {names(result[key])}.")
        if result.get("history_removed"):
            said.append("Hermes also took back one more turn. Type /reconnect to see what it kept.")
        self.state.add("notice", " ".join(said))

    def files_key(self, item) -> bool:
        """Arrows and Enter pick a checkpoint to look at. Enter never restores."""
        review = self.state.review
        if item.name == "escape":
            self.state.close_sheet()
        elif item.name in ("up", "down"):
            if review.checkpoints and not review.chosen:
                step = 1 if item.name == "down" else -1
                review.cursor = max(0, min(len(review.checkpoints) - 1, review.cursor + step))
                self.state.touch()
        elif item.name == "enter":
            if review.checkpoints and not review.chosen:
                self.show_diff(review.checkpoints[review.cursor]["hash"])
        else:
            self.state.close_sheet()
            return False
        return True
