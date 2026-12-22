# VAPOR × Abra Verification Harness

`tests/vapor_cap.hydro` + `tests/vapor_harness.hydro` compile to a zero-libc
dual-architecture native harness (`sysv_x64`, `aapcs64`) that drives the **real
production** Abra `buf`, `session`, and `compact` modules under the actual VAPOR
deterministic event engine, capability dispatch, coverage telemetry, and Zeller
`ddmin` shrinker.

It is an operational-correctness and fault-replay harness, not a vulnerability
scanner. Every session/branch/compaction operation executes against real files
inside an isolated per-process directory (default
`/tmp/opencode/abra-vapor-<pid>`), and every injected fault is replayed against
real on-disk bytes before the production recovery/retry path runs.

## Building and Running

From the Abra repository root with `vapor = "../vapor/vapor"` in
`sapphire.toml` and the sibling `vapor` workspace available:

```sh
# Build native x86_64 + QEMU AArch64 harness binaries
make -f Makefile -f tests/vapor.mk vapor-harness
# (after `include tests/vapor.mk` in Makefile this is just `make vapor-harness`)

# Fast native run of one campaign
./build/vapor_harness_x64 --campaign crash --seed 0x5641504f52414241 --steps 32

# Cross-arch deterministic campaign sweep + shrink/replay self-test
make -f Makefile -f tests/vapor.mk test-vapor
# Or the Python matrix (all campaigns × several seeds + replay roundtrip):
make -f Makefile -f tests/vapor.mk test-vapor-py

# Optional: build the real CLI and also exercise production session files
make cli
python3 tests/vapor_prod.py --abra build/abra_x64 --require-prod
```

Standalone `make -f tests/vapor.mk test-vapor` works too: the generated module
rule bootstraps missing `abra/*.asm` via the main Makefile.

The generated `tests/vapor_cap.asm` and `tests/vapor_harness.asm` are build
artifacts (reproducible from the `.hydro` sources), matching the repository's
generated `abra/*.asm` convention.

## Harness Design

* **Real production boundary** — `tests/vapor_cap.hydro` imports and calls
  `abra/buf.asm`, `abra/session.asm`, and `abra/compact.asm` (built from `src/`
  by the normal Makefile rules). It uses every existing public session/compact
  API: `session_create`, `session_create_new`, `session_open`, `session_append`,
  `session_read_payload`, `session_branch_path`, `session_set_leaf`,
  `session_close`, `session_export_jsonl`, `find_compaction_cut`,
  `serialize_for_summary`, `find_common_ancestor`, `session_relocate_file`,
  `session_search_file`, `estimate_tokens`, and `should_compact`.
* **VAPOR capability** — registered as `CAP_KIND_CUSTOM` id `65`, with callbacks
  routed through `vapor/dispatch.asm` (populated PC-relative by
  `tests/vapor_host.asm`). A real VAPOR `CAP_CLOCK` (id `66`) is registered too,
  so clock moves (`TrickRoom`, `ThunderWave`, `Haze`, etc.) also execute the
  built-in clock capability. The deterministic per-step operation stream is
  derived from `(seed, step)` only, so shrinking a move schedule never shifts
  unrelated random choices.
* **Shadow model + independent disk checks** — the capability keeps a
  caller-owned, dynamically grown model of every accepted record (id, parent,
  kind, flags, raw/disk length, payload hash, search marker). Invariants check
  node metadata, header fields, branch paths, payload round-trips through
  compression, and **raw on-disk header magic/version/counts/project-id and
  per-record headers + CRC32C** directly from the real file.
* **Real file faults** — damage is applied by opening/truncating/bit-flipping
  the actual session file, then closing the production session and running the
  production `session_open` recovery path. No toy in-memory model replaces the
  file format or compact algorithms.

## VAPOR Move Mapping

Cause moves received with `CAP_ID_ALL` (or cap 65) mutate the real capability
state. Cures clear them as in the built-in capabilities.

