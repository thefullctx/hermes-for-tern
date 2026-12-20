# Hermes for Tern

**Your agent, at home in Tern.**

A native [Tern](https://stencil.so/) frontend for [Hermes Agent](https://github.com/NousResearch/hermes-agent).
Type **`hermes`**, just as you normally would. Inside Tern, your conversation is rendered as
native Markdown, tool rows, subagents, buttons and a docked composer. In other terminals, the original
Hermes interface starts normally.

Hermes owns the agent. Tern owns the drawing. This adapter connects their existing protocols;
it does not patch Hermes, scrape ANSI output or embed a web chat.

> An unofficial community frontend. It is not affiliated with or endorsed by Nous Research,
> the makers of Hermes Agent, or by Stencil, the makers of Tern.

## Install

Prerequisites:

- macOS or Linux, Python 3.11+, Git and [uv](https://docs.astral.sh/uv/).
- Tern with Surface Protocol v1, `dock`, and the native component vocabulary.
- A working Hermes Agent installation and model configuration.

Install it, then let it take over `hermes` inside Tern:

```sh
uv tool install git+https://github.com/thefullctx/hermes-for-tern
hermes-for-tern --install
```

If your shell cannot find `hermes-for-tern`, run `uv tool update-shell` and open a new terminal.

Then open Tern in your project and run:

```sh
hermes
```

The installer saves your existing launcher beside it as `hermes.before-tern` and installs
a small wrapper. It never modifies the Hermes repository, dependencies, credentials or
approval configuration. `hermes-for-tern --doctor` checks the installation and the connection to Hermes.

To get the newest version later, run `uv tool upgrade hermes-for-tern`. The wrapper keeps working.

**Installed from a checkout before?** Run `hermes --uninstall` first, then the two commands above.
To keep working from a checkout instead, see [CONTRIBUTING.md](CONTRIBUTING.md).

If you also use omh, its own TUI keeps its look inside Tern: `omh` starts `hermes --tui` in the same
terminal, and the wrapper passes that launch straight through. To let Tern take over that launch
too, set `"omh_tui_passthrough": false` in `launcher.json` in `$XDG_CONFIG_HOME/hermes-for-tern/`
(by default `~/.config/hermes-for-tern/`).

To try it without installing the wrapper, run `hermes-for-tern` inside Tern.

## Preview

![Hermes for Tern: tools, subagents, a highlighted code block and a delivered turn](assets/screenshot.png)

[Animated session](assets/demo.gif). These previews were rendered by Tern itself, not mocked up in
a browser: a scripted turn (streaming, a failing test run, subagents and a fix) is played through
the real state and views, frame by frame, and replayed into a headless Tern. The events are
illustrative, so no model was called. The account avatar is Tern's headless test identity.

To re-record the scenes and render every preview image (needs Tern and ffmpeg):

```sh
./scripts/render_previews.sh
```

### Try the demo

Inside Tern, run `hermes-for-tern --demo 30` for a labelled simulation. It makes no model
requests, runs no tools, and changes no project files. `--demo` defaults to five minutes;
`--demo 30` and `--demo=30` accept durations from 10 to 1,800 seconds. Demo mode does not require
installed Hermes or launcher settings and never falls back to the real Hermes command: missing Tern,
incompatible capabilities, malformed durations and option combinations return an error.

The [visual design and motion notes](docs/design.md) describe the interface and its previews.

### Backend compatibility

The default backend uses Hermes's managed launcher and official gateway bootstrap to attach to
its shared gateway. It starts an owner through that bootstrap only when one is needed. Closing
this frontend detaches its viewer; other chats and the shared gateway keep running. No second
database writer or gateway lock bypass is used.

Older Hermes builds without the gateway bootstrap retain the original
`<original-hermes> --run-module tui_gateway.entry` backend. A failed shared connection never
falls back to a second writer. The adapter adds its own WebSocket dependency without changing
Hermes's managed environment.

For a conventional Hermes virtualenv installation without `--run-module`, specify its backend:

```sh
hermes-for-tern --install --backend '/absolute/path/to/hermes-venv/bin/python -u -m tui_gateway.entry'
```

That interpreter must have Hermes's dependencies and its modules must be importable from your
project directory. For example, install Hermes into its own virtualenv as an editable package.
Do not install Tern dependencies into Hermes's managed environment.
The explicit stdio override is for compatible older installations; newer Hermes refuses it when
a shared gateway owns that profile. Omit the override to use automatic shared-gateway attachment.

`--target /path/to/bin/hermes` can instead create a wrapper in a different directory placed
earlier in `PATH`, preserving the existing launcher at its original location.

## Core features

- Streamed Markdown, highlighted code, tool output, and live subagent controls.
- Native approvals, clarification questions, and masked secret input.
- PNG/JPEG image paste and path attachments, with previews and recovery alongside each message.
- Model selection, Hermes commands and skills, session names, resume and switching.
- Up to eight queued follow-ups, with explicit pause/continue after Stop or failure.
- Reconnect and resume after a backend crash, without automatically replaying work.
- Private recovery of unsent ordinary drafts and queues across frontend restarts.
- Search across loaded history and export to Markdown.

See the [full feature reference](docs/features.md) for details.

## Images

Paste a copied image into the composer, drag in an image file, or use `/paste-image`.
Use `/attach` to enter a local path, or `/attach /path/to/image.png` to import it directly.
Text and images travel together; sending without text is supported. Each preview has a **Remove**
button. Images queued during a turn are uploaded only when their own message is ready to send.

The defaults are four images per message, 8 MiB per image, and 20 megapixels. PNG and JPEG are
supported. On macOS clipboard import uses the system clipboard; Linux needs `wl-paste` for Wayland
or `xclip` for X11. Over SSH, use a path on the machine running this frontend. Tern's current SDK
signals an image paste without carrying its bytes, so clipboard import requires a clipboard
accessible to that machine. Hermes must support shared-gateway image admissions or the legacy
`image.attach_bytes` / `image.detach` APIs, and the selected model/provider must accept images.

Draft and queued images are saved as private snapshots, so changing the clipboard or source file
does not change a queued message. After an uncertain send, reconnect and review **Restore message**
before resending. See [image limits and recovery](docs/features.md#image-attachments) for storage,
cleanup, and export details.

## Recovering work

On a disconnect, choose **Reconnect and resume** or type `/reconnect`. Your draft and queue stay
available. Previously submitted work may already have changed files; it is never automatically
resent. A message Hermes refused returns to the composer; one it never acknowledged is kept for review.
If resume fails, retry or explicitly choose **Start new session**. Queued messages remain
paused until you choose **Continue queue** (`/queue-continue`); **Discard queue** (`/queue-discard`)
removes only queued messages.

After a frontend restart, **Restore saved text** (`/recover`) opens the saved text's own session,
restores its draft and queue, and sends nothing. Clear your current draft and queue first. Each
restored message keeps its own destination; a message intended for another session stays paused
and is not rewritten to the resumed session. Saved text is isolated by project, profile and session under
`$XDG_STATE_HOME/hermes-for-tern` (default `~/.local/state/hermes-for-tern`), in private files.
Ordinary text is saved at most twice a second, with immediate saves on submission and normal exit;
a sudden kill can lose the most recent half-second of typing. Secret and clarification answers
are excluded. **Discard saved text** deletes an offered recovery record.

Use `/find <text>`, `/find-next`, `/find-previous`, and `/find-close` to search loaded history.
Use `/export /path/to/conversation.md` to save it as Markdown. Export includes available full tool
output; cleared/unloaded history and output Hermes did not store cannot be reconstructed.

## Keys

| Key | Action |
| --- | --- |
| Enter | Send a prompt, answer a clarification, continue a multi-choice question, allow once on a pending approval, or switch model with the sheet open |
| 1–9 | Pick the choice shown on an approval or clarification card |
| Shift+Enter / Alt+Enter | Insert a newline |
| Ctrl+C | Stop an active turn, or clear the draft; a second Ctrl+C within two seconds exits, so a stray press never does |
| Escape | Stop the active turn; deny a pending approval; put the model sheet away |
| Ctrl+D with an empty draft | Exit |
| ↑ in an empty composer | Bring back your last message, with its images |
| ↑/↓ in a draft | Move between its lines |
| `/` on an empty draft | Opens the command list; keep typing to narrow it, ↑/↓ to move, Tab to complete, Enter to run, Escape to close |
| With the model sheet open | Type to filter, ↑/↓ to move the cursor, Enter to switch, Escape to close |
| While watching a subagent | Type a line to steer it, Enter to send, Escape to stop watching |
| Native selection / undo shortcuts | Handled through Tern's edit and undo events |

The composer stays editable while Hermes works: `Enter` holds your message and sends it the moment
the turn ends, rather than discarding it. **Send now** on a waiting message, or `/steer <text>`, gives it
to Hermes with its next step, without stopping the turn. Digits only pick a clarification option while
the answer box is still empty, so typing a number into a free-text answer types a number. Approvals work the same way:
once you have started a message, digits and `Enter` belong to it, and the card's buttons and Escape
still answer. `Enter` only ever allows once; anything broader takes its digit or a click.

`/model`, `/steer`, `/btw`, `/bg`, `/name` (also `/title`), `/resume` (also `/sessions`), `/undo`, `/context`, `/cost`, `/doctor`, `/clear`, `/stop`, `/help` and
`/quit` (also `/exit`) are answered in the pane; every other slash command goes to Hermes, which runs
it or says it does not know it. A command that is refused returns to the composer. A message that
starts with a path, such as `/usr/local/bin`, is sent as a message. Nothing else typed after a `/` is sent to the model as a message.

Type `@` to point Hermes at a file or folder: pick one from the list with ↑/↓ and `Tab` or `Enter`.

## Restore the original command

```sh
hermes --uninstall
uv tool uninstall hermes-for-tern
```

Keep that order. If the tool is removed first, `hermes` starts the original interface, and the wrapper
stays until you move `hermes.before-tern` back over it.

To temporarily use the original interface even inside Tern:

```sh
hermes --plain
```

`TERN_TSP=0 hermes` also disables surface detection. Before updating a Hermes
installation that replaces its outer `hermes` launcher, uninstall the wrapper.
The uninstaller validates the complete managed wrapper, including its marker, interpreter
environment and argument forwarding, and refuses to overwrite a launcher that somebody changed
after installation.

## Architecture

```text
Tern pane ⇄ Surface Protocol ⇄ Python adapter ⇄ private bridge ⇄ Hermes shared gateway
```

- `launcher.py`: reversible installation, surface detection and original-command fallback.
- `rpc.py`: bidirectional transport, request matching and backend lifecycle.
- `gateway_bridge.py`: authenticated shared-gateway attachment, protocol translation and viewer
  detachment; legacy stdio fallback only when Hermes lacks its gateway bootstrap.
- `state.py`: ordered transcript and pending-request state.
- `editor.py`: composer text/caret state and UTF-16 edit translation.
- `views.py`: semantic native components: turns, tools, subagents, questions and the dock.
- `design.py` and `design/`: packaged artwork, the palette with code colors, styles and motion.
- `demo_backend.py`: isolated simulation using the same JSON-RPC event path.
- `app.py`: UI event loop, streaming updates, approvals, clarification, interruption and reconnect.
- `lifecycle.py`: explicit session-transition ownership, bounded transition buffering and ordering.
- `recovery.py`: private, atomic storage of unsent ordinary drafts and queues.
- `diagnostics.py`: bounded startup and capability checks without an agent session.
- `transcript.py`: search and Markdown export of loaded conversation data.

The UI polls Tern input continuously while a background reader queues Hermes events.
Render updates are batched at roughly 30 Hz; the SDK handles diffing, credits and terminal cleanup.
The backend runs in a separate process with private pipes. Its stdout never reaches the pane directly.
Transition ownership and what survives each operation are documented in
[docs/lifecycle.md](docs/lifecycle.md).

## MVP boundaries

One live conversation per pane at a time. Recovery uses Hermes’s stored session and locally saved
ordinary drafts; it cannot reconstruct work Hermes did not store. Attachments, voice and desktop
browser bridges are not implemented. A session that runs for hundreds of turns
draws its newest 60 and says how many are left out (`… N earlier turns`), so a pane stays responsive
however long Hermes works; the transcript itself is not trimmed, and `/clear` still empties it. Hermes's other session commands
(`/new`, `/branch`, …) are not offered, since the pane follows one session at a time; `/resume` is
this pane's own.
Subagents show their goal, status, current tool and totals, nested by parent; click one to watch its
live transcript, steer it a line or interrupt it. The visual demo shows
sequential work phases, not subagents.
Unsupported Hermes launch flags fall back to the original interface rather than being silently discarded.
Hermes's one-string asks (`sudo`, `secret`, `vault.unlock_prompt`, `vault.code`) are answered in the
composer, masked; the answer is sent and kept nowhere. Other server requests — `tour`, `preview.act`,
`preview.read`, `terminal.read`, `window.read`, `vault.save_login` and the desktop bridges — receive an
explicit unsupported-method error so they cannot leave the agent waiting indefinitely.

In a narrow pane the thinking-effort button gives way first; the model, context use and the send or stop
button stay.

Tern's inline surface disappears when you return to the shell prompt. Hermes owns durable conversation
storage; the Tern transcript is not a persistence layer. Multiplexers such as tmux disable SDK detection.
Long tool output is visually truncated at 48,000 characters in this MVP; the row states how many
characters it left out.

## Validation

The automated suite covers message ordering, Unicode editing, approvals, session routing, queue
limits and pausing, reconnect/resume, saved drafts, search/export, bounded diagnostics, hung pipes,
launcher restoration, and the isolated demo.

```sh
uv run pytest -q
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
```

CI runs macOS and Linux with Python 3.11, 3.13 and 3.14. The
[release checklist and validation record](docs/release-checklist.md) distinguish controlled backend
checks from live Hermes checks and list remaining validation limits.

## Contributing

Bug reports, ideas and pull requests are welcome; every change is reviewed before it is merged.
See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, checks and the interface's house rules, and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## License and attribution

MIT. This is an independent integration, not an official Nous Research or Stencil product.
The composer was adapted from Stencil's MIT-licensed Python chat example, and the startup artwork
from Hermes Agent. The start screen's lettering is Space Grotesk, under the SIL Open Font License; see `THIRD_PARTY_NOTICES.md`.
