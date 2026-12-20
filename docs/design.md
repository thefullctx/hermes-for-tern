# Visual design and motion

Hermes is drawn as a conversation. Your messages are bubbles on the right; Hermes answers on the
left under its portrait and name, in the interface's own proportional face at a comfortable reading
measure of 748 pixels. Monospace is kept for what is code: commands, paths, output and code blocks.
Color is muted gold, on graphite in dark mode and warm ivory in light mode.

The work behind an answer stays out of its way. While a turn runs, its steps are one quiet list with
plain titles ("Ran a command", "Edited"), an icon, a target and a time, and the line below it says
what Hermes is doing now. When the turn finishes, the steps fold into "Worked for 23s · 4 steps";
click it to open them again. A finished turn closes with "Delivered in 23s", whose tooltip has the
tokens and Hermes's measured rate. Anything Hermes needs from you (an approval, a question, a
password) is a card in the conversation, and a failed turn is a card with **Try again**.

The message box holds the text, the attach button, the model, the thinking effort, the context in
use and one round button that sends or stops. Below it are the project, the session's name and what
Enter will do. Narrow panes drop the portrait's margin and the effort button first; send and stop
always stay.

![Hermes startup](../assets/startup.png)

[Startup entrance animation](../assets/entrance.gif).

The start screen asks "What would you like to work on?" over three suggestions and a button that
continues the last session, set in Space Grotesk. Tern does not load fonts for a program, so
`lettering.py` draws those words as images from the outlines in `design/lettering.json`; the plain
words are kept as each image's description. The HERMES wordmark writes itself in beside artwork
adapted from Hermes Agent.

Code is highlighted with Hermes's own palette: gold keywords, sky-blue functions, sage strings and
coral numbers. Tern 1.0.0 accepts a program's palette but does not apply it, so the stylesheet sets
these colors itself. Styling is scoped to this surface, and the surrounding Tern interface keeps
your theme.

### Continuous motion and visual demo

Messages rise in, streamed text is released at an even pace however bursty the model's output, and
the newest words dry from gold into the text color. While Hermes thinks in silence for a few
seconds, the spinner gives way to the pen writing the H of the wordmark, which also signs a finished
turn. These effects respect Reduce Motion and pause in hidden panes, apart from the pen's strokes
inside its images.

`scripts/record_motion.py` writes the scenes behind the previews (`assets/startup.jsonl` and
`assets/session.jsonl`); replay one with `surface-play "assets/session.jsonl" paced` in a
`tern shot` scenario to check motion frame by frame.

For a five-minute simulation inside Tern:

```sh
hermes --demo
```

It starts automatically and is visibly labelled **SIMULATED DEMO**. It runs the same native frontend
with a deterministic backend: no model requests, shell commands, or file changes. Stop works normally.
For a shorter run, use `hermes --demo 30` or `hermes --demo=30` (seconds). Ordinary `hermes` still
uses the real Hermes backend.
Demo durations must be between 10 and 1,800 seconds. The demo requires Tern and does not fall back
to the real agent in another terminal. It needs no installed Hermes command or launcher settings;
missing Tern, an incompatible Tern pane, malformed durations or extra demo options return an error
rather than invoking Hermes.
