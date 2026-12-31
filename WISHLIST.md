# Abra wishlist: responsive clients, recoverable turns

**Living roadmap.** See [HTTP](docs/HTTP.md) and [TUI](docs/TUI.md) for existing contracts.

### Shipped foundation (v0.10.3)

Several core pieces of this roadmap are already implemented:

- Server-side execution phase events (`preparing`, `waiting_for_provider`, `streaming`, `executing_tools`, `waiting_for_tool`, `committing`, `completed`), `src/progress.hydro`, and `src/metrics.hydro`.
- Request receipts, authenticated request lookup, and terminal `done`/`error`/`cancelled` frame handling.
- Asynchronous Road attachment, background history reads, and incremental replay.

### Remaining priorities

Make a turn independent of the connection delivering it and the tab displaying it. Use the same rules across loopback, Silph Road, Tailscale and HTTPS. Keep the native binary, HTTP/SSE, isolated execution workers and append-only journal. Changing transports would not tell us whether a lost prompt ran.

Three observations from the Road audit set the priorities:

- A delayed notification for turn A let a dropped prompt B appear successful. Only evidence about B can settle B.
- Delaying TCP close by one second held the composer busy for about one second after `done`. Application completion must not wait for teardown.
- Delaying LINK setup by 500 ms delayed typing by 502 ms. Moving only the health probe off the UI thread is insufficient.

## Give each decision one owner

```text
Input -> tab intent -> client session state -> I/O commands -> HTTP/Road
                            ^                                    |
                            +------ parsed events and results <--+
                            |
                            +-> transcript changes -> frame scheduler -> terminal

HTTP -> session coordinator -> execution worker -> providers and tools
               |                    |
               +<-- checkpoints ----+
               +-> ordered journal commits -> acknowledged state -> SSE / LINK / snapshots
               +-> sequenced live previews (not proof of a commit)
```

These are ownership boundaries, not a thread or service per box. Keep one writer per session on each side. A state transition consumes an input, updates owned state and emits commands. Slow work returns a result through the event loop; it never edits a tab or renders directly. Serialize decisions **within** a session, not waits across sessions.

| Owner | Owns | Must not decide |
| --- | --- | --- |
| `src/server.hydro` | Socket readiness, authorization, routing, listener flow control | Whether a disconnected request succeeded |
| Session coordinator + proposed `src/turn.hydro` | Admission, request-to-turn mapping, lifecycle, controls, commit order | Whether a client is watching |
| `src/journal.hydro`, `src/session.hydro`, `src/storage.hydro` | Durable records, checkpoints, recovery and spills | Provider context or display layout |
| Execution workers and adapters | Inference, tools, progress, cancellation acknowledgments | Client retries or transcript placement |
| `src/http.hydro`, `src/client.hydro`, proposed `src/connection.hydro` | Framing, transport, lease and subscription lifetimes | Turn outcome from socket state |
| Proposed `src/sync.hydro` | Per-session event ordering, pending requests, snapshots and recovery | Rendering or automatic prompt replay |
| Proposed `src/transcript.hydro` | Messages, tool groups, metadata and copy text for live and replay | Socket lifetime |
| Proposed `src/tabs.hydro`, existing `src/tui.hydro` | Drafts, queues, selected view, input, layout and frame scheduling | Network waits or durable acceptance |
| Proposed `src/metrics.hydro` | Correlated timings, counters and failure reasons | Control flow or user content |

Let `src/agent.hydro` wire these pieces together. Extract a boundary when moving its state and tests, not by splitting the file first. Keep `src/context.hydro` disposable: neither provider context nor rendered history is a receipt.

## 1. Make a submission recoverable

