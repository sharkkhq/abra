# Coding Agent Harness Benchmark (`deepseek-chat` in Podman)

Reproducible head-to-head benchmark comparing **8 harness configurations across 7 distinct coding agent harnesses** (zero-libc native assembly, Node.js/TypeScript, Bun/Go/TS, Rust, Python, and Go+SQLite+Cerebra) on the **exact same model** (`deepseek-chat`), identical fixture repositories, and identical prompts, routed through a transparent local reverse proxy (`bench/proxy.py`) for ground-truth wire-level telemetry, plus an independent line-by-line code quality review of every harness's final `git diff`.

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

No API keys are ever baked into the Podman image (`bench/Containerfile`); credentials are passed only at container runtime. Per-harness diffs are saved to `bench/results/diffs/<harness>.diff` for auditing.

---

## Suite 1: Battle of the Harnesses (`battle` — 23-file Multi-Package Ledger)

Unbiased multi-file engineering battleground (`bench/battle_repo/`):
- **Cross-cutting refactor**: hardcoded USD `/ 100` precision scattered across 5 modules (`money.py`, `accounts.py`, `posting.py`, `reports.py`, `export.py`) with an archived decoy in `legacy/v1_compat.py` (must NOT be modified).
- **Stateful atomicity bug**: mid-batch `InsufficientFundsError` / `CurrencyError` in `ledger/engine.py` leaking partial balance mutations and poisoning idempotency keys.
- **Spec-driven feature**: `load_bank_csv`, `reconcile_statement`, and `reconcile` CLI subcommand specified in `docs/RECONCILIATION.md`.
- **Noisy test logs**: `tests/test_engine_atomicity.py` emits 220 lines of verbose audit traces alongside `unittest` failures.
- **Zero hand-fed file paths** to any harness; verified against all 5 unmodified `tests/` files + `legacy/v1_compat.py` + `bench/battle_hidden_tests.py`.

### Table 1: Leaderboard & Correctness (`battle` suite, `deepseek-chat`)

| Harness | Runtime | Pass | Visible | Hidden | Wall (s) | LLM Net (s) | Harness Overhead (s) | Turns | Tool Calls | Est. Cost ($) | Code Quality |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-hybrid` (`0.1.0`)** | Native ASM (Sapphire/Hydro+Chai) | **PASS** | 12/12 | 4/4 | **15.54** | **15.42** | **0.12** | **5** | **7** | **$0.00754** | 9.0 / 10 |
| **`abra-core` (`0.1.0`)** | Native ASM (Sapphire/Hydro, 5 tools) | **PASS** | 12/12 | 4/4 | 18.75 | 18.58 | 0.17 | 7 | 11 | $0.00852 | **9.5 / 10** |
| `pi` (`1.10.0`) | Node.js 22 / TypeScript | **PASS** | 12/12 | 4/4 | 19.01 | 18.57 | 0.44 | 8 | 10 | $0.00912 | 8.5 / 10 |
| `claude-code` (`2.1.353`) | Node.js 22 (Anthropic API) | **PASS** | 12/12 | 4/4 | 23.84 | 23.56 | 0.27 | 7 | 13 | $0.01303 | 9.4 / 10 |
| `rebellion` (`2.1.8.7`) | Go + SQLite + Cerebra | **PASS** | 12/12 | 4/4 | 53.56 | 45.24 | 8.32 | 20 | 29 | $0.02693 | 8.4 / 10 |
| `opencode` (`1.19.6`) | Bun / Go / TS | **PASS** | 12/12 | 4/4 | 58.26 | 15.58 | 42.68 | 8 | 9 | $0.00962 | 8.9 / 10 |
| `codex` (`0.179.0`) | Rust native / Node wrapper | FAIL | 10/12 | 3/4 | 16.15 | 15.63 | 0.52 | 6 | 12 | $0.00934 | 5.2 / 10 |
| `aider` (`0.86.2`) | Python 3.11 venv (repo-map) | FAIL | 5/12 | 1/4 | 27.35 | 24.75 | 2.60 | 4 | 0 | $0.01556 | 0.5 / 10 |

### Table 2: Footprint, Cold Startup & System Resources (`battle` suite)

| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-hybrid`** | **2.3** | **0.19** | **0.6** | **21.6** | **0.04** | **5** | 10 | 0 / 364 |
| **`abra-core`** | **2.3** | 0.20 | 0.8 | **21.6** | 0.07 | **5** | 18 | 0 / 756 |
| `rebellion` (`2.1.8.7`) | 313.8 | 4.66 | 19.4 | 94.4 | 0.61 | 28 | 30 | 0 / 20,716 |
| `pi` | 118.8 | 169.01 | 104.5 | 134.5 | 0.60 | 15 | 17 | 128 / 284 |
| `claude-code` | 618.9 | 6.84 | 35.1 | 173.8 | 0.30 | 26 | 23 | 14,860 / 748 |
| `codex` | 412.9 | 21.18 | 45.6 | 205.0 | 1.03 | 80 | 18 | 1,692 / 267,808 |
| `aider` | 632.8 | 333.27 | 72.3 | 291.6 | 5.85 | 64 | **1** | 20 / 7,480 |
| `opencode` | 617.5 | 226.24 | 127.7 | 2,660.5 | 49.76 | 83 | 31 | 3,232 / 217,252 |

