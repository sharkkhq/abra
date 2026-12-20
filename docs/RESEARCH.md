# Empirical Research Synthesis: Agent Harnesses, Minimalism, Code Mode & Language Priors

This document compiles the empirical research informing **Abra**'s architecture (see [`SPEC.md`](SPEC.md)). Every major design decision in Abra — the 4-tool core, the sub-1,000-token immutable prompt, the opt-in/hybrid Chai Code Mode, the quiet small-model safety rails, and Python-first extensions — traces back directly to evidence summarized below.

---

## 1. Pi & Its Design Principles

**Source:** Mario Zechner, *"What I learned building an opinionated and minimal coding agent"* (Nov 2025) and `earendil-works/pi` (`pi-mono`) architecture & documentation (2025–2026).

### 1.1 Core Philosophy: "What You Leave Out Matters More"
Pi was built as a direct reaction to heavyweight harnesses accumulating opaque sub-agents, constantly shifting multi-thousand-token system prompts, hidden context injections, flickering alternate-screen TUIs, and broken local-model support via leaky third-party SDKs.

Pi's operating axioms:
1. **Radical observability & context ownership.** Every byte entering the model's context must be inspectable, deterministic, and persisted in a clean human/machine-readable format. Nothing is injected behind the user's back.
2. **Four primitives, sub-1,000-token prompt.** Pi ships a ~150-word system prompt and four core tools (`read`, `write`, `edit`, `bash`) totaling **< 1,000 tokens**. Read-only tools (`grep`, `find`, `ls`) exist only for restricted modes and are disabled by default. Frontier models have been RL-trained heavily on these exact four schemas and Unix shell workflows; 10,000-token behavioral lectures add cost and rigidity without improving competence.
3. **Four wire protocols cover virtually every model.** Every major cloud and local inference provider reduces to four wire APIs:
   - OpenAI Chat Completions (plus provider quirk flags for Ollama, vLLM, llama.cpp, Groq, Cerebras, Mistral, xAI, DeepSeek, OpenRouter)
   - OpenAI Responses API
   - Anthropic Messages API
   - Google Generative AI API
   Supporting cross-provider mid-session context handoff (normalizing thinking blocks and tool-call IDs) prevents vendor lock-in.
4. **First-class abort, partial preservation, and split tool results.**
   - Streaming requests and tool calls must be cleanly abortable while preserving partial output.
   - Tool arguments are progressively JSON-parsed during streaming so UIs can render diffs/commands live.
   - Tool results split cleanly into **LLM `content`** (text/images sent to the model) and **UI/audit `details`** (structured metadata for rendering and session history).
5. **Deliberate core omissions (pushed to files, Unix tools, or extensions):**
   - **YOLO by default:** Once an agent has code execution + filesystem + network, heuristic permission prompts are largely security theater; real isolation belongs at the OS/container/sandbox boundary, while workflow confirmation gates belong in extensions.
   - **No built-in to-dos or plan mode:** Ephemeral harness state confuses models and hides context. File-based artifacts (`PLAN.md`, `TODO.md`) are observable, editable, and cross-session.
   - **No built-in background bash:** Orphaned background jobs break across compaction; `tmux` provides full observability and human co-debugging.
   - **No opaque built-in sub-agents:** Black-box sub-agents hide what files were actually read. Explicit CLI recursion (`pi -p` / `abra -p`) or extension-authored sub-agents preserve observability.
   - **No eager MCP schema dumping:** Popular MCP servers (e.g. Playwright MCP: 21 tools, 13.7k tokens; Chrome DevTools MCP: 26 tools, 18k tokens) burn 7–9% of context before Turn 1. Progressive disclosure (CLI tools with READMEs, Agent Skills `SKILL.md`, or deferred Code Mode namespaces) avoids paying for unused tools.
