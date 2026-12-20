# Changelog

## Unreleased

### Fixes

- Starting in a project that has a file named like a Python module, such as `json.py`, no longer runs that
  file. Wrappers that are already installed are covered too.

## 0.1.4 — 2026-12-20

### Features

- Correct Hermes while it works, without stopping it: press **Send now** on a waiting message, or type
  `/steer <text>`.
- Point at a file or folder: type `@` and pick it from the list. `@diff` and `@staged` add your changes.
- Copy a reply as Markdown with the button beside "Delivered".
- See what fills the context window: press "22% context" or type `/context`. From 80% it offers to compress
  the conversation.
- Take back the last turn with **Undo** beside "Delivered", or `/undo`. Your message returns to the composer.
  With Hermes's checkpoints on, you can then review what changed on disk and restore it; files you edited
  yourself are kept.
- Install without a checkout: `uv tool install git+https://github.com/thefullctx/hermes-for-tern`, then
  `hermes-for-tern --install`. `uv tool upgrade hermes-for-tern` updates it.
- Press ↑ in an empty composer to bring back your last message. ↑ and ↓ now also move between the lines of
  a draft.

## 0.1.3 — 2026-12-20

### New look

- Hermes is now drawn as a chat instead of a console: your messages are bubbles, replies sit under
  Hermes's portrait in a proportional face, and monospace is kept for code.
- A turn's steps fold into one line ("Worked for 23s · 4 steps") when it finishes.
- The message box holds the attach button, model, thinking effort, context use and one send or stop
  button. The status strip is gone.
- A new start screen with three suggestions and a button that continues the last session.
- Plainer words: "Try again", "This reply didn’t arrive", "Allow Hermes to run this command?".
- `/find` shows the line that matched and opens the steps it is folded into.

### Fixes

- Typing a message no longer answers a pending approval. Digits and Enter belong to the message once
  one is started, Enter never grants more than "allow once", Shift+Enter never grants anything, and
  digits typed into a password prompt stay there.
- Send follow-ups automatically again after an earlier Stop, Escape, failed turn, session switch or
  reconnect. A pause now ends with the next turn unless messages are still held by it.
- Keep text prompts that did not go through: a refused prompt returns to the composer, and one
  Hermes never acknowledged before a disconnect is retained for review, as image messages already were.
- Send messages that start with a path as messages, and return refused commands to the composer.
- Let `/model <name>` confirm an expensive model, and let the thinking effort change without closing
  an open sheet. Filtering while a model is being confirmed starts a new choice.
- Continue a multi-choice question with Enter once something is picked.
- Time turns Hermes starts by itself from their own start, and clear finished to-dos between turns.
- Show the tokens each turn used instead of the session's running total, with the writing rate Hermes
  measures. `/cost` now shows the cost Hermes reports, and `/clear` keeps the session's usage.
- Scroll `/find` to each match.
- Let **Reconnect and resume** retry a first launch that failed, including its `--resume` target.
- Survive answering a question just as the backend disconnects.

## 0.1.2 — 2026-12-16

### Fixes

- Preserve each recovered message's explicit session destination instead of rewriting every queued
  message to the resumed session. Only messages belonging to the requested switch target are
  normalized to that session's canonical live ID; messages for other sessions stay retained and
  paused, with their text and images intact.
- Keep previously paused or restored queued messages paused when a session switch succeeds with a
  newly held message. Held messages append behind the existing queue in FIFO order and wait for
  explicit **Continue queue** or `/queue-continue`; only a fresh held batch with no older paused
  work continues automatically after the destination is confirmed and idle.
- Keep approvals, clarification questions and running-turn state reliable across initial resume,
  session switches and reconnects. Destination events and server requests are buffered in protocol
  order while a transition is unresolved and replayed after the new session identity is known.
  Running snapshots are reconciled with newer events, duplicate questions are ignored, unrelated or
  previous-session questions are rejected, and failed, timed-out, disconnected or retired
  transitions discard their buffered work without replaying it. Buffering is bounded to 512 frames.
- Refuse uninstall when a managed launcher was changed, including edits that keep the marker,
  alter argument forwarding or change the interpreter environment. Installation uses exclusive
  temporary files and cleans them up on failure.
- Keep demo requests isolated from the real Hermes launcher. `--demo`, `--demo <seconds>` and
  `--demo=<seconds>` never depend on installed launcher settings or a discovered Hermes command,
  and missing Tern, incompatible capabilities, malformed arguments, unsupported option combinations
  or demo startup failure return an error instead of falling back to the real agent.
