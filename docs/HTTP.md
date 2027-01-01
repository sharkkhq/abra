# Abra HTTP API v1

Abra's terminal and custom web clients can share the same sessions. The wire format is Abra's own HTTP/1.1, JSON and server-sent events (SSE). An OpenCode frontend needs an adapter for these routes and event names.

## Connecting

`abra server start` prints the base URL and is safe to run concurrently. Interactive `abra` starts that service automatically. A startup lock serializes discovery, a lifetime lock identifies the running service, and clients check its PID against `/v1/health`. A stale file after a crash is replaced on the next launch. The service outlives terminals. `abra server status` checks it and `abra server stop` shuts it down. `abra server restart` holds the startup lock across shutdown and startup, starting the service if absent. Shared terminals rediscover the new endpoint and reattach without replaying prompts. Other API clients must reread discovery before reconnecting.

The managed server binds `127.0.0.1`. Its private `~/.abra/server.json` contains `pid`, `port` and `token`. Read it on the server host. Reread after a restart; both the port and token can change. Port 7742 is preferred. A bind conflict produces a warning and a kernel-assigned free port. An occupied port alone never identifies an Abra server.

For an independent foreground process, run `abra serve --host 127.0.0.1 --port 0`. Supply `ABRA_SERVER_TOKEN` in the service environment or `--token`; otherwise the foreground server prints a generated token once to stderr. Protect that output. `abra --connect URL` accepts the same environment variable or `--token`. Configure providers and sign into ACP agents on the server machine. The server inherits its startup environment and caches the discovery catalog; restart it after changing credentials, installed agents or provider catalogs.

**Security:** Except for local `GET /v1/health`, send `Authorization: Bearer <token>` on every request. This is a single trusted account. The token grants access to every session, files readable by the account, and enabled tools including shell execution. `--readonly` restricts tools to read and grep; it provides no filesystem sandbox. The shared server detects an active [Silph Road tunnel](../README.md#silph-road) automatically; use `{}` in private `~/.abra/road.json` to stay loopback-only. Foreground `abra serve` does not enable discovery. The managed server shares one session catalog across both sockets. The Road listener requires a separate bearer for all `/v1` requests, even health, and relies on the encrypted tunnel for confidentiality. Automatic mode exposes only a service marker (`GET /road/info`) and the device pairing handshake under `/road/` before authorization. Signed challenges bind both tunnel endpoints and fresh nonces. Only approved leases authorize the API. `/v1/shutdown` and `POST /v1/road` (device approvals and revocation) are restricted to the authenticated local managed listener. For a UI hosted elsewhere, use SSH forwarding or a private authenticated TLS proxy, protect the UI with its own login and CSRF checks, and inject the Abra token on the backend. Keep it out of browser code, URLs and logs. Abra itself serves cleartext HTTP. Disable proxy buffering for SSE and allow long-running responses. Treat messages, tool results and plugin output as untrusted text when rendering.

### Minimal backend example (Node.js 20+)

Run on the Abra host after starting the service. This sends a real prompt to the configured provider. For another host, supply the protected upstream URL and token from your deployment instead of reading the local file.

```js
import { readFile } from 'node:fs/promises'
import { homedir } from 'node:os'

const { port, token } = JSON.parse(await readFile(`${homedir()}/.abra/server.json`, 'utf8'))
async function api(path, body, stream = false) {
  const res = await fetch(`http://127.0.0.1:${port}/v1${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      Accept: stream ? 'text/event-stream' : 'application/json',
    },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`Abra ${res.status}: ${await res.text()}`)
  return stream ? res.body : res.json()
}

