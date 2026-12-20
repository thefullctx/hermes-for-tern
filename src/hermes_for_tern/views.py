"""Compose the main surface from transcript, command and sheet components."""

from __future__ import annotations

import time
import re as re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from tern_sdk import ui

# Preserve existing component imports while their implementations live in focused modules.
from .lettering import CONTINUE, LINE, WORDS
from .view_helpers import button as button, pressable
from .context_views import context_sheet
from .undo_views import files_sheet
from .path_views import path_list, path_open
from .slash_views import (
    COMMAND_ROWS as COMMAND_ROWS,
    ALIASES as ALIASES,
    HIDDEN as HIDDEN,
    ALIAS_OF as ALIAS_OF,
    SLASH_ROWS as SLASH_ROWS,
    slash_typed as slash_typed,
    local_rows as local_rows,
    slash_rows as slash_rows,
    usage_free as usage_free,
    slash_window as slash_window,
    slash_open as slash_open,
    slash_list as slash_list,
    slash_ghost as slash_ghost,
)
from .sheet_views import (
    model_rows as model_rows,
    by_provider as by_provider,
    ago as ago,
    session_label as session_label,
    session_rows as session_rows,
    sheet_rows as sheet_rows,
    sheet_cursor as sheet_cursor,
    current_model as current_model,
    model_sheet as model_sheet,
    sessions_sheet as sessions_sheet,
)
from .transcript_views import (
    DIGITS as DIGITS,
    MARKUP as MARKUP,
    CLIP as CLIP,
    trail as trail,
    subagent as subagent,
    delegation as delegation,
    ERRAND as ERRAND,
    GLYPH_TONE as GLYPH_TONE,
    took as took,
    progress as progress,
    thought as thought,
    errand_list as errand_list,
    hits as hits,
    search_tree as search_tree,
    surface_hint as surface_hint,
    undelivered as undelivered,
    hermes_wire as hermes_wire,
    effort_notice as effort_notice,
    dispatches as dispatches,
    clipped_output as clipped_output,
    attachment_strip as attachment_strip,
    transcript_row as transcript_row,
    fold as fold,
    approval_card as approval_card,
    clarification_card as clarification_card,
    brand_image as brand_image,
    mask as mask,
    secret_card as secret_card,
    subagent_sheet as subagent_sheet,
    signature as signature,
)
from .editor import Draft, utf16_len as utf16_len
from .messages import ImageRef as ImageRef
from .transcript import matches, matching_line
from .state import (
    SECRET_METHODS,
    Conversation,
    Row,
    Agent as Agent,
    Dispatch as Dispatch,
    Question as Question,
)

# Tern diffs the whole view every frame, so a session that runs for hours is capped: the newest
# turns are drawn and the rest are counted in one line, never silently dropped.
MAX_TURNS = 60


def wordmark(assets: dict[str, str]):
    """HERMES, written in stroke by stroke over its own faint ghost; plain text without images."""
    if "wordmark" in assets:
        return ui.image(
            assets["wordmark"], w=163, h=34, alt="Hermes", key="wordmark", role="welcome-wordmark"
        )
    return ui.html.h1("Hermes", class_="hft-wordmark", key="wordmark")


def errand_pill(todos: list[dict], assets: dict[str, str] | None = None):
    """The turn's errands as a pill: a gold ring that fills as they are done, signed once all are."""
    done, total, current = progress(todos)
    if not total:
        return None
    finished = done == total
    return ui.row(
        ui.meter(done / total, style="ring", size="sm", key="ring"),
        ui.text([ui.span("To-do ", "muted"), ui.span(f"{done}/{total}")], key="count"),
        ui.text("all done" if finished else current[:60], key="now"),
        signature(assets, "errands", 11, role="errands-signature") if finished else None,
        gap="sm",
        role="errands-done" if finished else "errands",
        key="errands",
    )


