"""The sheet that shows what changed since a checkpoint, before any file is put back."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Callable

from tern_sdk import ui

from .state import Conversation
from .view_helpers import button

DIFF_LIMIT = 4000  # Hermes cuts a checkpoint's diff here without saying so
SHOWN = 8


def taken(stamp: str) -> str:
    try:
        when = datetime.fromisoformat(stamp).astimezone()
    except ValueError:
        return stamp
    today = when.date() == datetime.now().astimezone().date()
    return when.strftime("%H:%M:%S" if today else "%b %-d, %H:%M")


def label(message: str) -> str:
    return message[:1].upper() + message[1:80] if message else "Checkpoint"


def by_file(diff: str) -> list[tuple[str, str]]:
    """A git diff cut at its files, each with its name."""
    parts = re.split(r"^(?=diff --git )", diff, flags=re.MULTILINE)
    return [
        (part.split("\n", 1)[0].rpartition(" b/")[2] if part.startswith("diff --git ") else "", part)
        for part in parts
        if part.strip()
    ]


def files_sheet(state: Conversation, action: Callable | None):
    if state.sheet is None or state.sheet.kind != "files" or not state.reviewable():
        return None
    review, note = state.review, None
    body: list = []
    act = action or (lambda _: None)
    if review.checkpoints is None or (review.chosen and review.diff is None):
        note = "Asking Hermes…"
    elif not review.checkpoints:
        note = "Hermes has no checkpoints for this folder."
    elif not review.chosen:
        note = "Pick a moment to see what has changed since. Nothing is restored yet."
        first = max(0, min(review.cursor - SHOWN // 2, len(review.checkpoints) - SHOWN))
        for index, row in list(enumerate(review.checkpoints))[first : first + SHOWN]:
            body.append(
                ui.row(
                    ui.text(label(row["message"]), role="file-label", key="label"),
                    ui.text(taken(row["timestamp"]), role="file-time", key="time"),
                    on_click=lambda _, commit=row["hash"]: act(f"file-diff {commit}"),
                    role="file-current" if index == review.cursor else "file-row",
                    key=f"checkpoint-{index}",
                )
            )
    elif not review.restorable:
        note = "Nothing has changed since this checkpoint."
    else:
        diff = str(review.diff.get("diff") or "")
        if review.diff.get("stat"):
            body.append(ui.code(str(review.diff["stat"]).strip("\n"), role="file-stat", key="stat"))
        for index, (path, part) in enumerate(by_file(diff)):
            if path:
                body.append(ui.text(path, role="file-path", key=f"path-{index}"))
            body.append(ui.diff(part, role="file-diff", key=f"diff-{index}"))
        note = "Restoring takes these changes out. Files you edited yourself are kept as they are." + (
            " The diff is long: this is only the beginning." if len(diff) >= DIFF_LIMIT else ""
        )
    return ui.card(
        ui.text(note, role="context-note", key="note"),
        *body,
        ui.html.div(
            button(
                "Restoring…" if review.restoring else "Restore files",
                lambda: act("restore-files"),
                primary=True,
                disabled=review.restoring,
                key="restore",
            )
            if review.chosen and review.restorable
            else None,
            button("Back", lambda: act("review-files"), key="back")
            if review.chosen and not review.restoring
            else None,
            button("Close", lambda: act("close-files"), key="close"),
            class_="hft-actions",
            key="actions",
        ),
        head="Changes since this checkpoint" if review.chosen else "Review file changes",
        variant="bare",
        role="files",
        key="files",
    )