const { id } = await api('/sessions', { title: 'Review', readOnly: true })
const stream = await api(`/sessions/${id}/prompt`, { message: 'Summarize this project.' }, true)
for await (const chunk of stream) process.stdout.write(chunk) // forward SSE bytes unchanged
```

Use a streaming `fetch` or your backend's SSE relay. Native browser `EventSource` cannot set a bearer header. Write JSON bodies with `Content-Length`; request `Transfer-Encoding` is unsupported. The server closes each connection after its response. Headers are limited to 16 KiB. Authenticated request bodies must fit the JSON parser's 32-bit length range and available memory.

## Discovery and sessions

All paths below are relative to `/v1`. Use the returned opaque session ID for `:id`.

`Abra-Protocol: 1` and `Abra-Features` advertise support on HTTP responses without a separate handshake. Older hosts without these headers use full snapshots. `catalogETags` in capabilities indicates conditional reads. Send the quoted `ETag` from a previous catalog response in `If-None-Match` to receive a bodyless `304` if unchanged. Applies to sessions, models, providers, tools and capabilities. Root catalogs and session snapshots support sequential HTTP/1.1 keep-alive; authenticate every request. Never retry an uncertain mutation.

With `historyRecent`, `GET /sessions/:id?recentMs=1800000` returns complete turns ending within 30 minutes of the latest committed message. To expand the snapshot, append `&before=N` with the previous `messageOffset`: the window ends at the last turn before N, skipping idle gaps, and newer messages remain included. Use `?from=N` to refresh from the same positive offset as new messages arrive. Omit the query for full history.

When a snapshot includes `historyEpoch`, refresh with `GET /sessions/:id?since=EPOCH:COUNT` using its full `msg_count`. An `appendFrom` equal to COUNT means append only the returned records, retaining the old window. An empty delta still updates metadata. Without `appendFrom`, replace the window. Epochs and stream IDs require lossless integer handling. A reset, journal change outside the server, or restart can invalidate cursors.

`Abra-Compact: tools` opts into display-only snapshots. When `compactTools` is true, some tool results have an empty body, `outputBytes` and an opaque `deferred` key. Resolve one with `GET /sessions/:id?output=EPOCH:KEY` for `{output}`. On `409`, refresh instead of reusing the key. Omit the header for exports or model input.

Managed clients can request `GET /sessions/:id/link` with `Abra-Snapshot: recent`. A response with `Abra-Snapshot: N` starts with exactly N bytes of snapshot JSON followed by SSE notifications. Without that header, the stream is notifications only; fetch history separately. A compact opening snapshot can include ordered `turnFrames` and a `turnCursor` for a running turn. Apply the frames once, then follow `/events` with that cursor.

With `historyTail`, `GET /sessions/:id?tail=N` returns the last N committed messages. All ranges include matching cards and response metadata at absolute positions. `msg_count` remains the full count; `messageOffset` (default zero) is the number omitted. Older servers may ignore unknown parameters and return the full snapshot.

| Method and path | Behavior |
| --- | --- |
| `GET /health` | Public on loopback: `{ok, version, protocol, road, pid, port, sessions}`. `road` reports whether a listener is bound. |
| `GET /capabilities` | Version, supported operations, default `cwd`, `defaultModel`, tool settings, agents, skills and plugin commands. |
| `GET /providers` | Configured provider IDs, wire types and default models. Credentials and endpoint overrides are omitted. |
| `GET /models` | Array of `{id, name, provider}` plus optional `wire` and `efforts`. Use the full ID; append `#effort=high` only when offered. |
| `GET /tools` | Default native tool schemas, including `inputSchema`. |
| `GET /sessions` | Metadata array without transcripts. |
| `POST /directories` | Send `{}` for the server default or `{"path":"/absolute/host/path"}` to navigate. Returns `path`, `parent` (empty at root), sorted `children` directory names and `recent` paths (unique, newest session creation first; empty when `path` is supplied). Does not create a session. |
| `POST /sessions` | Create with `{}` or the options below. Returns `201` with session metadata. |
| `GET /sessions/:id` | Metadata (including monotonic `sessionRevision`) and committed `messages` in conversation order. `streaming` indicates a live prompt or skill turn that `/events` can follow; `busy` also includes non-streaming operations. Optional `toolCards` contains display-only ACP completions (`message`: number of preceding messages, `offset`: byte offset in the assistant reply, `name`, `target`, `output`, `failed`, `wall_ms`) or native outcome annotations (`native:true`, `message`: zero-based tool result index in `messages`, `failed`, `wall_ms`). Either can include `negative:true` for a probe miss. |
| `GET /sessions/:id/requests/:requestId` | Authoritative durable request receipt lookup: `{requestId, turnId, status, sessionRevision, busy}` (`status`: `accepted`, `running`, `completed`, `cancelled`, `failed`) or `404` `{requestId, status: "unknown"}`. Submit optional `requestId` in `POST /sessions/:id/prompt` for idempotent admission (matching duplicates return existing status/follow without starting a second worker; conflicting payload reuse returns `409`). |
| `PATCH /sessions/:id` | Change options, `{"reset":true}` to clear messages, counters and replay, or `{"reload":true}` to rebuild worker context on next use. Returns the updated session. |
| `DELETE /sessions/:id` | Remove the live binding and release its worker. Project history is unaffected. |
| `GET /sessions/:id/context` | Working context `contextUsed` (live ACP reading when available, otherwise estimated), effective `contextWindow`, `advertisedWindow` (zero if unknown), `parallelToolCalls` (true, false, or null for unspecified), `original`, `folded`, `cacheRead`, `in_tokens`, `cached_tokens`, `boundary`, `messages` (count), `nodes`, `leaf`, `journalBytes`. |
| `POST /sessions/:id/compact` | `{}` → same metrics after a deterministic reduction. Preserves history. |
| `GET /sessions/:id/capabilities` | Tools, agents, skills and plugin commands for this working directory and permission set. |
| `GET /sessions/:id/mcp` | Host MCP status and diagnostics as `{"text":"…"}`. Uses the session's worker and is available read-only. Requires an idle session; does not reconnect. |
| `POST /sessions/:id/mcp/reconnect` | `{"server":"name"}` reconnects that configured MCP server; `{}` or `{"server":""}` reconnects all. Returns `{"text":"…"}` with diagnostics or `400 {"error":"…"}` for unknown or disabled servers. An unnamed reset includes the ACP bridge on the next turn. Requires an idle, writable session; this action is denied in read-only sessions. |