| VAPOR move | Harness effect on real Abra session/compact operations |
| --- | --- |
| `WillOWisp` | Arms a crash-at-write countdown (`crash_write`, default 1). On the Nth append, after the real append executes, the on-disk image is damaged and production `session_open` recovers/replays it. Explicit `intensity 0..9` selects one of 10 damage modes: torn header, torn payload, payload bit-flip/CRC, record-header bit-flip, trailing garbage, old header with surviving record, corrupted header counts/leaf, bad magic header reject+restore+retry, short file reject+restore+retry, missing file reject+restore+retry. If the new record was discarded, the logical append is retried on the recovered prefix. |
| `Disable` | Arms one real error-path injection. Explicit `intensity 0..9` selects: missing-path open (no zombie file), short-file open, bad-magic open, live `flock` contention fail+retry, invalid API arguments + full verify, corrupt last committed CRC (drop one suffix record), empty-file open, relocate failure+restore+retry, search on corrupt file, and header `entry_count`/`leaf` repair clamp. |
| `Whirlpool` | Closes the session and holds a real external `flock(LOCK_EX|LOCK_NB)` on the session file while active; operations must fail opens gracefully with retry after expiry/cure. |
| `ThunderWave` | Stalls operation execution for the duration window. |
| `TrickRoom` | Updates the attached built-in `CAP_CLOCK` skew/freeze; session wall-clock timestamps are intentionally excluded from deterministic digests. |
| `Toxic` | Escalates `toxic_level`, feeding into fault-mode severity and pressure burst sizes. |
| `Spikes` | Enables pressure bursts with tail intensity; large appends/readback/JSONL re-validation. |
| `DoubleTeam` | Duplicates a successful append as a sibling record (seeded chance/copies), exercising branch divergence and duplicate/retry ordering. |
| `ConfuseRay` | Reorders the two scheduled operations for the step. |
| `Smokescreen` | Drops entire scheduled operation steps with calibrated probability. |
| `Sandstorm` | Compound combination of drop/reorder/dup/spike pressure. |
| `PerishSong` | Internal kill event forces a real torn-tail crash and production recovery. |
| `Refresh` / `HealBell` / `Haze` | Clear node/environment/partition/fault state and release the partition lock. |
| `Recover` | Clears pending crash state and reopens/verifies the durable file. |
| `Safeguard` | Arms fault immunity and verifies the full model/disk invariant. |
| `Mist` | Engine folds the capability snapshot hash; open sessions are fully verified. |

## Campaigns

Selected with `--campaign` (default `mixed`), available for any seed/steps:

| Campaign | Focus |
| --- | --- |
| `mixed` | Balanced coverage of all 13 record kinds, all 12 cause moves + cures, branch/cut/LCA/JSONL/search/relocate/error probes. |
| `tree` | Heavy branching, leaf changes, compaction cuts, serialization and LCA checks; `Whirlpool`/duplicate/reorder pressure. |
| `tools` | `tool_call`/`tool_result` ordering, orphan/sibling results, long >2000-byte tool-result summary truncation, search hits, compaction. |
| `crash` | Dense `WillOWisp` crash-at-write modes + `PerishSong` forced crashes, `Recover`/`Refresh` retries. |
| `partial` | Cycles all 10 `WillOWisp` partial-write/crash damage modes (`DAMAGE_MASK=0x3FF`) + `Disable`/retry. |
| `sync` | Cycles all 10 `Disable` error/lock/retry modes (`DISABLE_MASK=0x3FF`), close/reopen, relocate, search, flock partition. |
| `pressure` | High-volume large/compressible/incompressible payloads, pressure bursts, JSONL/summary/search under load, `Spikes`/`Toxic`. |

CLI flags:

```text
--campaign NAME      mixed|tree|tools|crash|partial|sync|pressure
--seed N             decimal or 0x-prefixed 64-bit seed (default 0x5641504f52414241)
--steps N            simulation steps (default 32; event/move buffers scale with steps)
--plant-bug N        set planted invariant code 990+N (shrinker self-test hook)
--shrink             on failure run scenario_shrink with unbounded iterations
--repro-out FILE     write minimal repro.toml (standard VAPOR TOML + metadata comments)
--replay FILE        replay a repro.toml (embedded campaign/plant-bug metadata honored)
--expect-fail        exit 0 when the replayed/expected failure is observed
--workdir DIR        override isolated temp dir (safe parallel default uses PID)
--keep               keep temp files for inspection
--self-test-shrink   built-in planted failure -> 3-move ddmin -> TOML replay proof
--list-campaigns / --help
```

`repro.toml` is valid VAPOR TOML emitted by `scenario_format_toml`, with two
extra comment lines (`# abra_campaign = ...`, `# abra_plant_bug = ...`) that the
harness reads on `--replay`. Shrink verifies candidate failures by exact
`(fail_kind, fail_cap_id, fail_inv_code)` signature and double-replays both in
memory and through parsed TOML, including combined trace-hash equality.

## Invariants and Failure Codes

`cap_check_inv` returns nonzero (recording the first error) on:

* opened session metadata mismatch against the model (`904`), payload loss or
  compression round-trip mismatch (`905`), header invalid (`906`),
  branch path/cycle mismatch (`907`), raw on-disk CRC/record-header mismatch
  (`917`), file bounds/offset/write-off mismatch (`914`), leaf invalid (`915`);
* compaction cut mismatch or invalid cut kind (`908`), summary serializer
  byte-for-byte mismatch including tool-result truncation (`909`);
* search score/snippet mismatch or invalid snippet node id (`910`);
* JSONL export byte-for-byte mismatch excluding timestamps from the digest
  (`911`), relocate failure (`912`), LCA mismatch (`913`), create/append/open
  contract violations (`901`–`903`), helper I/O failures (`916`).

