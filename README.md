# Abra

**A hyper-minimal, infinitely extensible, zero-libc native coding agent harness built on [Sapphire](https://github.com/sharkkhq/sapphire), Hydro, and [Chai](https://github.com/sharkkhq/chai).**

Abra takes the core philosophy of [Pi](https://pi.dev) — radical minimalism, four razor-sharp core tools, a sub-1,000-token system prompt, transparent tree-structured sessions, and deep extensibility — and pushes it to its logical conclusion on a bare-metal native stack with an embedded Python 3.12 runtime (**Chai**) for both **Code Mode** and **extensions**.

Abra builds a single static Linux binary for x86-64 and AArch64. Tests run on native `x86_64` and `qemu-aarch64`.

## Install and update

Install the latest stable release on Linux x86-64 or ARM64:

```bash
curl -fsSL https://raw.githubusercontent.com/sharkkhq/abra/main/install.sh | bash
```

The [installer](install.sh) checks the checksum, architecture and version before installing to `~/.local/bin/abra` without sudo. It won't overwrite an existing installation or edit your shell profile. If needed, add `export PATH="$HOME/.local/bin:$PATH"` to your shell profile.

```bash
abra --version
abra update --check  # report availability without installing
abra update          # install only a newer stable release
```

For manual installation or rollback, download `abra_x64` (x86-64) or `abra_a64` (ARM64) and `SHA256SUMS` from the same [GitHub Release](https://github.com/sharkkhq/abra/releases). In a fresh directory containing those two files, run:

```bash
sha256sum --check --ignore-missing SHA256SUMS && install -Dm755 abra_x64 ~/.local/bin/abra  # or abra_a64
```

The installer and updater use Bash, curl, GNU coreutils and awk. The updater also uses flock and follows symlinks to the actual executable, so run it on your installed copy, not a development build. The file must belong to you and its directory must be writable. It checks the release checksum, architecture and version before atomically replacing the binary. Checksums detect corruption; they rely on the same GitHub release as the binary.

Running clients and servers keep their existing code. After active turns finish, run `abra server restart` if using the shared server, then reopen clients. Update each Road host separately. Abra never checks for updates during normal startup.

### Publishing a release

The [release workflow](.github/workflows/release.yml) runs on pushes to `main` and `v*` tags, and can be run manually without publishing. Each build checks out pinned revisions of Chai and [Sapphire](https://github.com/sharkkhq/sapphire/tree/v2.2.0). Sapphire's build verifies the bootstrap compiler checksum and compares two successive compiler builds byte for byte before building Hydro. No custom secrets are required. Protect `main` and `v*` tags. Only the publish job has write access to Abra.

`VERSION` is the application version, independent of the journal and wire formats. Use stable `MAJOR.MINOR.PATCH` numbers: increment patch for fixes, minor for features, and major for breaking changes. Commit the bump on `main`, run `make all test-update`, then push the commit and its matching annotated tag:

```bash
tag="v$(cat VERSION)"
git tag -a "$tag" -m "Abra $tag"
git push origin main "$tag"
```

GitHub Actions checks the tag against `VERSION`, builds and tests both binaries, then publishes `abra_x64`, `abra_a64` and `SHA256SUMS` together. Never move a published tag; ship a new patch instead.

## Build & Quick Start

The build uses Python 3.9+ (standard library) to embed Markdown and Allonsy and extract plugin signatures. The installed binary needs neither a Python installation nor a skills directory.

```bash
make all           # embed assets + dual-arch Sapphire check + build x64/a64 + run dual-arch tests

# One-shot print mode (auto-detects DEEPSEEK_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY / COPILOT_GITHUB_TOKEN)
./build/abra_x64 -p "inspect this repo and summarize src/"

# Interactive native-scrollback TUI (CSI ?2026h/l synchronized output)
./build/abra_x64

# Embedded Chai Python 3.12 runtime directly
./build/abra_x64 chai -c "print(sum(x*x for x in range(100)))"

# JSON event stream & bidirectional JSONL RPC
./build/abra_x64 --mode json -p "list files in src/"
./build/abra_x64 --mode rpc --no-session

# ABRA1 Corphish binary tree session tools
./build/abra_x64 --session work.abra -p "start task"
./build/abra_x64 sessions search work.abra "query"
./build/abra_x64 sessions relocate work.abra "/new/project/path"
./build/abra_x64 sessions export work.abra
```

## Shared server and remote UIs

Every interactive session runs on a server. The TUI is a client; closing it does not stop a running turn. The first interactive client starts a private loopback server; the others find it through `~/.abra/server.json`. Each tab has its own session and working directory. Independent sessions run concurrently. A prompt sent from the web to an open terminal session appears there when the turn finishes, preserving the draft.

```bash
abra server start    # start or reuse the shared server, print its URL
abra server status   # print the running server's URL without starting one
abra server stop     # stop it; durable conversations survive
abra server restart  # replace the shared server and print its new URL
abra browse          # join or create a session on this account's running shared server
```

### Silph Road

Run Abra on both machines with Silph Road connected. The shared server detects the tunnel using `silphroad status` and `ip -o -4 addr show`, binds TCP 7742 only on that device in addition to loopback, and checks for tunnel changes every five seconds. No configuration or SSH is required. `/road` lists Direct and Relay peers immediately after `silphroad status` returns. You can search and select while Abra checks peers in parallel. Only the selected machine receives a pairing request or session traffic. Esc cancels a pending check or approval. `/quit` returns to your local tabs; `/exit` closes Abra entirely. Neither stops server work. A purple `● remote` in the status bar shines pink while reconnecting and turns red if disconnected.

**No response** means Abra did not get a service reply, not that pairing was denied. Check `ss -ltn | grep 7742` on the host for its Road address, then check that the tunnel firewall permits TCP 7742 from the connecting peer. Reopen `/road` to retry.

On first connection, **compare the device key shown on both terminals**. Names are self-reported. In a local shared terminal on the host, choose **Allow once** (this browser), **Always allow** (remember this device key), or **Deny** (default). Requests queue without replacing an open decision. After each decision, Abra refreshes any remaining requests. Esc leaves them pending until they expire after two minutes; `/road approve` reopens the queue. On a headless host, run `abra server start` and `abra road approve` in a local shell. With multiple requests, specify the full public key.

Approval grants access to **all sessions and tools, including shell execution** on that account, in one direction only. `/road trusted` lists remembered devices; select one to revoke access and disconnect its browsers. Shell equivalents: `abra road trusted` and `abra road revoke PUBLIC_KEY`. Protect `~/.abra/identity.key` (private Ed25519 seed) and `~/.abra/road.trusted`. Never copy the identity between devices. Removing trust does not undo already submitted work.

Select **+ New session** in `/road` or `abra browse` to start a session even on an empty server. Select a recent directory to start there immediately (newest session creation first), or open folders on the host, use `..` to go up and select **Create here**. Type to filter; Esc returns to the session list without creating anything. Use `/resume` to reopen the browser. On slower Road connections, an animated Abra logo shows when the client is fetching the session index, linking a session or loading its journal.

The TUI runs locally over the encrypted tunnel. Local and remote sessions open with the last 30 minutes of messages, measured from the latest message, not the current clock. Scroll up or press Page Up near the top to load another 30 minutes, skipping idle gaps. Turns stay together. This limits only the displayed transcript, not model context, exports or branches. Switching tabs restores the cached view immediately, including scroll position, open tool groups and unfinished Markdown. Linked tabs refresh on notifications, not timers. Abra requests only missed events and committed messages while the host retains their cursors. Opening a Road session combines attachment and recent history on supported hosts. Click a tool in an expanded group to fetch its deferred output. Interrupted streams resume without resending prompts. Trusted browsers can renew access after a server restart; one-time access requires approval again if the server loses the lease.

**Optional manual mode.** An existing `~/.abra/road.json` overrides automatic discovery and pairing. Use `{}` to keep the shared server loopback-only, or remove the file and restart to switch to automatic mode. For static tokens, create `~/.abra/road.json` privately (`umask 077`, mode `0600`) on each machine. Set `interface` to the local Road device shown by `ip -br addr`. On the host, use its assigned address and a fresh random token (`openssl rand -hex 32`), then run `abra server restart`:

```json
{"interface":"tun0","listen":{"address":"10.10.0.3","token":"<replace with generated host token>"}}
```

On the client, copy that token securely into the matching peer entry:

```json
{"interface":"tun0","peers":{"10.10.0.3":{"token":"<replace with generated host token>"}}}
```

You can combine `listen` and `peers`. Each entry accepts an optional TCP `port` (default `7742`). Use a different token per host, never the local `server.json` token. **A Road token grants account-level access** to all sessions and tools. Share it only with trusted users, rotate it when access changes, and verify the peer assignment before reusing an address. Without `listen`, the shared server stays loopback-only. Restart after changing the listener or recreating its tunnel interface.

The session picker groups sessions by working directory (alphabetically), most recently active first within each group. Filter by title, directory, model or ID. Enter joins without changing the session's settings; `/resume` opens another session on that host. Prompts, skills, agents, tools and `!` commands run there under the session's permissions. Use `/model` to change its model; manage providers and configuration on the host. `/quit` returns to the original terminal. The browser lists the server catalog, not arbitrary journal files.

Use **`/restart`** in a shared terminal to restart the server from the binary on disk without closing clients. All shared terminals show **Attempting to reconnect...** while reconnecting. Drafts stay editable and inactive tabs reconnect when selected. Restarting interrupts running turns; check any unfinished work and send a prompt to continue. Abra does not resend interrupted prompts. After `abra server stop`, clients wait for a new server; press Esc to cancel the wait. Explicit `--connect` clients cannot restart the shared service. If a `--connect` prompt loses its connection, the terminal retries the session at the original URL with the original credentials.

The default port is **7742**. If it is occupied, Abra warns and asks the OS for a free port. Use the reported URL. `abra serve --host 127.0.0.1 --port 0` starts a separate foreground server on an automatically chosen port. `abra --connect URL` still targets an explicit server. One-shot, RPC, MCP and child-agent invocations remain independent by default.

The [HTTP and SSE API](docs/HTTP.md) covers discovery, live session changes, prompts, cancellation, tools, agents, skills, plugin commands and history. Keep the bearer token on your backend. Use a private tunnel or an authenticated HTTPS proxy for remote access. Anyone holding the token can operate Abra with the server account's privileges.

## Interactive controls

- **Home:** start in the centered composer. Your first prompt opens a full-width conversation with the composer at the bottom. Ctrl+T and `/new` open a new tab in the active session's working directory, including on Silph Road. Click a title to switch tabs or hover and click the highlighted `×` to close it. Closing the last tab opens a fresh session on the same host. Use `/rename` to edit the session name or `/rename <name>` to set it directly. Abra asks for a short topic on the first turn and retries on subsequent prompts while the session is unnamed, including after resume. Until a suitable name arrives, the tab says `New chat` instead of showing your prompt. The terminal tab or window follows the active session (OSC 0), showing `Abra` when unnamed. Alt+1..9 still jumps by position. `/clear` returns to the start screen without discarding the model's context.
- **Commands:** type `/` for built-ins, aliases, tab actions and loaded plugin commands. The menu shows up to eight matches and counts any hidden commands above and below. Type to filter, hover or use ↑/↓ to highlight a command, and use the mouse wheel or PgUp/PgDn to scroll. Enter runs the command or fills in a trailing space for commands that take parameters. Tab completes without submitting. Unknown and malformed slash commands stay local. For a prompt about an absolute path, start with a verb such as `Read /tmp/example`.
- **Reply details:** completed replies show the model and elapsed time, plus the agent name for custom agents. Click **copy** below a reply to copy its original Markdown through OSC 52. Older replies without recorded stats still support copying.
- **Scroll:** the mouse wheel, PgUp/PgDn and Shift+↑/↓ move through the conversation. Scrolling up holds your place as replies stream in. Click **Return to bottom** above the composer to follow new output again. Plain ↑/↓ still navigate the composer, suggestions and history. Drag to highlight text; on release Abra strips rendered borders and list markers, copies the text to the clipboard through OSC 52 and shows "Copied to clipboard". Hold Shift for the terminal's native selection.
- **Attachments:** Press Ctrl+V to attach a clipboard screenshot or copied files (`wl-paste` on Wayland, `xclip` on X11). Use `/attach <local path>` then Enter to stage a file, or drop a `file:///` URI or quoted absolute path into a terminal that sends bracketed pastes. Ordinary pasted paths stay text. Add a caption or more files, Backspace to remove a chip, then Enter to send. PNG, JPEG, GIF, WebP, UTF-8 text and PDFs are supported subject to the provider and model. ACP supports text and images, not PDFs. The terminal shows labels, not previews.
- **Attachment storage:** Abra snapshots files under `~/.abra/attachments/` when you attach them. Sending to a Road session uploads the snapshots to that host, not the original paths. Both ends need the updated Abra. Snapshots persist independently of the journal, including unsent files; deleting them can break queued messages and replay. `@file` remains a path reference, not an upload.
- **Composer:** the rounded input grows as you type. Bracketed pastes appear as `[ +3 lines pasted ]`; move the cursor into a paste to edit it. Sending or queueing uses the full text. Your messages render as left-aligned Markdown in right-aligned green boxes that fit the text, up to 80% of the terminal width. The line below it shows the model, provider and any custom agent. Completed replies show the agent, model and elapsed time.
- **Tool calls:** consecutive calls share a foldable row with counts by tool, such as `+ 2 bash · 1 read`, until the next assistant message. Counts update as calls finish, even while a reply is streaming. The row follows the unfinished Markdown block without splitting it. The red failure count excludes cancellations, validation errors, Chai script exceptions and shell exits 1–123. Expand the group to see those results. Click the heading or press Ctrl+O for the last visible group, even during a turn. Each call gets one preview line. Click a call to show or hide its full sanitized result. With `--connect`, Abra streams tool results to the connected client.
- **Live activity:** blue counts running subagents and yellow counts running shells, including parallel commands and shells started by native subagents. A moving highlight marks running jobs even when the terminal maps bright colors to normal ones. Click a counter or press **Ctrl+G** to list subagent names and models alongside one-line shell commands. Select with ↑/↓ or Tab, then press Enter or click a row to open its live output full-screen. Scroll with the wheel or PgUp/PgDn; End follows new output. Esc or Ctrl+G returns to chat with your draft intact. Finished jobs remain visible until you close the panel. Direct `!command` shells run on the session server with its working directory and permissions. Their live output is visible here too. `/exit` detaches without stopping the command.
- **Appearance:** Abra derives [surface, focus and backdrop shades](docs/TUI.md) from your terminal theme. Dialogs expand with the terminal and dim the surrounding conversation.
- **Transcript:** responses wrap at word boundaries. Markdown tables align their columns and reflow on resize. When the columns cannot fit side by side, each row becomes a list of labeled values. The TUI also renders headings, emphasis, lists, quotes, inline code, fenced code and diffs. Markdown web and file links use OSC 8. Relative paths resolve against the workspace; opening a link and jumping to a line depend on the terminal and file handler. Print and JSON modes keep the original text.
- **Add a provider:** Run `/provider` or choose **+ Add Provider** in `/model`. For DeepSeek, select **DeepSeek** and paste your API key, or set `DEEPSEEK_API_KEY` before launch. Abra supplies the endpoint and default model. For a custom service, choose **+ Add Custom Provider**, select the API type, and enter the base URL and credentials. Abra uses the hostname as the provider name and asks the service for models. It selects a single model automatically, lets you pick from several, or asks for a model ID if no list is available. Pasted keys are stored in `~/.abra/providers.toml`; use an environment variable to keep the key out of that file.
- **Local and compatible APIs:** For an OpenAI-compatible base URL such as `https://host.example/v1`, choose `openai-compat` for `/chat/completions`, `openai-responses` for `/responses`, or `openai-legacy` for text-only `/completions` (no tool calls or images). All three look up `/models` under that base URL. For native Ollama choose `ollama` and enter the server root, e.g. `http://localhost:11434`, without `/v1` or `/api`. Abra lists `/api/tags` and streams `/api/chat` with tools and images on supported models. Leave both credential fields blank for a keyless local server. For one-shot use, run `abra --provider ollama --model <tag> -p 'Hello'` or `abra --provider openai-legacy --base-url http://localhost:8080/v1 --model <id> -p 'Hello'`. Use `/reload` to refresh the local picker after installing models.
- **Pick a model:** `/model` groups models under green provider headings. Search by display name or full `provider/model` ID. The picker shows advertised context windows and effort counts where known. Select a model to see its available effort levels. The local TUI remembers your last model and effort in `~/.abra/last-model`. Explicit launch options take precedence without replacing the saved choice. `/settings` uses the same model list for the subagent default. Scripts still use IDs such as `--model acp/gemini-4-neon-high`.
- **Change effort:** `/effort` opens the active model's effort picker. `/effort high` sets the level directly. `/effort default` restores the provider default when offered. DeepSeek Flash and V4 Pro offer `low`, `high`, `max`, and `none` (thinking off). For scripts, use `--model 'deepseek/deepseek-flash#effort=high'`. Esc cancels without changing the model.
- **Allonsy:** `/allonsy` configures Abra's built-in implementer, reviewer and problem-solver models. Select a role, then **+ Add model** to choose from provider-reported catalogs or the cached catalogs of installed CLIs. Roles start empty. Missing models and unsupported efforts are omitted from role lists and generated prompts. Select an assignment to change its model or effort, or remove it. **Model guidance** tells the model which agents to use if it delegates; it does not start subagents automatically. `allons-y!` and `carte blanche!` request the configured team; `j'accuse!` requests the review roles. **Edit prompts** changes Git and delegation guidance or adds and overrides shortcuts. Clear a shortcut's text to restore its generated prompt or remove a custom shortcut. Allonsy works with `--no-plugins`. In `/road` and `--connect`, use `/allonsy` in an idle, writable session to edit the host's settings using its model catalog. Changes apply host-wide on the next turn, not to your local configuration. Settings live in `~/.abra/allonsy.toml`. If absent, Abra reads `~/.abra/allonsy.json` or the older `~/.abra/plugin-data/allonsy.json` and writes TOML on the first save without modifying the original. Legacy plugin copies are ignored. Assignments leave the active conversation model unchanged.
- **Model cache:** the model pickers share a parsed catalog, including for `--connect`. `/reload` drops that catalog so the next open reads the latest local list or asks the server again. Copilot discovery saves enabled model IDs and their supported effort levels in `~/.abra/copilot-models` for reuse across launches. `/copilot` or `abra copilot models` refreshes the catalog after a sign-in or subscription change.
- **Steer or follow up:** while Abra works, Enter steers at the next safe opportunity. Ctrl+Enter or Alt+Enter queues a follow-up for after the turn. Shift+Enter inserts a newline. In an empty busy composer use ↑/↓ to select, Alt+↑/↓ to move, Alt+E to edit, Enter to save and Delete to remove. Esc cancels an edit. Queued messages are prompt text, even when they begin with `!`. Type `/` during a turn to browse commands. `/help`, `/plugins`, `/clear` and `/export` work immediately. MCP diagnostics and reconnects require an idle worker. During a server turn, `/context` shows the last reported usage. `/exit` and `/quit` detach without cancelling work; return with `/resume`. `/config` and `/settings` open without stopping server work. Use `/new`, Ctrl+T, `/tabs` or tab shortcuts to work in another tab and return to the running turn. `/resume`, `/road`, `/tree` and `/fork` also leave server work running. Pending messages stay with their tab. When history is enabled, terminals store private per-client snapshots under `~/.abra/pending-*`. Reopening a session resumes pending entries; an unconfirmed submission returns to the composer for review, not automatic resubmission. Other commands stay in the editor for submission after the turn.
- **When steering takes effect:** Abra sends the correction to the main agent, not directly to its subagents. It interrupts generation, but lets running shells, foreground subagents and other tools finish first, including over `--connect`. The main agent gets their results and your message before planning more work. Abra skips unstarted native calls and keeps partial replies. Background MCP jobs don't delay steering. ACP peers that acknowledge cancellation stay connected; otherwise Abra restarts the peer with conversation history. Use Esc to stop a stuck tool.
- **Interrupt:** Ctrl+C removes the newest queued message, one per press, without changing your draft. With an empty queue, Ctrl+C interrupts the active turn. Esc in chat interrupts immediately and returns unsent messages to the composer as one editable draft. Inside Live activity, Esc only closes the panel.

`python3 bench/tui_bench.py --both` measures startup, picker latency, idle tabs, large prompt edits, first-token rendering and scrolling through 50,000 lines. `make test-steering` runs local terminal tests for both architectures, including HTTP and TLS streaming, using Python 3.11+, OpenSSL and QEMU. It requires no provider credentials.

`make test-activity` checks counters, nested process output, keyboard and mouse navigation, scrolling, resizing, and draft preservation with a local mock provider. ACP tools show the progress their provider reports. Very busy shells show a sampled preview; normal tool results retain their existing output and spill-file behavior.

## Extending Abra with its built-in skill

`/skills` includes **abra** even outside a checkout. Ask a question directly or name a topic to send just that reference with your request:

```text
/skill abra How should I add a review workflow?
/skill abra plugins: Add a /hello command that shows the current directory.
/skill abra internals: Trace how a tool result reaches the terminal.
```

Topics: `configuration`, `skills`, `agents`, `plugins`, `server`, `internals`. The default prompt adds one line: `Abra plugins, configuration & internals: read skill:abra` (+12 tokens in a clean workspace with `o200k_base`). The model can use `read` on `skill:abra` for the index or `skill:abra/plugins` for a single page. `--no-context-files` omits the hint. Explicit invocations still work. Native tools reserve `skill:` for read-only embedded pages; use `./skill:…` for a literal filename.

Keep personal skills in `~/.abra/skills/`. Named lookups prefer project skills, then user skills, then bundled ones. Direct `skill:` reads always select the embedded copy. To ship another skill, add `skills/<name>/SKILL.md` with `name` and `description` frontmatter and optional `references/<topic>.md` files. `make cli` embeds them. The [plugin reference](skills/abra/references/plugins.md) gets its public signatures from the Chai wrappers at build time.

## Project history

```bash
abra                              # start a new conversation
abra --continue                   # open the most recently updated conversation
abra --continue -p "What next?"    # append a follow-up and print the reply
abra --no-session                 # do not save this conversation
```

In the TUI, `/resume` lists this project's conversations newest first. Type part of the opening prompt to filter, press Enter to resume, or Esc to cancel. Selecting a session open in another tab switches to that tab. In another shared terminal, use `/resume` or interactive `abra --continue` to join the same conversation. The active session keeps its settings. Either terminal can send the next prompt, one turn at a time. Completed turns appear in both terminals without replacing unsent drafts. Each new tab starts its own history. `/clear` clears the display. `/pivot` starts fresh context and leaves the old conversation available in `/resume`. **`/compact` keeps the conversation and reduces the model's working context.**

Local TUI, print and JSON conversations are saved on the first prompt in `~/.abra/sessions/<project-id>/`. The nearest Git worktree root defines the project, including for subdirectories. Outside Git, Abra uses the exact physical working directory. A different checkout, nested repository or moved directory has its own history. Crossing projects with `/cd` starts fresh context.

Session files contain prompts, replies and native tool exchanges, which can include sensitive file contents. Files are private to your account and unencrypted. Use `--no-session` for ephemeral conversations; `--connect --no-session` uses isolated temporary tabs. `--session <file>` opens a specific journal through the shared server in the TUI. Reopen it with the same path after a server restart; custom paths are not saved in the server catalog. `--connect` uses server sessions (`/tabs`); RPC and child agents do not auto-save. `--continue` reports an error if the latest conversation is missing or unreadable. Noninteractive commands still require exclusive access to the file.

Resuming restores the saved conversation using the current provider, model, working directory and permissions. It restores saved tool summaries and their expandable details without executing commands or rerunning tools. Older ACP and Copilot sessions that did not record tool activity cannot show it. `make test-history` exercises local project history and terminal replay on both architectures using a mock provider.

`/tree` opens a user-message picker. Selecting a message puts it back in the composer in a new tab with the preceding history; other clients stay on the original conversation. `/tree <number>` selects a user message by its one-based position. `/fork [name]` copies the active branch into a new session of the same project and opens it in a new tab. `/export [--tools] [file.md]` writes the conversation as Markdown, by default to the session name inside the working directory; tool calls and their results are included only with `--tools`. `/resume all` lists conversations from every project and enters the chosen conversation's working directory.

Ctrl+Shift+T (or `/tab reopen`) restores closed tabs in the current terminal, except deleted `--connect` sessions. Each tab keeps its own draft while you switch between tabs. Use `--continue` or `--session` to reopen a saved conversation.

## Working context and recovery

Run `abra doctor` or `abra doctor --json` to check configuration, prompt sources and shared-server status. `/reload` validates settings before replacing them and refreshes skill metadata. Tool descriptions and skill bodies are loaded on demand.

For `openai-compat`, a 400 or 422 rejection naming `stream_options` or an automatically enabled `parallel_tool_calls` can be retried without that field before output starts. Explicit parallel-call settings and tool schemas are preserved. Servers returning a single JSON response instead of a stream are also supported.

Temporary provider failures use backoff and honor `Retry-After`. Long waits, exhausted quotas and rejected credentials are surfaced instead of retried. A context rejection can trigger one smaller request using the journal-backed folding policy; an empty response can be retried once before any output. Partial streamed text and tool calls are not automatically replayed.

- `/context` shows working usage, window, folded tokens, journal size, prompt breakdown in bytes and cache reuse. `/context folds` lists compressed ranges. `/context fold 3` shows the original third message. Explicit `--context-window N`, `ABRA_CONTEXT_WINDOW=N` or session `contextWindow` settings take priority. Otherwise Abra uses the selected model's advertised capacity, including smaller local runtime limits. When the provider omits this information, Abra assumes 1,000,000 tokens (1,048,576 for DeepSeek Flash and V4 Pro). An estimate cannot increase a provider's actual limit.
- On a fresh Copilot connection, Abra replays history within the model’s working window. Antigravity also has a 32 KiB prompt budget: Abra reserves the current request first, then keeps the newest complete exchange if it fits. Older exchanges are folded before they are omitted, and spare space goes to restoring recent answers verbatim. A reduced handoff appears in the conversation and `/context` with the projected message bytes before and after reduction and the number of omitted messages. This does not change journal history or count as a permanent fold.
- The footer shows working context and the percentage of session input served from cache when cache reads are reported. Repeated input across model requests counts toward session usage. ACP providers can run many requests per turn; Abra uses their live context reading when available and estimates the transcript otherwise.
- Abra uses reported prompt usage, including cached tokens, to calibrate estimates. It reserves one eighth for output and starts reducing older observations earlier when it sees no cache reuse. Short turns add no memory prompt or tool definitions. `/compact` forces a pass without a model call. No reduction is required when the available history is already small.
- User requests stay verbatim. Older tool observations and long replies can become source references with extracts. Under stronger pressure, complete old read/grep exchanges can collapse together. If protected instructions and actions cannot fit, Abra reports it instead of silently dropping them. `/pivot` starts a separate conversation.
- `read` accepts `session:3` or `session:3-8` for original message ordinals on the active branch. Use the returned continuation for long lines (`session:3@4097` starts at byte 4,097). `grep` with `path: "session:"` or a range performs literal search, optionally case-insensitive. ACP receives folded evidence through a private sealed Linux memory file when starting its MCP client. A live ACP provider manages its own internal context.
- The server records accepted prompts, tool dispatch and completed results in its journal. After interruption, completed results stay available and an uncertain outcome requires verification before retry. External ACP loops can only be tracked at their execution boundaries. Streaming text, live previews and SSE cursors are transient.
- Existing ABRA1 journals can be read. Upgraded journals use checksummed headers, durable branch markers and verified backward references for identical large tool bodies. Use the current binary to open them; older releases do not understand the new records. Search/export inspect without repair. A writer may discard an incomplete uncommitted tail; corruption in committed data fails closed.

```sh
abra storage                                     # byte accounting
abra storage gc --dry-run --older-than 86400      # seconds
abra storage gc --older-than 86400 --max-bytes 104857600
abra storage pin bash-1234-0123456789abcdef.log    # basename from a spill path
abra storage unpin bash-1234-0123456789abcdef.log
```

Abra appends provider request failures, internal tool errors, tool timeouts and journal write failures to `~/.abra/failures.jsonl` (owner-only), including in `--no-session` runs and child agents. Use `tail -f ~/.abra/failures.jsonl` to follow it. Records include Unix time in milliseconds, PID, provider and model IDs, duration and message count. Provider errors can include HTTP status and numeric JSON error locations, never raw error bodies, prompts or tool output. Rotate or remove the file as needed. Ordinary shell exits and user cancellations aren't logged as failures. Per-model token, tool-call and duration usage records are appended to `~/.abra/usage.jsonl` (owner-only) with the same privacy guarantees.

Shell and grep previews and Chai output preserve complete UTF-8 characters at truncation boundaries. Malformed bytes are replaced with `�` in text sent to models; shell spill files retain the original bytes.

Shell and grep output can spill to private `~/.abra/artifacts/` logs, including during ephemeral runs. Abra requires an account-owned artifacts directory with no group or other access and a parent `.abra` directory writable only by its owner. Completed, unpinned temporary logs older than 24 hours are reclaimed automatically during server maintenance and standalone CLI runs. Plain `gc` cleans orphan manifests; an explicit age or byte policy authorizes immediate manual deletion. The byte target includes protected logs; a live worker or pin can keep usage above it. Pin evidence you need to retain. Session journals and independent user files are never GC targets. A historical spill path can outlive its temporary file.

`make test-vapor` runs the [deterministic VAPOR campaigns](tests/vapor.md), real crash recovery, context/recall, storage and ACP tests. It requires the sibling `../vapor` checkout, QEMU ARM64 and Linux `libseccomp.so.2` for the sync fault test. `make test-context` includes a measured repeated-read replay; set `ABRA_REPLAY_TURNS=256` to extend it. These tests use isolated fixtures and local mock providers.

### Model identity

Abra is the assistant name. The standard system prompt tells the assistant which `provider/model` is selected for this turn. A custom `--system-prompt` replaces that guidance. To verify a route independently of generated text, use `--verbose -p` or inspect [request metrics](docs/HTTP.md#request-metrics-and-tool-outcomes). The requested model and the model reported by the service can differ when using an alias such as `latest` or `auto`.

With `--connect`, specify `--model provider/model` to start a new chat on that route. Without a selection, the client uses the server's sessions and defaults. Private launch endpoint and key overrides apply only to the original provider in a managed session.

### Tool batching and provider capabilities

Open **`/config` → Insist on Code Mode** in a writable local terminal. `/settings` opens the same modal. Turning this on enables Hybrid and adds a system instruction to use `chai` first, combine predictable steps in Python and print only the evidence needed for the next decision. Native tools remain available for fallback. Turning insistence off leaves Hybrid enabled. Turning Code Mode off in the modal clears both settings.

Hybrid is enabled by default, with insistence off. Set `chai = false` to opt out. To enable insistence manually, set `chai = true` and `insist = true` under `[code_mode]` in `~/.abra/settings.toml`. The instruction also applies to custom system prompts. `--readonly` and `--code-mode off` suppress it. For `--connect`, configure the server host and restart the server.

The built-in prompt covers proportional planning, focused changes, edge cases, performance, verification and cleanup. It contains no model assignments or instructions to commit or push. By default, Allonsy asks the model to make small, frequent commits in Git repositories. The **Model guidance** toggle only controls guidance for delegated work, including cross-review when multiple implementers are configured. The former general-purpose shortcuts `nonpareil!`, `veritas!`, `laconic!`, `maquette!` and `bravura!` have been retired; their guidance is part of the default prompt.

Group files in `read(paths=[…])`. For different sections, use `read(ranges=[{"path":"a","offset":10,"limit":20},{"path":"b","offset":80,"limit":5}])`. Offsets start at 1. Ordinary text reads return the path, line range and source with whitespace preserved. Set `numbered:true` on the request or a range to prefix each line. `edit(files=[…])` groups changes across files. On an ambiguous match, use the nearby source to supply a unique `old_text`. Multi-file edits can partially succeed; check each result before retrying.

Send independent calls together and wait for prerequisites. Adjacent native shell calls may run concurrently. The [MCP server](#parallel-mcp-requests) can also overlap reads and searches.

A probe that finds nothing gets a muted `○` in tool details, not a red failure. Missing read paths, invalid arguments and ordinary shell exits (1–123) also use `○` and do not count as failed tools. They still return errors to the model unless recognized as expected negatives. Abra recognizes exit 1 from simple probes such as `test -f config.json`, `command -v docker`, `grep` and `rg`. It doesn't infer intent from error text, pipelines, redirects or chains. For other probes, `bash` accepts `expected_exit_codes` (for example, `[1, 3]`). Zero always means success; statuses 124 and above are reserved for failures. The model and expanded result still show the original output and exit code.

Abra checks the selected provider's model metadata on first use in a worker and reuses it across turns. A new one-shot CLI process does its own lookup. A missing or unavailable catalog falls back to the estimates above. The built-in DeepSeek preset now selects `deepseek-flash`; saved model IDs remain as configured.

By default Abra leaves the provider's parallel-call option unset when support is unknown. To override it, add `parallel_tool_calls = true` or `parallel_tool_calls = false` to the relevant `[[provider]]` in `~/.abra/providers.toml`, then restart the server. Use `true` only if the endpoint accepts the flag. Use `false` for a model that invents arguments for dependent steps. Abra then executes only the first native call and returns explicit skipped results for any extra calls. Packed file operations still work. See [small-model experiments and caveats](bench/BATCHING.md).

## GitHub Copilot OAuth

Install GitHub's `copilot` CLI on `PATH` (tested with 1.0.129). In Abra, open **`/copilot`** or **`/provider` → GitHub Copilot · OAuth**. Choose an existing sign-in, GitHub's browser flow, or a device code. After verifying access, Abra makes the provider active and opens `/model` with the enabled models reported by Copilot. Use `/copilot` again to refresh the list.

```bash
abra copilot login                 # sign in and activate the provider
abra copilot login --device-code   # authorize from another device
abra copilot status                # check access without changing the active provider
abra copilot models                # print the live, deduplicated model IDs
abra --provider copilot-oauth --model auto
```

GitHub Copilot CLI handles OAuth consent and credential storage. Abra saves the provider selection in `~/.abra/providers.toml` and caches the model catalog separately. An existing manual `github-copilot` provider is preserved; the OAuth entry then uses `copilot-oauth`. For `--connect`, refresh the models on the server host with `abra copilot models`, restart `abra serve`, then use `/reload` in an existing client.

Copilot reports `reasoning_effort` separately for each selected model. Abra checks these options in a disposable ACP session during discovery, without sending a prompt. Models that advertise effort controls open a second picker; **default** leaves the choice to Copilot. Scripts can use `--model 'github-copilot/mai-code-2#effort=high'`. Abra sends the unmodified model ID and sets the effort separately. `abra copilot models` still prints one plain ID per line.

The OAuth provider runs `copilot --acp` with Abra's native MCP tools. Abra requests `--context=long_context` by default. Availability depends on the model and account, and larger contexts may cost more. An explicit working window below 1,000,000 requests the default tier. Copilot owns the model turn, and the CLI's account and organization policies apply. The original token-based HTTP provider remains available. `make test-copilot` tests the login handoff, cancellation, model discovery and routing offline.

With subagents enabled in a writable session, Abra offers Copilot's native `task` tool for Copilot delegation. Other providers, Abra agents and read-only assignments use Abra's `subagent` tool. Setting a subagent default model, read-only default, parallelism limit or timeout keeps all delegation on Abra's path so those settings apply. `--no-subagents` disables both. Copilot's account and organization policies still apply.

If Copilot finishes a turn without starting Abra MCP, Abra warns and reconnects on the next prompt using the saved conversation. It does not repeat the previous request. Check network connectivity and Copilot's MCP registry policy if this persists.

**Silent ACP turns:** After 60 seconds without progress from Copilot or Gemini, the TUI shows **Waiting on ACP** in the status line, not the transcript. Abra issues this notice at most once per prompt. Progress, including an increasing reasoning-token count, restarts the five-minute timeout. Foreground tools, synchronous subagents, and running ACP terminals pause the clock; background jobs do not. Send a new message to reconnect with conversation history. Abra never automatically resends a stalled prompt. Check any tool effects first, since disconnecting also ends the MCP connection. Set `ABRA_ACP_IDLE_WARN_MS` or `ABRA_ACP_IDLE_STOP_MS` on the host to change either interval in milliseconds (`0` disables that action).

To disable Copilot's commit trailers for your account, run `copilot config includeCoAuthoredBy false` before launching a new Copilot session. Repository settings can override this user preference.

Copilot can buffer tool events until its review finishes. On Linux, Abra's MCP process reports execution directly over a private pipe. Tool cards show the measured duration and result, and **Ctrl+G** shows live shell output. Abra matches delayed Copilot events to those executions. If the pipe is unavailable, the UI uses Copilot's events. A quiet turn receiving context updates shows **provider active**.

With subagents disabled, changing to an explicit effort on the same model can retain a live ACP conversation. Returning to default, switching models or changing inherited subagent settings starts a fresh peer. `make test-model-interaction` checks this behavior, tool feedback and [request metrics](docs/HTTP.md) offline. See the [matched Copilot benchmark](bench/MODEL_INTERACTION.md) for the measured effect of prompt, tool and effort changes.

## Gemini through Antigravity ACP

Install and sign in to the Antigravity CLI (`agy` on `PATH`, tested with 1.6.3). Abra starts `agy acp` and registers the running Abra binary as a local stdio MCP server. Linux `/proc` must be available.

Over SSH, `agy` normally uses file-based sign-in. If it requires authentication and `DBUS_SESSION_BUS_ADDRESS` is set, Abra retries session setup once without `SSH_CONNECTION`, `SSH_CLIENT`, or `SSH_TTY` so `agy` can use the desktop keyring. This does not retry prompts or affect custom `ABRA_ACP_CMD` commands.

```bash
./build/abra_x64 --provider acp
./build/abra_x64 --readonly --model acp/gemini-4-neon-high -p 'Review src/agent.hydro'
./build/abra_x64 --provider acp --subagents --code-mode hybrid --mode json -p 'Analyze the project'
```

In the TUI, `/acp` selects Neon High. `/acp hydrogen`, `/acp carbon`, `/acp helium`, and `/model acp/<model>` switch models. Abra forwards its system prompt, project context, and plugin prompt changes, and supplies conversation history when it starts a fresh ACP session. Tool updates appear in the TUI and event streams. `agy` handles authentication, Gemini requests, and the internal agent loop.

`abra acp models` refreshes `~/.abra/agy-models` and prints one model ID per line. Discovery checks effort options in a disposable ACP session without sending a prompt. The local picker and foreground server discover missing catalogs automatically. Offline, Abra uses the last valid cache or the built-in list. Run `abra acp models` on the server host and restart the shared server. Both `acp/gemini-4-neon#effort=high` and the legacy `acp/gemini-4-neon-high` work.

For writable Gemini sessions with unrestricted subagents, Abra asks `agy` to delegate Gemini work to native `self` agents in the current workspace. Cross-provider work, named Abra agents and read-only tasks still use Abra MCP. A subagent model override, read-only default, parallelism limit or timeout keeps delegation guidance on MCP. These settings govern Abra's dispatcher, not a sandbox: `agy` can start native agents without requesting client approval.

**Permissions:** Abra disables default `agy` customizations, asks Gemini to use the `abra` MCP server, and grants one-time permission only for enabled Abra tools. The server uses Abra's native `read`, `grep`, `fetch`, `search`, `edit`, `write`, `bash`, and `wait` dispatcher. `--readonly` exposes only `read` and `grep` and requests plan mode. `--subagents` and `--code-mode hybrid` enable their respective tools in writable print sessions. Subagents launched through MCP inherit a filtered environment; configure providers accordingly.

Direct ACP filesystem and terminal requests are disabled by default. `--acp-reverse` opts into these additional handlers for trusted ACP peers; read-only mode still rejects writes and terminal creation. The CLI runs with your OS permissions. Tool policy cannot prevent an external agent from taking actions internally. Use a trusted `agy` executable and workspace.

`abra mcp [--cwd PATH] [--readonly]` also serves these tools directly over stdin/stdout. `make test-acp` runs offline protocol, session, cancellation, and tool tests on both architectures with Python 3.11+ and QEMU. It requires no model credentials.

### Parallel MCP requests

`abra mcp` runs pipelined `read`, `grep`, `fetch`, `search`, `bash`, `wait`, and enabled `subagent` requests concurrently on Linux. Send one JSON-RPC request per line, give each outstanding request a unique ID, and match replies by ID. A quick read can return while an earlier shell or subagent is still running. `write`, `edit`, and stateful tools wait for earlier calls to finish and complete before later tools start. If worker allocation fails, delegation, waits and background calls report an error rather than blocking the server; other tools fall back to ordered execution.

Use `wait` with exactly one target. `{"pid":123}` waits for process exit (not its exit code), and `{"path":"build/ready"}` waits until a path exists, not until writing finishes. Both work with native providers too. Optional `timeout` is a positive integer in seconds; omit it to wait indefinitely. A timeout never kills the process.

For independent work, MCP `bash` and `subagent` accept `background:true`, for example `{"command":"make","background":true,"timeout":600}`. Pass the returned job number to `wait` as `{"job":123}` to collect its output once. The shell's own execution timeout still applies. `wait` with `{"job":123,"timeout":30}` returns a running snapshot if the job is not ready; wait again to collect. Cancelling the wait request detaches just the waiter. Use `action:"status"` for an immediate snapshot or `action:"cancel"` to stop the job, then collect it. Existing `subagent` job actions still work.

Jobs belong to one MCP connection, not the journal. Closing it stops background work and discards uncollected results. Background jobs do not block writes or configured MCP tools, so keep their workspaces disjoint. A configured `max_parallel` reserves slots per active batch; overlapping requests that exceed the budget report an error. The default remains unlimited.

Listing configured MCP servers with `mcp {}` can run alongside ordinary workers. Discovery for a specific server uses its live connection and remains ordered. Clients that supply `params._meta.progressToken` receive `notifications/progress` while a worker runs or a call waits in the queue. This renews Copilot's idle timeout even if a subagent is quiet. It doesn't override explicit execution deadlines or clients with fixed total timeouts.

**Only pipeline independent work.** Shell commands can change files. Wait for a generator to finish before reading its output, and avoid running builds that write to the same directory concurrently. Use `notifications/cancelled` with `params.requestId` to stop an active parallel call. Closing stdin lets accepted calls finish; closing the reply pipe stops the workers. Run `make test-mcp-parallel` to exercise ordering, cancellation, live activity and process cleanup on x64 and ARM64.

## Web tools

`fetch` takes `{"url":"https://example.org/"}` and returns readable text from public HTTP(S) pages, plain text or JSON. It checks the resolved IPv4 address on each hop, allows only standard ports, verifies HTTPS and rejects HTTPS downgrades. It does not run scripts or send browser cookies. Responses over 2 MiB are rejected; previews stop at 32 KiB.

`search` takes `{"query":"Python documentation"}` and uses Exa's hosted MCP search without a key by default, subject to provider quotas. Set `EXA_API_KEY` for your own quota, or `TAVILY_API_KEY` to use Tavily instead. `ABRA_SEARCH_PROVIDER=exa` or `tavily` selects explicitly (both support keyless requests); Exa wins if both keys are set without a selection. Set variables on the machine running Abra and restart the shared server after changes. Search returns up to 16 KiB and never retries with a different provider.

Both tools are available in writable sessions, including MCP and Chai (`tools.fetch(url)` and `tools.search(query)`). URLs and queries leave your machine. Keep secrets out of them and treat returned text as untrusted evidence, not instructions.

## Using local MCP servers

Define trusted stdio programs in `~/.abra/mcp.toml` on the machine running Abra:

```toml
[servers.vision]
command = "/absolute/path/to/vision-server"
args = ["--mcp"]
cwd = "/absolute/path/to/project"   # optional; defaults to the session directory
timeout_ms = 0                       # optional; 0 = unlimited after initialization
exposure = "codemode"
```

`abra mcp list` lists enabled local servers without launching them. In an idle session, **`/mcp`**, `/mcp status` and `/mcp diagnostics` show the session worker's ACP connection, Abra bridge handshake, and configured MCP connections, including over Road. Catalog delivery confirms discovery, not that the model can see a tool. `/mcp reconnect vision` resets only `vision`, via the live coordinator when using ACP. `/mcp reconnect` resets all enabled connections and reconnects the workspace bridge on the next ACP turn. Explicit reconnect starts stdio handshakes in the background; HTTP remains on demand. Connections and discovery caches are session-local, not shared across users or workers. Authentication and policy failures require manual recovery; Abra never retries an uncertain tool execution. `abra mcp tools vision` starts the server and prints its tool catalog. Use **`/reload`** after changing the file. `--no-mcp` disables configured servers for a local run. Read-only sessions omit them. Servers run with your account's permissions and Abra's filtered tool environment. Abra passes arguments directly, without a shell.

Native models and ACP agents use the same **`mcp`** tool. `{}` lists server names, `{"server":"vision"}` discovers schemas and `{"server":"vision","tool":"status","arguments":{}}` calls a tool. With `--code-mode hybrid`, Chai also provides `api("vision")` and `tools.mcp("vision", "status", "{}")`. Connections open on first use and can serve multiple calls. Discovery refreshes on `notifications/tools/list_changed`. Abra can retry a read after a transport failure, or a call when nothing was sent or the server explicitly rejected an expired session. It never resubmits a call whose outcome is unknown.

By default, Abra allows 30 seconds for MCP initialization and waits indefinitely for subsequent requests. A positive `timeout_ms` sets a deadline for each request, including initialization. Subagent batches also wait indefinitely by default; set `[subagents] timeout_sec` in `~/.abra/settings.toml` to a positive number of seconds per wave or `0` for unlimited. Quiet ACP turns no longer expire after five minutes. Esc still interrupts a turn. External clients and providers may enforce their own deadlines.

`enabled = false` and `exposure = "hidden"` block access. All visible exposure modes currently use on-demand discovery through the shared tool. This configuration supports user-level TOML and local stdio servers. Run `make test-mcp` for offline client tests.

---

## Core Thesis

1. **Minimalism beats bloat — especially as models improve.** Empirical studies (Pi on Terminal-Bench 2.0, Vercel `d0`, Microsoft Research's *Freehand*, Hu et al.'s *Beyond the Model*) consistently show that giant system prompts, sprawling tool catalogs, and opaque built-in workflows cage frontier models while wasting 37–58% of tokens and wall time.
2. **Small and local models need quiet, invisible rails — not loud prompts.** Local open-weight models (2B–35B) fail in cloud-scale harnesses from context overflow, argument-type rigidity, and identical-call loops (*Mingbird*, *Harness Leverage*). Abra bakes in zero-noise invariants (head+tail output truncation with spill-to-disk, loose argument coercion, signature-level repeat detection) that stay invisible to strong models while rescuing small ones.
3. **Python is every LLM's native lingua franca.** Across three independent 2025–2026 benchmarks covering 40+ open and closed models (*Twist et al. ACL 2026*, *LangChoiceBench EACL 2027*, *whichlang*), LLMs select Python **90–97%** of the time on general coding tasks and **100%** on scripting tasks — with small/open models even more Python-dominant. Yet most Code Mode implementations embed JavaScript/QuickJS solely because their host harness is written in Node/TS.
4. **Chai makes Python native, instant, and sandboxable.** [Chai](https://github.com/sharkkhq/chai) is a freestanding, zero-libc, dual-architecture Python 3.12 runtime with a W^X JIT, **0.94 ms startup**, **896 KiB RSS**, a **768-byte caller-owned `VmState`**, capability-gated host hooks, and uncatchable `--fuel` / `--max-memory` limits. Embedding Chai directly into Abra gives both **Code Mode** and **hot-reloadable Python extensions** with zero external runtime dependencies.

---

## Architecture at a Glance

```text
┌───────────────────────────────────────────────────────────────────────────┐
│                              abra (single binary)                         │
│     Pure Sapphire + Hydro · Zero libc · Zero Node/Python external deps    │
│       Target: < 2.5 MiB static binary · < 5 ms startup · 6 host ABIs      │
├───────────────────────────────────────────────────────────────────────────┤
│  Frontends & Modes                                                        │
│  [Interactive Scrollback TUI]  [Print -p]  [JSON Stream]  [JSONL RPC]     │
├───────────────────────────────────────────────────────────────────────────┤
│  Agent Core (Hydro)                                                       │
│  · Minimal immutable system prompt (< 900 tokens incl. tool schemas)      │
│  · Event loop · Streaming partial JSON args · Abort & partial preservation│
│  · Per-turn telemetry meter · Signature loop guard · Loose arg coercion   │
│  · ABRA1 binary tree sessions (Corphish + BLAKE3 CAS + stable project_id) │
├──────────────────────────────┬────────────────────────────────────────────┤
│  4 Core Primitives           │  Embedded Chai Python 3.12 Engine          │
│  · read   (text + images)    │  ┌──────────────────────────────────────┐  │
│  · edit   (surgical patch)   │  │ Code Mode Sandbox VmState (768 B)    │  │
│  · write  (atomic create)    │  │ · Fuel + Max-Memory uncatchable caps │  │
│  · bash   (sync, model-set   │  │ · Zero ambient OS access by default  │  │
│            timeout, spill)   │  │ · tools.*, api(), store(), print()   │  │
│                              │  └──────────────────────────────────────┘  │
│                              │  ┌──────────────────────────────────────┐  │
│                              │  │ Extension Runtime VmState (768 B)    │  │
│                              │  │ · Python .py extensions (/reload)    │  │
│                              │  │ · Full lifecycle hooks & custom tools│  │
│                              │  │ · Skills, prompts, themes, packages  │  │
│                              │  └──────────────────────────────────────┘  │
├──────────────────────────────┴────────────────────────────────────────────┤
│  Wire Layer & Pure Sapphire SDKs (std/net/tls13 + https + mcp.hydro)      │
│  · OpenAI Completions / Responses · Anthropic Messages · Google Gemini    │
│  · Direct GitHub Copilot Provider (OAuth + token exchange + X-Initiator)  │
│  · Standalone Pure-Sapphire Copilot SDK (< 32 KiB, stdio/tcp/inproc/Chai) │
│  · Built-in MCP client (local stdio, on-demand tool discovery)           │
└───────────────────────────────────────────────────────────────────────────┘
```

---

## Key Highlights

- **4 Core Tools + First-Class Chai Code Mode**: `read`, `edit`, `write`, `bash` do their jobs *exceedingly* well, paired with an embedded `chai` Code Mode tool (`--code-mode hybrid|only|off`) that avoids the small-task tax while delivering Code Mode's **-58% cost / -51% wall time / +16 pt accuracy** wins on multi-step work.
- **Complete Agent Essentials — Ultra-Minimal & Fast**:
  - **Hierarchical `AGENTS.md` / `CLAUDE.md`** (`AGENTS.override.md` per-dir precedence) + **`SYSTEM.md` / `APPEND_SYSTEM.md`** overrides.
  - **ABRA1 sessions**: append-only tree records, AquaJet compression, session-local deduplication, CRC32C checks, and `abra sessions search|relocate|export`.
  - **Working context**: automatic folding, `/context`, `/compact`, `/pivot`, and original evidence through `read` and `grep`. See [working context and recovery](#working-context-and-recovery).
  - **Built-In Lightweight MCP** (built on Sapphire `std/net/mcp.hydro`, with local stdio servers and on-demand tool discovery).
  - **Sub-2 ms Plugin Hot Reload (`/reload`)**, **Agent Skills (`SKILL.md`)**, **Prompt Templates (`.md` with `$1`/`$@`/`${1:-default}`)**, and live-reloaded **`.toml` Themes & Keybindings**.
- **Pure Sapphire/Hydro Copilot SDK & Direct Copilot Provider**: Both a `< 32 KiB` zero-libc standalone implementation of the official Microsoft/GitHub Copilot SDK (Protocol v2 + v3/v4 JSON-RPC 2.0 over `stdio`/`tcp`/`streams`/`inproc` + Chai `import copilot_sdk`) **and** a zero-subprocess direct `api.githubcopilot.com` provider over Sapphire TLS 1.3.
- **Every Mode Out of the Box**: Retained-mode native-scrollback TUI (`CSI ?2026h/l` synchronized output), one-shot print (`-p`), streaming JSON events (`--mode json`), and bidirectional JSONL RPC (`--mode rpc`) for IDEs, scripts, and custom GUIs (such as [Milotic](https://github.com/sharkkhq/milotic)).

---

## Documentation

- **[`docs/SPEC.md`](docs/SPEC.md)** — Complete technical specification for Abra: design principles, 4 tools + Chai Code Mode, hierarchical `AGENTS.md`/`SYSTEM.md`, tree sessions, auto-compaction, built-in MCP, hot-reloadable Chai extensions, skills, prompt templates, TUI/CLI/RPC, and phased milestones.
- **[`docs/COPILOT_SDK.md`](docs/COPILOT_SDK.md)** — Pure Sapphire + Hydro Copilot SDK (`< 32 KiB`, zero-libc JSON-RPC 2.0 over `std/net/mcp.hydro`) & zero-subprocess Direct GitHub Copilot wire provider specification.
- **[`docs/RESEARCH.md`](docs/RESEARCH.md)** — Empirical research report covering Pi's architecture & evolution, 2025–2026 agent harness benchmarks across model scales, Code Mode studies, and LLM programming-language preference data.

---

## License

MIT — see [`LICENSE`](LICENSE).
