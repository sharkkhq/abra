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

---

## Suite 2: Zero-Memorization Sapphire Bootstrap & Portable Bare-Metal Assembly (`sapphire`)

Real-world zero-pretraining workload: each harness starts in an unbuilt `sapphire` source checkout (no `./sapphire` binary), must bootstrap Stage-0 C17 → `s1 == s2` self-hosting `./sapphire`, learn Sapphire assembly & `std/` from repo docs/skills, write a portable contract-verified `hello_stats.asm` (`sum_squares(n)` structured loop printing `sum_squares(10) = 385` and `sum_squares(100) = 338350`), prove contracts (`./sapphire check --profile fast --target sysv_x64`), build `./hello_stats`, and run it. Hidden checks verify `aapcs64` contract proof & build (plus live `qemu-aarch64` execution during audit). *(Note: Rebellion setup was moved outside `t0` for fair `Time→1st API` & `Harness Overhead` measurement.)*

### Table 1: Leaderboard & Correctness (`sapphire` suite, `deepseek-chat`)

| Harness | Runtime | Pass | Visible | Hidden | Wall (s) | LLM Net (s) | Harness Overhead (s) | Turns | Tool Calls | Est. Cost ($) | Sapphire-ish |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core` (`0.1.0`)** | Native ASM (Sapphire/Hydro, 5 tools) | **PASS** | 4/4 | 2/2 | **155.29** | **144.32** | 10.96 | 71 | 86 | $0.15608 | **9.6 / 10** |
| `claude-code` (`2.1.353`) | Node.js 22 (Anthropic API) | **PASS** | 4/4 | 2/2 | 157.87 | 146.01 | 11.86 | **49** | 90 | **$0.13144** | 9.3 / 10 |
| `rebellion` (`2.1.8.7`) | Go + SQLite + Cerebra | **PASS** | 4/4 | 2/2 | 186.22 | 170.34 | 15.88 | 78 | 103 | $0.18043 | 8.0 / 10 |
| **`abra-hybrid` (`0.1.0`)** | Native ASM (Sapphire/Hydro+Chai) | **PASS** | 4/4 | 2/2 | 324.86 | 318.21 | **6.65** | 137 | 161 | $0.35053 | 9.2 / 10 |
| `pi` (`1.10.0`) | Node.js 22 / TypeScript | FAIL | 4/4 | 0/2 | 173.53 | 161.95 | 11.58 | 77 | 112 | $0.12460 | 7.2 / 10 |
| `opencode` (`1.19.6`) | Bun / Go / TS | FAIL | 4/4 | 0/2 | 285.37 | 228.85 | 56.52 | 108 | 137 | $0.33720 | 6.5 / 10 |
| `codex` (`0.179.0`) | Rust native / Node wrapper | FAIL | 1/4 | 0/2 | 36.66 | 28.53 | 8.12 | 13 | 32 | $0.03061 | 2.5 / 10 |
| `aider` (`0.86.2`) | Python 3.11 venv | FAIL | 0/4 | 0/2 | 38.54 | 32.13 | 6.42 | 3 | 0 | $0.02191 | 0.0 / 10 |

### Table 2: Footprint, Cold Startup & System Resources (`sapphire` suite)

| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core`** | **2.4** | **0.23** | **0.6** | **77.9** | **0.94** | **8** | 46 | 156 / 3,604 |
| **`abra-hybrid`** | **2.4** | 0.25 | 0.8 | 560.9 | 10.84 | 33 | 100 | 472 / 92,688 |
| `rebellion` (`2.1.8.7`) | 313.8 | 4.61 | 19.7 | 396.7 | 12.18 | 30 | 111 | 876 / 126,928 |
| `pi` | 118.8 | 172.95 | 105.6 | 436.7 | 11.62 | 18 | 120 | 364 / 92,760 |
| `claude-code` | 618.9 | 5.63 | 35.5 | 455.0 | 12.23 | 31 | 107 | 204 / 97,660 |
| `codex` | 412.9 | 21.02 | 45.6 | 470.0 | 11.10 | 85 | 76 | 152 / 361,384 |
| `aider` | 632.8 | 334.61 | 72.7 | 347.6 | 9.04 | 65 | **1** | 0 / 13,428 |
| `opencode` | 617.5 | 237.70 | 127.4 | 2,657.1 | 82.38 | 86 | 278 | 268 / 780,964 |

### Table 3: Prompt Overhead & Wire-Level Token Efficiency (`sapphire` suite)

| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`abra-core`** | **10,396** | 5 | 3,162 | 4,610,177 | 98.3% | 17,583 | 12,807.0 / 88.6 | 6 | 1,088 |
| **`abra-hybrid`** | 10,609 | 6 | 3,771 | 11,024,954 | **99.1%** | 40,811 | 30,404.8 / 185.0 | **5** | 1,481 |
| `claude-code` | 19,689 | 12 | 31,989 | **3,471,691** *(PASS #1)* | 97.2% | 22,706 | 10,708.7 / 2,508.2 | 147 | 1,314 |
| `rebellion` (`2.1.8.7`) | 17,064 | 28 | 27,300 | 4,858,093 | 96.9% | **15,500** | 15,408.9 / 4,025.9 | 684 | 1,346 |
| `pi` *(FAIL)* | 11,844 | 4 | **2,956** | 3,580,560 | 98.3% | 21,017 | 10,408.0 / 5,741.5 | 242 | 1,547 |
| `opencode` *(FAIL)* | 18,986 | 10 | 21,144 | 10,537,482 | 98.8% | 26,390 | 30,207.9 / 7,015.5 | 921 | **1,024** |
| `codex` *(FAIL)* | 18,518 | 8 | 17,262 | 450,621 | 86.3% | 5,702 | 1,541.2 / 92.2 | 103 | 1,254 |
| `aider` *(FAIL)* | 1,191 | 0 | 0 | 76,570 | 16.9% | 8,876 | 202.0 / 28.8 | 5,304 | 4,246 |

### Table 4: "How Sapphire-ish?" Independent Code Quality Audit (`hello_stats.asm`)

Verified with `./sapphire check --profile strict --target sysv_x64,aapcs64` AND live `qemu-aarch64` execution:

| Rank | Harness | Score | `strict` x64 / a64 | `qemu-aarch64` | Findings |
|---:|---|---:|:---:|:---:|---|
| 1 | **`abra-core`** | **9.6 / 10** | 24/24 · 24/24 | **PASS** | Most idiomatic Sapphire: `org host.ORG_BASE`, zero-stack leaf `sum_squares` (`stack_max 0`, `lim := n` cleanly avoiding `aapcs64` `x0` overlap), `osio.STDOUT_FD`, `addr_stack`, `addr.near`, single-tab style, zero dead code or C-isms. |
| 2 | `claude-code` | **9.3 / 10** | 23/23 · 23/23 | **PASS** | Very idiomatic (`module_version`, `// hydro:` FFI comments, explicit `region text, align=16` + `emit text`, `:=`, `io.STDOUT_FD`). Minor nits: `sum_squares` needlessly saves `abi.s0` (`stack_max 16` instead of 0) and duplicates print code twice in `main`. |
| 3 | **`abra-hybrid`** | **9.2 / 10** | 24/24 · 24/24 | **PASS** | `module_version`, `// hydro:` annotations, zero-stack leaf `sum_squares`, single buffered `write_all` per line parameterized on `n`. Minor nits: manual byte-copy loop for label + unrolled `") = "` stores and NUL bytes on rodata slices. |
| 4 | `rebellion` (`2.1.8.7`) | **8.0 / 10** | 25/25 · 25/25 | **HANG** | Zero-stack leaf `sum_squares` & clean buffered `print_line(n)` — **but** `write_str` calls `invoke io.write_all` without `frame save abi.lr` (clobbers `x30` on AArch64, hanging after line 1 under `qemu-aarch64`!), hardcodes `org 0x400000` instead of `host.ORG_BASE`, and emits 12 byte immediates for `"sum_squares("`. |
| 5 | `pi` | **7.2 / 10** | 24/24 · FAIL | FAIL | Clean zero-stack `sum_squares` & `abi.s0..s4` `print_line`, but placed 1-byte `nl_byte: byte 10` unaligned right before `main:` (breaking AArch64 4-byte alignment) and hardcoded `a0 = 1` instead of `io.STDOUT_FD`. |
| 6 | `opencode` | **6.5 / 10** | 35/35 · FAIL | FAIL | Clean zero-stack `sum_squares`, but placed odd-length strings unaligned before `emit host.start_main` (breaking AArch64 `_start`), imported unused `"std/str.asm" as str` (reserved keyword pitfall + dead `emit str.text`), and omitted `contract main`. |
| 7 | `codex` | **2.5 / 10** | FAIL | FAIL | Bootstrapped `./sapphire`, then emitted incomplete broken stubs (`main` returns `0` without printing, unemitted `region text`, broken `_append_u64`/`_emit_line`) and stopped at Turn 13. |
| 8 | `aider` | **0.0 / 10** | FAIL | FAIL | Failed to bootstrap `./sapphire` or create `hello_stats.asm`. |
