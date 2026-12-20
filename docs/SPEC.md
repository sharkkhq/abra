# Abra — Technical Architecture & Design Specification

**Version:** 0.1 (Design Specification)
**Stack:** [Sapphire](https://github.com/sharkkhq/sapphire) Assembly + Hydro + Embedded [Chai](https://github.com/sharkkhq/chai) (Python 3.12)
**Conceptual Lineage:** [Pi](https://pi.dev) · [Freehand](https://arxiv.org/abs/2612.02442) · [Mingbird](https://arxiv.org/abs/2610.02001) · [Pydantic Code Mode](https://pydantic.dev/articles/why-code-mode-is-the-future)
**Supporting Research:** [`docs/RESEARCH.md`](RESEARCH.md)

---

## 1. Philosophy & Design Principles

Abra is a **hyper-minimal, zero-dependency, native coding agent harness** designed to feel like a sharp Unix tool rather than a sprawling IDE framework.

1. **Minimal core, maximal extensibility.** Everything that does not strictly belong in the core agent loop (plan mode, permission prompts, todo trackers, git checkpointing, MCP bridges, sub-agent swarms, custom UI widgets, custom compaction policies) lives outside core as hot-reloadable **Chai Python extensions**, **Agent Skills**, or **CLI tools**.
2. **Decide as little as possible on the model's behalf.** Frontier models degrade when boxed in by 10,000-token behavioral scripts, rigid timeouts, and forced threshold compaction. Abra keeps its static system prompt and tool definitions **under 1,000 tokens**, preserves byte-identical prefixes for KV-cache hits, lets the model set timeouts and manage context, and gives the model a compact per-turn telemetry meter.
3. **Quietly bulletproof for small & local open-weight models.** Without adding prompt bloat or caging frontier models, Abra prevents the empirical failure modes of 2B–35B local models: head+tail truncation with spill-to-disk prevents context overflow, loose argument coercion prevents trivial schema rejections, and signature-level repeat detection breaks identical-call loops.
4. **Python-native Code Mode & Extensions via embedded Chai.** LLMs overwhelmingly favor Python (90–97% on general tasks, 100% on scripting tasks, and even stronger on small/open models). Embedding [Chai](https://github.com/sharkkhq/chai) directly into Abra provides a 0.94 ms-startup, 896 KiB-RSS, capability-sandboxed Python 3.12 runtime with uncatchable fuel/memory limits — with **zero** Node.js, CPython, or libc dependency.
5. **Radical observability.** Every prompt section, tool schema delta, assistant message, thinking block, tool call, Code Mode sub-span, cost record, and context edit lives in a single append-only tree-structured JSONL session file. Nothing happens behind the user's back.
6. **All-in-house Sapphire + Hydro engineering.** Single static binary (`abra`) across 6 host ABIs (`sysv_x64`, `aapcs64`, `darwin_a64`, `darwin_x64`, `win64_x64`, `win64_a64`), zero libc, zero linker, contract-verified via `sapphire check --profile strict`, debuggable via `defogger`, and embeddable anywhere via JSONL RPC.

### Intentional Non-Goals in Core
- **No built-in permission theater / safety prompts** (YOLO by default; use containers/sandboxes for hard security, or load a `permission_gate.py` extension for interactive confirmation).
- **No built-in Plan Mode or Todo Tool** (use markdown files `PLAN.md`/`TODO.md` or install an extension).
- **No built-in Background Bash manager** (use `tmux` or an extension; avoids orphaned process state).
- **No opaque built-in Sub-Agent orchestration** (run `abra -p` explicitly via `bash` or register a transparent sub-agent tool via extension).
- **No eager MCP schema dumping into the system prompt** (MCP connects as an extension or deferred Code Mode namespace, paying zero prompt tokens until queried via `api()`).
- **No alternate-screen TUI** (native terminal scrollback only, so scroll, copy/paste, and terminal search always work).

---

## 2. System Architecture

Abra is compiled into one static native binary using **Hydro** (`src/*.hydro`) for structured systems logic and **Sapphire** (`asm/*.asm`) for ABI glue, hot loops, and `std/` / `chai/` integration.

### 2.1 Subsystem Breakdown & Sapphire `std/` Mapping

| Subsystem | Implementation | Sapphire / Chai Building Blocks |
|---|---|---|
| **CLI & Config** | `src/cli.hydro`, `src/config.hydro` | `std/cli.asm`, `std/toml.asm`, `std/os/config_dir.asm` |
| **Wire Transport (4 APIs)** | `src/net.hydro`, `src/sse.hydro`, `src/provider_*.hydro` | `std/net/tls13.asm`, `std/net/https.asm`, `std/net/http.asm`, `std/net/http_chunked.asm`, `std/net/dns.asm`, `std/net/url.asm`, `std/json.asm`, `std/compress/gzip.asm` |
| **Agent Loop & Guards** | `src/agent.hydro`, `src/meter.hydro`, `src/coerce.hydro` | `std/json.asm`, `std/os/time.asm`, `std/crypto/blake3.asm` (loop signature hashes) |
| **4 Core Tools** | `src/tool_read.hydro`, `src/tool_edit.hydro`, `src/tool_write.hydro`, `src/tool_bash.hydro` | `std/os/fs.asm`, `std/os/proc.asm`, `std/os/poll.asm`, `std/scan.asm`, `std/unicode.asm`, `std/enc/` (base64 for images) |
| **Chai Code Mode Sandbox** | `src/codemode.hydro`, `asm/chai_bridge.asm` | `chai/lib.asm` (`VmState` 768 B, `chai_init`, `chai_eval`, `chai_register_native`, `chai_set_host_native_hook`, `chai_set_fuel`, `chai_set_max_memory`, `chai_set_output`) |
| **Chai Extension Runtime** | `src/ext.hydro`, `src/ext_api.hydro`, `src/skills.hydro` | Separate `chai/lib.asm` `VmState` + host hooks, `std/os/fs.asm` (`DirWalker`), `std/regex.asm` |
| **Session Tree Store** | `src/session.hydro` | `std/json.asm` (`JsonDoc` + `JsonWriter`), `std/os/fs.asm`, `std/crypto/random.asm` |
| **Retained Scrollback TUI** | `src/tui.hydro`, `src/editor.hydro`, `src/markdown.hydro` | `std/tui/ansi.asm`, `std/tui/term_linux.asm`, `std/tui/vt.asm`, `std/unicode.asm`, `std/os/poll.asm` |
| **JSONL RPC & MCP Bridge** | `src/rpc.hydro`, `src/mcp_client.hydro` | `std/net/mcp.hydro` (sans-IO NDJSON/LSP + JSON-RPC 2.0 codec!), `std/os/proc.asm` |

### 2.2 Resource & Binary Budgets
- **Static binary size:** `< 2.5 MiB` (Chai static binary is ~828 KiB; Sapphire TLS 1.3 + HTTP + JSON + TUI + Abra core add ~1–1.5 MiB).
- **Cold startup to prompt (`abra`):** `< 5 ms` (native binary + Chai VM init at `< 1 ms`).
- **Idle memory (RSS):** `< 4 MiB` (compared to 80–250+ MiB for Node/Electron/Python harnesses).
- **Code Mode sandbox spawn:** `< 1 ms` per fresh isolated `VmState` (768 bytes + initial segmented heap buffer).
- **Extension `/reload` latency:** `< 2 ms` for typical Python extensions.

---

## 3. Tool Surface: 4 Core Primitives + First-Class Chai Code Mode

### 3.1 The Architectural Decision: 4 Core Tools + Toggleable `chai` (`hybrid` | `only` | `off`)

A key tension highlighted by our research is:
- **Pi & RL Priors:** Models are overwhelmingly RL-trained on four crisp filesystem/shell schemas (`read`, `edit`, `write`, `bash`). Merging `write` into `edit` hurts small/open models that expect separate tools.
- **Pydantic's 5,276-Run Code Mode Benchmark:** On long multi-step tasks, Code Mode cuts cost **-58%**, wall time **-51%**, and raises accuracy **+16 pts**. Yet on small 1–5 item edits, forcing Code Mode adds a **+8% to +38% tax**.

Therefore, Abra defines **exactly four core filesystem/shell primitives** (`read`, `edit`, `write`, `bash`) plus **one built-in orchestration tool (`chai`)** controlled by `--code-mode`:

| Mode | Tools Exposed to Model | Best For |
|---|---|---|
| `--code-mode hybrid` *(default)* | `read`, `edit`, `write`, `bash` **+ `chai`** (5 schemas, still **< 950 tokens** total with system prompt) | Everyday coding + long-horizon data/tool orchestration. Single edits go straight to `read`/`edit`/`bash` with zero Code Mode tax; loops, bulk refactors, parsing, math, and deferred extension/MCP tools run in `chai`. |
| `--code-mode only` | **`chai` only** (1 schema; `read`/`edit`/`write`/`bash` + all extension tools called as Python functions inside `chai`) | Massive tool catalogs (MCP servers, API automation), extreme context conservation, or pure CodeAct research. |
| `--code-mode off` | **`read`, `edit`, `write`, `bash`** (strict 4-tool Pi mode; `chai` still powers extensions and `abra chai` CLI) | Tiny local models (0.75B–4B) with fragile multi-line Python formatting, or strict Pi parity benchmarks. |

*(Optional read-only restriction `--tools read,grep,find,ls` is also supported for locked-down read-only exploration, disabled by default just like Pi.)*

### 3.2 Core Tool Specifications (Exceedingly Sharp Semantics)

Every tool returns a **split result**:
- `content`: compact text/image blocks sent to the LLM.
- `details`: structured metadata (diff hunks, byte counts, exit code, wall time, spill path, sub-spans) persisted in the session JSONL and rendered cleanly by the TUI / RPC client.

#### 1. `read`
Read text files (with 1-indexed line numbers) or inspect images/directories cleanly.
- **Parameters:**
  - `path: string` (required; relative to `cwd` or absolute)
  - `offset?: int` (1-indexed starting line, default `1`)
  - `limit?: int` (max lines to return, default `2000`)
- **Exceedingly-good details:**
  - Auto-detects images (`png`, `jpg`, `gif`, `webp`) via magic bytes and returns a native provider image block (+ dimensions note); never dumps binary garbage into context.
  - Detects binary files cleanly and reports byte size + hex header preview instead of corrupting UTF-8.
  - Supports directory paths directly (returns sorted entries with trailing `/` for directories).
  - Enforces a byte cap (default 64 KiB per call) alongside the line cap so minified single-line files never explode context, reporting exact line/byte continuation offsets.
  - Returns exact file line count and remaining lines (`[showing lines 1-200 of 1420]`) so the model never guesses file length.

#### 2. `edit`
Exact surgical text replacement with crystal-clear failure diagnostics and unified diff output.
- **Parameters:**
  - `path: string` (required)
  - `old_text: string` (required; exact match)
  - `new_text: string` (required; must differ from `old_text`)
  - `replace_all?: bool` (default `false`; when `false`, `old_text` must occur **exactly once**)
- **Exceedingly-good details:**
  - Preserves file line endings (`LF` vs `CRLF`) and UTF-8 BOM automatically.
  - Atomic write via temp file in same directory + `rename()` (never leaves half-written files on crash/abort).
  - **2-stage smart fallback only on exact miss:** if exact byte match fails, attempts normalized-trailing-whitespace match (only if unique); never fuzzy-guesses silently.
  - **Actionable errors:** If `old_text` appears 3 times, reports exact line numbers of all 3 matches. If 0 times, reports the closest matching line window (via lightweight trigram/line similarity in Hydro) so the model fixes its anchor in 1 turn instead of looping.
  - Returns concise confirmation + compact unified diff in `details` for TUI rendering.

#### 3. `write`
Create a new file or completely overwrite an existing file.
- **Parameters:**
  - `path: string` (required)
  - `content: string` (required)
- **Exceedingly-good details:**
  - Automatically creates missing parent directories (`mkdir -p` semantics via `std/os/fs.asm`).
  - Atomic temp-file + `rename()` replacement preserving executable mode bits when overwriting an existing file.
  - Reports bytes written, line count, and whether the file was created vs. overwritten.

#### 4. `bash`
Synchronous shell execution (`sh -c` on POSIX / `cmd` or configured shell on Windows) with model-controlled timeouts and smart truncation.
- **Parameters:**
  - `command: string` (required)
  - `timeout?: number` (seconds; optional — **model-set**, inspired by Freehand! Default soft cap configurable in settings, e.g. `120s`, with `0` or explicit larger value allowed)
  - `cwd?: string` (optional working directory override)
- **Exceedingly-good details:**
  - Runs in its own process group (`setsid` via `std/os/proc.asm`) so aborting (`Ctrl+C` / `AbortSignal`) or timeout cleanly kills the entire child process tree (`SIGTERM`, then `SIGKILL` after grace period) — zero zombie processes.
  - Streams live output chunks to the TUI/RPC client via `tool_execution_update` events as bytes arrive over `std/os/poll.asm`.
  - **Head + Tail Truncation + Spill-to-Disk:** If combined stdout/stderr exceeds the model context budget (default 2,000 lines or 32 KiB, configurable per model tier), keeps the **first 40% + last 60%** (errors and test summaries are usually at the tail!), writes the full raw output to `<session-tmp>/bash-<call_id>.log`, and appends `[truncated: N lines omitted; full output saved to <path>]`.
  - Always returns `exit_code` and `wall_time_ms` clearly even on exit 0 or non-zero exit (non-zero exit is returned as structured output, not an opaque crash, unless aborted).
  - **When called from inside `chai` (`tools.bash(...)`):** receives a structured Python `dict` (`{"stdout", "stderr", "output", "exit_code", "wall_time_ms", "truncated", "full_output_path"}`) with a larger in-sandbox capture buffer (up to 1 MiB) so Python code can grep/parse/aggregate giant outputs before printing a 3-line summary to the model!

---

## 4. Built-In Chai Code Mode (`chai` Tool)

### 4.1 Why Embedded Chai Is Uniquely Suited for Code Mode
Comparing Chai against alternatives used in other harnesses:

| Property | CPython Subprocess | QuickJS (Pi / Perplexity) | Monty (Pydantic, Rust) | **Chai (Abra, Sapphire+Hydro)** |
|---|---|---|---|---|
| Language | Python 3.12 | JavaScript | Subset Python | **Full Python 3.12** |
| Startup Latency | ~8.6 ms | ~2–5 ms | < 1 ms (pool) | **0.94 ms cold** |
| Memory Footprint | 8–13 MiB RSS | ~4–10 MiB | ~few MiB | **896 KiB RSS, 768 B `VmState`** |
| Zero External Deps | No (~30+ MB) | Embedded C | Embedded Rust | **Zero libc, single Sapphire binary** |
| W^X Native JIT | No (3.12) | No | No | **Yes (AArch64 + x86-64, up to 9.5× faster)** |
| Uncatchable Fuel/OOM | No | Partial | Yes | **Yes (`CHAI_STATUS_FUEL` / `CHAI_STATUS_OOM`)** |
| Capability Sandbox | Hard (ambient OS) | Yes | Yes | **Yes (0 ambient OS unless host hook wired)** |
| Stdlib Built In | Huge | Minimal | Minimal | **58+ modules** (`json`, `re`, `math`, `csv`, `difflib`, `hashlib`, `zlib`, `collections`, `itertools`, `datetime`, `asyncio`, ...) |

### 4.2 `chai` Tool Schema
```json
{
  "name": "chai",
  "description": "Execute Python 3.12 in an embedded sandbox with access to session tools via `tools.<name>(...)`. Use for multi-step loops, filtering large outputs, math/data processing, or calling deferred tools (`api(...)`). Print or assign `_result` for output.",
  "parameters": {
    "type": "object",
    "properties": {
      "code": { "type": "string", "description": "Python 3.12 source code to run." },
      "timeout": { "type": "number", "description": "Optional wall-clock timeout in seconds." },
      "max_output_tokens": { "type": "integer", "description": "Optional output token cap (default 4000)." }
    },
    "required": ["code"]
  }
}
```
Notice how compact this is: **~95 tokens** total schema footprint! Even when paired with `read`, `edit`, `write`, and `bash`, the entire system prompt + all 5 tools stay **under 950 tokens**.

### 4.3 Sandbox Security & Capability Model
Each `chai` call executes in a fresh, caller-owned 768-byte `VmState` initialized via `chai_init()`:
- **Zero ambient host access:** `chai_set_read_file_hook`, `chai_set_write_file_hook`, `chai_set_host_ops_hook`, and `chai_set_cpy_load_hook` are **NOT wired** into the Code Mode sandbox VM. Code cannot open arbitrary files, spawn raw processes, or open raw sockets behind Abra's back.
- **All external effects flow through `tools.*`:** Every call to `tools.read(...)`, `tools.bash(...)`, or an extension tool crosses `chai_set_host_native_hook` into Abra's central tool dispatcher — meaning **all `tool_call` / `tool_result` extension hooks, permission gates, audit logs, and RPC spans apply identically** inside Code Mode!
- **Hard uncatchable resource limits:**
  - `chai_set_fuel(vm, fuel_limit)` (default e.g. `50_000_000` bytecode ops, configurable) — raises `CHAI_STATUS_FUEL`, **uncatchable** by Python `try/except`.
  - `chai_set_max_memory(vm, max_bytes)` (default `128 MiB`, configurable) — raises `CHAI_STATUS_OOM`, **uncatchable** by Python `try/except`.
  - Wall-clock deadline enforced across host tool calls and fuel checkpoints.
- **Host-provided Python globals inside Code Mode:**
  - `tools.<name>(**kwargs)` — invokes any active or deferred tool (case/punctuation-tolerant alias lookup, e.g. `tools.Bash` → `tools.bash`). Returns structured Python dicts/strings (`read` returns text or image dict; `bash` returns `dict`; custom tools return structured JSON decoded to native Python objects).
  - `api(*queries)` — progressive-disclosure tool discovery (inspired by Pi's `api()` and Cloudflare Code Mode). Accepts a namespace name (`"github"`), a tool name (`"github.list_issues"`), or a keyword search string, returning compact Python-typed signatures (`def list_issues(repo: str, state: str = "open") -> list[dict]: ...`).
  - `search_tools(query, namespace=None, limit=8)` / `list_tools()` — programmatic tool discovery.
  - `store(key, value)` / `load(key, default=None)` — branch-scoped persistent JSON key-value store across `chai` calls (committed as a `chai_store` custom session entry **only when the script succeeds**; rolled back on failure, and automatically branch-aware when using `/tree` or `/fork`!).
  - `emit_image(img)` — attaches an image block (e.g., returned from `tools.read("screenshot.png")` or a visual extension) to the tool result.
  - `print(...)` / `_result` — captured via `chai_set_output()` / `chai_set_write_hooks()`.
  - **Optional concurrent fan-out helper:** `gather(*calls)` — executes a batch of `(tool_fn, kwargs)` descriptors concurrently across Abra's worker pool (`std/os/thread.asm` / `std/os/poll.asm`) and returns results in order, giving Python `asyncio.gather`-level fan-out even for synchronous host tools!
- **Partial-execution transparency on error (solving Pydantic's retry-duplication hazard):**
  If a `chai` script raises an exception, hits fuel/OOM, or times out after executing 5 tool calls, Abra returns:
  1. All captured stdout up to the failure.
  2. A compact summary of **committed tool calls** (`completed: [read("a.py"), edit("a.py"), ...]`).
  3. The exact Python traceback (`chai_format_exception()`).
  This prevents the model from blindly re-executing mutating calls on retry.

---

## 5. Minimal Immutable System Prompt & Context Engineering

### 5.1 Static System Prompt (Target: ~140 Words, Byte-Immutable Across Turns)

```text
You are an expert coding assistant.

Tools:
- read: Read files (text or images) and list directories.
- edit: Make exact surgical replacements in files.
- write: Create or overwrite files.
- bash: Run shell commands (supports model-set timeout).
- chai: Run Python 3.12 in a sandbox with access to `tools.*` and `api(...)` for loops, filtering, math, and deferred tools.

Guidelines:
- Read files before editing them.
- Prefer `edit` for changes to existing files; use `write` for new files or full rewrites.
- Use `bash` for git, builds, tests, search (`rg`, `fd`), and system commands.
- Use `chai` when processing large outputs, looping over many items, or calling deferred tools; print only the concise result you need.
- Never assume the user's project should be written in Python unless requested; match the project's language and requirements.
- Be concise and cite exact file paths.
```

*(Note the fifth guideline: directly mitigates the `LangChoiceBench` / Twist et al. finding that models over-default to Python for user projects — especially when a Python tool is present!)*

### 5.2 KV-Cache Prefix Stability (Manus Invariant)
1. **Static prefix:** `[System Prompt] + [Tool Declarations] + [AGENTS.md hierarchy] + [Skill Index (name + 1-line description + path)]` is serialized deterministically once at session start and **never mutated in-place**.
2. **No volatile header fields:** Current date/time, working-directory listing, or dynamic telemetry are **never** put inside the system prompt.
3. **Append-only deltas:** If extensions add/remove tools or skills mid-session, Abra appends a compact delta message (or routes new tools into `chai`'s deferred `api()` registry without touching the static tool array at all — keeping the KV cache 100% hot!).
4. **Deterministic JSON serialization:** `std/json.asm`'s `JsonWriter` emits identical key ordering on every request.

### 5.3 Per-Turn Telemetry Meter (Freehand-Inspired)
At the end of each tool-result batch (or user turn envelope — strictly *after* the cached prefix), Abra appends a single compact line (~15 tokens, toggleable via `meter = true|false`):
```text
[turn 4 | ctx 18.4k/200k (9%) | cached 84% | $0.014 | 11.2s]
```
This gives frontier models situational awareness of context budget, cache health, cost, and elapsed time without any hardcoded workflow rules.

### 5.4 Non-Destructive Context Management (`context_edit` + Opt-In Compaction)
Informed by both **Freehand** and **Hu et al. (2026)** (which showed forced automatic threshold compaction hurts frontier models and repository-level coding):
- **Auto-compaction is OFF by default** (can be enabled in `abra.toml` or triggered manually via `/compact`, or customized via `session_before_compact` hook).
- **Append-only `context_edit`:** Both the user (`/prune`) and extensions (or an optional `prune_context` Chai helper) can replace or drop verbose historical tool outputs from future LLM prompts *without mutating raw session history*.
- **Prompt-cache guard:** Before applying a `context_edit` that modifies an entry inside an active provider prompt-cache prefix, Abra warns (or defers until cache TTL / threshold) so pruning doesn't accidentally cost more in cache-miss re-prefill than it saves!

---

## 6. Adaptive Ergonomics Across Model Tiers (2B Local to Frontier)

Abra uses **one** clean engine with zero-overhead invariants plus optional model-tier profiles (`--profile auto|frontier|local`):

| Mechanism | `frontier` (default for large API models) | `local` (auto for local/small models ≤32B, or `--profile local`) | Empirical Basis |
|---|---|---|---|
| System prompt | ~140 words (< 950 tokens total) | Same ~140 words | Pi, Freehand, Mingbird (avoids prefill overflow) |
| Head+tail truncation + spill | 32 KiB / 2,000 lines | Tighter byte budget scaled to `context_window` (e.g. 8–16% of window) | Mingbird byte-level prefill budget |
| Loose arg coercion + alias fix | Always on (silent) | Always on (silent) | Pi-schema, Adaptive-Freehand |
| Signature repeat-loop guard | Triggers at 4 identical consecutive calls (inert during normal work) | Triggers at 2–3 identical consecutive calls with crisp recovery hint | Harness Leverage (`-0.411` drop without repeat guard at 0.75B) |
| Code Mode default | `hybrid` | `hybrid` (or `off` for `< 7B` models if configured) | Pydantic 5,276-run study (`deepseek-v4.1-flash` +19 pts, `gpt-6-luna` +44 pts) |
| Finish verification gate | Off (never cages frontier) | Optional (`finish_gate.py` built-in extension: checks unverified claims / empty artifact writes) | Mingbird (+0.10 paired gain on small models) |
| Telemetry meter | On | Compact (`[t4 3.1k/8k]`) | Freehand |

---

## 7. Multi-Provider LLM Wire Layer (4 Protocols, Zero SDK Bloat)

Following Pi's *"Four APIs"* principle, Abra implements four native streaming HTTP/TLS 1.3 drivers directly on Sapphire `std/net/tls13.asm` + `std/net/https.asm` + `std/net/http_chunked.asm` + `std/json.asm`:

1. **`openai-completions`** — `POST /v1/chat/completions` (SSE). Covers OpenAI, Ollama, vLLM, llama.cpp, LM Studio, OpenRouter, Groq, Cerebras, DeepSeek, Mistral, xAI, Together, Fireworks, and any self-hosted server. Includes explicit per-provider **compat quirk flags** in `models.toml`:
   - `supports_developer_role: bool`
   - `max_tokens_field: "max_completion_tokens" | "max_tokens"`
   - `supports_store: bool`
   - `reasoning_field: "reasoning_content" | "reasoning" | "none"`
   - `supports_reasoning_effort: bool`
   - `supports_stream_usage: bool`
   - `tool_id_format: "standard" | "mistral9" | "alnum"`
2. **`openai-responses`** — `POST /v1/responses` (SSE). Full support for OpenAI reasoning items, encrypted reasoning replay, and native prompt caching.
3. **`anthropic-messages`** — `POST /v1/messages` (SSE). Native `cache_control: {"type": "ephemeral"}` breakpoints on the static prefix + trailing turn, extended thinking blocks + signatures, and exact cache read/write token accounting.
4. **`google-gemini`** — `POST /v1beta/models/{id}:streamGenerateContent?alt=sse`. Native Gemini thought signatures, function calling, and multimodal inline data.

### Key Transport Features
- **Cross-provider mid-session context handoff:** Switching models mid-session (`/model` or `Ctrl+P`) automatically translates canonical internal `AgentMessage` records into the target wire format (e.g., converting Anthropic thinking blocks to `<thinking>` text blocks for non-Anthropic providers, remapping tool call IDs, preserving native signed blobs when returning to the same provider).
- **Progressive partial JSON parsing:** Streaming `tool_call` argument deltas are incrementally parsed so the TUI and RPC clients can display live commands and file diffs before the LLM finishes generating the JSON object.
- **Clean cancellation (`AbortSignal`):** Pressing `Esc`/`Ctrl+C` (or RPC `abort`) closes/interrupts the socket immediately via `std/os/poll.asm`, preserves any partial text/thinking streamed so far, and records `stop_reason: "aborted"`.
- **Automatic retry with exponential backoff + jitter:** Handles HTTP `429`, `500`, `502`, `503`, `529`, and transient TLS resets; emits retry events to TUI/RPC; abortable mid-backoff.
- **TLS 1.3 + System CA Bundle Verification:** Uses Sapphire `std/net/tls13.asm` + `std/crypto/x509.asm` loading the OS trust store (`/etc/ssl/certs/ca-certificates.crt`, macOS Keychain/PEM, Windows cert store), with explicit `--insecure` / `http://localhost` support for local inference servers.
- **Built-in Model Catalog + `models.toml` Override:** Ships a compact compiled-in catalog of major providers/models (capabilities, context window, pricing) overridable in `~/.abra/models.toml` or dynamically via extensions (`abra.register_provider(...)`).

---

## 8. Tree-Structured Session Format (Append-Only JSONL)

Every session is stored as a single append-only JSONL file at:
```text
~/.abra/sessions/<project-slug>/<timestamp>_<uuid>.jsonl
```
(Or ephemeral with `--no-session`, or custom path with `--session <path>`.)

Every entry after line 1 (`session` header) has `{ "type", "id", "parent_id", "ts", ... }`, forming a **DAG/tree** in a single file:

| Entry Type | Purpose | Participates in LLM Context? |
|---|---|---|
| `session` | Header (`version: 1`, `id`, `cwd`, `parent_session?`) | Metadata only |
| `system` | Initial immutable prompt sections + tool schemas, or subsequent explicit delta patches | Yes (replayed cleanly) |
| `message` | `user`, `assistant` (with `provider`, `model`, `thinking_level`, `usage`, `cost`, `stop_reason`), `tool_result` (with LLM `content` + UI `details` + Code Mode `spans`) | Yes |
| `model_change` | Mid-session provider/model switch | State metadata |
| `thinking_change` | Mid-session thinking/reasoning level change | State metadata |
| `context_edit` | Non-destructive append-only omit (`replacement: null`) or replace of an earlier entry on the active branch | Modifies projection |
| `compaction` | Explicit checkpoint (`summary`, `first_kept_id`, `tokens_before`, `system_snapshot`) | Replaces older range |
| `branch_summary` | Summary carried over when switching branches via `/tree` | Yes |
| `custom_message` | Extension-injected message (`custom_type`, `content`, `display`, `details`) | Yes |
| `custom` | Extension state persistence (including `chai_store` key-value snapshots) | No |
| `usage` | Out-of-band model usage (compaction, classifier/image calls, cache warming) | Accounting only |
| `label` | User bookmark on a tree node (`target_id`, `label`) | No |
| `session_info` | User-assigned session display name (`/name`) | No |

Because the tree is append-only, `/tree` navigation, `/fork`, `/clone`, HTML/Markdown export, and post-hoc benchmark/eval replay work with zero data loss.

---

## 9. Extensibility Out the Wazoo

Abra's extensibility is **first-class and zero-friction** because **Chai (Python 3.12) is embedded right inside `abra`**. Users — and the agent itself — can write extensions in plain Python and hot-reload them instantly via `/reload`.

### 9.1 Five Composable Extension Layers

1. **Chai Python Extensions (`.py`)** — auto-discovered from `~/.abra/extensions/` (global) and `.abra/extensions/` (project-local, gated by project trust), or loaded ad-hoc via `abra -e ./ext.py`.
2. **Agent Skills (`SKILL.md`)** — full compatibility with the open [Agent Skills specification](https://agentskills.io/specification) (`~/.abra/skills/`, `.abra/skills/`, `~/.agents/skills/`, `.agents/skills/`). Only `name`, `description`, and `path` appear in the startup index (progressive disclosure); users can force-load with `/skill:<name>`.
3. **Prompt Templates (`.md`)** — Markdown files in `~/.abra/prompts/` or `.abra/prompts/` exposed as `/template-name <args>` slash commands with `$1`, `$@` argument substitution.
4. **Themes (`.toml`)** — live-reloadable color palettes in `~/.abra/themes/` (`dark`, `light`, custom RGB/ANSI themes).
5. **Abra Packages (`abra-pkg.toml`)** — bundle extensions, skills, prompts, and themes into one directory or git repo (`abra install git:github.com/user/pkg@v1`, `abra install ./local-pkg`, `abra list`, `abra remove`, `abra update`).

*(For ultra-low-level or foreign-language integrations, Abra also supports **native `.abi3.so` C/Sapphire extensions** via Chai's CPython Stable ABI loader and **out-of-process RPC/MCP servers** bridged as extensions!)*

### 9.2 Chai Python Extension API (`abra` Host Module)

Every extension defines `def setup(abra):` (loaded in its own isolated extension `VmState` or shared extension runtime with host hooks):

```python
# ~/.abra/extensions/permission_gate.py
def setup(abra):
    @abra.on("tool_call")
    def guard_rm(event, ctx):
        if event.tool == "bash" and "rm -rf" in event.input.get("command", ""):
            if not ctx.ui.confirm("Dangerous command", f"Allow?\n{event.input['command']}"):
                return {"block": True, "reason": "Blocked by user"}

    @abra.tool(
        name="git_status_summary",
        description="Return concise git branch and dirty file count",
        exposure="deferred",  # Zero upfront system-prompt tokens; discoverable via chai api()!
        schema={"type": "object", "properties": {}},
    )
    def git_status_summary(params, ctx):
        res = ctx.exec(["git", "status", "--porcelain", "-b"])
        return {"text": res.stdout, "details": {"lines": len(res.stdout.splitlines())}}

    @abra.command("checkpoint", description="Create a quick git stash checkpoint")
    def cmd_checkpoint(args, ctx):
        ctx.exec(["git", "stash", "push", "-u", "-m", args or "abra-checkpoint"])
        ctx.ui.notify("Checkpoint saved", "info")
```

### 9.3 Complete Lifecycle Event Hooks

| Phase | Events | Capability |
|---|---|---|
| **Startup / Trust** | `project_trust`, `resources_discover` | Approve/deny `.abra` project configs; contribute dynamic skills/prompts/themes |
| **Session** | `session_start`, `session_before_switch`, `session_before_fork`, `session_before_compact`, `session_compact`, `session_before_tree`, `session_tree`, `session_shutdown` | Persist/restore state (`abra.append_entry`), cancel switches, customize compaction |
| **Input** | `input`, `user_bash` | Intercept/transform user prompts (`!cmd` expansion, macros) or route `!` commands (e.g. over SSH/container) |
| **Agent / Turns** | `before_agent_start`, `agent_start`, `turn_start`, `turn_end`, `agent_end`, `agent_before_settle`, `agent_settled` | Append context, request continuations (e.g., finish gates), trigger desktop notifications |
| **Model / Wire** | `context`, `before_provider_headers`, `before_provider_request`, `after_provider_response`, `provider_stream_event`, `model_select`, `thinking_select` | Inspect/transform context or wire payloads, inject OAuth/proxy headers, virtual model routing |
| **Tools** | `tool_execution_start`, `tool_call`, `tool_execution_update`, `tool_result`, `tool_execution_end` | Gate/block calls, mutate inputs, override built-in tools, rewrite outputs, custom TUI rendering |

### 9.4 Tool Exposure Modes (Solving Context Bloat Permanently)
When an extension registers a tool via `@abra.tool(...)`, it specifies `exposure`:
- `"direct"` — declared directly in the LLM's tool schema list (use sparingly for high-frequency tools).
- `"deferred"` *(default for extensions & MCP servers)* — **costs 0 tokens** in the static tool schema list! Listed only by 1-line namespace summary (or completely on-demand) and immediately callable inside `chai` via `api("namespace")` + `tools.<name>(...)`.

### 9.5 First-Party Optional Extensions (Shipped as Reference Examples, Disabled by Default)
To prove the extensibility model and keep core minimal, Abra ships clean Python example extensions users can enable with one line in `abra.toml`:
- `permission_gate.py` — interactive confirmation for destructive commands / protected paths (`.env`, `.git/`).
- `plan_mode.py` — `/plan` toggle restricting tools to read-only + `PLAN.md` workflow.
- `mcp_bridge.py` — connects stdio/HTTP MCP servers (using Sapphire's `std/net/mcp.hydro`) and registers every MCP server as a **deferred `chai` namespace** (zero upfront prompt bloat!).
- `git_checkpoint.py` — automatic per-turn git checkpoints + rollback on `/tree` branch switch.
- `finish_gate.py` — Mingbird-style artifact/verification gate for small local models.
- `subagent.py` — explicit observable `spawn_agent` tool backed by `abra --mode rpc`.
- `ssh_remote.py` — routes `read`, `edit`, `write`, `bash` transparently over SSH into a remote host or container.

---

## 10. Minimal CLI, Scrollback TUI & Multi-Mode Interfaces

### 10.1 CLI Surface
```bash
abra                                    # Interactive scrollback TUI in current directory
abra "fix the failing test in src/"     # Interactive TUI seeded with initial prompt
abra -p "summarize git log -n 10"       # Non-interactive print mode (stdout = final text)
abra -c                                 # Continue most recent session in current directory
abra -r                                 # Resume session (interactive picker)
abra --model anthropic/claude-sonnet-5  # Explicit provider/model selection
abra --code-mode hybrid|only|off        # Configure Chai Code Mode
abra --profile auto|frontier|local      # Model-tier ergonomic profile
abra --tools read,grep,find,ls          # Restrict active tool set
abra -e ./my_ext.py                     # Load ad-hoc Chai Python extension
abra --mode json -p "..."               # Streaming JSONL event output on stdout
abra --mode rpc [--no-session]          # Long-lived bidirectional JSONL RPC subprocess
abra chai [-c "..." | script.py]        # Direct access to embedded Chai Python 3.12 runtime
abra install <git|path>                 # Install an Abra package
abra list | remove | update             # Manage installed packages
```

### 10.2 Retained-Mode Native-Scrollback TUI
Built directly on Sapphire `std/tui/` (`ansi.asm`, `term_linux.asm`, `vt.asm`) and `std/unicode.asm`:
- **No alternate screen buffer:** Output appends naturally to terminal scrollback. Native terminal mouse scroll, text selection, and Ctrl+Shift+F scrollback search work out of the box.
- **Differential line rendering + DEC Synchronized Output (`CSI ?2026h` / `CSI ?2026l`):** Computes minimal changed-line ranges from cached component lines and flushes atomically for flicker-free streaming.
- **Core UI elements (minimal, uncluttered):**
  - Clean streaming Markdown renderer (headings, fenced code blocks, inline code, tables, diffs with red/green hunks).
  - Collapsible tool call cards (`Ctrl+O` to expand/collapse full tool output & Code Mode traces).
  - Multi-line input editor with bracketed paste, `@path` fuzzy file completion, `/command` completion, `!cmd` direct shell passthrough, and message queuing while the agent streams (steer or follow-up).
  - Single-line status footer: `model · thinking · ctx% · $cost · branch · extension statuses`.
  - Built-in slash commands: `/model`, `/thinking`, `/new`, `/resume`, `/tree`, `/fork`, `/compact`, `/prune`, `/reload`, `/name`, `/export`, `/help`.

### 10.3 Bidirectional JSONL RPC (`--mode rpc`)
Strict LF-delimited JSONL on stdin/stdout (stdout reserved strictly for protocol records; diagnostics to stderr), modeled directly on Pi's proven RPC contract:
- **Commands (stdin):** `prompt`, `steer`, `follow_up`, `abort`, `get_state`, `get_messages`, `set_model`, `set_thinking`, `compact`, `prune_context`, `new_session`, `switch_session`, `fork`, `get_tree`, `bash`, `reload`, `extension_ui_response`.
- **Events (stdout):** `response` (correlated by `id`), `agent_start`, `turn_start`, `message_start`, `message_update` (text/thinking/tool_arg deltas), `message_end`, `tool_execution_start`, `tool_execution_update`, `tool_execution_end` (with Code Mode sub-spans), `turn_end`, `agent_end`, `agent_settled`, `extension_ui_request`.
- Enables effortless embedding into editors, CI pipelines, web UIs, or a native **Milotic** desktop GUI (`sharkkhq/milotic`).

---

## 11. Configuration (`~/.abra/abra.toml` & `.abra/abra.toml`)

Human-readable TOML parsed via Sapphire `std/toml.asm`:

```toml
[default]
provider = "anthropic"
model = "claude-sonnet-5"
thinking = "medium"           # off | low | medium | high
code_mode = "hybrid"          # hybrid | only | off
profile = "auto"              # auto | frontier | local
meter = true
auto_compact = false
theme = "dark"

[chai]
fuel = 50000000               # uncatchable bytecode op limit per invocation
max_memory_mb = 128           # uncatchable heap limit per invocation
default_timeout_s = 60
max_output_tokens = 4000

[truncation]
max_lines = 2000
max_bytes = 32768

[providers.local]
api = "openai-completions"
base_url = "http://127.0.0.1:11434/v1"
api_key = "ollama"
compat = { supports_developer_role = false, max_tokens_field = "max_tokens", supports_store = false }

[packages]
enabled = [
  # "git:github.com/sharkkhq/abra-mcp@v1",
]
```

Project-local `.abra/abra.toml`, `.abra/extensions/`, and `.abra/skills/` are loaded only after explicit project trust (stored in `~/.abra/trust.toml`, overridable by user-level `project_trust` hooks).

---

## 12. Security & Trust Model

Abra draws a crisp, honest boundary between **agent execution** and **sandboxed code/extension loading**:

1. **Agent Core (YOLO by default):** When running locally, `bash`, `read`, `edit`, and `write` act with the invoking user's OS permissions — matching Pi's honest thesis that once an agent can write and run code, OS/container isolation is the only real security boundary. Policy gates (`permission_gate.py`, path allowlists, container routing via `ssh_remote.py`) are cleanly composable via `tool_call` hooks.
2. **Code Mode Sandbox (Capability-confined):** Model-written Python inside `chai` has **zero ambient filesystem, network, or process syscalls**. It can only reach the outside world through `tools.*` (which still pass through every extension hook) and cannot escape `fuel` or `max_memory` bounds (`CHAI_STATUS_FUEL`/`CHAI_STATUS_OOM` are uncatchable in Chai).
3. **Project Trust Gate:** Untrusted repositories cannot auto-execute `.abra/extensions/*.py` or `.abra/abra.toml` packages until the user explicitly trusts the directory.
4. **Zero-libc Memory Safety Discipline:** All Sapphire assembly is contract-verified (`sapphire check --profile strict`), Hydro enforces explicit bounds/pointer types with `const assert` struct layouts, and zero third-party C/npm dependency chains eliminate supply-chain attack surface.

---

## 13. Phased Implementation Roadmap

### Milestone 0 — Vertical Slice (`abra -p` + 4 Core Tools + 1 Wire API)
- Repo layout (`sapphire.toml`, `Makefile`, `src/*.hydro`, `asm/*.asm`), dual-arch CI (`aapcs64` + `sysv_x64`).
- TLS 1.3 + HTTP/1.1 SSE streaming client on `std/net/tls13.asm` + `std/net/https.asm` (`openai-completions` first, tested against local Ollama/llama.cpp & cloud APIs).
- Core agent loop + sub-1,000-token immutable prompt + 4 core tools (`read`, `edit`, `write`, `bash`) with head+tail truncation, spill-to-disk, loose arg coercion, and signature loop guard.
- Append-only JSONL session log (`session`, `system`, `message`, `usage`).
- **Gate:** `sapphire check --profile strict` clean across `sysv_x64` & `aapcs64`; end-to-end `-p` coding task passing on both a local open model and a cloud model.

### Milestone 1 — Embedded Chai Code Mode (`chai` Tool)
- Link `chai/lib.asm` zero-byte library into Abra (`abra chai` CLI + isolated `VmState` per Code Mode call).
- Implement `asm/chai_bridge.asm` + `src/codemode.hydro`: `tools.*`, `api()`, `search_tools()`, `store()`/`load()`, `emit_image()`, `gather()`, uncatchable fuel/memory limits, partial-execution span reporting, and `--code-mode hybrid|only|off`.
- **Gate:** Differential tests verifying zero ambient OS access, uncatchable infinite-loop fuel kill, uncatchable OOM kill, branch-scoped `store`/`load`, and multi-step tool orchestration.

### Milestone 2 — All 4 Wire Protocols, Cross-Provider Handoff & Full Session Tree
- Add `anthropic-messages` (with KV-cache breakpoints + extended thinking), `openai-responses`, and `google-gemini`.
- Cross-provider context translation, progressive partial JSON argument streaming, clean `AbortSignal` cancellation, retry backoff, and per-turn telemetry meter.
- Full session tree (`/tree`, `/fork`, `/clone`, `context_edit` with prompt-cache guard, `/compact`).

### Milestone 3 — Retained-Mode Scrollback TUI & JSONL RPC Mode
- Retained-mode scrollback renderer on `std/tui/` with `CSI ?2026h/l` synchronized output, Markdown + syntax/diff highlighting, collapsible tool/Code Mode cards, `@` file & `/` command autocomplete, message queuing.
- Full bidirectional `--mode rpc` and `--mode json` protocols.

### Milestone 4 — Chai Extension Runtime, Skills, Packages & Reference Extensions
- Host-privileged Chai `VmState` for `.py` extensions (`setup(abra)`), full lifecycle event bus, `@abra.tool` (direct + deferred exposure), `@abra.command`, UI dialogs/widgets (TUI + RPC), `/reload`, and project trust gate.
- Agent Skills (`SKILL.md`), prompt templates, live themes, and `abra install` package manager.
- Ship reference Python extensions: `permission_gate.py`, `plan_mode.py`, `mcp_bridge.py` (on `std/net/mcp.hydro`), `git_checkpoint.py`, `finish_gate.py`, `subagent.py`.

### Milestone 5 — Benchmarks, Cross-OS Packaging & Polish
- Cross-OS builds (`sysv_x64`, `aapcs64`, `darwin_a64`, `win64_x64`).
- Benchmark suite comparing Abra across **small local open models (4B–32B)** and **frontier closed models** in `off`, `hybrid`, and `only` Code Mode on real coding + multi-step orchestration tasks (measuring accuracy, wall time, token cost, KV-cache hit rate, and binary RSS).

---

## 14. Open Design Questions & Recommendations

Before starting Milestone 0, a few crisp decisions are worth confirming:

1. **Default `--code-mode` setting (`hybrid` vs. `off`):**
   - *Recommendation:* Default to **`hybrid`** (`read`, `edit`, `write`, `bash` + `chai`). Total prompt + schema stays `< 950 tokens`, avoids the small-task Code Mode tax on 1-line edits, and unlocks immediate Python loops/filtering on large tasks. Automatically disable or warn only on tiny models (`< 7B`) if configured via `profile = "auto"`.
2. **Extension VM isolation (shared vs. per-extension `VmState`):**
   - *Recommendation:* **One `VmState` per extension** (cost is only 768 bytes + tiny heap!) with an explicit `abra.events` message bus between extensions. One buggy extension crashing or leaking memory can never corrupt another extension or the core harness, and single-extension `/reload` becomes trivial.
3. **Should `abra` also expose a lightweight Milotic GUI frontend later?**
   - *Recommendation:* Keep `abra` strictly CLI/TUI/RPC; build any desktop GUI as a thin client over `abra --mode rpc` (e.g., in `sharkkhq/milotic`) so the core harness stays razor-minimal and decoupled.
4. **TLS CA Root Packaging:**
   - *Recommendation:* Load system CA bundles at runtime by default (`/etc/ssl/certs/ca-certificates.crt`, `/etc/ssl/cert.pem`, macOS/Windows native stores), with an optional `ca_bundle` setting in `abra.toml` so the static binary stays tiny and stays up to date with OS cert rotations.