Session options: `title`, absolute server-side `cwd`, `model`, `agent` (empty to clear), and boolean `readOnly`, `codeMode`, `subagents`. On creation, `messages` can seed a conversation from a previous response. Preserve assistant tool calls, IDs and matching tool results together. A foreground server's `--readonly`, `--code-mode hybrid|off` and `--subagents` / `--no-subagents` govern what sessions may enable. A terminal launched with `--readonly` stays read-only. Session metadata also includes `id`, `attached` (at least one managed terminal is linked; `attached` and `detached` events mark the first link and last disconnect), `busy`, `updatedMs`, `msg_count`, `turns`, `in_tokens` and `out_tokens`.

`in_tokens` and `cached_tokens` are cumulative session counters, also included in session details and prompt results. Divide `cached_tokens` by `in_tokens` for the input cache hit rate. `cacheRead` applies to the individual working prompt when known. ACP turn totals can exceed `contextWindow` because a turn may include many model requests.

Use `ephemeral:true` at creation for temporary work. A positive `contextWindow` on creation or PATCH overrides the model window estimate. A bound conversation's `cwd` must remain in its project; create a different session to switch projects. `durable`, `cold`, `interrupted`, `uncertain` and `needsBinding` report persistence state. For cold sessions list metadata can be stale; fetch the ID to load the current branch. A writer already holding that journal can return `409`.

The first context inspection, compaction or prompt may fetch the provider's model catalog. The worker uses only metadata for the exact selected ID. `advertisedWindow` stays separate from explicit overrides. `parallelToolCalls` reflects the effective provider policy, including a configured override. A model change or worker reload refreshes discovery. ACP usage updates can refine the window during a conversation.

## Driving turns

`POST /sessions/:id/prompt` takes `{"message":"…"}`. Add `"skill":"name"` to expand a discovered skill with the message as its arguments. Normal prompts are literal text. The TUI sets `"autoTitle":true` to request a short model-generated title while a session has no title, including later turns after an ignored or rejected title. This uses the same model response, not a second request.