def working(state: Conversation, label: str, assets: dict[str, str] | None = None):
    """One console line: a spinner, what Hermes is doing, how long the turn has run, its errands.
    While Hermes muses in silence the spinner gives way to the pen, writing its H over and over."""
    waiting = bool(state.questions)
    started = state.turn_started or time.monotonic()
    done, total, _ = progress(state.todos)
    # one write-on at a time: the errands' signature outranks the working mark
    pen = signature(assets, "pen", 13, role="working-pen", key="pen")
    if waiting:
        mark = ui.text("◆", key="mark", role="working-still")
    elif pen and state.musing and not (total and done == total):
        mark = pen
    else:
        mark = ui.spinner(style="braille", key="mark")
    return ui.row(
        mark,
        ui.text(label, key="label") if waiting else ui.shimmer(label, key="label"),
        ui.elapsed(max(0, (time.monotonic() - started) * 1000), key="clock"),
        errand_pill(state.todos, assets) if state.busy else None,
        gap="sm",
        role="activity",
        key="working",
    )


def grouped(state: Conversation) -> list[tuple[str, list[Row]]]:
    """Each turn is its own column, so a gold thread can run down its gutter."""
    turns: list[tuple[str, list[Row]]] = []
    for row in state.rows:
        if row.visible or row.kind in ("tool", "errands"):
            if row.kind == "user" or not turns:
                turns.append((row.key, []))
            turns[-1][1].append(row)
    return turns


# The steps of a turn: what folds into one line once its reply has arrived.
STEPS = ("thought", "tool", "errands")


@dataclass
class Part:
    """Rows drawn together: one row on its own, a run of steps, or a finished turn's folded steps."""

    rows: list[Row]
    steps: bool = False
    folds: bool = False

    @property
    def key(self) -> str:
        return f"steps-{self.rows[0].key}"


def arrange(rows: list[Row], live: bool) -> list[Part]:
    """A turn's rows in the parts the transcript draws. While Hermes works, every step stays open
    where it happened. Once a reply has arrived, all from the first step to the last folds into one
    line, with what Hermes said in between, but never its last words, an error or a notice."""
    parts: list[Part] = []
    segments: list[list[Row]] = [[]]
    for row in rows:
        segments[-1].append(row)
        # Hermes can start a turn of its own, which has no message of yours to begin it.
        if row.kind == "delivered" or (row.kind == "error" and row.name == "turn"):
            segments.append([])
    if not segments[-1]:
        segments.pop()
    for index, segment in enumerate(segments):
        steps = [at for at, row in enumerate(segment) if row.kind in STEPS]
        if not steps:
            parts += [Part([row]) for row in segment]
        elif live and index == len(segments) - 1:
            for row in segment:
                if row.kind not in STEPS:
                    parts.append(Part([row]))
                elif parts and parts[-1].steps:
                    parts[-1].rows.append(row)
                else:
                    parts.append(Part([row], steps=True))
        else:
            span = segment[steps[0] : steps[-1] + 1]
            last = next((row for row in reversed(segment) if row.kind == "assistant"), None)
            inside = [row for row in span if row.kind in STEPS or row.kind == "assistant" and row is not last]
            parts += [Part([row]) for row in segment[: steps[0]]]
            parts.append(Part(inside, steps=True, folds=True))
            parts += [Part([row]) for row in span if row not in inside]
            parts += [Part([row]) for row in segment[steps[-1] + 1 :]]
    return parts


def is_live(state: Conversation, rows: list[Row]) -> bool:
    return state.busy and bool(state.rows) and any(row is state.rows[-1] for row in rows)


def row_id(state: Conversation, key: str) -> str | None:
    """The node a transcript row is drawn as."""
    for turn, rows in grouped(state):
        for part in arrange(rows, is_live(state, rows)):
            if any(row.key == key for row in part.rows):
                return f"main.canvas.{turn}." + (f"{part.key}.{key}" if part.steps else key)
    return None


def folded_steps(part: Part, nodes: list, state: Conversation, spent: float | None):
    """A finished turn's steps as one line that opens them again."""
    count = sum(row.kind != "assistant" and row.kind != "thought" for row in part.rows)
    steps = f"{count} step{'s' * (count != 1)}" if count else ""
    time_spent = f"Worked for {took(spent)}" if spent is not None else ""
    keys = {row.key for row in part.rows}

    def toggle(event):
        state.unfolded -= keys
        if not event.collapsed:
            state.unfolded.add(part.rows[0].key)
        state.touch()

    return ui.section(
        *nodes,
        head=[ui.span(" · ".join(filter(None, (time_spent, steps))) or "Thought it through")],
        collapsible=True,
        collapsed=not keys & state.unfolded,
        on_toggle=toggle,
        role="steps-done",
        key=part.key,
    )