1. **Before sending**, assign a client `requestId` to one intent. Retain its session, prompt, attachments and queue position separately from the editable draft. A deliberate repeat gets a new ID. Persist the pending identity before dispatch for restart recovery; protect local data and respect ephemeral mode.
2. **On admission**, serialize lookup and creation by `(sessionId, requestId)`. Check duplicates before the busy check. Bind the original payload and options to a server `turnId` in the same durable acceptance record as the prompt. Matching duplicates return the existing status; conflicting reuse is rejected. Neither starts another worker. Rebuild the lookup from history after restart, not just the latest replay buffer.
3. **After commit**, acknowledge the same identity for streaming and async submissions and allow execution. Preserve the existing async durability guarantee. Expose authenticated request lookup independent of the currently active turn. Ephemeral sessions can only promise recovery within their lifetime.
4. **During execution**, checkpoint dispatch before external effects and record results before dependent work. A crash between those records leaves an uncertain effect, not permission to run the tool again. Surface it for verification. Deduplicating admission does not guarantee exactly-once external effects.
5. **On settlement**, commit the terminal outcome and release the turn before publishing its terminal result. If persistence fails, report the failure and reconcile from the last checkpoint; never publish a successful commit that did not happen.

On disconnect, look up **that request**. Follow an accepted active turn, apply a committed result, or show the retained submission as unconfirmed. A negative lookup can race a delayed POST. Never automatically resend an uncertain prompt, consume its queue entry as successful or let a later prompt silently overtake it. Keep typing available throughout. Transcript growth, turn counts, deltas and `busy:false` cannot prove acceptance.

**Example:** B is dropped while A's completion is in flight. A's notification may update the transcript. It cannot remove B from pending submissions. If B did reach the server and C has since completed, B's receipt still identifies B.

### Separate execution, observation and cancellation

- Execution: `accepted -> preparing -> waiting_for_provider -> streaming -> executing_tools / waiting_for_tool -> committing -> completed | cancelled | failed`. Allow repeated provider/tool cycles, tool-only replies and early exits through commit. Record interruption explicitly when recovery cannot establish an outcome.
- Observation: pending, following, caught up or uncertain. Losing an observer is not a worker failure. Preserve explicit `cancelOnDisconnect` and acknowledged background handoff semantics.
- Control: target abort and steering at the acknowledged turn, retaining stale-control rejection. Distinguish requested, acknowledged, settled and unconfirmed cancellation. Completion may win the race. Never imply that cancellation rolled back a tool effect.

Have native providers, ACP, Copilot, native tools, MCP, Chai and subagents report through this contract. Keep adapter-specific progress and safe retry rules, especially after output or side effects begin. Do not equate a quiet provider with a broken connection.

## 2. Reconcile one ordered session view

Use a versioned, capability-negotiated envelope across prompt SSE, follow/replay, session notifications (LINK) and snapshots. Include only applicable fields. Keep existing `Last-Event-ID` resume semantics.

| Field | Meaning |
| --- | --- |
| `sessionId`, `sessionRevision` | Session identity and monotonic committed change number, including branch changes; not a message count or leaf position |
| `requestId`, `turnId` | Client intent and accepted execution |
| `eventSequence` | Ordered position within that turn, including transient deltas; not a durable revision |
| `messageId`, `type` | Stable logical message where applicable and the operation to apply |

- **Prompt and follow share one consumer.** Apply each event once in order. Advance the cursor only after applying its state change. Ignore duplicates, recover gaps and reject mismatched turns. A new turn's sequence cannot fill an old gap.
- **LINK is a hint.** Track the highest advertised revision separately from the highest fully applied revision. Coalesce hints. If SSE already supplied the change, do nothing. Otherwise fetch missing changes or a snapshot. A counter in `done` alone does not prove all history is present.
- **Snapshots have a precise boundary.** Subscribe first, then load a consistent snapshot with revision and the active turn cursor it actually covers. Buffer newer events and apply them after installation. If partial text is absent, replay from its last included boundary. Reject stale results; on overflow or an expired cursor (`409`), resynchronize that session without resubmitting.
- **`done` ends the stream, not necessarily successfully.** Give the HTTP consumer distinct continue, finished, cancelled and failed outcomes. On a complete, validated terminal frame for this turn, honor `ok`, prior errors and cancellation, settle once and release the composer. Do not append final text twice. Close asynchronously. A partial frame, malformed result or premature EOF is not success.

