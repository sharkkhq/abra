# Coding Agent Harness Benchmark (`deepseek-chat` in Podman)

Reproducible head-to-head benchmark comparing **8 harness configurations across 7 distinct coding agent harnesses** (zero-libc native assembly, Node.js/TypeScript, Bun/Go/TS, Rust, Python, and Go+SQLite+Cerebra) on the **exact same model** (`deepseek-chat`), identical fixture repositories, and identical prompts, routed through a transparent local reverse proxy (`bench/proxy.py`) for ground-truth wire-level telemetry.

## Reproduce

```bash
export DEEPSEEK_API_KEY="sk-..."

# Default: 23-file multi-package `battle` suite (event-sourced multi-currency ledger)
./bench/run.sh

# Or the quick 3-file `calc` bugfix suite:
BENCH_SUITE=calc ./bench/run.sh

# Or run a subset:
BENCH_SUITE=battle BENCH_ONLY="abra-core,abra-hybrid,pi,claude-code,rebellion" ./bench/run.sh
```

No API keys are ever baked into the Podman image (`bench/Containerfile`); credentials are passed only at container runtime.

---

## Suite 1: Battle of the Harnesses (`battle` — 23-file Multi-Package Ledger)

Unbiased multi-file engineering battleground (`bench/battle_repo/`):
- **Cross-cutting refactor**: hardcoded USD `/ 100` precision scattered across 5 modules (`money.py`, `accounts.py`, `posting.py`, `reports.py`, `export.py`) with an archived decoy in `legacy/v1_compat.py` (must NOT be modified).
- **Stateful atomicity bug**: mid-batch `InsufficientFundsError` / `CurrencyError` in `ledger/engine.py` leaking partial balance mutations and poisoning idempotency keys.
- **Spec-driven feature**: `load_bank_csv`, `reconcile_statement`, and `reconcile` CLI subcommand specified in `docs/RECONCILIATION.md`.
- **Noisy test logs**: `tests/test_engine_atomicity.py` emits 220 lines of verbose audit traces alongside `unittest` failures.
- **Zero hand-fed file paths** to any harness; verified against all 5 unmodified `tests/` files + `legacy/v1_compat.py` + `bench/battle_hidden_tests.py`.

### Table 1: Leaderboard & Correctness (`battle` suite, `deepseek-chat`)

| Harness | Runtime | Pass | Visible | Hidden | Wall (s) | LLM Net (s) | Harness Overhead (s) | Turns | Tool Calls | Est. Cost ($) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `aider` (`0.86.2`) | Python 3.11 venv (repo-map, no tools) | **PASS** | 12/12 | 4/4 | **22.24** | **19.55** | 2.69 | **4** | 0 | **$0.00798** |
| **`abra-core` (`0.1.0`)** | Native ASM (Sapphire/Hydro, 5 tools) | **PASS** | 12/12 | 4/4 | **25.57** | **25.39** | **0.18** | 9 | 12 | **$0.00918** |
| `claude-code` (`2.1.353`) | Node.js 22 (Anthropic API) | **PASS** | 12/12 | 4/4 | 26.48 | 26.12 | 0.35 | 7 | 9 | $0.01272 |
| **`abra-hybrid` (`0.1.0`)** | Native ASM (Sapphire/Hydro+Chai) | **PASS** | 12/12 | 4/4 | 26.67 | 26.30 | 0.37 | 13 | 16 | $0.01316 |
| `pi` (`1.10.0`) | Node.js 22 / TypeScript | **PASS** | 12/12 | 4/4 | 32.34 | 31.76 | 0.58 | 11 | 16 | $0.01271 |
| `codex` (`0.179.0`) | Rust native / Node wrapper | **PASS** | 12/12 | 4/4 | 49.67 | 48.77 | 0.89 | 17 | 31 | $0.03075 |
| `rebellion` (`2.1.8.5`) | Go + SQLite + Cerebra | **PASS** | 12/12 | 4/4 | 79.90 | 71.23 | 8.67 | 35 | 40 | $0.04557 |
| `opencode` (`1.19.6`) | Bun / Go / TS | FAIL | 12/12 | 3/4 | 61.66 | 20.54 | 41.11 | 10 | 14 | $0.01152 |

### Table 2: Footprint, Cold Startup & System Resources (`battle` suite)

| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core`** | **2.3** | **0.19** | **0.6** | **19.0** | **0.02** | **5** | 15 | 0 / 324 |
| **`abra-hybrid`** | **2.3** | 0.26 | 0.8 | 21.1 | 0.07 | **5** | 34 | 0 / 552 |
| `rebellion` (`2.1.8.5`) | 313.8 | 4.71 | 19.3 | 97.4 | 1.08 | 31 | 27 | 0 / 23,588 |
| `pi` | 118.8 | 179.04 | 104.5 | 134.5 | 0.76 | 15 | 24 | 0 / 1,244 |
| `claude-code` | 618.9 | 5.65 | 35.5 | 170.7 | 0.30 | 17 | 22 | 0 / 740 |
| `codex` | 412.9 | 22.77 | 46.0 | 215.7 | 1.27 | 82 | 58 | 0 / 271,172 |
| `aider` | 632.8 | 350.69 | 71.5 | 313.0 | 6.15 | 67 | **12** | 0 / 7,760 |
| `opencode` | 617.5 | 243.77 | 127.2 | 2,563.1 | 51.03 | 81 | 37 | 136 / 217,716 |

### Table 3: Prompt Overhead & Wire-Level Token Efficiency (`battle` suite)

| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core`** | **995** | 5 | **3,064** | **113,316** *(tool-calling #1)* | 86.5% | 5,142 | **381.5 / 23.6** | **1** | 997 |
| **`abra-hybrid`** | 1,206 | 6 | 3,673 | 207,906 | 91.5% | 6,926 | 700.9 / 31.5 | **1** | **860** |
| `claude-code` | 16,839 | 12 | 31,989 | 155,966 | 84.8% | 5,646 | 614.2 / 690.2 | 79 | 1,116 |
| `opencode` | 9,643 | 10 | 21,144 | 162,763 | 87.5% | **4,396** | 621.5 / 1,294.1 | 958 | 990 |
| `pi` | 2,387 | 4 | 2,956 | 183,255 | 88.8% | 5,701 | 641.7 / 1,699.3 | 230 | 2,725 |
| `codex` | 18,355 | 8 | 17,262 | 550,272 | 92.0% | 10,192 | 2,165.4 / 178.1 | 94 | 1,959 |
| `rebellion` (`2.1.8.5`) | 17,064 | 29 | 27,241 | 1,128,114 | **96.5%** | 9,452 | 4,368.9 / 2,575.4 | 5,289 | 1,121 |
| `aider` | 1,191 | 0 | 0 | 24,397 *(no tools)* | 33.1% | 7,572 | 95.3 / 31.3 | 2,232 | 2,885 |

---

## Key Highlights

- **`abra-core` takes #1 among all tool-calling coding agents** (`claude-code`, `pi`, `codex`, `opencode`, `rebellion`) across **every primary axis simultaneously**:
  - **Fastest wall time**: **25.57 s** (beats `claude-code` 26.48 s, `pi` 32.34 s, `codex` 49.67 s, `opencode` 61.66 s, `rebellion` 79.90 s).
  - **Lowest cost**: **$0.00918** — under 1¢ (**28% cheaper** than `pi` and `claude-code`, **70% cheaper** than `codex`, **80% cheaper** than `rebellion`).
  - **Fewest input tokens**: **113,316** (**27% fewer** than `claude-code`, **38% fewer** than `pi`, **79% fewer** than `codex`, **90% fewer** than `rebellion`).
  - **Extreme systems efficiency**: **2.3 MiB** disk, **0.19 ms** cold start, **1 ms** to first API request, **0.6 MiB** cold RSS, **19.0 MiB** peak tree RSS, **0.02 s** total CPU, and **0.18 s** local overhead.
- **Turn-Reduction Engineering Impact on Abra** (from `39.07 s / 15 turns / 221.6k tok` → `25.57 s / 9 turns / 113.3k tok`):
  - Batched multi-file `read(paths=[...])` + multi-file atomic `edit(files=[...])` (still 5 tools total, ~3 KB schema).
  - UTF-8-safe nearest-line context hints on `old_text` misses + zero-schema-cost key aliases.
  - Balanced 50/50 `16 KiB / 250 lines` head+tail `bash` capture preserving both stderr-first (`unittest`) and tail-failing test tracebacks in 1 run.
  - 100% cross-session static system prompt + immutable Turn-1 sorted repo tree + rolling Anthropic `cache_control: ephemeral` + OpenAI `prompt_cache_key`.
- **`abra-hybrid`** (`26.67 s`, **91.5% cache hit**, **21.1 MiB peak RSS**, **860 ms** 1st TTFT — #1 overall) trails `claude-code` by just 0.19 s while beating `pi`, `codex`, `opencode`, and `rebellion` by wide margins.