def speaker(assets: dict[str, str]):
    """Hermes's face and name, above what it says."""
    return ui.row(
        ui.html.div(
            ui.image(assets["hermes"], w=50, h=54, alt="", key="face", on_click=lambda _: None)
            if "hermes" in assets
            else ui.icon("sparkle", tone="accent", key="face"),
            class_="hft-face",
            key="frame",
        ),
        ui.text("Hermes", key="name"),
        role="speaker",
        key="speaker",
    )


def turn_nodes(rows: list[Row], state: Conversation, draw: Callable, assets: dict[str, str]) -> list:
    """One turn: your message, then Hermes by name and everything it did and said."""
    nodes, named, live = [], False, is_live(state, rows)
    parts = arrange(rows, live)
    for index, part in enumerate(parts):
        first = part.rows[0]
        if not named and (part.steps or first.kind in ("assistant", "delivered", "error")):
            nodes.append(speaker(assets))
            named = True
        if part.folds:
            end = next((p.rows[0] for p in parts[index:] if p.rows[0].kind == "delivered"), None)
            drawn = [draw(row) for row in part.rows]
            nodes.append(folded_steps(part, drawn, state, end.duration if end else None))
        elif part.steps:
            nodes.append(ui.col(*(draw(row) for row in part.rows), role="steps", key=part.key))
        else:
            nodes.append(draw(first))
    if live:
        nodes += [] if named else [speaker(assets)]
        nodes.append(working(state, activity(state), assets))
    return nodes


def activity(state: Conversation) -> str:
    if state.questions:
        return "Waiting for your answer"
    return {"Thinking": "Working", "terminal": "Running a command"}.get(
        state.activity, state.activity.replace("_", " ")
    )


def continue_label(state: Conversation) -> str:
    return f"Continue “{session_label(state.earlier)[:32]}”"


def word(assets: dict[str, str], name: str, *, key: str, tag=ui.html.span):
    """A start screen word in its own lettering, or in the pane's font where images are not drawn."""
    text, size, *_ = WORDS[name]
    blob = assets.get(f"word-{name}")
    if blob:
        return ui.image(blob, alt=text, h=round(size * LINE), key=key, role="lettering")
    return tag(text, class_=f"hft-word-{'sub' if name.endswith('-sub') else 'title'}", key=key)


def start_screen(state: Conversation, suggest: Callable, resume: Callable | None, assets: dict[str, str]):
    """The mark, one question, three ways to begin and the last conversation to pick back up."""
    prompts = {
        "explore": "Inspect this project and explain its structure. Do not modify files.",
        "plan": "Help me plan ",
        "review": "Review this project's code for bugs and explain your findings. Do not modify files.",
    }
    again = None
    if state.earlier and resume:
        label = continue_label(state)
        blob = assets.get(f"continue-{label}")
        again = pressable(
            ui.image(blob, alt=label, h=round(CONTINUE[0] * LINE), key="label", role="lettering")
            if blob
            else ui.html.span(label, key="label"),
            ui.icon("chev-r", key="go"),
            class_="hft-continue",
            label=label,
            fn=lambda: resume(state.earlier["id"]),
            key="continue",
        )
    return ui.col(
        ui.row(
            brand_image(assets, "hermes", 96, key="logo", role="welcome-logo"),
            wordmark(assets),
            role="welcome-brand",
            key="brand",
        ),
        word(assets, "heading", key="heading", tag=ui.html.h1),
        ui.html.div(
            *(
                pressable(
                    word(assets, name, key="title"),
                    word(assets, f"{name}-sub", key="sub"),
                    class_="hft-card",
                    label=f"{WORDS[name][0]}. {WORDS[f'{name}-sub'][0]}",
                    fn=lambda text=prompt: suggest(text),
                    key=name,
                )
                for name, prompt in prompts.items()
            ),
            class_="hft-cards",
            key="suggestions",
        ),
        again,
        role="welcome",
        key="welcome",
    )


EFFORT_NAMES = {"off": "Thinking off", "xhigh": "Extra high effort", "max": "Maximum effort"}


def effort_label(level: str) -> str:
    return EFFORT_NAMES.get(level, f"{level.capitalize()} effort")