Roll out readers before requiring new fields. For older peers retain existing wire compatibility, refresh conservatively and show uncertainty where identity cannot be proved. Never fall back to guessing from history length. Update `docs/HTTP.md` when each contract ships.

## 3. Recover only what failed

Model transport (offline, connecting, online), lease (valid, renewing, approval needed) and each session attachment (detached, subscribing, syncing, following, unavailable) independently. A healthy tunnel does not imply a valid lease or an existing session.

| Signal | Smallest recovery |
| --- | --- |
| LINK EOF during a healthy turn | Reopen that subscription and check its revision; leave the prompt stream and other tabs alone |
| Prompt stream lost | Resolve the request and resume the matching turn after the applied cursor |
| Missing revision or expired replay | Reconcile only that session |
| Session deleted or unavailable | Stop attachment retries, keep the draft and report the session state |
| Expired lease | Share one renewal per peer; require approval when revoked, never bypass pairing |
| Server restart | Rediscover the endpoint, invalidate old connection results and reattach affected sessions by identity |
| Tunnel unavailable | Retry immediately, then back off with jitter; reset after meaningful recovery, not just a successful health probe |

Move discovery, health checks, renewal, LINK connect and header reads, history fetch, parsing and reconciliation preparation off the composer path. Use pollable I/O or existing worker mechanisms. Tag results with peer, session, attachment generation and base revision. Discard obsolete completions and close their resources. A valid inactive tab may update its own cache, never the selected tab's draft. Cancel obsolete jobs on close. Avoid retry loops when health succeeds but attachment fails.

Track transport bytes/heartbeats, worker activity and meaningful progress separately. Use missed advertised heartbeats to detect half-open streams and resume them. Heartbeats do not trigger redraws or history loads. Show whether Abra is reconnecting, waiting for a provider or running a tool. Do not impose a maximum turn duration.

### Bound memory without losing ordering

Keep the server's 1 MiB listener backlog as backpressure, not a maximum replay size. Give each listener a replay cursor and an offset within the current frame. Refill on writable readiness, including frames larger than the queue. Use the same ordered source for replay and live delivery so newly arriving events cannot overtake catch-up. A slow observer must not stall the worker or other listeners.

Bound retained replay separately. Evict only with a reconstructible snapshot/checkpoint or spill path. Report expired cursors explicitly; if retention overtakes an open reader, signal resync rather than silently skipping bytes. Never treat an eviction as a failed turn.

## 4. Render messages, not network callbacks

- Keep partial text, message identity, timing, model, tool groups and applied cursor together in session presentation state. Snapshot, follow, reconnect and tab suspension must preserve the same logical message. Discarding an HTTP parser must not discard copy text.
- Use one live/replay projection. Finalize text, its copy/model/time footer and pending tools as one visible change at `messageEnd`. Give every completed text message its own footer, including intermediate replies. Keep tools expandable while running, commit groups between messages and never cut prose at blank lines. Tool-only messages get no empty footer.
- Prioritize input, then drain ready events fairly across sessions. Show the first token promptly; coalesce subsequent text, tool updates and dirty regions using measured frame cost. Preserve all semantic events even when skipping intermediate paints. Keep expensive wrapping and terminal backpressure out of network callbacks. Preserve native scrollback.
- Activate cached tabs immediately. Show per-tab loading or stale state while cold history, subscriptions and provider/MCP setup proceed asynchronously. Keep drafts, queues and scroll position local to the tab. Do not tear down shared integrations merely because focus changed.

## 5. Keep storage latency local to a session

Leave socket readiness, routing and short state transitions in the server loop. Measure catalog writes, journal loads, history reconstruction, tool-output projection, snapshot construction and notification fan-out. Move expensive work to ordered jobs. Read jobs return revision-tagged results; serialize writes **before** they reach storage, not by discarding stale acknowledgments after a write. A slow disk in one session must not block another session's heartbeat.

Measure append and sync costs before batching. Combine related presentation metadata within a commit when safe. Never merge across the barriers for acceptance, tool dispatch, tool result or terminal outcome. The tradeoff is more explicit pending states and recovery work in exchange for responsiveness without weaker durability.

