# Session lifecycle and transition ownership

A session change is explicit in `src/hermes_for_tern/lifecycle.py`. The `Lifecycle` mix-in owns
the unresolved transition fields (`resume`, `switching`, `held_switch`, `recovering`, `restoring`
and `transition_frames`) and the helpers that begin, complete or abandon them. `Sessions`,
`Recovery`, `Attachments` and `App` use those helpers instead of clearing transition markers
independently.

## Ordering guarantee

The main loop drains backend frames before it resolves completed requests:

```python
self.read_backend()
self.check_requests()
```

A gateway bridge emits a `session.resume` response before destination events and server requests,
while the RPC reader thread may resolve the response future independently. To preserve protocol
order, frames addressed to a different session are held in a bounded `TransitionBuffer` while a
transition is pending:

- **Eligibility.** Only event or server-request frames with a `params.session_id` different from
  the currently displayed `state.session_id` are buffered. `local_error` and connection-level
  `gateway.ready` frames are still processed immediately, even when `gateway.ready` carries a
  session id before the first session identity exists. Frames for the currently displayed session
  stay live until the switch succeeds and the old transcript is cleared.
- **Ownership.** The buffer is associated with the active backend connection. The destination is
  identified by the resolved canonical live `session_id` after `session.resume` / `session.create`,
  not by the requested stored id or title.
- **Delivery.** After the session response establishes the new session identity, running state is
  applied first, then held frames are replayed in FIFO order through the normal frame processor.
  Approval and clarification requests therefore register against the new session with their
  original frame ids.
- **Failure, timeout and retirement.** A failed switch, failed/timed-out resume, explicit fresh
  session, backend failure/disconnect or reconnect discards held frames. Requests discarded by a
  live explicit failure are answered with the existing `-32601 "Session is not displayed here"`
  rejection; requests on a disconnected or retired backend are dropped without a replay. Pending
  futures are cleared, so late responses from an abandoned transition cannot mutate the current
  session.
- **Bound.** At most 512 frames are held. Overflow discards the buffer, rejects buffered requests
  while the connection is still live, and enters the explicit failed connection state with a
  reconnect message. It never resends work. Backend draining remains bounded to 200 frames per
  loop iteration.

Questions are bound to their session: `server_request()` only registers a request whose
`params.session_id` equals the displayed session, rejects unrelated or previous-session requests
with `-32601`, ignores duplicate delivery of an already pending request with the same frame id and
params, and preserves settlement/cancellation (`request.cancel`, `approval.cancelled`) semantics.
No approval or clarification is accepted, denied or answered implicitly by a transition.

## Running state

`session.resume` and `session.create` responses reconcile `state.busy` from `running` before
buffered events are replayed. A later `message.complete` can therefore leave the composer idle, a
new `message.start` can leave it busy, and a `message.start` followed by `message.complete` in the
same destination stream ends idle. The latest valid protocol frame wins.

## Message destinations

`Message.text`, `images` and `destination` are immutable identity. A message submitted during a
switch is held with the requested target and is not sent until the switch succeeds. On success,
`canonicalize_destinations()` rewrites only queued/held messages whose `destination` equals the
captured requested identity to the resolved canonical stored session id. It never rewrites
messages recovered from another session, messages with a different destination, or legacy
messages with a null destination. `send_message()` remains the final guard: a message addressed to
another session is retained with its text, image references and destination, the queue is paused,
and nothing is sent or attached until the user explicitly switches to its destination or restores
it for review.

## Transition state survival table

