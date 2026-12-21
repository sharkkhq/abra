# Coding Agent Harness Benchmark (`deepseek-chat` in Podman)

Reproducible head-to-head benchmark comparing **8 harness configurations across 7 distinct coding agent harnesses** (zero-libc native assembly, Node.js/TypeScript, Bun/Go/TS, Rust, Python, and Go+SQLite+Cerebra) on the **exact same model** (`deepseek-chat`), **identical fixture repository** (`bench/fixture_repo/`), and **identical prompt**, routed through a transparent local reverse proxy (`bench/proxy.py`) for ground-truth wire-level token, prompt, schema, latency, and cost telemetry.

## Reproduce

```bash
export DEEPSEEK_API_KEY="sk-..."
./bench/run.sh
# Or run a subset:
BENCH_ONLY="abra-core,abra-hybrid,pi,rebellion" ./bench/run.sh
```

No API keys are ever baked into the Podman image (`bench/Containerfile`); credentials are passed only at container runtime.

## Benchmark Task

Identical fresh git-initialized copy of `bench/fixture_repo/` (`calc/parser.py`, `calc/cli.py`, `tests/test_calc.py`):
- 3 realistic bugs in a recursive-descent expression evaluator (`ZeroDivisionError` vs `CalcError`, unary precedence + right-associative `**`, `-0.0` / whole-float formatting)
- 1 missing feature (`stats` CLI subcommand outputting JSON `count`, `mean`, `median`, nearest-rank `p95`)
- Graded automatically after exit against **10 visible tests** (`tests/test_calc.py`, verified unmodified) + **4 hidden edge-case tests** (`bench/hidden_tests.py`).

---

## Results (Podman `abra-bench:latest`, `deepseek-chat`, 2026-12-20)

### 1. Leaderboard & Correctness

| Harness | Runtime | Pass | Visible | Hidden | Wall (s) | LLM Net (s) | Harness Overhead (s) | Turns | Tool Calls | Est. Cost ($) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `pi` (`1.10.0`) | Node.js 22 / TypeScript | **PASS** | 10/10 | 4/4 | 7.80 | 7.13 | 0.67 | 4 | 3 | $0.00215 |
| `abra-core` (`0.1.0`) | Native ASM (Sapphire/Hydro, 4 tools) | **PASS** | 10/10 | 4/4 | 12.98 | 12.89 | **0.09** | 8 | 10 | $0.00314 |
| `aider` (`0.86.2`) | Python 3.11 venv | **PASS** | 10/10 | 4/4 | 20.62 | 17.91 | 2.71 | 5 | 0 | $0.00572 |
| `claude-code` (`2.1.353`) | Node.js 22 (Anthropic API) | **PASS** | 10/10 | 4/4 | 21.84 | 21.56 | 0.28 | 8 | 16 | $0.00996 |
| `abra-hybrid` (`0.1.0`) | Native ASM (Sapphire/Hydro + Chai) | **PASS** | 10/10 | 4/4 | 33.09 | 32.84 | 0.25 | 17 | 25 | $0.00801 |
| `rebellion` (`2.1.8.4`) | Go + SQLite + Cerebra | **PASS** | 10/10 | 4/4 | 44.96 | 36.36 | 8.60 | 19 | 30 | $0.02309 |
| `codex` (`0.179.0`) | Rust native / Node wrapper | FAIL | 9/10 | 2/4 | 17.16 | 16.38 | 0.78 | 10 | 11 | $0.00684 |
| `opencode` (`1.19.6`) | Bun / Go / TS | FAIL | 10/10 | 3/4 | 66.27 | 23.56 | 42.71 | 15 | 20 | $0.01009 |

### 2. Footprint, Cold Startup & System Resources

| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `abra-core` | **2.2** | 0.97 | **0.6** | 17.7 | **0.01** | **4** | **7** | 32 / 140 |
| `abra-hybrid` | **2.2** | **0.20** | **0.6** | **17.2** | 0.04 | **4** | 23 | 236 / 156 |
| `pi` | 118.8 | 334.64 | 106.3 | 137.7 | 0.70 | 14 | 12 | 156 / 112 |
| `rebellion` | 313.8 | 4.47 | 19.6 | 255.4 | 0.77 | 65 | 20 | 0 / 20,604 |
| `codex` | 412.9 | 22.31 | 45.0 | 198.9 | 1.14 | 80 | 21 | 104,244 / 267,904 |
| `opencode` | 617.5 | 253.43 | 126.9 | 2,509.2 | 50.79 | 80 | 37 | 16,072 / 217,620 |
| `claude-code` | 618.9 | 6.12 | 35.3 | 159.5 | 0.28 | 15 | 12 | 96,080 / 236 |
| `aider` | 632.8 | 396.65 | 71.4 | 279.5 | 3.92 | 36 | 8 | 36,756 / 6,256 |

### 3. System Prompt Overhead & Wire-Level Token Efficiency

| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `abra-core` | **579** | 4 | **1,651** | 34,803 | 87.5% | 2,552 | 128.6 / 13.2 | 2 | 729 |
| `abra-hybrid` | 847 | 5 | 2,310 | 134,208 | 92.5% | 4,102 | 490.7 / 23.5 | **1** | 845 |
| `pi` | 2,387 | 4 | 2,956 | **16,320** | 75.3% | **1,624** | **61.4** / 496.7 | 423 | 644 |
| `aider` | 1,191 | 0 | 0 | 18,373 | 34.1% | 5,124 | 69.4 / 21.0 | 2,265 | 6,081 |
| `opencode` | 9,643 | 10 | 21,144 | 187,913 | 92.6% | 3,189 | 737.7 / 806.2 | 1,023 | 630 |
| `codex` | 18,355 | 8 | 17,262 | 101,983 | 89.7% | 3,207 | 568.8 / 68.6 | 192 | 1,422 |
| `claude-code` | 16,839 | 12 | 31,989 | 132,353 | 86.1% | 3,821 | 531.0 / 424.5 | 137 | 902 |
| `rebellion` | 17,295 | 54 | 48,145 | 490,284 | **94.4%** | 5,668 | 1,933.3 / 1,459.5 | 5,547 | 2,175 |

## Key Takeaways

- **Runtime & Footprint**: Abra's zero-libc native binary is **54×–288× smaller on disk** (`2.2 MiB` vs `119–633 MiB`), **22×–1,983× faster on cold start** (`0.20 ms` vs `4.5–397 ms`), hits the first LLM API request in **1–2 ms** (vs `137–5,547 ms`), uses **8×–145× less peak RAM** (`17 MiB`, dominated by the child `python3 -m unittest` process), and adds only **0.09 s** of local harness overhead (`0.01 s` total CPU).
- **Prompt & Tool Schema Tax**: Fixed per-turn overhead ranges from **2.2 KB** (`abra-core`, 4 tools) and **5.3 KB** (`pi`, 4 tools) up to **48.8 KB** (`claude-code`, 12 tools) and **65.4 KB** (`rebellion`, 54 tools). Even with 94.4% prefix cache hits, shipping 54 tool schemas across 19 turns drove Rebellion to `490k` input tokens (`$0.02309`, **7.4×** `abra-core`'s `$0.00314`).
- **Small-Task Code Mode Tax**: `abra-core` (`--code-mode off`) solved the small 3-file bugfix in 8 turns (`$0.00314`, `12.98 s`) vs `abra-hybrid`'s 17 turns (`$0.00801`, `33.09 s`), empirically validating the toggleable `--code-mode` design.
- **Methodology Notes**:
  - `claude-code` ran against DeepSeek's official Anthropic-compatible endpoint (`/anthropic/v1/messages`) using `deepseek-chat`.
  - `codex` (`0.179.0`, Responses API only) ran through `bench/proxy.py`'s `/v1/responses` ↔ `/v1/chat/completions` adapter.
  - `rebellion` (`2.1.8.4`) ran in `-plain chat` with `/allow-all on` via a controlling PTY using its built-in DeepSeek profile (`deepseek-flash` mapped by the proxy to upstream `deepseek-chat`) and bundled Cerebra embedder (`libgomp1` installed in image).
  - Cost computed from exact wire usage at DeepSeek `deepseek-chat` rates (`$0.028/1M` cache hit, `$0.28/1M` cache miss, `$0.42/1M` output).
