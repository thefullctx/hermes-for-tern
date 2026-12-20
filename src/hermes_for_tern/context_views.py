"""The context sheet: what fills the window Hermes reads from, largest first."""

from __future__ import annotations

from typing import Callable

from tern_sdk import ui

from .state import Conversation
from .view_helpers import button

COMPRESS_AT = 80  # percent full, where the meter beside the send key turns to a warning too


def amount(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f}M"
    return f"{tokens / 1000:.1f}K" if tokens >= 1000 else str(tokens)


def number(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def context_rows(payload: dict) -> list[dict]:
    """The parts that hold anything, largest first, with each one's share of the whole window."""
    window = number(payload.get("context_max"))
    categories = payload.get("categories")
    rows = []
    for item in categories if isinstance(categories, list) else ():
        tokens = number(item.get("tokens")) if isinstance(item, dict) else 0
        if tokens <= 0:
            continue
        part = tokens / window if window else 0.0
        share = "" if not window else "<1%" if part < 0.01 else f"{part * 100:.0f}%"
        label = str(item.get("label") or item.get("id") or "Other")
        rows.append({"label": label, "tokens": tokens, "share": share, "part": min(1.0, part)})
    return sorted(rows, key=lambda row: -row["tokens"])


def context_sheet(state: Conversation, events: Callable | None):
    """Drawn above the message box, opened from the meter or with `/context` (see App.sheet_key)."""
    if state.sheet is None or state.sheet.kind != "context":
        return None
    payload = state.context
    rows = context_rows(payload) if payload is not None else []
    percent = number(payload.get("context_percent")) if payload else 0
    if payload is None:
        body = [ui.text("Asking Hermes…", role="context-note", key="note")]
    elif not rows:
        body = [
            ui.text("Nothing to show yet. Send a message first.", role="context-note", key="note"),
        ]
    else:
        used, window = number(payload.get("context_used")), number(payload.get("context_max"))
        about = "about " if payload.get("context_estimated") else ""
        body = [
            ui.text(
                f"{about}{amount(used)}" + (f" of {amount(window)}" if window else "") + " tokens",
                role="context-total",
                key="total",
            ),
            *(
                ui.row(
                    ui.text(row["label"], role="context-label", key="label"),
                    ui.meter(row["part"], role="context-bar", key="bar") if window else None,
                    ui.text(amount(row["tokens"]), role="context-tokens", key="tokens"),
                    ui.text(row["share"], role="context-share", key="share") if window else None,
                    role="context-row",
                    key=f"part-{index}",
                )
                for index, row in enumerate(rows)
            ),
            ui.text("The size of each part is an estimate.", role="context-note", key="note"),
        ]
    return ui.card(
        *body,
        ui.html.div(
            button("Compress the conversation", lambda: events("compress"), primary=True, key="compress")
            if percent >= COMPRESS_AT
            else None,
            button("Close", lambda: events("cancel"), key="close"),
            class_="hft-actions",
            key="actions",
        )
        if events
        else None,
        head=f"Context · {percent}% full" if rows else "Context",
        variant="bare",
        role="context",
        key="context",
    )
