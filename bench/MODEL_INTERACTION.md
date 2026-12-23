# Copilot model interaction benchmark

## Matched `money` trial, 2026-12-22

One group, three tickets, four prompts per ticket (implement, test, review,
verify). All six variants used Copilot OAuth and `gpt-6.3-astra`. The 72 user
prompts produced 291 model requests and 443 tool calls. Per-request usage
agreed with the 72 Copilot session checkpoints: **830.89044 AIU** in total.

| Variant | Build | Effort and tools | Seconds | AIU | Requests | Tools (failed) | Patch probes | Median TTFT |
|---|---|---|---:|---:|---:|---:|---:|---:|
| A | `1ef4df4` baseline with ranges | High Core | 224.20 | 156.67704 | 54 | 86 (14) | 10 | 2.21 s |
| B | `7dafeca` revised guidance | High Core | 171.75 | 136.31820 | 47 | 71 (4) | 0 | 2.11 s |
| C | `dcfd67d` adds edit feedback | High Core | 194.72 | 153.08820 | 49 | 82 (8) | 0 | 2.23 s |
| D | `7b7cdbc` adds compact reads | High Core | 215.89 | 153.53808 | 52 | 81 (5) | 0 | 2.24 s |
| E | same as D | Medium Core | 144.71 | 112.90428 | 43 | 59 (3) | 0 | 1.89 s |
| F | same as D | Medium Hybrid | 151.22 | 118.36464 | 46 | 64 (5) | 0 | 1.74 s |

Every variant passed all five ticket-specific hidden checks and its generated
tests (10–12 per variant). All preserved protected files. The diagnostic suite
passed 9/12 for each: two reconciliation tests and one batch rollback test
cover other tickets. All generated suites detected defects in the starting code.

E was 35.5% faster and used 27.9% less AIU than A. Against D, which isolates
the effort change, E took 33.0% less time and 26.5% less AIU. B was the
fastest High run. No variant retried a failed native edit, and F never called
Chai. The trial gives little evidence about those features. All six ran
concurrently on a shared account and host, with possible cache sharing and
contention. One group cannot establish a general ranking or a default effort.
These builds predate the warm-session and telemetry changes. Each prompt
launched a new process and resumed the same variant's Abra journal.

Two offline checks provide context:

- Five earlier Copilot traces (six user turns) contained 102 requests, 278
  tools, 23 failed calls and 12 patch probes. Of 96 tool-producing rounds,
  91 contained multiple calls. Cache reads covered 6,910,578 of 7,298,056
  input tokens. Median provider time to first token was 7.79 seconds.
- Reading lines 200–599 in `src/{agent,provider,tools}.hydro` at `dea35a0`
  through MCP returned 47,707 bytes with A and 41,734 with D (12.5% smaller).
  This measures returned text bytes; token savings depend on the tokenizer.

## Usage

Planning and replay are offline. The reporter accepts individual Copilot CLI
`events.jsonl` files or session directories, including untagged conversations.
Use Python 3.11+ and the prerequisites in [ENDURANCE.md](ENDURANCE.md).

```sh
python3 bench/model_bench.py plan trial --groups money
python3 bench/model_report.py /path/to/session/events.jsonl
python3 bench/model_bench.py report trial
python3 -m unittest discover -s bench -p 'test*.py'
```

**`live` spends credits**. Build the four revisions above with `make cli`
and save each `build/abra_x64` separately. Put a working `copilot` executable
on PATH and build the offline Podman grader first. The example issues 72 user
prompts plus model follow-ups. Each extra group or repeat multiplies that cost.

```sh
python3 bench/model_bench.py live trial --groups money --parallel \
  --copilot-home "$HOME/.copilot" --bin A=/path/A --bin B=/path/B \
  --bin C=/path/C --bin D=/path/D
```

E and F reuse D unless overridden. `--variants` selects a subset. Groups are
`money`, `ledger` (development), `report` and `bank` (holdout). Serial runs
rotate a seeded order across groups and repetitions. Each variant gets a fresh
repository, HOME and journal. Plugins and subagents are disabled. Only F
enables Hybrid. The CLI uses the supplied `COPILOT_HOME` for login and state.
Live tools run on the host with the user's permissions. Only grading runs in
an offline container. Use a trusted, isolated host. Keep the ignored results
directory private; it contains model output, source, journals and diffs.

`report` uses the saved plan, grades and per-turn measurements in `trace.json`.
Supply `--copilot-home` to recompute them from CLI events matching the original
working directories. It matches the final task tag in each replayed prompt, checks
model, effort, tool pairing and usage, and writes `results.json` and `REPORT.md`.
Elapsed seconds sum CLI invocations, excluding grading. TTFT pools generation
samples. Credits are `totalNanoAiu / 1e9` from deduplicated usage records with
per-session checkpoint deltas as fallback. Uncached input excludes both cache
reads and cache writes. A pass requires the targeted hidden checks, unchanged
protected files and passing generated tests that detect a baseline failure for
each ticket. Tool failure categories and
verification signals from older logs are heuristics. Cost per pass includes
the cost of failed runs. Missing grades, failed tests and incomplete traces
cause a nonzero exit. Inspect partial runs before spending additional credits.