| Operation | Draft | Queue | Images | Pending questions | In-flight work | Session identity |
|---|---|---|---|---|---|---|
| **Create** | Preserved; typing while connecting is not cleared. | Preserved; not sent automatically. | Draft image refs preserved; demo mode keeps image loading disabled. | None pending before first session; destination frames buffered during startup are replayed after identity resolves; unrelated requests rejected. | None before first turn. | `state.session_id` becomes canonical `session_id`; `stored_session_id` comes from `stored_session_id` in the response; running snapshot applied. |
| **Switch** (`/resume`) | Current composer draft preserved; secret and answer drafts cleared. Messages submitted while pending are held separately. On success held messages move to the queue in order; only a fresh batch with no older paused work may continue automatically. | Existing queued messages survive only if all are addressed to the requested target; otherwise the switch is refused. On success, held messages append behind any surviving queue within the 8-message limit. The queue pauses during the switch; only a fresh held batch with no earlier surviving or restored paused work resumes automatically after the destination is confirmed and idle. If older paused work remains, the combined queue stays paused until explicit **Continue queue** or `/queue-continue`. | Draft image refs follow their unconsumed draft; images on held messages stay attached to those messages and destinations. | Previous-session questions are cleared with the old transcript. Destination questions are held until success and then registered; duplicates ignored, unrelated/previous session requests rejected, cancellation/settlement preserved. | Switch requires an idle session, so no active turn or image delivery is carried across. | Previous session closed after success; new canonical live `session_id` and stored id installed before buffered frames are flushed. Only destinations equal to the requested target are canonicalized. |
| **Reconnect** | Ordinary draft and draft image refs preserved; secret and answer drafts cleared. If a saved restore is pending, it is applied only after resume and only if the user has not typed a new draft. | Preserved in order, destinations untouched, always paused with a no-resubmission notice; never automatically sent. | Draft and queued/held image refs preserved; queued/restored images re-registered. Interrupted image delivery becomes a retained message for review, not a retry. | Cleared on disconnect/reconnect; old backend frames and buffered transition frames are discarded. Fresh destination questions arrive after resume and are buffered until resolved. | Previously in-flight work is represented by the retained uncertain/held message and is never resent; `message.complete`/`running` state from the replacement session updates busy later. | `session_id` clears during reconnect; resume targets `stored_session_id`; success installs the canonical live id and stored id. Old backend is retired and pending futures dropped. |
| **Restore** (recovery record) | Applied only to an empty draft/queue/images state. If the user types or imports images during an async session switch, the new draft wins, the saved record remains, and nothing is overwritten. | Restores queued messages in order with each explicit destination and capacity preserved; queue is paused and nothing is sent. Saved work is written before the old recovery file is removed. | Draft and message image references are restored and registered; missing files stay visibly unavailable for review rather than being dropped. | Does not answer or dismiss existing questions; setup is refused while busy or switching. | Saved `pending` becomes the retained/uncertain `held_message`, never an automatic submission. | Restores within the current session when no target is saved; otherwise switches/reconnects to the record's target session before applying. Legacy records without destinations remain readable. |
| **Failure** (disconnect/error) | Ordinary draft preserved; secret and answer drafts cleared; text-only messages held by a failed switch are joined into the draft. | Preserved; image-bearing held switch messages return to the paused queue with their destinations; never sent. | Draft/queued/held image refs preserved; queued/staged delivery clears active delivery/preparation state and retains the message when uncertain; no replay. | Cleared; buffered transition frames discarded; running tools marked cancelled and agents aborted; no automatic answers. | Active work becomes uncertain (`uncertain_work` and/or retained `held_message`); busy clears; no prompt or image is retried. | Displayed/stored session identity remains for recovery; connection becomes disconnected/failed; failed switch does not change the displayed session; transition markers clear. |
| **Start fresh** (explicit new session) | Draft and draft image refs preserved; secret and answer drafts cleared. | Preserved in order and paused; not sent. | Draft and queued image refs preserved; retained/uncertain messages stay held for explicit restore or discard. | Cleared; buffered frames from the retired backend discarded and never replayed. | `uncertain_work` clears and nothing is replayed; a retained uncertain/held message remains for explicit review. | `stored_session_id` clears; `session_id` clears until `session.create` returns the new canonical id and stored id; old backend is retired. Initial resume fallback before any session exists is refused during recovery/restore instead of silently changing sessions. |
