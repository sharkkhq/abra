# 256-turn ledger benchmark

The default comparison runs **Abra Core, Abra Hybrid, Pi and Claude Code**. Each configuration gets an isolated copy of `battle_repo`, a new home, and one continuing conversation. The runner sends 256 ordered user requests per harness and records every model generation separately. Sixteen tickets alternate among money handling, atomic posting, reconciliation, reports, CLI integration, and a final release review. Every ticket includes a brief, ten short scored acceptance examples, an implementation request, a delayed handoff question, a request for regression tests, a code review and verification. There are **64 hands-on code and verification turns**, 160 example questions, 16 briefs, and 16 recall probes. The handoff codes are deterministic and only provided in the corresponding brief.

## Running

These commands use a paid API. Prepare `~/.abra/bench-deepseek.key` as a regular owner-only file (mode 0600) containing the key. Avoid putting the value in command arguments or shell history. Use a unique run name. The default run issues 1,024 user prompts plus tool follow-ups and any auxiliary requests.

```sh
make cli
podman build -f bench/Containerfile -t localhost/abra-bench:latest .
python3 -m unittest discover -s bench -p test_long.py
python3 -u bench/long_bench.py probe --smoke
python3 -u bench/long_bench.py endurance-256
python3 bench/long_report.py endurance-256
```

Use the same local image for all runs. The current host `build/abra_x64` is mounted read-only over the image's Abra executable. The Linux host needs rootless Podman with `keep-id`, a private temporary directory under `/tmp/opencode`, and Python 3.14 for compressed Responses requests. The containers run without external networking. Each has a local HTTP relay to a dedicated Unix socket. Only the host adds the key for model discovery and allowed generation routes on `api.deepseek.com`. The proxy fetches the selected model's public limits once and serves them locally to clients that request the catalog. `models.json` records these fields. The old single-prompt runner is a separate entry point with different credential handling and pricing.

For a new Rebellion build, pass `--rebellion-dir /path/to/linux-cli` to both the smoke test and the scored run. This mounts the distribution, including `rebellion`, its helpers and matching `cerebra/` directory, read-only at `/opt/rebellion` in just that worker. Check `rebellion --check-cerebra-bundle` and `rebellion cli -version` before comparing results. Record the commit and binary digest alongside the results. Installation size reflects the supplied distribution, which can differ from the desktop-inclusive image.

Use `--only` to select a different set, for example `--only abra-core pi`. The original eight-configuration run can still be requested with `--only abra-hybrid abra-core pi opencode claude-code codex aider rebellion`. A completed run is skipped when invoked again. If a turn fails validation, inspect the private logs and workspace before retrying. A worker failure can leave a completed model call or an edit without a final turn record. Do not blindly resubmit it. Use a new run name for a fresh attempt. Rebellion uses a live terminal and can resume a single unambiguous saved benchmark session.

## Short comparisons

Use a separate run name per build and group. Each group starts a fresh ledger and keeps one conversation for three tickets, four prompts per ticket: implement, write regression tests, review, verify. This skips the briefs, examples and recall questions. The prompts name the contract directly and ask the model to leave unrelated pre-existing failures alone.

```sh
python3 bench/long_bench.py trial-money --short money --only abra-core abra-hybrid
python3 bench/long_report.py trial-money
```

| Group | Tickets | Targeted hidden checks |
| --- | --- | ---: |
| `money` | 1–3: currency conversion, multi-file display and export, fees | 5 |
| `ledger` | 4, 6, 9: atomic batches, reconciliation, allocation | 5 |
| `report` | 8, 10, 13: currency totals, running balances, monthly summaries | 3 |
| `bank` | 5, 11, 12: CSV import and export (including currency helpers), entry reversal | 4 |

Compare `money` and `ledger` first and reserve `report` and `bank` for separate checks. Compare extra calls beyond the 12 initial requests, output tokens, cost and time. Inspect both hidden and generated tests and protected files before accepting a speedup. The original 12-test suite is diagnostic: some features it exercises were deliberately left unassigned. These runs omit long-history effects and cannot establish recall or compaction performance.

## Comparability and interpretation