Additional failure modes: engine invariant checks run every step and after
`Safeguard` moves; `Mist` folds the capability snapshot (state digest + full
model/fault state) into VAPOR's `trace_hash`. Cross-run, cross-architecture
`TRACE_HASH`/`STATE_ACCUM` parity is asserted by `test-vapor`, `test-vapor-py`,
and the self-test. Wall-clock timestamps (`created_ms`, `updated_ms`, record
`ts_ms`, path names, PIDs) are deliberately never mixed into the deterministic
digest; JSONL timestamps are still checked locally against the current file.

## Output Format

The harness prints deterministic `KEY=VALUE` lines (no stdout paths except
`REPRO_PATH` when requested):

```text
RUN=primary
CAMPAIGN=partial
SEED=...
STEPS=32
MOVES=...
PLANT_BUG=0
RESULT=PASS|FAIL
FAIL_KIND=... FAIL_CAP=... FAIL_CODE=... FAIL_STEP=...
TRACE_HASH=0xXXXXXXXXXXXXXXXX
NOW_NS=... MOVES_APPLIED=... EVENTS=... FAULTS=... COVERAGE_STATES=... COVERAGE_TRANSITIONS=...
OPS=... APPENDS_OK=... APPENDS_FAIL=... OPENS_OK=... OPENS_FAIL=... RECOVERIES=... RETRIES=... INJECTED=...
DAMAGE_MASK=0x... DISABLE_MASK=0x...
CUT_CHECKS=... SEARCH_CHECKS=... JSONL_CHECKS=... RELOCATE_CHECKS=... PAYLOAD_CHECKS=...
MODEL_LEAF=... STATE_ACCUM=...
```

On `--shrink`: `MIN_MOVES=...`, one `MIN_MOVE=<step>:<Move>:<intensity>:<duration>:<param_u32>:<param_i64>`
line per minimal move, `MIN_TRACE_HASH=...`, and either `REPRO_PATH=...` or a
`REPRO_TOML_BEGIN`/`END` block.

## Adding Final Integration Scenarios

The harness is intentionally modular for the pending `session_open_readonly` /
sync/dedup / context / server-protocol work:

1. **Hydro capability scenarios** — add a campaign ID/name in
   `tests/vapor_cap.hydro` and `tests/vapor_harness.hydro`
   (`campaign_name`, `parse_campaign_name`), add its move schedule in
   `build_campaign_moves` and operation spread in `choose_op`, and add real
   operations in `op_*` using the existing `cap_ensure_session`,
   `cap_verify_full`, `cap_backup_file`, `cap_append_one` helpers and real
   `sess.*`/`compact.*` calls. If a new production module is imported (for
   example a context module), add its `.asm` to `VAPOR_ABRA_DEPS` in
   `tests/vapor.mk` (or override it in the Makefile) and `emit_once` its
   `text`/`rodata` plus `import` in `tests/vapor_host.asm`. New read-only APIs
   can be invoked from a new operation and compared against the same shadow
   model; sync/dedup moves can reuse the real file backup/CRC/retry helpers.
2. **CLI production scenarios** — extend `exercise_production` in
   `tests/vapor_prod.py` (or import additional scenario modules there) to drive
   the full `build/abra_x64` / server HTTP-SSE paths with realistic provider
   fixtures. It already verifies real CLI session creation, tool records,
   `--continue` history, tail garbage truncation, torn-record recovery, and
   live-writer lock retry.
3. **Make integration** — include `tests/vapor.mk`; targets are
   `vapor-harness`, `vapor-check`, `vapor-selftest`, `vapor-campaigns`,
   `test-vapor`, `test-vapor-py`, `test-vapor-prod`. `VAPOR_ABRA_DEPS` and
   `VAPOR_DIR` are overridable; `sapphire.toml` now declares
   `vapor = "../vapor/vapor"`.

## Known Limitations

* Faults are injected by real file mutation + production reopen/error-path
  calls, not by intercepting syscalls inside `asm/host.asm`; therefore a raw
  `fsync()` return error cannot be forced on the host filesystem. Crash/partial
  write/header/CRC/lock/error/retry semantics are exercised through the real
  file and production APIs instead.
* `TrickRoom` clock skew is tracked by VAPOR's built-in `CAP_CLOCK`; session
  wall-clock timestamps are never deterministic across runs and are not mixed
  into trace digests. Timestamp-based history ordering features
  (`history_list`/`project_id` recursive discovery) are not the focus of this
  harness.
* The harness is single-process for Hydro file faults; concurrent lock
  contention is represented deterministically via an external `flock` owner.
  Multi-process CLI concurrency is covered optionally by `tests/vapor_prod.py`
  and existing repo tests.
* Generated `.asm` artifacts are not committed; the Makefile rules rebuild them
  from `tests/vapor_cap.hydro` and `tests/vapor_harness.hydro`.