def view(
    state: Conversation,
    draft: Draft,
    answer_draft: Draft,
    cwd: Path,
    stop: Callable,
    approve: Callable,
    choose: Callable,
    skip: Callable,
    suggest: Callable,
    submit: Callable | None = None,
    assets: dict[str, str] | None = None,
    retry: Callable | None = None,
    effort: Callable | None = None,
    model: Callable | None = None,
    secret: Draft | None = None,
    watch: Callable | None = None,
    unqueue: Callable | None = None,
    commands: Callable | None = None,
    resume: Callable | None = None,
    action: Callable | None = None,
    image_path: Draft | None = None,
    send_now: Callable | None = None,
    files: Callable | None = None,
    copy: Callable | None = None,
) -> dict:
    assets = assets or {}
    action = action or (lambda _: None)
    model_name = str(state.info.get("model") or "Connecting…")
    turns = grouped(state)
    found = matches(state)
    selected = found[state.search_index % len(found)] if found else None
    start = max(0, len(turns) - MAX_TURNS)
    if selected:
        at = next((i for i, (_, rows) in enumerate(turns) if selected in rows), 0)
        start = max(0, min(at - MAX_TURNS // 2, len(turns) - MAX_TURNS))
    hidden = start
    later = max(0, len(turns) - start - MAX_TURNS)
    turns = turns[start : start + MAX_TURNS]
    turns = [
        (
            key,
            turn_nodes(
                rows,
                state,
                lambda row: transcript_row(row, state, retry, assets, watch, copy, action),
                assets,
            ),
        )
        for key, rows in turns
    ]
    welcome = not turns
    rows: list = [start_screen(state, suggest, resume, assets)] if welcome else []
    asks = [approval_card(q, approve) for q in state.questions.values() if q.method == "approval"]
    clarification = state.clarify()
    if clarification:
        asks.append(clarification_card(clarification, choose, skip))
    asks += [secret_card(q) for q in state.questions.values() if q.method in SECRET_METHODS]
    (rows if welcome else turns[-1][1]).extend(asks)
    secret_ask = state.secret()
    active_draft = (secret or Draft()) if secret_ask else (answer_draft if clarification else draft)
    dock = []
    if state.recovery_available:
        dock.append(
            ui.row(
                ui.text(f"Saved text for {state.recovery_label}", tone="muted", key="label"),
                button("Restore saved text", lambda: action("restore"), key="restore"),
                button("Discard saved text", lambda: action("forget-saved"), key="forget"),
                key="saved-text",
                role="recovery",
                wrap=True,
                gap="sm",
            )
        )
    if state.failed:
        dock.append(
            ui.row(
                button("Reconnect and resume", lambda: action("reconnect"), primary=True, key="reconnect"),
                button("Start new session", lambda: action("new-session"), key="new"),
                key="reconnect",
                role="recovery",
                wrap=True,
                gap="sm",
            )
        )
    if state.switching:
        dock.append(
            ui.text("Opening session · submitted messages are held for it", key="switching", role="activity")
        )
    if state.queue_paused and state.queued:
        dock.append(
            ui.row(
                ui.text("Queue paused", tone="muted", key="label"),
                button("Continue queue", lambda: action("continue-queue"), key="continue"),
                button("Discard queue", lambda: action("discard-queue"), key="discard"),
                key="queue-actions",
                role="queue-actions",
                wrap=True,
                gap="sm",
            )
        )
    if state.search_query:
        index = state.search_index % len(found) + 1 if found else 0
        dock.append(
            ui.col(
                ui.text(f"Find “{state.search_query}” · {index}/{len(found)} matches", key="query"),
                ui.text(
                    matching_line(selected, state.search_query)[:240]
                    if selected
                    else "No matches in the loaded conversation.",
                    tone="muted",
                    key="preview",
                ),
                ui.row(
                    button("Previous", lambda: action("find-previous"), key="previous"),
                    button("Next", lambda: action("find-next"), key="next"),
                    button("Close search", lambda: action("find-close"), key="close"),
                    key="actions",
                    wrap=True,
                    gap="sm",
                ),
                key="search",
                role="transcript-search",
            )
        )
    if state.failed:
        dock.append(ui.text(state.activity, tone="error", role="activity", key="working"))
    elif not state.ready or (state.busy and not any(is_live(state, rows) for _, rows in grouped(state))):
        dock.append(working(state, activity(state), assets))
    fuel = state.usage.get("context_percent")
    fuel = fuel if isinstance(fuel, (int, float)) and not isinstance(fuel, bool) else None
    if not secret_ask and not clarification:
        if state.held_message:
            held = state.held_message
            dock.append(
                ui.col(
                    ui.text(
                        "Previous send uncertain · review before resending"
                        if state.held_uncertain
                        else "Message not sent · retained for review",
                        key="title",
                    ),
                    ui.text(held.label[:160], tone="muted", key="text"),
                    attachment_strip(held.images, assets),
                    ui.row(
                        button("Restore message", lambda: action("image-held-restore"), key="restore"),
                        button("Discard message", lambda: action("image-held-discard"), key="discard"),
                        wrap=True,
                        gap="sm",
                        key="actions",
                    ),
                    key="held-message",
                    role="image-controls",
                    gap="sm",
                )
            )
        image_controls = []
        if state.image_loading:
            image_controls.append(ui.text("Importing image…", tone="muted", key="status"))
        if state.draft_images:
            image_controls.append(attachment_strip(state.draft_images, assets, action))
        if image_controls:
            dock.append(ui.col(*image_controls, role="image-controls", key="image-controls", gap="sm"))
        if image_path is not None:
            dock.append(
                ui.col(
                    ui.text("Image file path", key="label"),
                    ui.editor(
                        image_path.text,
                        cursor=image_path.caret,
                        placeholder="/path/to/image.png",
                        sendable=not state.image_loading,
                        readonly=state.image_loading,
                        key="attach-path",
                        role="attachment-path",
                    ),
                    ui.row(
                        button(
                            "Attach",
                            lambda: action("image-path-submit"),
                            disabled=state.image_loading,
                            key="attach",
                        ),
                        button("Cancel", lambda: action("image-path-close"), key="cancel"),
                        wrap=True,
                        gap="sm",
                        key="actions",
                    ),
                    role="image-controls",
                    key="image-path",
                    gap="sm",
                )
            )
        dock.append(context_sheet(state, model))
        dock.append(files_sheet(state, action))
        dock.append(slash_list(state, draft, commands) or path_list(state, draft, files))
    dock.append(
        ui.editor(
            mask(active_draft.text) if secret_ask else active_draft.text,
            cursor=active_draft.caret,
            ghost=None if secret_ask or clarification else slash_ghost(state, draft),
            key="composer",
            role="composer",
            tone="pending" if state.busy else None,
            placeholder={
                "sudo": "Password…",
                "secret": "Value…",
                "vault.unlock_prompt": "Master password…",
                "vault.code": "Code…",
            }.get(secret_ask.method if secret_ask else "", "Your answer…")
            if secret_ask or clarification
            else "Write a follow-up"
            if state.busy
            else "Message Hermes",
            # Not readonly on failure: /doctor and /quit must still be typeable.
            readonly=False,
            sendable=state.ready
            and not state.image_loading
            and not state.failed
            and not state.switching
            and (not state.busy or bool(clarification)),
            max_lines=8,
        )
    )
    can_send = (
        (
            bool(active_draft.text.strip())
            or (bool(state.draft_images) and not secret_ask and not clarification)
        )
        and not state.image_loading
        and state.ready
        and not state.failed
        and (not state.held_message or bool(secret_ask) or bool(clarification))
        and not state.switching
        and (not state.busy or bool(clarification))
    )
    for index, held in enumerate(state.queued):
        dock.insert(
            index,
            ui.row(
                ui.text("Next" if index == 0 else "Then", role="queued-when", key="when"),
                ui.text(
                    held.label[:80]
                    + (f" · {len(held.images)} image(s)" if held.images and held.text else ""),
                    role="queued",
                    key="queued",
                ),
                ui.text(f"{index + 1}/{len(state.queued)}", role="depth", key="depth")
                if len(state.queued) > 1
                else None,
                pressable(
                    "Send now",
                    class_="hft-now",
                    label="Send this message into the running turn",
                    title="Hermes reads it with its next step, without stopping",
                    fn=lambda i=index: send_now(i),
                    key="now",
                )
                if send_now and state.busy and state.steering is None and not held.images
                else None,
                ui.text("Sending…", role="queued-sending", key="sending")
                if held is state.steering
                else pressable(
                    ui.icon("x", key="icon"),
                    class_="hft-round",
                    label="Remove queued message",
                    fn=lambda i=index: unqueue(i),
                    key="drop",
                ),
                role="queued-line",
                key=f"queued-{index}",
            ),
        )
    stopping = state.busy and not clarification
    send = submit or (lambda: None)
    # The lower half of the message box: what Hermes runs on, and the one round key.
    dock.append(
        ui.row(
            pressable(
                ui.icon("plus", key="icon"),
                class_="hft-round",
                label="Attach an image",
                title="Attach an image",
                fn=None if secret_ask or clarification else lambda: action("image-path"),
                key="attach",
            ),
            pressable(
                ui.html.span(model_name, key="label"),
                ui.icon("chev", key="more"),
                class_="hft-chip",
                label=f"Change model, now {model_name}",
                fn=(lambda: model("open")) if model else None,
                role="model",
                key="model",
            ),
            pressable(
                ui.html.span(effort_label(state.effort), key="label"),
                class_="hft-chip",
                label="Change thinking effort",
                title="Press to think harder",
                fn=effort,
                role="effort",
                key="effort",
            ),
            ui.text("Simulated demo", role="demo", key="demo") if state.info.get("demo") else None,
            ui.html.span(class_="hft-space", key="space"),
            ui.text(
                f"{fuel:.0f}% context",
                role="fuel",
                tone="error" if fuel >= 95 else "warning" if fuel >= 80 else None,
                title="See what fills the context window",
                on_click=(lambda _: model("context")) if model else None,
                key="fuel",
            )
            if fuel is not None
            else None,
            pressable(
                ui.icon("stop" if stopping else "arrow-up", key="icon"),
                class_="hft-key",
                label="Stop" if stopping else "Answer" if clarification else "Send",
                title="Stop (Esc)" if stopping else None,
                fn=stop if stopping else send if can_send else None,
                role="stop" if stopping else "send" if can_send else "send-off",
                key="action",
            ),
            role="bar",
            key="bar",
        )
    )
    dock.append(
        ui.row(
            ui.icon("folder", key="icon"),
            ui.text(cwd.name, key="project"),
            ui.text("·", key="dot"),
            ui.text(state.title, role="session-title", title=state.title, key="title")
            if state.title
            else None,
            ui.text("·", key="dot-title") if state.title else None,
            ui.text(
                "Press Ctrl+C again to exit"
                if state.exit_armed is not None
                else "Enter sends your answer"
                if secret_ask or clarification
                else "Enter queues your message"
                if state.busy
                else "Shift+Enter for a new line",
                role="exit-hint" if state.exit_armed is not None else None,
                key="hint",
            ),
            role="meta",
            key="meta",
        )
    )
    return {
        "main": ui.col()
        if welcome
        else ui.col(
            ui.col(
                ui.text(
                    f"… {hidden} earlier turns · /clear empties the transcript",
                    role="earlier",
                    key="earlier",
                )
                if hidden
                else None,
                ui.text(f"… {later} later turns · /find-close returns to latest", key="later", role="earlier")
                if later
                else None,
                *(
                    ui.col(
                        *nodes,
                        role="turn",
                        tone="pending" if state.busy and index == len(turns) - 1 else None,
                        key=key,
                    )
                    for index, (key, nodes) in enumerate(turns)
                ),
                role="canvas",
                key="canvas",
            ),
        ),
        "layer": ui.col(
            # The welcome fades while the command list is open, which would sit over it; only its
            # class changes, so its entrance does not play again when the list closes.
            ui.html.div(
                *rows,
                class_="hft-welcome-stage"
                + (
                    " hft-tucked"
                    if slash_open(state, draft)
                    or path_open(state, draft)
                    or (state.sheet and state.sheet.kind in ("context", "files"))
                    or state.draft_images
                    or image_path is not None
                    else ""
                ),
                role="stage",
                key="stage",
            )
            if welcome
            else None,
            model_sheet(state, model),
            sessions_sheet(state, model),
            subagent_sheet(state, watch),
            dispatches(
                state.dispatches,
                (
                    state.effort,
                    f"effort-{state.effort_presses}",
                    hermes_wire(state),
                )
                if state.effort_notice_live(time.monotonic())
                else None,
            )
            if state.dispatches or state.effort_notice_live(time.monotonic())
            else None,
        ),
        "dock": ui.col(*dock, gap="none"),
    }