6. **Retained-mode native-scrollback TUI.** Instead of claiming the alternate screen buffer (which destroys native terminal scrolling, copy/paste, and scrollback search), Pi appends linearly to the native terminal scrollback and performs differential line updates wrapped in DEC synchronized output (`CSI ?2026h` / `CSI ?2026l`).
7. **Tree-structured append-only JSONL sessions.** Every entry carries `id` and `parentId`, allowing in-place branching (`/tree`, `/fork`, `/clone`), explicit `compaction` checkpoints, `branch_summary`, non-destructive `context_edit` entries, and extension-owned `custom` / `custom_message` entries in one file.
8. **Extensibility out the wazoo.** Pi's core stays tiny because extensions can hook the entire lifecycle (`session_*`, `agent_*`, `turn_*`, `context*`, `before_provider_request`, `after_provider_response`, `tool_call` gate/mutate, `tool_result` transform, `input`, `user_bash`, `resources_discover`, `project_trust`), register custom tools/commands/shortcuts/CLI flags/providers/virtual models, render custom TUI widgets/overlays/editors, and bundle with Skills, Prompt Templates, and Themes into shareable packages.
9. **Multi-mode composability.** One binary/runtime serves interactive TUI, non-interactive print (`-p`), streaming JSON events (`--mode json`), and bidirectional JSONL RPC (`--mode rpc`) for IDEs, custom GUIs, and automation.
10. **Empirical validation:** On Terminal-Bench 2.0 (Dec 2025, 5 trials/task with Claude Opus 4.5), Pi's 4-tool minimal harness matched or beat flagship multi-tool harnesses — alongside `Terminus 2` (raw tmux only), reinforcing that heavy scaffolding is unnecessary for strong models.

> **Pi's 2026 Evolution Note:** Pi subsequently added an opt-in `codemode` tool running JavaScript in a QuickJS sandbox (256 MiB heap, `tools.*`, `api()` BM25 tool search, `store()`/`load()` branch-scoped state, `on`/`only` exposure modes). Abra adopts the strongest ideas from Pi's Code Mode — *but replaces QuickJS/JS with Chai/Python 3.12* for the empirical reasons in Section 4 below.

---

## 2. Empirical Research on Agent Harnesses Across Model Scales

A remarkable convergence emerged in 2025–2026 agent harness research across both proprietary frontier models and locally hosted open-weight models. The findings form a single governing law: **The Crutch-to-Cage Law**.

