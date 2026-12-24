# Copilot SDK & Direct Copilot Transport — Pure Sapphire + Hydro Specification

**Target:** The fastest, lightest, most minimal implementation of both:
1. **`copilot_sdk`** — a standalone, zero-libc, zero-global, pure **Sapphire + Hydro** implementation of the [Microsoft / GitHub Copilot SDK](https://github.com/github/copilot-sdk) wire protocol (Protocol v2 + v3/v4 JSON-RPC 2.0 with `Content-Length` framing over `stdio`, `tcp`, arbitrary streams, and optional `in-process` C ABI), plus a zero-overhead **Chai Python binding** (`import copilot_sdk`).
2. **`provider_copilot`** — a direct, zero-subprocess **GitHub Copilot Wire API** driver for Abra over Sapphire's native TLS 1.3 + HTTP/1.1 stack (`api.github.com/copilot_internal/v2/token` → `api.githubcopilot.com`), so Abra can run Copilot models at native bare-metal speed without spawning any external runtime.

---

## 1. Why a Pure Sapphire + Hydro Copilot SDK?

Official Copilot SDKs ship heavy runtimes and multi-hundred-megabyte payloads:

| Implementation | Runtime / Deps | Binary / Package Footprint | Cold Start | Framing / Event Loop |
|---|---|---|---|---|
| Official Node.js / TS SDK | Node.js + `vscode-jsonrpc` + bundled CLI | ~130–160 MB | ~80–200 ms | V8 + Node event loop |
| Official Python SDK | CPython + `asyncio` + `ctypes` + bundled CLI | ~130–160 MB | ~50–120 ms | CPython event loop |
| Official Rust SDK | `tokio` + `serde` + OpenSSL 3 / AWS-LC + bundled CLI | ~130–160 MB (bundled) | ~10–30 ms | Multi-threaded Tokio |
| **`copilot_sdk` (Sapphire + Hydro)** | **Zero libc, zero OpenSSL, zero async runtime** | **< 32 KiB compiled library** | **< 0.5 ms** | **Single-threaded `std/os/poll.asm` + `std/net/mcp.hydro`** |

Sapphire's standard library **already ships every hard primitive needed**:
- **`std/net/mcp.hydro`** — freestanding sans-IO `Content-Length` LSP framing (`frame_lsp_decode` / `frame_lsp_encode`) and JSON-RPC 2.0 message codec (`decode_message`, `encode_request`, `encode_result`, `encode_error`) — zero OS calls, zero hidden allocations, pin-safe across all 6 ABIs!
- **`std/json.asm`** — flat caller-owned token-tape RFC 8259 parser (`JsonDoc` / `JsonToken`) and overflow-safe structural `JsonWriter`.
- **`std/os/proc.asm`** — cross-OS stdio child process spawning (`fork`/`execve`/`setsid` on POSIX, Win32 `CreateProcess` + Job object on Windows).
- **`std/os/net.asm` & `std/os/poll.asm`** — cross-OS non-blocking TCP sockets (`host:port`) and readiness multiplexing (`epoll`/`kqueue`/`poll`).
- **`std/net/tls13.asm` & `std/net/https.asm`** — freestanding RFC 8446 TLS 1.3 + HTTP/1.1 for direct GitHub Copilot OAuth & token exchange.
- **`std/ffi.asm` & `std/elf64_dyn.asm`** — optional dynamic loading of the SDK v2 native C-ABI runtime library without libc.

---

## 2. Architecture of `lib/copilot_sdk` (Standalone Reusable Library)

`copilot_sdk/lib.asm` follows Sapphire/Chai library invariants:
- **0 bytes emitted on import** (`region rodata` + `region text`, zero-byte `alias` exports, `// hydro:` FFI headers).
- **Zero mutable globals:** all state lives in a caller-owned `CopilotClient` struct + caller-supplied I/O ring buffers and flat session table.
- **Contract-proven across 6 ABIs:** `sysv_x64`, `aapcs64`, `darwin_a64`, `darwin_x64`, `win64_x64`, `win64_a64`.

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ Caller (Abra Core · Chai `import copilot_sdk` · Any Sapphire/Hydro App) │
├─────────────────────────────────────────────────────────────────────────┤
│ copilot_sdk/session.hydro                                               │
│  · create / resume / send / send_and_wait / abort / destroy / delete    │
│  · Session event router + mandatory fail-closed Permission callback     │
│  · Local Tool & Hook dispatch tables (v3/v4 broadcast + v2 RPC compat)  │
├─────────────────────────────────────────────────────────────────────────┤
│ copilot_sdk/client.hydro                                                │
│  · Handshake (`ping` / `status.get`, protocolVersion >= 2)              │
│  · Pending request table (monotonic u64 IDs, zero UUID heap alloc)      │
│  · Single-threaded poll/pump loop (`client_poll(cli, timeout_ms)`)      │
│  · Cached `models.list` snapshot + `auth.getStatus` + `account.getQuota`│
├─────────────────────────────────────────────────────────────────────────┤
│ copilot_sdk/transport.hydro (4 Pluggable Transports, 1 Interface)       │
│  [STDIO Child]   [TCP host:port]   [Caller Streams]   [In-Proc C ABI]   │
├─────────────────────────────────────────────────────────────────────────┤
│ Sapphire stdlib: std/net/mcp.hydro (Content-Length + JSON-RPC 2.0)      │
│                  std/json.asm · std/os/proc.asm · std/os/net.asm        │
└─────────────────────────────────────────────────────────────────────────┘
```

### 2.1 Transport Modes (Zero Bloat, Zero Auto-Downloading)
Unlike official SDKs that embed 150 MB archives or run hidden downloaders, `copilot_sdk` takes an explicit, transparent transport descriptor:

| Transport Enum | Wire Mechanism | Use Case |
|---|---|---|
| `COPILOT_TRANSPORT_STDIO` | Spawns explicit `cli_path` (or `$COPILOT_CLI_PATH`) with `--stdio --sdk-protocol-version 4` over pipes (`std/os/proc.asm`) | Process-isolated Copilot CLI / runtime subprocess |
| `COPILOT_TRANSPORT_TCP` | Plaintext TCP socket to `host:port` (`std/os/net.asm`) — no HTTP/TLS wrapper, matching official SDK TCP mode | Connecting to `copilot-runtime --server` or remote/containerized server |
| `COPILOT_TRANSPORT_STREAMS` | Caller-supplied `read_fn(ctx, buf, cap)` + `write_fn(ctx, buf, len)` callbacks | Unit tests, replay harnesses, custom pipes/sockets, or child-extension `joinSession` mode |
| `COPILOT_TRANSPORT_INPROC` | Optional dynamic C ABI bridge via `std/ffi.asm` into a local SDK v2 native runtime `.so`/`.dylib`/`.dll` | Zero-IPC in-process execution when host supplies native runtime library |

### 2.2 Core Structs & Memory Footprint
- `CopilotClient`: fixed-size header (~512 B) + growable RX/TX ring buffers (default 64 KiB each, grows dynamically on >64 KiB frames — no artificial cap!) + flat pending-RPC slot array + flat active-session table.
- `CopilotSession`: fixed-size slot (~256 B) holding `session_id` slice, `workspace_path` slice, user `ctx: u64`, event callback, mandatory permission callback, tool table pointer, and hook bitmask + callback.
- **Zero-copy event dispatch:** Incoming `session.event` JSON stays inside the RX ring buffer while parsed into a stack/scratch `JsonDoc` token tape (`std/json.asm`); event callbacks receive typed `Slice` views directly into the frame without per-token heap allocation.

### 2.3 Protocol Coverage (v2 + v3/v4 Minimal Complete Surface)

#### Client → Runtime RPCs
| Group | Methods |
|---|---|
| **Handshake & Server** | `ping`, `status.get`, `auth.getStatus`, `models.list`, `account.getQuota`, `tools.list` |
| **Session Lifecycle** | `session.create`, `session.resume`, `session.destroy`, `session.delete`, `session.list`, `session.getMessages`, `session.getLastId` |
| **Execution & Control** | `session.send`, `session.abort`, `session.model.getCurrent`, `session.model.switchTo`, `session.compaction.compact`, `session.log` |
| **v3/v4 Async Responses** | `session.tools.handlePendingToolCall`, `session.permissions.handlePendingPermissionRequest` |
| **Generic Escape Hatch** | `copilot_call_raw(cli, method, params_json, out_buf)` — lets callers invoke any new/experimental protocol-4 RPC method without waiting for an SDK update! |

#### Runtime → Client Notifications & Reverse Requests
- **Streaming `session.event` notifications:** routed by `sessionId` to the registered session callback before `session.create` returns (eliminating early-event races):
  - `session.start`, `session.resume`, `session.idle`, `session.error`, `session.shutdown`, `session.usage_info`, `session.compaction_start`, `session.compaction_complete`, `session.model_change`
  - `assistant.turn_start`, `assistant.reasoning_delta`, `assistant.reasoning`, `assistant.message_delta`, `assistant.message`, `assistant.turn_end`, `assistant.usage`
  - `tool.execution_start`, `tool.execution_partial_result`, `tool.execution_progress`, `tool.execution_complete`
- **v3/v4 Broadcast Callbacks (handled transparently by the SDK):**
  - `external_tool.requested` → invokes registered local tool handler → sends `session.tools.handlePendingToolCall({ requestId, result | error })`.
  - `permission.requested` → invokes mandatory `on_permission` callback → sends `session.permissions.handlePendingPermissionRequest({ requestId, result })`. **Fail-closed:** if callback is nil or errors, automatically responds with `{"kind": "denied-no-approval-rule-and-could-not-request-from-user"}`.
- **v2 Legacy Reverse RPCs (supported simultaneously for backwards compatibility):**
  - `tool.call`, `permission.request`, `userInput.request`, `hooks.invoke` (`preToolUse`, `postToolUse`, `userPromptSubmitted`, `sessionStart`, `sessionEnd`, `errorOccurred`).

### 2.4 Minimal Hydro Public API
```hydro
// Zero-alloc, poll-driven, single-threaded — trivial to integrate in TUI, RPC, or Chai
export function client_init(cli: *CopilotClient, opts: *const ClientOpts): i32
export function client_start(cli: *CopilotClient): i32
export function client_poll(cli: *CopilotClient, timeout_ms: i32): i32
export function client_stop(cli: *CopilotClient): i32

export function client_ping(cli: *CopilotClient, out_proto_ver: *u32): i32
export function client_list_models(cli: *CopilotClient, dst: *u8, cap: usize): isize
export function client_call_raw(cli: *CopilotClient, method: Slice, params: Slice, dst: *u8, cap: usize): isize

export function session_create(cli: *CopilotClient, cfg: *const SessionCfg, out: *CopilotSession): i32
export function session_resume(cli: *CopilotClient, id: Slice, cfg: *const SessionCfg, out: *CopilotSession): i32
export function session_send(sess: *CopilotSession, prompt: Slice, mode: u32): i32
export function session_send_and_wait(sess: *CopilotSession, prompt: Slice, timeout_ms: i32, out_msg: *u8, cap: usize): isize
export function session_abort(sess: *CopilotSession): i32
export function session_destroy(sess: *CopilotSession): i32
```

### 2.5 Chai Python Binding (`import copilot_sdk`)
Because Abra embeds Chai, `copilot_sdk` is also exposed as a built-in frozen/native module inside Chai extensions (never inside untrusted Code Mode sandboxes unless explicitly granted):

```python
import copilot_sdk

client = copilot_sdk.Client(transport="tcp", addr="127.0.0.1:4321")  # or transport="stdio", cli_path=...
client.start()
session = client.create_session(
    model="claude-sonnet-5",
    on_permission=copilot_sdk.approve_all,
    tools=[{"name": "ping_host", "description": "...", "parameters": {...}, "handler": fn}],
)
reply = session.send_and_wait("Summarize src/agent.hydro")
session.destroy()
client.stop()
```

---

## 3. Direct GitHub Copilot Wire Provider (`src/provider_copilot.hydro`)

When running Abra itself with `--provider github-copilot`, you should **not** need a second agent harness (Copilot CLI) sitting underneath Abra's own minimal harness. `provider_copilot.hydro` speaks directly to GitHub Copilot's model endpoints over Sapphire's native TLS 1.3 + HTTP/1.1 stack:

### 3.1 Authentication Chain (Zero Friction)
Resolved in strict priority order:
1. Explicit env var: `COPILOT_GITHUB_TOKEN` → `GH_TOKEN` → `GITHUB_TOKEN`
2. Abra credential store: `~/.abra/auth.toml` (`[github-copilot] oauth_token = "..."`, mode `0600`)
3. Existing GitHub Copilot CLI / editor store (read-only reuse): `~/.config/github-copilot/hosts.json` or `apps.json`
4. Interactive OAuth Device Code flow (`/login github-copilot` or `abra login github-copilot`):
   - `POST https://github.com/login/device/code` (`scope=read:user`) → displays user code + verification URI
   - Polls `POST https://github.com/login/oauth/access_token` respecting server `interval` until authorized → saves token to `~/.abra/auth.toml` (`0600`).

### 3.2 Short-Lived Copilot Token Exchange & Seat Routing
Raw GitHub OAuth tokens are rejected by `api.githubcopilot.com`. Before requests (and automatically 60 seconds prior to `expires_at`):
1. `GET https://api.github.com/copilot_internal/v2/token`
   - `Authorization: token <github_oauth_token>`
   - `Accept: application/json`
   - `Editor-Version: abra/<VERSION>`
   - `Editor-Plugin-Version: abra/<VERSION>`
   - `User-Agent: abra/<VERSION>`
2. Parses `token`, `expires_at`, and `endpoints.api` (defaults to `https://api.githubcopilot.com`; automatically routes Business/Enterprise seats to their tenant endpoint).
3. Caches in-memory inside `CopilotAuthState` (zero disk writes for ephemeral short-lived tokens).

### 3.3 Model Discovery & Wire Routing
- `GET <endpoints.api>/models` (with exchanged Bearer token) populates available models, capabilities (`vision`, `tool_calls`, `reasoning`), context window, max output tokens, and supported wire endpoint (`chat/completions`, `responses`, or `messages`).
- Routes each request seamlessly through Abra's existing `openai-completions`, `openai-responses`, or `anthropic-messages` SSE drivers with Copilot's required headers:
  - `Authorization: Bearer <copilot_token>`
  - `Editor-Version: abra/<VERSION>`
  - `Editor-Plugin-Version: abra/<VERSION>`
  - `Copilot-Integration-Id: vscode-chat` (or configured integration ID)
  - `Openai-Intent: conversation-panel`
  - `X-Initiator: user` **only** on turns initiated by a new user message; `X-Initiator: agent` on tool-result follow-up turns (prevents multi-step agent loops from multiplying premium request billing!)
  - `Copilot-Vision-Request: true` automatically added whenever any message block carries an image.
- Quota inspection: `/usage` calls `GET https://api.github.com/copilot_internal/user` to show remaining premium request allowance cleanly in the TUI/CLI.

---

## 4. Two Complementary Ways to Use Copilot in Abra

| Mode | Command | How It Works | Best For |
|---|---|---|---|
| **Direct Copilot Provider** *(default)* | `abra --provider github-copilot --model gemini-4-neon` | Abra's own 4-tool + Chai minimal harness talks directly to `api.githubcopilot.com` over Sapphire TLS 1.3 | Maximum speed (< 5 ms), full Abra minimalism, zero external binary, full Chai Code Mode & extensions |
| **Pure Sapphire Copilot SDK** | `lib/copilot_sdk` (or `import copilot_sdk` in Chai / extension) | Native `< 32 KiB` Sapphire+Hydro JSON-RPC 2.0 client talking to `copilot-runtime` over stdio/TCP/in-proc | Delegating to Copilot's managed runtime, interoperability with Copilot SDK ecosystems, building Sapphire/Hydro apps on Copilot |