When `attachments` is advertised, `message` may instead be `{"text":"Inspect [file: note.txt #0123456789abcdef01234567]","files":[{"mime":"text/plain","data":"hello"}]}`. Generate a fresh random 24-character lowercase hex ID per snapshot. The files array follows marker order; reuse an ID only for the identical snapshot. Send UTF-8 text directly and `image/png`, `image/jpeg`, `image/webp`, `image/gif` or `application/pdf` as standard base64. Do not combine with `skill`. The host stores snapshots separately; events and journals carry only text with references.

For example, `{"skill":"abra","message":"plugins: Add a /hello command"}` sends the bundled plugin reference and the request in one turn. To display the reference without calling a model, `POST /sessions/:id/tool` with `{"name":"read","arguments":{"path":"skill:abra/plugins"}}`. Use `skill:abra` for the topic index.

Matching retries during admission wait for the same durable acceptance. While the turn runs, a retry follows the stream or receives `202` with `duplicate:true`, the original `requestId` and `turnId`, and `sessionRevision`. A settled request returns its terminal status even while another request is being admitted. Reusing the ID with a different payload returns `409`.

Choose one response style:

- Default: wait for JSON `{ok, text, turns, in_tokens, out_tokens}`.
- `Accept: text/event-stream` or `"stream":true`: receive SSE through `done`. Add `"includeMessages":true` for a `messages` event containing `{append:[...], toolCards?:[...]}` with this turn's new records on the submitting stream.
- `"async":true`: receive `202` with `{ok:true, status:"running", turnId, requestId?}` after the durable prompt has been synced (or immediately for an ephemeral turn), then `GET /sessions/:id/events`. The turn runs independently of the submitting connection.

`Abra-Catchup: 1` on a turn's `/events` request asks the server to bracket a nonempty replay with unnumbered `catchup` events (`{"catchup":true}` then `{"catchup":false}`). Apply the numbered events in order but paint once. `done` can include the absolute half-open committed range `[startMessage,endMessage)` to reconcile a live reply with a history delta.

Adjacent text deltas can share a frame. Replay cursors are assigned after batching; tool and state transitions remain distinct. `GET /sessions/:id/events` replays the current or most recent turn, follows it live if busy, then closes. Send `Last-Event-ID` with the last complete SSE `id` string to resume after that frame. IDs are opaque; keep them as strings. The next prompt, bounded replay retention eviction, idle eviction or restart can expire the replay. On `410` (`{"error":"event_expired","resync":true,"firstEvent":...,"lastEvent":...}`, or legacy `409`) or an explicit SSE `event: resync` frame when retention overtakes a live reader, fetch the committed session snapshot and reattach without treating eviction as a failed turn. Without a cursor replace the partial turn on reconnect to avoid duplicating deltas. Split SSE on blank lines, join all `data:` lines for each event, then parse JSON. A network chunk can contain part of an event or several events.

| SSE event | Data |
| --- | --- |
| `prompt` | `{message, turnId, requestId?}` before inference. The server assigns `turnId` and echoes `requestId` if supplied. |
| `title` | `{chatTitle}` when the model supplies a session name. |
| `delta` | `{text}` to append. |
| `phase` | Execution lifecycle transition: `{type:"phase", phase, cancelState}` (`preparing`, `waiting_for_provider`, `streaming`, `executing_tools`, `waiting_for_tool`, `committing`, `completed`, `cancelled`, `failed`, `interrupted`, `uncertain`; `cancelState` is `none`, `requested`, `acknowledged`, `settled`, `unconfirmed`). |
| `warning` | `{acpIdle:true,warning:"…"}` at most once per prompt when an ACP provider is silent without foreground work. Progress resets the timeout, not the warning. A continued stall ends with an `error`; send a new message to reconnect. `{copilotBridgeMissing:true,bridgeWarning:"…"}` on ACP bridge disconnect, explicit policy denial or unconfirmed readiness. The legacy flag is retained for compatibility. A transient failure reconnects on the next turn, never by resending the current prompt. Policy denial requires manual recovery. |
| `compaction` | Context compaction event: `{type:"compaction", compaction:true, message, boundary, folds, savedTokens, usedTokens, windowTokens, mode, forced}`. Persisted into session history for replay. |
| `request_metrics` | Timing, outcome and token counts for one native generation or ACP prompt. |
| `tool_call`, `tool_call_update` | Activity, target, status and results. A probe miss is `completed` with `negative:true`. ACP may emit additional session updates. |
| `activity` | Native process preview: `{activity, id, parent?, data}`. See below. |
| `error` | `{error}` including `cancelled`. |
| `done` | Final result with counters and `ok`. `text` is the final answer; avoid appending it again after deltas. When present, `requestId` and `turnId` must match the submission and accepted turn. Abra rejects conflicting frames before rendering or advancing the cursor. |

