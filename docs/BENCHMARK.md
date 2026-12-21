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
BENCH_SUITE=battle BENCH_ONLY="abra-core,abra-hybrid,pi,rebellion" ./bench/run.sh
```

No API keys are ever baked into the Podman image (`bench/Containerfile`); credentials are passed only at container runtime.

---

## Suite 1: Battle of the Harnesses (`battle` — 23-file Multi-Package Ledger)

Unbiased multi-file engineering battleground (`bench/battle_repo/`):
- **Cross-cutting refactor**: hardcoded USD `/ 100` precision scattered across 5 modules (`money.py`, `accounts.py`, `posting.py`, `reports.py`, `export.py`) with an archived decoy in `legacy/v1_compat.py` (must NOT be modified).
- **Stateful atomicity bug**: mid-batch `InsufficientFundsError` / `CurrencyError` in `ledger/engine.py` leaking partial balance mutations and poisoning idempotency keys.
- **Spec-driven feature**: `load_bank_csv`, `reconcile_statement`, and `reconcile` CLI subcommand specified in `docs/RECONCILIATION.md`.
- **Noisy test logs**: `tests/test_engine_atomicity.py` emits 220 lines of verbose audit traces before the real assertion failure at the tail.
- **Zero hand-fed file paths** to any harness; verified against all 5 unmodified `tests/` files + `legacy/v1_compat.py` + `bench/battle_hidden_tests.py`.

### Table 1: Leaderboard & Correctness (`battle` suite, `deepseek-chat`, 8/8 PASS)

| Harness | Runtime | Pass | Visible | Hidden | Wall (s) | LLM Net (s) | Harness Overhead (s) | Turns | Tool Calls | Est. Cost ($) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `claude-code` (`2.1.353`) | Node.js 22 (Anthropic API) | **PASS** | 12/12 | 4/4 | **20.09** | **19.82** | 0.27 | 7 | 10 | $0.01341 |
| `codex` (`0.179.0`) | Rust native / Node wrapper | **PASS** | 12/12 | 4/4 | 24.32 | 23.70 | 0.62 | 8 | 15 | $0.01281 |
| `pi` (`1.10.0`) | Node.js 22 / TypeScript | **PASS** | 12/12 | 4/4 | 25.02 | 24.50 | 0.51 | 9 | 18 | **$0.01067** |
| **`abra-hybrid` (`0.1.0`)** | Native ASM (Sapphire/Hydro+Chai) | **PASS** | 12/12 | 4/4 | 32.31 | 32.09 | **0.23** | 16 | 29 | $0.01462 |
| `aider` (`0.86.2`) | Python 3.11 venv (repo-map) | **PASS** | 12/12 | 4/4 | 36.70 | 33.98 | 2.72 | **6** | 0 | $0.01668 |
| **`abra-core` (`0.1.0`)** | Native ASM (Sapphire/Hydro, 5 tools) | **PASS** | 12/12 | 4/4 | 39.07 | 38.80 | 0.27 | 15 | 25 | $0.01341 |
| `opencode` (`1.19.6`) | Bun / Go / TS | **PASS** | 12/12 | 4/4 | 62.35 | 20.66 | 41.69 | 9 | 19 | $0.01094 |
| `rebellion` (`2.1.8.5`) | Go + SQLite + Cerebra | **PASS** | 12/12 | 4/4 | 70.40 | 61.40 | 9.00 | 22 | 48 | $0.02959 |

### Table 2: Footprint, Cold Startup & System Resources (`battle` suite)

| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core`** | **2.3** | 0.21 | **0.5** | **19.4** | **0.05** | **5** | 24 | 16 / 588 |
| **`abra-hybrid`** | **2.3** | **0.20** | 0.6 | 20.9 | 0.06 | **5** | 16 | 0 / 308 |
| `rebellion` (`2.1.8.5`) | 313.8 | 4.46 | 19.1 | 118.7 | 1.06 | 29 | 47 | 5,760 / 22,372 |
| `pi` | 118.8 | 171.90 | 105.0 | 136.8 | 0.73 | 15 | 19 | 172 / 592 |
| `claude-code` | 618.9 | 6.39 | 35.1 | 173.0 | 0.29 | 18 | **13** | 524 / 504 |
| `codex` | 412.9 | 22.71 | 46.1 | 187.8 | 1.10 | 79 | 23 | 7,064 / 268,464 |
| `aider` | 632.8 | 379.94 | 71.3 | 314.4 | 6.16 | 67 | **13** | 20 / 7,516 |
| `opencode` | 617.5 | 229.52 | 127.5 | 2,498.7 | 50.79 | 78 | 28 | 140 / 217,416 |

### Table 3: Prompt Overhead & Wire-Level Token Efficiency (`battle` suite)

| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core`** | **686** | 5 | **2,388** | 221,576 | 92.1% | 6,632 | 803.3 / 31.1 | **1** | 1,922 |
| **`abra-hybrid`** | 914 | 6 | 2,997 | 246,975 | 92.0% | 6,553 | 882.0 / 31.2 | **1** | 1,417 |
| `pi` | 2,387 | 4 | 2,956 | 129,642 | 86.6% | 6,333 | 469.6 / 1,866.6 | 225 | 1,306 |
| `aider` | 1,191 | 0 | 0 | **51,114** | 12.0% | 9,319 | **184.6** / 39.9 | 2,176 | 6,913 |
| `codex` | 18,355 | 8 | 17,262 | 144,834 | 82.5% | 5,602 | 659.8 / 100.8 | 94 | 2,696 |
| `opencode` | 9,643 | 10 | 21,144 | 149,512 | 87.1% | **4,475** | 576.3 / 1,242.3 | 915 | 1,029 |
| `claude-code` | 16,839 | 12 | 31,989 | 165,534 | 84.3% | 5,297 | 635.4 / 641.3 | 81 | 1,176 |
| `rebellion` (`2.1.8.5`) | 17,064 | 29 | 27,241 | 585,532 | **94.3%** | 11,254 | 2,250.8 / 3,232.6 | 5,290 | **818** |

---

## Key Highlights

- **8/8 Clean Sweep**: Every single harness solved all 12 visible tests + 4 hidden tests with `tests/` and `legacy/` untouched.
- **Caching & Tail-Budget Impact on Abra**:
  - `abra-hybrid` cut input tokens by **45%** (`449,511` → `246,975`), wall time by **37%** (`51.58 s` → `32.31 s`), and cost by **37%** (`$0.02316` → `$0.01462`), landing within 8% of `abra-core` (`$0.01341`).
  - Both `abra-core` (**92.1%**) and `abra-hybrid` (**92.0%**) beat `pi` (`86.6%`), `opencode` (`87.1%`), `claude-code` (`84.3%`), `codex` (`82.5%`), and `aider` (`12.0%`) on prefix cache efficiency.
  - Systems leadership remains untouched: **2.3 MiB disk**, **0.20 ms cold start**, **1 ms to 1st API request**, **0.5 MiB cold RSS**, **19.4 MiB peak tree RSS**, **0.05 s total CPU**, and **0.23 s local overhead**.
- **Rebellion `2.1.8.5` vs `2.1.8.4`**: Peak RSS dropped **55%** (`262.5 MiB` → `118.7 MiB`, lighter than Pi's `136.8 MiB`), max threads dropped **55%** (`65` → `29`), tool schemas dropped **43%** (`55 tools / 47.9 KB` → `29 tools / 27.2 KB`), and raw cache hit hit **94.3%** (#1 overall).