- The **Model round trips** table counts generation requests beyond the first per user prompt, including retries and auxiliary requests. Compare the hands-on subset to avoid diluting the result with the 192 short prompts. Several calls in a single response or several paths in a single read can both save round trips. Check correctness and recall alongside request counts.
- The proxy selects DeepSeek `deepseek-flash` with thinking disabled and native Chat Completions, Anthropic Messages, or Responses as applicable. Tool schemas, prompt construction, automatic compaction, sampling defaults, tool handling and storage are harness decisions. The benchmark preserves native CLI defaults where possible. The commands run concurrently on one host and share a provider account/cache. This is one observation per harness. Cache sharing, host contention and model variation can affect rankings.
- Abra uses an explicit session file in both code modes. Pi resumes its JSONL file, OpenCode continues the isolated most recent session, Claude Code resumes a named UUID, Codex resumes the last project session, and Aider restores its chat history. Aider gets the same named file targets in its CLI file list for coding turns. These seven configurations include CLI launch and teardown in each turn. Codex analytics are disabled in its isolated benchmark profile to avoid an offline shutdown wait. The report's post-API interval runs from the last observed API response to the worker recording completion, including any remaining local work. Rebellion retains `cli -plain` with a persistent PTY across versions. Its timing excludes interactive setup. This comparison measures the chosen workflows, including those differences.
- A verified turn requires a clean CLI return or Rebellion completion, its unique `[Lnnn]` marker in a successful upstream request, positive output usage, and at least one matching generation without a tool call. The previous marker is a continuity diagnostic: natural summarization can remove it. Short answers use exact matching after stripping surrounding whitespace and backticks. Incorrect answers still count as completed turns. Raw upstream prompts and response bodies are not stored by the proxy. Local harness histories and diagnostic logs remain private under ignored `bench/results/`.
- The report breaks out prompt bytes, tool definitions, token counts, cache hits, output, tool calls, HTTP errors, latencies, installation sizes, version timings, tree RSS, CPU, threads, processes, I/O and home directory bytes. Request totals include the harness payload after HTTP decompression and separately the normalized upstream body. Time outside the union of API intervals includes startup, tools, local I/O and shutdown. First content is a proxy observation, with full-response time for nonstreaming requests. CPU uses child resource counters for one-shot commands. Process-tree monitoring samples every 20 ms; Rebellion uses differences of cumulative samples. Home size includes caches and configuration, excluding the workspace. Installation size uses the harness-specific paths in `run_bench.py`, excluding common OS packages. Cold startup is the median of three fresh version commands, with separate peak RSS measurement.
- Prices in `long_report.py` use the [published Flash rates](https://api-docs.deepseek.com/quick_start/pricing/) and UTC weekday schedule for the December 2026 run. Update for different pricing periods or holiday exceptions. Estimates exclude setup probes. Missing usage and network interruptions can understate cost.
- A separate offline container runs pristine visible tests (12), original hidden tests (4), and new release tests (20) against the final production modules. The original fixture scores **7/36**. `tests/` and `legacy/` edits are independently flagged. The candidate's own `check_*.py` tests also run against the final code and the starting version. A failure on the starting version may simply reflect a missing API. Review the diffs for semantic quality; function length and decision counts are diagnostics, never a universal score.

The separate `long_scale.py` diagnostic compares reconciliation with a reference implementation on 100 seeded cases. It also times 250, 1,000 and 2,000 exact-reference matches in reverse order using median process CPU time over three runs. Timings are omitted for incorrect results. After reviewing the generated implementations, we added two money probes for a 30-digit dollar amount with cents and a positive exponent. These diagnostics were designed after the runs began and do not contribute to the 36-test grade. Active time sums prompt execution durations; elapsed time also includes interruptions between prompts. Hands-on time covers implementation, testing, review and verification requests only.

`bench/results/<run>/` contains the task manifest, report and JSON breakdown. Each configuration has its workspace, per-call `wire.jsonl`, per-prompt `turns.jsonl` and `turns.csv`, `startup.json`, `changes.diff`, and `grade.json`. Keep these private. `--metrics-only` skips executing the grader. Rebellion marks some finished answers `[unverified]`; these count as answered prompts when the wire also shows a completed generation. The report counts these statuses separately. Only the isolated tests determine correctness.
