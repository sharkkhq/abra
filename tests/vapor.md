# VAPOR × Abra verification harness

Real production `abra/{buf,json,session,compact,journal,context}.asm` primitives driven
through VAPOR's deterministic engine/fault capabilities on isolated real files
(default `/tmp/opencode/abra-vapor-<pid>`, removed after each run).

## Run

```sh
make vapor-harness     # native x64 and ARM64 binaries
make test-vapor        # contracts, matrix, shrinking/replay, production integration
make test-vapor-py     # deterministic engine matrix only
make test-vapor-prod   # matrix plus CLI file and lock tests
./build/vapor_harness_x64 --campaign pressure --seed 42 --steps 256
./build/vapor_harness_x64 --self-test-shrink --repro-out build/repro.toml
qemu-aarch64 ./build/vapor_harness_a64 --replay build/repro.toml --expect-fail
```

Requires the sibling [VAPOR](https://github.com/sharkkhq/vapor) project at `../vapor` with its generated modules. VAPOR is a test dependency only. Work directories must be new. Generated `tests/vapor_{cap,harness}.asm` are build artifacts. The default matrix runs 35 cases: seven campaigns × three seeds at 32 steps plus 128 and 256 steps on the first seed. Each case runs twice natively and once under QEMU. Set `--seeds`, `--steps`, `--deep-steps` and `--deep-seed-count` on `python3 tests/vapor_prod.py` to change the workload.

## What is exercised

* **Production session APIs**: create/create_new/open/`open_readonly`/sync/close,
  append/read/branch/leaf/export, `REC_HEAD` durable markers, header CRC32C
  sealing and legacy-header upgrade, poisoned failed sessions, `FLAG_MESSAGE_JSON`
  and validated backward `FLAG_DEDUP_REF` content references with independent
  intent metadata verification and direct-ContentRef validation, fail-closed
  interior CRC/semantic corruption with no truncation, shared-reader/writer
  locks, relocate, search (readonly, non-mutating; snippet content checked), and
  export (readonly and writer; byte-exact and non-mutating).
* **Production compact + journal APIs**: cut selection, summary serialization
  (including >2000-byte tool result truncation), LCA, search, and
  `journal.seed`/`journal.restore` canonical replay with dedup refs, torn-tail
  readonly preservation and durable head-marker branch replay. A partial batch verifies completed, dispatched-but-unknown and never-started calls separately. Context checks vary the token window, project original and recovered messages, verify both parallel results remain addressable, then calibrate usage and verify stable prefix reuse.
* **VAPOR mapping**: `WillOWisp` schedules 10 append-boundary crash/partial-write
  modes (torn header/payload, CRC bit-flip, record-header corruption, trailing
  garbage, stale header, corrupt header counts/leaf, bad magic,
  short file, missing file). Each mode has an exact expected head before retry. Complete valid appends behind a stale header must survive; a sealed count claiming missing records must fail without changing any bytes. `Disable`
  schedules 13 real error/lock/readonly/interior/dedup/bad-fd modes; `Whirlpool`
  holds a real external `flock`; `ThunderWave` stalls; `Toxic` escalates
  pressure; `Spikes`/`DoubleTeam`/`ConfuseRay`/`Smokescreen`/`Sandstorm` perturb
  ordering/bursts; cures and `Safeguard`/`Mist`/`Recover`/`PerishSong` behave as
  VAPOR moves. Masks record modes only when the fault actually executes.

## Campaigns / CLI

Campaigns: `mixed`, `tree`, `tools`, `crash`, `partial`, `sync`, `pressure`.
`partial` requires all 10 damage modes (`DAMAGE_MASK=0x3FF`), `sync` all 13
disable modes (`DISABLE_MASK=0x1FFF`), `crash` all 10 damage modes. Options:
`--campaign --seed --steps --plant-bug --shrink --repro-out --replay
--expect-fail --workdir --keep --verbose --self-test-shrink --list-campaigns`.
Explicit `--seed`/`--steps`/`--campaign`/`--plant-bug` override replay
metadata/config. `--shrink` uses VAPOR ddmin with exact failure signature and
proves parsed-TOML replay and double-replay trace equality.

Invariant checks compare every node against independently recorded intent
(parent, kind, flags, lengths, payload hash, dedup content hash/target) plus raw
on-disk header seal and record CRC/reference checks. Light checks run per step,
full checks run at final step/audit, open/reopen, recovery, and dedicated ops.
Timestamps, paths and PIDs are never mixed into deterministic digests.

## Integration

`make test-vapor` also runs the independent server and worker process-kill, ephemeral client, context, recall, ACP/MCP and storage tests. New production modules: add their `.asm` to `VAPOR_MODULES`,
`emit_once` text/rodata in `tests/vapor_host.asm`, then add operations/campaign
entries in `vapor_cap.hydro` / `vapor_harness.hydro`. `tests/vapor_prod.py`
drives the real CLI/session files and asserts only the original session file
survives (same inode, no sidecars) and fixture dirs are removed.

## Limitations

The CLI tests require Linux `libseccomp.so.2`. A disposable child returns `EIO` on `fsync` during continuation on both architectures, including rollback sync. The test checks the previous journal bytes, absence of a provider request and successful subsequent continuation. This tests process-visible I/O errors; it cannot establish physical disk behavior during a power loss.
Wall-clock timestamps/`TrickRoom` timestamps are excluded from deterministic
digests; built-in `CAP_CLOCK` still runs. Hydro file faults are single-process,
with lock contention represented by an external `flock` owner; CLI production
scenarios run the real multi-process-compatible binary.

## Measuring long sessions

`make test-context` runs a local OpenAI-compatible fixture. Each turn requests the same generated source file and receives a short answer. The full and folded runs use identical content and different working windows. `ABRA_REPLAY_TURNS=256 python3 tests/test_projection.py build/abra_x64` extends the replay. A second fixture compares request bodies with and without repeated worker reloads, using a seeded conversation and varying reported token usage.

| Turns | Cumulative request bytes, full → folded | Last request bytes, full → folded | Journal bytes, full → folded |
| ---: | ---: | ---: | ---: |
| 64 (x64 and QEMU ARM64) | 42,932,994 → 6,778,488 | 668,772 → 59,050 | 39,059 → 40,352 |
| 256 (x64) | 683,905,256 → 35,159,566 | 2,669,569 → 83,436 | 143,088 → 154,038 |

These byte counts include JSON envelopes and tool schemas. Provider billing and reasoning quality were outside this measurement. Both journals deduplicate repeated results; the folded run additionally records projection changes. Different observations, tokenization and prompt content will change the ratios.