## Delivery order and release checks

Ship small vertical changes with their regression cases. Use isolated homes, mock providers, PTYs and controlled delays. Exercise loopback, Silph Road and explicit HTTP/HTTPS sessions.

| Order | Change | Evidence required |
| --- | --- | --- |
| P0.1 (done) | Terminal frame handling; remove inferred success | Delay EOF by one second; split and truncate `done`; send `error` then `done`. Verify prompt readiness and actual outcome. |
| P0.2 (done) | Display execution phases and immediate local feedback | Show `Sending…` immediately on Enter, then server-emitted phases (`Accepted`, `Preparing context…`, `Waiting for provider`, tool status, `Saving…`) independently of connection state. |
| P0.3 (done) | Unified remote connection recovery (Road, HTTP, HTTPS, Tailscale) | Background reconnection, SSE idle liveness detection, automatic interrupted-stream resume, and non-blocking recovery across all remote transports. |
| P0.4 (done) | Persist submission identity and resolve reconnect intent | Persist `requestId` with queued intent; distinguish not-sent, possibly-sent, and accepted submissions during reconnect so Enter never leaves an ignored submission or duplicates execution. |
| P0.5 (done) | Eliminate fresh connections per prompt (HTTP/HTTPS) | Reuse or pre-establish persistent connections for prompt streams while keeping a separate connection for abort/steering and never auto-retrying uncertain POSTs. |
| P1.1 (done) | Faster durable acceptance and duplicate admission | Return `requestId` + `turnId` in ack, consolidate acceptance writes, resolve matching concurrent submissions before `409 session busy`. |
| P1.2 (done) | Asynchronous tab activation, startup and storage isolation | Remove remaining synchronous startup health checks, initial LINK setup, cold tab history reads, ACP/MCP teardown on focus change, and cold LINK snapshots on the server loop; index receipts by ID. |
| P1.3 (done) | Observability accuracy and persistent message projection | Fix misattributed timestamps/replay byte counts/loopback buckets; instrument Enter → local feedback → ack → first delta → settlement → ready; keep logical messages across reconnects. |
| P2.1 (done) | Direct Unix socket Road discovery and degraded/capability feedback | Query Silph Road's local Unix control socket directly before falling back to subprocesses; display degraded tunnel state and outdated-peer capability hints in `/road`. |
| P2.2 (done) | Explicit replay eviction and seamless client resync | Return HTTP `410` (`event_expired`, `resync: true`) on evicted `Last-Event-ID` cursors and emit SSE `event: resync` on clean frame boundaries when retention overtakes a live reader; resync clients cleanly without failing turns or losing drafts. |

Extend `tests/test_road.py`, `tests/test_server.py`, `tests/test_history.py`, `tests/test_steering.py` and `tests/test_acp.py` where each behavior is observable. Add a Road target to `Makefile` and CI. Change `bench/road_e2e_bench.py` to verify the draft, next accepted prompt and execution counts instead of waiting for a reconnect notice. Silent recovery is valid.

### Measure what the user waits for

Correlate request, turn and session IDs without logging prompts, tool payloads or credentials. Use monotonic intervals within each process, not differences between unsynchronized host clocks. Record submit, send, durable acceptance, provider request/first byte, server/client first delta, first visible frame, last visible delta, durable completion, `done` received and composer ready. Track reconnect reasons, replay bytes, queue depth, refresh time, render cost, sync latency and event-loop lag.

Report sample counts and P95 separately for loopback, Road and injected delay. Isolate provider delay from tunnel delay. These are engineering targets, not runtime deadlines:

| Interaction | Target |
| --- | ---: |
| Keystroke to visible edit, normal / reconnecting | <16 ms / <32 ms P95 |
| Cached tab activation | <16 ms P95 |
| Received delta to visible frame | <33 ms P95 |
| Complete `done` received to composer ready | <33 ms P95 |

**Correctness gates:** zero silently lost submissions, duplicate executions caused by recovery, unnecessary reconnects on healthy turns or network waits on the composer path. A fast UI that reports the wrong outcome fails the release check.
