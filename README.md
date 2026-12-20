# Abra

**A hyper-minimal, infinitely extensible, zero-libc native coding agent harness built on [Sapphire](https://github.com/sharkkhq/sapphire), Hydro, and [Chai](https://github.com/sharkkhq/chai).**

Abra takes the core philosophy of [Pi](https://pi.dev) — radical minimalism, four razor-sharp core tools, a sub-1,000-token system prompt, transparent tree-structured sessions, and deep extensibility — and pushes it to its logical conclusion on a bare-metal native stack with an embedded Python 3.12 runtime (**Chai**) for both **Code Mode** and **extensions**.

> **Status:** Working dual-arch zero-libc native implementation (`v0.1.0`) — **2.1 MiB** (`aapcs64`) / **2.2 MiB** (`sysv_x64`) single static binary, **0.17 ms** cold CLI startup, **0.37 ms** embedded Chai Python 3.12 execution, **1,897 / 1,877 contract-proven** Sapphire checks (`0` findings), and **8/8 dual-arch test suites passing** on native `x86_64` and `qemu-aarch64`.

## Build & Quick Start

```bash
make all           # hydro compile + dual-arch sapphire check + build x64/a64 + run dual-arch tests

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
│  · Built-in Lightweight MCP Client (stdio + streamable HTTP, 0-token def) │
└───────────────────────────────────────────────────────────────────────────┘
```

---

## Key Highlights

- **4 Core Tools + First-Class Chai Code Mode**: `read`, `edit`, `write`, `bash` do their jobs *exceedingly* well, paired with an embedded `chai` Code Mode tool (`--code-mode hybrid|only|off`) that avoids the small-task tax while delivering Code Mode's **-58% cost / -51% wall time / +16 pt accuracy** wins on multi-step work.
- **Complete Agent Essentials — Ultra-Minimal & Fast**:
  - **Hierarchical `AGENTS.md` / `CLAUDE.md`** (`AGENTS.override.md` per-dir precedence) + **`SYSTEM.md` / `APPEND_SYSTEM.md`** overrides.
  - **Compact `ABRA1` Binary Tree Sessions + Relocation**: Crash-safe CRC32C append-only `.abra` tree logs with unified **Corphish** compression (`TIER_AQUA_JET` live, `TIER_VICE_GRIP` + `FLAG_SEEK_TABLE` for BLAKE3-deduped CAS blobs & `gc`), 64 B headers (`< 1 ms` `/resume`), stable `project_id` keying + `abra sessions move|merge` so moving project folders never orphans sessions, and streaming `abra export --format jsonl|md|html`.
  - **Zero-Weight, Pivot-Safe Knowledge Layer**: Staleness-anchored `.abra/NOTES.md` + user `~/.abra/MEMORY.md`, executable Chai Python recipes (`.abra/recipes/`), zero-SQLite BM25 `sessions.search()` exposed only inside `chai` (0 prompt tokens), boundary-only `distill.py`, `/pivot`, and `/cd` clean project switching.
  - **Auto-Compaction & Branch Summarization** (single-pass cut point, split-turn handling, overflow/`length` recovery, per-model overrides, `session_before_compact` hook).
  - **Built-In Lightweight MCP** (built on Sapphire `std/net/mcp.hydro`, stdio + streamable HTTP, lazy background connect, `exposure = "codemode"` default for **0 upfront prompt tokens**).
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