For a live process view, track `activity` events by numeric `id` within a turn. `activity` is `subagent` or `shell` at start (`data` is the task or command), `output` for preview chunks to append, and `done` or `failed` at exit. A shell launched inside a subagent carries its `parent` ID. Remove remaining children when a parent ends and clear the list at the turn's `done` event. Count process starts: one tool batch can launch many processes. Previews may omit high-volume output; use the completed tool result for the transcript.

For Copilot and Antigravity ACP, Abra's MCP server sends `tool_call` and `tool_call_update` with `source:"mcp"` and a matching string `toolCallId`. Completions include `wall_ms`, `status` and `rawOutput`. Shell and subagent previews arrive as separate `activity` events. Abra suppresses matching delayed ACP copies. Other ACP events retain the provider's format.

`POST /sessions/:id/abort` with `{}` requests cancellation and returns `{ok:true, cancelState, busy}` (`cancelState` is `requested`, `acknowledged`, `settled` or `unconfirmed`; completion may win the race). For abort and steering requests, send the acknowledged stream's `Last-Event-ID` to reject stale controls with `409` if that turn has ended. Wait for `done` or `busy:false` before submitting another turn. Completed tool effects can remain. `"cancelOnDisconnect":true` opts a synchronous prompt into cancellation when the client disconnects. `POST /sessions/:id/background` with `{}` releases that cancellation for the current streaming prompt. Wait for acknowledgment before disconnecting, then use `GET /sessions/:id/events` to follow the turn without resending it. `POST /sessions/:id/steer` requests a yield to the next main-agent message, preserving partial text and skipping unstarted native calls. Running foreground tools, including shells and subagents, finish before Abra interrupts generation or requests ACP cancellation. Background MCP jobs do not delay the yield. `POST /sessions/:id/unsteer` withdraws a pending request but cannot undo cancellation or replay skipped calls. Send the next message after the turn settles.

For a live session list, subscribe to **`GET /events`** before fetching `/sessions`. Use `GET /events?session=:id` for one session. Ignore SSE comments. Each `session` event includes `{type, id, busy, updatedMs}`. Types: `created`, `attached`, `detached`, `updated`, `started`, `completed`, `cancelled`, `failed`, `deleted`. Refresh a changed ID, follow the selected turn via `/sessions/:id/events`, and refetch the list after reconnecting. This feed carries no transcript and has no durable cursor.

### Request metrics and tool outcomes

`request_metrics` also appears in JSON and RPC output and on stderr with `--verbose -p`. `scope:generation` describes one HTTP model request including retries. `scope:acp_turn` covers a whole prompt, which may involve multiple model requests; `warm` indicates session reuse. `status` is `completed`, `cancelled` or `failed`.

`provider` identifies the selected provider (wire name for an unnamed endpoint). `model` is the selected ID including any Abra effort qualifier. `reported_model` is the model ID returned in native response metadata, or `null` if unavailable. Providers can resolve aliases to dated snapshots. A reported ID never changes subsequent routing. To audit a reply, check its `request_metrics` event alongside the session's `model`.

`sent_ms`, `first_byte_ms`, `first_text_ms`, `first_tool_ms`, `tool_ready_ms` and `duration_ms` are elapsed milliseconds from request start. Missing observations are `null`. Tool readiness uses the first complete call boundary when available. Token fields are `input_tokens`, `cached_tokens`, `uncached_tokens` (input less cache reads), `output_tokens` and `reasoning_tokens` (nullable). These events stay outside the transcript.

