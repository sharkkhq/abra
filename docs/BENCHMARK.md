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
| **`abra-hybrid` (`0.1.0`)** | Native ASM (Sapphire/Hydro+Chai) | **PASS** | 12/12 | 4/4 | **17.86** | **17.75** | **0.11** | **7** *(tool-calling #1)* | **8** | **$0.00911** *(tool-calling #1)* |
| `claude-code` (`2.1.353`) | Node.js 22 (Anthropic API) | **PASS** | 12/12 | 4/4 | 26.00 | 25.75 | 0.25 | 8 | 42 | $0.01706 |
| `codex` (`0.179.0`) | Rust native / Node wrapper | **PASS** | 12/12 | 4/4 | 28.46 | 27.74 | 0.71 | 13 | 23 | $0.01884 |
| `aider` (`0.86.2`) | Python 3.11 venv (repo-map, no tools) | **PASS** | 12/12 | 4/4 | 30.95 | 23.14 | 7.81 | **4** | 0 | **$0.00828** |
| **`abra-core` (`0.1.0`)** | Native ASM (Sapphire/Hydro, 5 tools) | **PASS** | 12/12 | 4/4 | 33.68 | 33.47 | 0.21 | 17 | 22 | $0.01724 |
| `pi` (`1.10.0`) | Node.js 22 / TypeScript | **PASS** | 12/12 | 4/4 | 35.98 | 35.37 | 0.62 | 16 | 26 | $0.01469 |
| `rebellion` (`2.1.8.5`) | Go + SQLite + Cerebra | **PASS** | 12/12 | 4/4 | 43.50 | 34.85 | 8.65 | 16 | 33 | $0.02413 |
| `opencode` (`1.19.6`) | Bun / Go / TS | FAIL | 12/12 | 3/4 | 59.29 | 18.35 | 40.94 | 9 | 10 | $0.01041 |

### Table 2: Footprint, Cold Startup & System Resources (`battle` suite)

| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-hybrid`** | **2.3** | **0.24** | **0.6** | **17.7** | **0.02** | **5** | **10** | 152 / 256 |
| **`abra-core`** | **2.3** | 0.26 | **0.6** | 20.6 | 0.04 | **5** | 18 | 136 / 320 |
| `rebellion` (`2.1.8.5`) | 313.8 | 4.95 | 19.7 | 96.1 | 0.70 | 30 | 22 | 165,556 / 21,368 |
| `pi` | 118.8 | 177.97 | 106.3 | 158.9 | 0.74 | 15 | 28 | 5,400 / 612 |
| `claude-code` | 618.9 | 6.27 | 35.5 | 172.3 | 0.40 | 16 | 16 | 20 / 736 |
| `codex` | 412.9 | 20.83 | 46.1 | 201.6 | 1.16 | 86 | 33 | 8,116 / 269,656 |
| `aider` | 632.8 | 335.45 | 72.0 | 312.4 | 6.18 | 67 | 12 | 30,824 / 7,932 |
| `opencode` | 617.5 | 239.72 | 127.4 | 2,580.6 | 49.42 | 84 | 35 | 15,424 / 215,940 |

### Table 3: Prompt Overhead & Wire-Level Token Efficiency (`battle` suite)

| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-hybrid`** | 1,270 | 6 | 3,771 | **98,960** *(tool-calling #1)* | 82.0% | 4,405 | **328.7 / 19.3** | **1** | 1,192 |
| **`abra-core`** | **1,059** | 5 | 3,162 | 306,682 | **93.2%** | 8,014 | 1,050.9 / 38.8 | **1** | 985 |
| `opencode` | 9,643 | 10 | 21,144 | 138,208 | 85.9% | **3,846** | 537.0 / 1,162.2 | 1,225 | **778** |
| `claude-code` | 16,839 | 12 | 31,989 | 199,128 | 83.3% | 7,399 | 753.8 / 817.4 | 77 | 912 |
| `pi` | 2,387 | 4 | **2,956** | 257,716 | 92.9% | 6,846 | 906.9 / 1,968.6 | 242 | 1,353 |
| `codex` | 18,355 | 8 | 17,262 | 292,555 | 89.4% | 6,806 | 1,258.7 / 124.9 | 93 | 1,749 |
| `rebellion` (`2.1.8.5`) | 17,064 | 29 | 27,241 | 448,238 | 92.8% | 8,142 | 1,696.4 / 2,348.5 | 5,576 | 1,211 |
| `aider` | 1,191 | 0 | 0 | 25,432 *(no tools)* | 33.7% | 7,907 | 98.8 / 32.4 | 7,400 | 3,902 |

---

## Key Highlights

- **`abra-hybrid` takes #1 OVERALL on Wall Time (`17.86 s`) — faster than every harness including Aider (`30.95 s`) and Claude Code (`26.00 s`) — and #1 among all tool-calling agents on Turns (`7`), Tool Calls (`8`), Input Tokens (`98,960`), Cost (`$0.00911`), Overhead (`0.11 s`), Peak RSS (`17.7 MiB`), CPU (`0.02 s`), and Procs (`10`)!**
- **Zero-Dependency Native Repo Map via Sapphire `std/parse/code_scan`**:
  - Instead of Aider's 632 MiB Python + tree-sitter + PageRank venv (`7,400 ms` to 1st API request, `312.4 MiB` peak RSS, `33.7%` cache hit), Abra uses Sapphire's Layer 1 freestanding `std/parse/code_scan` module (0-byte import, 6-ABI, 9 languages) to generate a deterministic 1-line-per-file Repo Symbol Map (`path (sym1, sym2, ...)`) in **`< 1.5 ms`** (`1 ms` to 1st API request) while keeping **82–93% KV-cache hit** and **2.3 MiB disk**.
  - `read(outline=true)` exposes the same freestanding scanner on demand for large files (`<line>: <signature>`), paired with batched `read(paths=[...])` and multi-file atomic `edit(files=[...])`.
- **Single-Run LLM Sampling Variance Note**: Both `abra-core` (`9 turns / 25.57 s / $0.00918` prior run; `17 turns / 33.68 s / 93.2% cache hit` this run) and `abra-hybrid` (`7 turns / 17.86 s / $0.00911` this run) share the identical native repo map + batched tools and consistently pass `12/12` visible + `4/4` hidden tests at `< 21 MiB` peak RSS and `<= 0.04 s` CPU.