- Centralize session transition state and lifecycle coordination in `lifecycle.py`, and document
  each operation's draft, queue, image, question, in-flight work and session-identity rules in
  `docs/lifecycle.md`.

### Fixes

- Keep `omh`'s own TUI when running inside Tern: `omh` starts `hermes --tui` in the same terminal,
  and the Tern launcher took that over. The launcher now hands OMH's TUI launch straight to Hermes,
  so `omh` keeps its look, while plain `hermes` still opens in Tern. Set
  `"omh_tui_passthrough": false` in `launcher.json` to let Tern take over OMH's TUI again.

## 0.1.1 — 2026-11-19

### Fixes

- Fix model switching with current Hermes Agent: send the execution generation that Hermes now
  requires for model changes, so switching no longer fails with `invalid_params` (#34).
- Fix image paste on macOS: the clipboard script used the reserved AppleScript word `picture`
  and never ran, so every paste reported no readable image (#33). A test now compiles the real
  script on macOS.

Thanks to @ebreen for reporting both and proposing the fixes.

## 0.1.0 — 2026-10-23

### Image attachments

- Remove the permanent Attach image / Paste image buttons and idle hint from the composer;
  keep draft thumbnails and loading feedback, with images available through commands, paste and drop.
- Open image previews with the original PNG/JPEG pixels instead of the small chat thumbnail,
  preserving detail when viewing at full size or zooming.
- Recognize local image paths dropped or pasted into an empty composer before slash-command
  handling, including escaped spaces and local file URLs. Keep failed imports editable.

- Handle Tern's empty image-paste signal with a bounded local clipboard snapshot; add Paste image,
  Attach image and `/attach` / `/paste-image` controls for PNG/JPEG.
- Preview, remove and send images with or without text. Keep immutable image snapshots with queued
  messages and their session destination; queue overflow retains both text and images.
- Upload through Hermes's existing attachment API immediately before the associated prompt, with
  acknowledged staging, rollback on cancellation/rejection, and reconnection after uncertain sends.
- Extend private recovery to image drafts, queues and retained sends, preserving old text records.
  Detect missing snapshots and clean up only old, unreferenced adapter-owned copies.
- Include image filenames in search and metadata in Markdown export; do not embed image bytes.

### Reliability and recovery

- Say when an approval or question was already answered in another window. Hermes reports that
  as success (`already_resolved`), so the card used to vanish as if your answer had been applied.
- Keep the shared gateway connected after failed read-only queries, pre-send validation errors,
  refused approval/question answers and malformed updates. Preserve reconnect-and-review for
  uncertain mutations and event-history gaps; allow longer session-list and model-refresh queries.
- Fix startup disconnects with newer Hermes when its shared gateway already owns the profile.
  Attach through the official bootstrap and authenticated WebSocket, translating session lifecycle,
  image admissions, Stop and pending controls. Closing Tern detaches its viewer without stopping
  the gateway. Preserve legacy stdio for Hermes versions without the shared bootstrap.
- Extend the bounded doctor startup check for cold shared gateways and report the negotiated protocol.

- Preserve all queued messages when the queue reaches eight; leave overflow in the composer.
- Hold messages during session switches and route them only to the confirmed destination.
- Pause the queue after Stop, interruption, failed turns, or a backend disconnect.
- Offer reconnect-and-resume without replaying uncertain work; keep new sessions an explicit
  choice if recovery fails.
- Save unsent ordinary drafts and queues privately by project/profile/session. Offer explicit
  restoration after restart, and leave restored queues paused. Exclude secret and clarification
  answers and ignore records owned by another live pane.
- Ignore stale session responses and release timed-out transport requests.
- Compare animation and interaction timers against deadlines so exact boundaries do not depend on
  floating-point rounding of the runner's uptime.
- Keep blocked backend pipe writes off the UI thread and terminate owned backend processes on exit.

### Conversation tools

- Search all loaded turns with `/find`, navigate matches and return to the latest transcript.
- Export loaded conversation and available tool output as Markdown without overwriting files.
- Expand `/doctor` and `--doctor` to check launcher integrity and a bounded, session-free backend
  handshake. Do not print arbitrary backend errors, stderr or credentials in the doctor report.

### Validation and documentation

- Expand CI to macOS/Linux on Python 3.11, 3.13 and 3.14. Run once per PR update and on pushes to
  main, avoiding duplicate branch-push and PR checks.
- Add regression coverage for failure, recovery, persistence, search/export and transport hangs.
- Separate the quick-start README from feature and visual-design references; add a release checklist.

### Maintenance

- Split command handling, sheets, session switching, recovery and transcript components into
  focused modules while preserving behavior and existing public imports.
