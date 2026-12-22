# VAPOR × Abra verification harness

Real production `abra/{buf,json,session,compact,journal}.asm` primitives driven
through VAPOR's deterministic engine/fault capabilities on isolated real files
(default `/tmp/opencode/abra-vapor-<pid>`, removed after each run).

## Run

```sh
make -f Makefile -f tests/vapor.mk vapor-harness   # x64 + ARM64 binaries
make -f Makefile -f tests/vapor.mk test-vapor      # check + selftest + campaigns
make -f Makefile -f tests/vapor.mk test-vapor-py   # 7 campaigns x seeds at 32,
                                                   # 128 and 256 steps + replay
make cli && make -f Makefile -f tests/vapor.mk test-vapor-prod  # real CLI faults
```

Standalone `make -f tests/vapor.mk vapor-harness` bootstraps missing `abra/*.asm`
via the root Makefile. Generated `tests/vapor_{cap,harness}.asm` are build
artifacts.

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
  readonly preservation and durable head-marker branch replay.
* **VAPOR mapping**: `WillOWisp` schedules 10 append-boundary crash/partial-write
  modes (torn header/payload, CRC bit-flip, record-header corruption, trailing
  garbage, old header/adopt or drop, corrupt header counts/leaf, bad magic,
  short file, missing file) with retry on the recovered prefix; `Disable`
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

`tests/vapor.mk` defines `vapor-harness`, `vapor-check`, `vapor-selftest`,
`vapor-campaigns`, `test-vapor`, `test-vapor-py`, `test-vapor-prod`,
`vapor-clean`. New production modules: add their `.asm` to `VAPOR_ABRA_DEPS`,
`emit_once` text/rodata in `tests/vapor_host.asm`, then add operations/campaign
entries in `vapor_cap.hydro` / `vapor_harness.hydro`. `tests/vapor_prod.py`
drives the real CLI/session files and asserts only the original session file
survives (same inode, no sidecars) and fixture dirs are removed.

## Limitations

Faults use real file mutation + production reopen/error paths rather than
syscall interception, so raw `fsync()` errno injection is not forced directly.
Wall-clock timestamps/`TrickRoom` timestamps are excluded from deterministic
digests; built-in `CAP_CLOCK` still runs. Hydro file faults are single-process,
with lock contention represented by an external `flock` owner; CLI production
scenarios run the real multi-process-compatible binary.