Abra tool completions include `outcome`: `completed`, `no_match`, `validation_failed`, `command_failed`, `timed_out`, `cancelled`, `internal_error` or `tool_failed` (other failures, such as a missing file). A search miss is successful with `negative:true`. `detailOnly:true` gives an error a muted marker and excludes it from the TUI group failure count without changing its status or outcome. Shell exit 124 alone does not indicate a timeout. JSON/RPC tool results carry the same labels; MCP exposes them in `result._meta["abra/outcome"]`. External ACP peers may supply only their own status.

## Direct actions and history

`POST /sessions/:id/tool` also accepts `Accept: text/event-stream`. It sends `started` with a control ID, live `activity` previews, then `done` with the normal JSON tool result. Use the `started` ID as `Last-Event-ID` for `/abort`. Disconnecting does not cancel the tool. These frames are not part of prompt replay; a missing result is unconfirmed, not a reason to retry automatically.

| Method and path | Behavior |
| --- | --- |
| `GET /metrics` | Authenticated server runtime metrics: `{eventLoopLagMaxMs, eventLoopLagLastMs, storageJobsTotal, storageJobsFailed, syncMaxMs, syncLastMs, activeSessions, busySessions}`. Never includes prompts, tool payloads or credentials. |
| `POST /sessions/:id/tool` | `{"name":"read","arguments":{"path":"README.md"}}` → `{isError, text, exitCode, outcome}`. Uses the session's native dispatcher and permissions. For `bash`, `expected_exit_codes` can declare additional normal probe statuses (integers 0–123). Probe misses return `isError:false` with the original `exitCode`. Direct calls do not add messages. |
| `GET /sessions/:id/allonsy` | Host-wide Allonsy settings as normalized `toml` and the host's role `models`. Requires an idle, writable session. |
| `POST /sessions/:id/allonsy` | `{previous, toml}` replaces host settings after validation. Send the last normalized TOML as `previous`; reopen on conflict. Returns `{saved:true}`. Same permissions as GET; applies on subsequent turns. |
| `POST /sessions/:id/command` | `{"line":"/plugin-name args"}` → `{notices, stdout, stderr}` for a registered plugin command. Plugin dialogs require the terminal. |
| `POST /sessions/:id/save` | `{}` → `{id, leaf}` for the current committed position. Repeated saves of an unchanged branch reuse the same journal. Store both fields. |
| `GET /sessions/:id/history` | Project history, newest first: `[{id, title, updatedMs}]`. |
| `GET /sessions/:id/history/:historyId` | `{messages}` for a saved conversation. Append `@<leaf>` to the history ID to select an earlier checkpoint. Pass the returned array to `POST /sessions` with the same `cwd` to branch from it. Other active writers hold exclusive locks. |

For original evidence use `read` with `path:"session:3"` or `path:"session:3-8"`. `grep` accepts `path:"session:"` to search the active branch. These are one-based message positions; `leaf` is a journal record ID that also counts internal records.

The server owns durable web and managed terminal journals. A private routing catalog under `~/.abra/live-*.json` restores IDs on restart. Managed and foreground servers use separate catalogs; foreground identity includes the launch project and requested port (including `0`). An additional simultaneous listener uses its own catalog. Private launch credentials, endpoint overrides, and the `--trust` grant are not restored from disk. Reattach the original local client or resume with the appropriate settings if `needsBinding` is true. Empty and temporary local tabs are reclaimed after disconnect. Idle workers retire after about a minute. Durable inactive transcripts can be unloaded and read from disk on demand.

If an acknowledgement or response is lost, inspect the session before retrying. An interrupted turn is never automatically resubmitted; verify unknown external effects separately. A disconnected client cannot infer that a command failed. Prompt-level idempotency keys are not part of this API. Streaming deltas and live previews have no disk replay log.

Errors use HTTP status and `{"error":"…"}`. Handle `400` invalid or unavailable operation, `401` missing or incorrect bearer, `403` disabled action, `404` unknown route/session, `405` wrong method, `409` busy session, `413` oversized request, `500` failed turn and `503` unavailable worker. After SSE headers, use `error` and `done.ok`. Only one worker operation can run per session at a time; metadata, events, steering and cancellation remain available during a turn.

`make test-server` exercises the API, concurrent terminals, restart recovery and occupied-port fallback with isolated homes and a local mock provider on x64 and emulated ARM64.