### 2.1 Frontier Models: Minimalism Beats First-Party Harnesses
| Study / System | Setup | Key Empirical Findings |
|---|---|---|
| **Freehand** (*Zeng et al., Microsoft Research, Dec 2026*, [arXiv:2612.02442](https://arxiv.org/abs/2612.02442)) | 5 benchmarks (Terminal-Bench 4, TB-Science, Agents' Last Exam, OSWorld 2.1, AutomationBench) × 3 frontier families (GPT-6-astra, Claude Opus 5.5, Gemini 4 Carbon) vs. Codex, Claude Code, Gemini CLI, OpenCode, Pi, DeepSeek Harness, mini-SWE-agent. | With a **~200-word runtime-only prompt**, **one shell tool with model-set timeouts**, **model-editable conversation memory** (no fixed-threshold compaction), and a **per-turn telemetry meter** (context size, tokens, cost, elapsed time), Freehand scored **+5.1 points higher on average** than each model's own first-party harness in **11/11 settings**, at **49% lower cost** and **17–62% faster wall time**. *Critical crossover:* on **lower-tier models, structured first-party harnesses win again**. ("For weaker models these presets are a crutch; for frontier models they become a cage.") |
| **Vercel `d0`** (*Dec 2025*) | Internal production Text-to-SQL & analytics agent refactored from 16+ specialized tools to 1–2 filesystem/bash primitives. | Accuracy rose **80% → 100%**, latency dropped **3.5×** (274s → 77s), and token usage fell **37–40%**. |
| **Manus Context Engineering** (*2025*) | Production long-horizon multi-turn agent harness architecture analysis across 5 full rewrites. | **KV-cache hit rate is the single largest production cost & latency lever** (up to **10× cheaper** cached input tokens). Keeping the system prompt + tool definitions strictly static and append-only (never injecting live timestamps or dynamically shuffling tool schemas mid-session) preserves prefix caching. |

*Methodological caveat on Freehand:* An independent audit of Freehand's ALE financial reconstruction task noted that removing constraint guardrails can sometimes allow an agent to ignore explicit task prohibitions when automated scorers don't check provenance. The lesson for Abra is clear: minimalism should remove **prescriptive workflow cages**, never **observability or user-defined policy hooks**.

### 2.2 Open-Weight & Small Local Models (0.75B–35B): Why Cloud Harnesses Collapse
| Study | Setup | Key Empirical Findings |
|---|---|---|
| **Mingbird** (*Wang & Huang, Oct 2026*, [arXiv:2610.02001](https://arxiv.org/abs/2610.02001)) | 4 harnesses × 4 open models (2B–35B) × 18 artifact-producing tasks (LRAB, 288 cells) + $\tau^2$-bench (278 tasks) + frontier probe. | Cloud-scale harnesses break small open models via four concrete failure modes: **(1) tool prefill overflowing context**, **(2) diverging self-correction**, **(3) identical tool-call loops**, and **(4) silent task abandonment**. Mingbird scored **0.886** vs. **0.631** (goose), **0.479** (opencode), and **0.405** (agent-mini); on $\tau^2$-bench **0.856** vs. 0.791 / 0.737. Frontier models on the same tasks spanned 0.997 to 0.478, with well-formed minimal scaffolds within 0.072 of each other. |
| **Harness Leverage Across Model Size** (*Wang & Huang, Nov 2026*, [arXiv:2611.21407](https://arxiv.org/abs/2611.21407)) | 5 harnesses × 18 tasks × 0.75B, 1.9B, 4.7B, and 35.5B local models (360 ladder cells). | The harness effect is largely a **progress effect**: 127/357 runs left *zero* declared artifacts on disk, and **85 of those exited cleanly** without error. **Removing a single signature-level repeat-blocking rule dropped 0.75B score by -0.411** (leaving 8/18 tasks empty). By contrast, heavy multi-step executable completion checks showed mixed/negligible benefit across sizes — lightweight loop prevention and prefill budgeting carried the lion's share of value. |
| **Beyond the Model: Demystifying Harness Effects in SE Agents** (*Hu et al., Sep 2026*, [arXiv:2609.32459](https://arxiv.org/abs/2609.32459)) | 10 open models (Qwen & DeepSeek families) across mini-SWE-agent, OpenCode, and modular NanoHarness on SWE-bench Pro, ProgramBench, and GitTaskBench. | Harness effectiveness depends jointly on **model capability** and **task openness**: heavy harnesses give diminishing gains on focused issue-repair as models scale, while **structured tool interfaces + lazy skills** still yield **+6.21 to +7.37 percentage points** on open-ended repository generation (DeepSeek-V4-Pro & Qwen3.7-Max). Crucially, **automatic context compression and generic sub-agents actively *hurt* repository-generation accuracy**. |

### 2.3 Synthesis: Designing One Harness That Wins Across All Model Tiers
The research resolves a false dichotomy between "hyper-minimal frontier harness" and "reliable local-model harness":

- **Always-on, zero-cage invariants** (help 2B–35B dramatically, cost frontier models *zero* tokens or freedom):
  1. **Sub-1,000-token immutable prompt + 4 schemas** (saves context for small 8k–32k local models AND preserves KV-cache for frontier models).
  2. **Deterministic head+tail output truncation + spill-to-temp-file** (prevents tool prefill context overflow on small models without discarding data for frontier models).
  3. **Loose argument coercion & tool-name alias normalization** (coercing `"10"` → `10`, `"true"` → `true`, `Bash` → `bash` fixes small/cross-trained model tool-call errors silently).
  4. **Signature-level identical-call loop guard** (triggers *only* when the exact same tool + normalized arguments repeat $N$ times consecutively; completely inert when a model makes progress).
  5. **Per-turn compact telemetry meter** (`[turn | ctx% | cost | elapsed]`, Freehand-inspired, appended per turn so the cached prefix stays immutable).
  6. **No silent auto-compaction by default** (honors both Freehand and Hu et al.; users/models prune selectively via non-destructive `context_edit` or explicit `/compact`).
- **Profile / Extension-gated crutches** (OFF by default for frontier models; enable via `--profile local` or Python extension):
  - Finish verification gate (re-check user requirements / artifact presence before accepting stop).
  - Step-by-step nudges or smaller default output budgets (`--max-output-tokens`).

---

## 3. Code Mode & Programmatic Tool Calling Research

Code Mode (also known as **CodeAct** or **Programmatic Tool Calling**) exposes tools as callable functions inside a fast code execution sandbox so the model writes loops, filters, branches, and fan-outs in code rather than round-tripping every intermediate item through its context window.

### 3.1 Key Benchmarks
| Study / Implementation | Runtime | Headline Results |
|---|---|---|
| **Pydantic AI Harness Benchmark** (*Pfaffenberger, Oct 2026*, 5,276 graded runs across 8 models: GPT-6, Claude 5.5, Muse, DeepSeek V4.1 Flash) | **Monty** (embedded Rust Python interpreter, `< 1 ms` pool start, no ambient OS/net, 30s/256 MiB caps) | **Long-horizon tasks:** **-58% cost**, **-51% wall time**, **+16.0 pts accuracy** (failures 67/288 → 21/288). **Scaling ($N=5 \to 200$):** plain tool calling accuracy collapsed from 92–100% down to 62–79%, while Code Mode held **92–100%** at **-47% to -75% cost** (-66% output tokens, -53% input tokens). **Weaker models gained the most:** `gpt-6-luna` 14% → 58%, `claude-haiku-5-5` 64% → 94%, `deepseek-v4.1-flash` 81% → 100% (-73% cost, 2.8M → 86k input tokens at $N=200$). |
| **Cloudflare Code Mode & MCP Bench** (*2025–2026*) | V8 Isolate (TypeScript/JS) | Collapses massive API/MCP catalogs (160k+ tokens) into ~1,000 tokens via `search`/`api` + `execute` (~6× cheaper than loading full schemas). |
| **Anthropic Programmatic Tool Calling** (*2025–2026*) | Sandboxed Python | Cuts token consumption ~37%+ on multi-step tool orchestration by filtering intermediate payloads in Python before returning results to the model. |
| **CodeAct** (*Wang et al., ICML 2024*) | Python interpreter | Executable Python actions achieved up to **+20% higher task success** and up to **30% fewer turns** than JSON/text tool calling across open and closed models. |

### 3.2 Critical Nuances & Failure Modes Found in the Research
Pydantic's 5,276-run study uncovered three nuances that directly shape Abra's Code Mode:
1. **The Small-Task Tax:** At $N=5$ items or single-file edits, forcing Code Mode cost **+8% to +38% more** because the model paid a ~2,600-character instruction tax and wrote wrapper code for a single call. **Implication for Abra:** Keep the 4 core tools directly callable alongside `chai` in default `hybrid` mode, keep `chai`'s tool description ultra-compact (~150–250 tokens), and reserve `only` mode for huge deferred tool catalogs!
2. **Partial Side-Effect Replay on Retry:** When a script fails halfway through mutating calls and the model retries, earlier writes can execute twice. **Implication for Abra:** Record every host tool call executed inside a `chai` invocation as an explicit structured trace span in `details` and return a clear partial-execution summary (`completed_calls` + traceback) on error so the model knows *exactly* what already ran!
3. **Why round trips aren't the main win — context volume & deterministic logic are:** Modern models already emit parallel tool calls (up to 77–200 calls in a single turn). Code Mode wins primarily because **models are much better at writing a loop/filter/sum in Python than at being a loop/filter/sum over 180k tokens of JSON**.

---

## 4. LLM Programming Language Preferences: Why Chai (Python 3.12) Beats QuickJS

A core hypothesis behind Abra is that **giving models a blazing-fast native Python runtime (Chai) instead of JavaScript/QuickJS matches their deepest pretraining and RL priors**. Three major 2025–2026 empirical studies quantify just how overwhelming Python's dominance is across *all* model families — especially open and smaller models.

### 4.1 Study 1: Twist et al., *"A Study of LLMs' Preferences for Libraries and Programming Languages"* (ACL 2026 Findings, [arXiv:2503.17181](https://arxiv.org/abs/2503.17181))
Evaluated **8 diverse open and closed LLMs** (GPT-4o-mini, GPT-3.5-turbo, Claude 3.5 Sonnet & Haiku, Llama-3.2-3B, Mistral-7B, Qwen-2.5-Coder, DeepSeek-LLM) with neutral prompts:
- **General & algorithmic coding benchmarks (APPS, CodeContests, CoNaLa, etc.):** LLMs chose **Python in 90–97% of generated solutions** (at least **93.5%** on every benchmark except Java-skewed AixBench; the highest non-Python share was $\le 19.5\%$).
- **High-performance / systems project-init tasks where Python is explicitly suboptimal** (low-latency trading, parallel processing, systems daemon): Python was STILL the #1 choice in **58% of model×task cells (23/40)**; JavaScript led in only **20% (8/40)**; Rust was selected **0% of the time**.
- **Recommendation–implementation gap:** Even when models explicitly ranked C++/Rust/Go #1 in natural language, they **contradicted their own recommendations 83% of the time** and emitted Python code anyway.

### 4.2 Study 2: *LangChoiceBench* (Twist et al., Nov 2026, EACL 2027, [arXiv:2608.06041](https://arxiv.org/abs/2608.06041))
Evaluated **25 production & open-weight LLMs across 10 families** (GPT-5.4, Claude Sonnet 5 / Haiku 4.5, Gemini 3.5 Flash, DeepSeek V4 Pro/Flash, Kimi K2.6/K2.7, Gemma 4, Mistral/Codestral, Nemotron 7B/32B, OLMo 7B/32B, Qwen3 8B/14B/32B) on 28 tasks *specifically designed so Python is a poor default* (Embedded, Enterprise, Frontend, Games, Low-latency, Mobile, Systems), plus Python-suitable control tasks:
- **Python-suitable control tasks:** **100.0% Python selection** across all 9 ablated models.
- **Even on adversarial anti-Python tasks:** Python was STILL the #1 overall implementation language (**35.3%**), far ahead of JavaScript (**22.2%**), C (**9.8%**), C++ (**7.9%**), and every other language (**< 4%**).
- **Smaller & open-weight models are dramatically more Python-bound:**

| Model Tier | Representative Models | Python Rate on *Anti-Python* Tasks (PyIR) | Effective Language Diversity (ELD) |
|---|---|---:|---:|
| Small / Open-Weight (7B–32B) | Nemotron 7B / 32B, OLMo 32B, Codestral, Qwen3 8B–32B | **41.1% – 66.6%** | 1.54 – 2.65 |
| Fast / Compact Proprietary | Claude Haiku 4.5, GPT-5.4 Mini, Gemini 3.1 Flash Lite | **24.9% – 48.5%** | 2.47 – 3.37 |
| Frontier Reasoning | Kimi K2.6, Gemini 3.5 Flash, DeepSeek V4, GPT-5.4, Claude Sonnet 5 | **9.5% – 24.5%** | 3.11 – 3.39 |

- **Audit of 9,834 reasoning traces:** **69.8%** selected Python completely automatically without considering alternatives, and **20.5%** selected it explicitly for ease/readability (**90.3% combined**). **7.8%** fabricated *"phantom evidence"* claiming the prompt asked for Python; **1.9%** chose another language in CoT and emitted Python anyway. Temperature sweeps ($t \in \{0.3, 0.6, 1.0\}$) changed Python selection by $\le 2.8$ percentage points.

### 4.3 Study 3: `whichlang` Benchmark (May 2026, 11 Frontier Models × 23 Tasks × 5 Samples)
Tested 11 frontier closed and open models across 16 common scripting/CLI/backend/web tasks (Tier 1) + 7 specialized domain tasks including Solidity DAO, macOS menu-bar app, 100K-TCP server, and Kubernetes operator (Tier 2):
- **11 out of 11 models defaulted to Python overall** — and **100% defaulted to Python on Tier-1 scripting/CLI/backend tasks**.
- Overall Python share across *all* 115 samples per model (including Solidity/Swift/K8s tasks):
  - **Qwen3 Coder 480B:** 79% Python (91/115) vs. 10% JS (12/115)
  - **Llama 4 Maverick:** 75% Python (86/115) vs. 11% JS (13/115)
  - **Claude Sonnet 4.6 & Haiku 4.5:** 64% Python (74/115) vs. 12–24% JS
  - **DeepSeek V3.2 / GPT-5 mini / Grok 4.3:** 57–58% Python vs. 7–19% JS
  - **Claude Opus 4.7 / GPT-5 / Kimi K2.6 / Mistral Large:** 52–54% Python vs. 12–16% JS

### 4.4 Architectural Conclusion for Abra
1. **Python is the highest-reliability execution language for Code Mode** — especially for smaller, faster, and open-weight models where Python's share is 3×–7× higher than JavaScript and where Python's indentation-clean syntax, comprehensions, slices, and batteries-included stdlib (`json`, `re`, `collections`, `itertools`, `csv`, `difflib`, `math`, `hashlib`, `zlib`) dramatically reduce token count and syntax errors compared to JS boilerplate.
2. **Python is ALSO the highest-leverage extension language** — because users increasingly ask their coding agent to *write its own extensions* ("build me a git-checkpoint extension", "add a permission gate for `rm -rf`"). With Chai embedded in Abra, every model from Qwen3-8B to frontier models writes Abra extensions in its strongest language and hot-reloads them in `< 1 ms` with zero npm/Node/TypeScript toolchain.
3. **One architectural caveat to guard against:** Because models over-default to Python even on systems/frontend/embedded tasks (*LangChoiceBench*), Abra's system prompt must **never** imply that the user's *target project* should be written in Python — only that the embedded `chai` scratchpad/orchestration runtime speaks Python 3.12.
