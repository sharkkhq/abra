# Abra

**A hyper-minimal, infinitely extensible, zero-libc native coding agent harness built on [Sapphire](https://github.com/sharkkhq/sapphire), Hydro, and [Chai](https://github.com/sharkkhq/chai).**

Abra takes the core philosophy of [Pi](https://pi.dev) — radical minimalism, four razor-sharp core tools, a sub-1,000-token system prompt, transparent tree-structured sessions, and deep extensibility — and pushes it to its logical conclusion on a bare-metal native stack with an embedded Python 3.12 runtime (**Chai**) for both **Code Mode** and **extensions**.

> **Status:** Architecture & Design Specification (`v0.1-spec`). See [`docs/SPEC.md`](docs/SPEC.md) for the full technical specification and [`docs/RESEARCH.md`](docs/RESEARCH.md) for the empirical research synthesis behind every decision.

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
│  · Tree-structured append-only JSONL sessions (branch/fork/context_edit)  │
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
│  4-Protocol Wire Layer (Sapphire std/net/tls13 + https + json)            │
│  · OpenAI Completions (OpenAI, Ollama, vLLM, llama.cpp, OpenRouter, ...)  │
│  · OpenAI Responses  · Anthropic Messages (KV cache)  · Google Gemini     │
└───────────────────────────────────────────────────────────────────────────┘
```

---

## Key Highlights

- **4 Core Tools + First-Class Chai Code Mode**: `read`, `edit`, `write`, `bash` do their jobs *exceedingly* well, paired with an embedded `chai` Code Mode tool (`--code-mode hybrid|only|off`) that avoids the small-task tax while delivering Code Mode's **-58% cost / -51% wall time / +16 pt accuracy** wins on multi-step work.
- **Sub-1,000-Token Immutable Prefix**: Static system prompt (~140 words) + compact schemas stay byte-for-byte identical across turns for maximum KV-cache hit rates (up to 10× cheaper cached input tokens).
- **Zero-Bloat Extensibility**: Write extensions in plain Python 3.12 (`~/.abra/extensions/*.py`, `.abra/extensions/*.py`), hot-reload in `< 1 ms`, intercept every lifecycle event (`input`, `context`, `before_provider_request`, `tool_call`, `tool_result`, `turn_end`, `agent_settled`, `session_*`), register custom tools/commands/shortcuts/providers/TUI widgets, load Agent Skills (`SKILL.md`), or bridge MCP servers as lazy Code Mode namespaces with **zero** upfront prompt bloat.
- **Every Mode Out of the Box**: Retained-mode native-scrollback TUI (`CSI ?2026h/l` synchronized output), one-shot print (`-p`), streaming JSON events (`--mode json`), and bidirectional JSONL RPC (`--mode rpc`) for IDEs, scripts, and custom GUIs (such as [Milotic](https://github.com/sharkkhq/milotic)).

---

## Documentation

- **[`docs/SPEC.md`](docs/SPEC.md)** — Complete technical specification for Abra: design principles, system architecture, tool contracts, Chai Code Mode & extension runtime, 4-protocol LLM transport, tree session format, CLI/TUI/RPC interfaces, adaptive local/frontier ergonomics, and phased milestones.
- **[`docs/RESEARCH.md`](docs/RESEARCH.md)** — Empirical research report covering Pi's architecture & evolution, 2025–2026 agent harness benchmarks across model scales, Code Mode studies, and LLM programming-language preference data.

---

## License

MIT — see [`LICENSE`](LICENSE).