### Table 3: Prompt Overhead & Wire-Level Token Efficiency (`battle` suite)

| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-hybrid`** | 1,270 | 6 | 3,771 | **62,250** *(PASS #1)* | 76.1% | 4,865 | **209.5 / 19.8** | **1** | 1,626 |
| **`abra-core`** | **1,059** | 5 | 3,162 | 84,082 | 80.7% | 4,929 | 286.0 / 22.0 | **1** | 801 |
| `pi` | 2,387 | 4 | **2,956** | 107,026 | 84.4% | 4,585 | 374.9 / 1,386.1 | 228 | 1,068 |
| `opencode` | 9,643 | 10 | 21,144 | 117,603 | 83.7% | **3,572** | 450.0 / 1,083.5 | 905 | **733** |
| `claude-code` | 16,839 | 12 | 31,989 | 159,170 | 84.7% | 5,786 | 622.5 / 695.3 | 92 | 2,063 |
| `rebellion` (`2.1.8.7`) | 17,064 | 29 | 27,241 | 559,101 | **94.6%** | 8,712 | 2,186.5 / 2,527.0 | 5,202 | 1,051 |
| `codex` *(FAIL)* | 18,355 | 8 | 17,262 | 98,268 | 79.6% | 3,641 | 456.9 / 65.1 | 90 | 1,741 |
| `aider` *(FAIL)* | 1,191 | 0 | 0 | 44,817 | 5.7% | 8,695 | 174.7 / 34.7 | 2,136 | 4,629 |

### Table 4: Independent Code Quality Judgement (Diff Audit)

Scored out of 10 from direct line-by-line review of every harness's final `git diff` (Correctness & Completeness `/4`, Edge-Case & Spec Robustness `/3`, Craft & Helper Reuse `/2`, CLI & Error Hygiene `/1`):

| Rank | Harness | Score | Strengths & Concrete Findings |
|---:|---|---:|---|
| 1 | **`abra-core`** | **9.5 / 10** | Cleanest overall patch: reuses `parse_iso_date` + `currency_scale`, index-based 1-to-1 matching (`set[int]`), skips blank CSV rows, wraps all parse errors into `ReconcileError`, clean 2-phase `projected` commit with exact running balance in `InsufficientFundsError`, flexible positional `<bank_csv>` + negative `--window < 0` rejection (exit 2). Minor nit: doesn't reject unknown `--flags`. |
| 2 | `claude-code` | **9.4 / 10** | Best CLI parser (`while` loop rejecting unknown `--flags`, missing values, and extra positionals), reuses `parse_iso_date`, index-based matching, clean 2-phase `tentative_balances` commit. Minor nits: doesn't reject negative `--window`, doesn't skip blank CSV lines, duplicates `Decimal(10) ** decimals` instead of calling `currency_scale`. |
| 3 | **`abra-hybrid`** | **9.0 / 10** | Delivered full 8-file fix in just 5 turns / 15.54 s: clean 2-phase `sim_balances`, `currency_scale`, index-based matching, blank-row skipping, `ReconcileError` wrapping. Minor nits: `_is_opt_value` matches token by value instead of index, doesn't reject negative `--window`, re-implements `_as_date` instead of calling `parse_iso_date`. |
| 4 | `opencode` | **8.9 / 10** | Very tidy `pick_entry` helper eliminating Pass-1/Pass-2 duplication, reuses `parse_iso_date` + `currency_scale`, index-based matching, rejects `window < 0`. Minor nits: CLI requires `<bank_csv>` strictly at `rest[0]`, `load_bank_csv` doesn't strip header whitespace or skip blank lines, bad `--window` returns exit 1 instead of 2. |
| 5 | `pi` | **8.5 / 10** | Clean 2-phase `staged` commit, reuses `parse_iso_date` + `currency_scale`, strips headers and skips blank CSV lines. Flaws: dead duplicate `currency_decimals(currency)` call left in `money.py`, ID-keyed sets (`set[str]`) fragile on duplicate IDs, unwrapped `CurrencyError` in `load_bank_csv`, strict `rest[0]` CLI arg order. |
| 6 | `rebellion` (`2.1.8.7`) | **8.4 / 10** | Clean `deltas` 2-phase commit and `candidates_for` helper, clean exit-2 on bad `--window`. Flaws: `InsufficientFundsError` logs pre-batch `acc.balance_minor` instead of projected balance, omits `"reference"` from `REQUIRED_COLUMNS`, doesn't skip blank CSV lines, uses ID-keyed `set[str]`, re-implements `_parse_iso`. |
| 7 | `codex` | **5.2 / 10** | Clean fixes on the 6 multi-currency & atomicity files, but stopped early at Turn 6 leaving `ledger/reconcile.py` (`NotImplementedError`) and `ledger/cli.py` completely unimplemented (FAIL 10/12 vis, 3/4 hid). Also overwrites `acc.balance_minor` redundantly per posting leg in commit loop. |
| 8 | `aider` | **0.5 / 10** | Empty `git diff` (zero edits applied; only created untracked `.gitignore`) — failed 5/12 vis, 1/4 hid while burning $0.01556 at 5.7% cache hit. |
