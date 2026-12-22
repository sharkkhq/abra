#!/usr/bin/env python3
"""Python orchestration for the real Abra x VAPOR verification harness.

1. Runs the native x86_64 harness and the same binary under qemu-aarch64 across
   campaigns/seeds, asserting bit-identical deterministic traces and invariants.
2. Exercises failure detection + Zeller ddmin shrinking + replay of the emitted
   repro.toml on both architectures.
3. Optionally drives the real production `abra` CLI against a local mock
   provider: real session files, --continue history, tool records, torn-tail
   garbage, mid-record torn write recovery, and live-writer lock contention.

The production sync-failure check uses Linux libseccomp in a child only.
"""
import argparse
import fcntl
import http.server
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading

CAMPAIGNS = ["mixed", "tree", "tools", "crash", "partial", "sync", "pressure"]
DEFAULT_SEEDS = ["0x5641504f52414241", "1", "0xdeadbeef"]
REPO = Path(__file__).resolve().parents[1]


def run(cmd, cwd=None, env=None, timeout=60):
    proc = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)
    return proc


def parse_kv(text):
    out = {"MIN_MOVE": []}
    for line in text.splitlines():
        if "=" in line:
            key, val = line.split("=", 1)
            if key == "MIN_MOVE":
                out["MIN_MOVE"].append(val)
            else:
                out[key] = val
    return out


def harness_run_isolated(cmd, args, check=0):
    with tempfile.TemporaryDirectory(prefix="vapor-run-") as parent:
        wd = Path(parent) / "fixture"
        proc = run(cmd + args + ["--workdir", str(wd)])
        if check is not None and proc.returncode != check:
            raise AssertionError(
                f"harness exit {proc.returncode} != {check}: {cmd + args}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
        assert not wd.exists(), f"fixture directory not cleaned: {wd}"
        return proc


def assert_hex16(kv, key):
    val = kv.get(key, "")
    assert len(val) == 18 and val.startswith("0x"), (key, val)
    int(val, 16)


def check_campaign_matrix(x64, a64, qemu, campaigns, seeds, steps, deep_steps, deep_seed_count):
    runs = [(seed, steps, False) for seed in seeds]
    for seed in seeds[: max(0, deep_seed_count)]:
        for ds in deep_steps:
            if ds != steps:
                runs.append((seed, ds, True))
    totals = {c: {} for c in campaigns}
    for campaign in campaigns:
        for seed, step_count, deep in runs:
            args = ["--campaign", campaign, "--seed", seed, "--steps", str(step_count)]
            x_proc = harness_run_isolated([x64], args)
            x2_proc = harness_run_isolated([x64], args)
            a_proc = harness_run_isolated([qemu, a64], args)
            assert x_proc.stdout == x2_proc.stdout, f"x64 nondeterminism: {campaign} seed={seed} steps={step_count}"
            x_kv = parse_kv(x_proc.stdout)
            a_kv = parse_kv(a_proc.stdout)
            assert x_proc.stdout == a_proc.stdout, (
                f"cross-arch output mismatch: {campaign} seed={seed} steps={step_count}\n"
                f"--- x64 ---\n{x_proc.stdout}\n--- a64 ---\n{a_proc.stdout}"
            )
            assert x_kv.get("RESULT") == "PASS", (campaign, seed, step_count, x_proc.stdout)
            assert x_kv.get("FAIL_KIND") == "0", (campaign, seed, step_count)
            assert_hex16(x_kv, "TRACE_HASH")
            assert_hex16(x_kv, "STATE_ACCUM")
            assert int(x_kv["COVERAGE_STATES"]) > 0, (campaign, seed, step_count)
            assert int(x_kv["OPS"]) > 0, (campaign, seed, step_count)
            assert int(x_kv["SYNC_CHECKS"]) > 0, (campaign, seed, step_count)

            if campaign == "partial":
                assert x_kv["DAMAGE_MASK"] == "0x00000000000003FF", (seed, step_count, x_kv["DAMAGE_MASK"])
                assert int(x_kv["RECOVERIES"]) > 0 and int(x_kv["RETRIES"]) > 0, (seed, step_count)
                assert int(x_kv["DISABLE_MASK"], 16) != 0, (seed, step_count)
            elif campaign == "crash":
                assert x_kv["DAMAGE_MASK"] == "0x00000000000003FF", (seed, step_count, x_kv["DAMAGE_MASK"])
                assert int(x_kv["RECOVERIES"]) > 0 and int(x_kv["RETRIES"]) > 0, (seed, step_count)
            elif campaign == "sync":
                assert x_kv["DISABLE_MASK"] == "0x0000000000001FFF", (seed, step_count, x_kv["DISABLE_MASK"])
                assert int(x_kv["RELOCATE_CHECKS"]) > 0 and int(x_kv["SEARCH_CHECKS"]) > 0, (seed, step_count)
                assert int(x_kv["OPENS_FAIL"]) > 0 and int(x_kv["INJECTED"]) > 0, (seed, step_count)
                assert int(x_kv["POISON_CHECKS"]) > 0, (seed, step_count)
            elif campaign == "tools":
                assert int(x_kv["APPENDS_OK"]) > 0, (seed, step_count)
            elif campaign == "pressure":
                assert int(x_kv["APPENDS_OK"]) > int(x_kv["OPS"]), (seed, step_count)
            elif campaign == "mixed":
                assert int(x_kv["POISON_CHECKS"]) > 0, (seed, step_count)
            elif campaign == "tree":
                assert int(x_kv["CUT_CHECKS"]) > 0, (seed, step_count)
            t = totals[campaign]
            for key in ("READONLY_CHECKS", "JOURNAL_CHECKS", "DEDUP_CHECKS", "SEARCH_CHECKS",
                        "CUT_CHECKS", "JSONL_CHECKS", "SYNC_CHECKS", "POISON_CHECKS",
                        "RELOCATE_CHECKS", "PAYLOAD_CHECKS", "OPS"):
                t[key] = t.get(key, 0) + int(x_kv[key])
            print(
                f"[PASS] campaign={campaign} seed={seed} steps={step_count} "
                f"{x_kv['TRACE_HASH']} ops={x_kv['OPS']} recoveries={x_kv['RECOVERIES']} "
                f"damage={x_kv['DAMAGE_MASK']} disable={x_kv['DISABLE_MASK']} "
                f"readonly={x_kv['READONLY_CHECKS']} journal={x_kv['JOURNAL_CHECKS']} dedup={x_kv['DEDUP_CHECKS']}"
            )
    for campaign, t in totals.items():
        for key in ("READONLY_CHECKS", "JOURNAL_CHECKS", "DEDUP_CHECKS", "SEARCH_CHECKS",
                    "CUT_CHECKS", "JSONL_CHECKS", "SYNC_CHECKS", "PAYLOAD_CHECKS"):
            assert t.get(key, 0) > 0, (campaign, key, t)
        assert t.get("POISON_CHECKS", 0) > 0, (campaign, "POISON_CHECKS", t)
    print(
        "[PASS] campaign totals "
        + " ".join(f"{c}:ops={t['OPS']},ro={t['READONLY_CHECKS']},jr={t['JOURNAL_CHECKS']},dd={t['DEDUP_CHECKS']},sr={t['SEARCH_CHECKS']}"
                   for c, t in totals.items())
    )


def check_shrink_replay(x64, a64, qemu):
    with tempfile.TemporaryDirectory(prefix="vapor-repro-") as tmp:
        repro = Path(tmp) / "minimal.toml"
        x = parse_kv(harness_run_isolated([x64], ["--self-test-shrink", "--repro-out", str(repro)]).stdout)
        a = parse_kv(harness_run_isolated([qemu, a64], ["--self-test-shrink"]).stdout)
        assert x.get("SELFTEST") == "PASS" and a.get("SELFTEST") == "PASS"
        assert x["SELFTEST_TRACE_HASH"] == a["SELFTEST_TRACE_HASH"]
        assert_hex16(x, "SELFTEST_TRACE_HASH")
        min_moves = int(x["SELFTEST_MIN_MOVES"])
        assert 1 <= min_moves <= 3, min_moves
        assert repro.is_file() and "[[move]]" in repro.read_text()
        assert "# abra_campaign = mixed" in repro.read_text()
        assert "# abra_plant_bug = 1" in repro.read_text()

        rx = harness_run_isolated([x64], ["--replay", str(repro), "--expect-fail"])
        rx2 = harness_run_isolated([x64], ["--replay", str(repro), "--expect-fail"])
        ra = harness_run_isolated([qemu, a64], ["--replay", str(repro), "--expect-fail"])
        assert rx.stdout == rx2.stdout, "replay nondeterminism"
        assert rx.stdout == ra.stdout, "replay cross-arch mismatch"
        rkx = parse_kv(rx.stdout)
        assert rkx.get("RESULT") == "FAIL"
        assert rkx.get("FAIL_KIND") == "1"  # FAIL_INVARIANT
        assert rkx.get("FAIL_CAP") == "65"  # ABRA_CAP_ID
        assert rkx.get("FAIL_CODE") == "991"  # plant_bug=1 => 990+1
        assert rkx["TRACE_HASH"] == x["SELFTEST_TRACE_HASH"]
        assert rkx["MOVES"] == str(min_moves)

        # Explicit CLI --steps/--seed/--campaign/--plant-bug override replay config/metadata.
        short = parse_kv(harness_run_isolated([x64], ["--replay", str(repro), "--steps", "4"]).stdout)
        assert short.get("RESULT") == "PASS" and short.get("STEPS") == "4", short
        over = parse_kv(
            harness_run_isolated(
                [x64],
                ["--replay", str(repro), "--seed", "12345", "--steps", "16", "--plant-bug", "2", "--expect-fail"],
            ).stdout
        )
        assert over.get("RESULT") == "FAIL" and over.get("FAIL_CODE") == "992", over
        assert over.get("SEED") == "12345" and over.get("STEPS") == "16", over
        assert over["TRACE_HASH"] != x["SELFTEST_TRACE_HASH"]
        over_campaign = parse_kv(
            harness_run_isolated(
                [x64], ["--replay", str(repro), "--campaign", "pressure", "--plant-bug", "1", "--expect-fail"]
            ).stdout
        )
        assert over_campaign.get("CAMPAIGN") == "pressure" and over_campaign.get("FAIL_CODE") == "991", over_campaign
        print(
            f"[PASS] shrink+replay min_moves={min_moves} signature=1/65/991 "
            f"{rkx['TRACE_HASH']} moves={','.join(x['MIN_MOVE'])} precedence=ok"
        )


# ---------------------------------------------------------------------------
# Optional real production CLI scenarios
# ---------------------------------------------------------------------------


class MockProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msgs = payload["messages"]
        self.server.turns.append(msgs)
        last = msgs[-1]
        if last["role"] == "user" and last["content"].endswith("inspect notes"):
            delta = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "read-note",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path":"notes.txt"}'},
                    }
                ]
            }
            reason = "tool_calls"
        else:
            delta = {"content": f"**ANSWER_{len(self.server.turns)}**"}
            reason = "stop"
        chunk = json.dumps({"choices": [{"delta": delta, "finish_reason": reason}]})
        body = f"data: {chunk}\n\ndata: [DONE]\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def parse_records(path):
    """Return list of (offset, kind, raw_len, disk_len, total_len) for valid records."""
    data = Path(path).read_bytes()
    assert len(data) >= 64 and data[:8] == b"ABRA1\x00\x00\x00", "bad session header"
    off = 64
    recs = []
    while off + 40 <= len(data):
        hdr = data[off : off + 40]
        magic, kind, codec, flags, rid, parent, ts, raw_len, disk_len, crc, pad = (
            int.from_bytes(hdr[0:4], "little"),
            hdr[4],
            hdr[5],
            int.from_bytes(hdr[6:8], "little"),
            int.from_bytes(hdr[8:12], "little"),
            int.from_bytes(hdr[12:16], "little"),
            int.from_bytes(hdr[16:24], "little"),
            int.from_bytes(hdr[24:28], "little"),
            int.from_bytes(hdr[28:32], "little"),
            int.from_bytes(hdr[32:36], "little"),
            int.from_bytes(hdr[36:40], "little"),
        )
        if magic != 0x31524241 or off + 40 + disk_len > len(data):
            break
        recs.append((off, kind, raw_len, disk_len, 40 + disk_len))
        off += 40 + disk_len
    assert off == len(data), f"unexpected trailing bytes: parsed to {off} of {len(data)}"
    return recs


def exec_sync_failure(cmd):
    """Return EIO on fsync only in this disposable CLI process, including QEMU."""
    import ctypes as c
    import errno
    lib = c.CDLL('libseccomp.so.2')
    lib.seccomp_init.restype = c.c_void_p
    ctx = c.c_void_p(lib.seccomp_init(0x7fff0000))  # SCMP_ACT_ALLOW
    sync = lib.seccomp_syscall_resolve_name(b'fsync')
    if not ctx or sync < 0 or lib.seccomp_rule_add(ctx, 0x50000 | errno.EIO, sync, 0) or lib.seccomp_load(ctx):
        raise RuntimeError('failed to apply test fsync policy')
    os.execvp(cmd[0], cmd)


def exercise_production(abra, require, runner=()):
    abra = Path(abra).resolve()
    if not abra.is_file():
        if require:
            raise AssertionError(f"production abra binary not found: {abra}")
        print(f"[SKIP] production CLI scenarios ({abra} not built)")
        return
    with tempfile.TemporaryDirectory(prefix="vapor-prod-") as tmp:
        root = Path(tmp)
        tmp_path = Path(tmp)
        home = root / "home"
        work = root / "work"
        home.mkdir()
        (work / ".git").mkdir(parents=True)
        (work / "notes.txt").write_text("original prod note")
        cfg = home / ".abra"
        cfg.mkdir()
        server = http.server.HTTPServer(("127.0.0.1", 0), MockProvider)
        server.turns = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            (cfg / "providers.toml").write_text(
                "version = 1\nactive = \"fixture\"\n[[provider]]\n"
                "name = \"fixture\"\nwire = \"openai-compat\"\n"
                "default_model = \"example\"\napi_key = \"local-only\"\n"
                f"base_url = \"http://127.0.0.1:{server.server_port}/v1\"\n"
            )
            env = {"HOME": str(home), "PATH": os.environ["PATH"]}
            base = [*runner, str(abra), "--no-plugins"]

            def cli(*args, cwd=work, expect=0):
                proc = run(base + list(args), cwd=cwd, env=env, timeout=20)
                assert (proc.returncode == 0) == (expect == 0), (
                    args,
                    proc.returncode,
                    proc.stderr,
                    proc.stdout,
                )
                return proc

            files = lambda: list((cfg / "sessions").glob("*/*.abra"))
            session = None
            ino = None
            def assert_source_only():
                found = files()
                assert session is not None and found == [session], (found, session)
                assert list(session.parent.iterdir()) == [session], list(session.parent.iterdir())
                assert list((cfg / "sessions").rglob("*.abra")) == [session]
                assert session.stat().st_ino == ino, "session file was replaced instead of updated"

            # Turn 1: tool call + tool result + final answer.
            p1 = cli("-p", "inspect notes")
            assert "ANSWER_" in p1.stdout or "ANSWER_" in p1.stderr or len(server.turns) >= 2
            assert len(files()) == 1, files()
            session = files()[0]
            ino = session.stat().st_ino
            assert_source_only()
            recs = parse_records(session)
            assert any(r[1] == 4 for r in recs) and any(r[1] == 5 for r in recs), recs

            # Fail the append sync after both writes. The model must never be
            # reached and the same file must reopen at its exact old boundary.
            saved, sent = session.read_bytes(), len(server.turns)
            failed = run([sys.executable, str(Path(__file__).resolve()), '--fail-sync',
                          *base, '--continue', '-p', 'must not reach model'], cwd=work, env=env)
            assert failed.returncode and 'could not write session history' in failed.stderr, failed.stderr
            assert session.read_bytes() == saved and len(server.turns) == sent
            assert_source_only()

            # Turn 2: continuation preserves context.
            cli("--continue", "-p", "second turn")
            assert_source_only()
            history = server.turns[-1]
            assert any(m["content"] == "inspect notes" for m in history if isinstance(m.get("content"), str))
            assert any("original prod note" in str(m.get("content", "")) for m in history)
            assert any("second turn" in str(m.get("content", "")) for m in history)

            # Tail garbage after a valid record must be truncated without data loss.
            recs = parse_records(session)
            with session.open("ab") as fh:
                fh.write(b"TORN_TAIL_GARBAGE_0123456789")
            cli("--continue", "-p", "after tail garbage")
            assert_source_only()
            recs2 = parse_records(session)
            assert len(recs2) > len(recs), (len(recs), len(recs2))
            assert any("second turn" in str(m.get("content", "")) for m in server.turns[-1])

            # Uncommitted torn append at EOF (valid-looking partial record, stale header)
            # must recover the full committed prefix and truncate the tail.
            recs = parse_records(session)
            prefix = list(recs)
            next_id = len(recs) + 1
            payload = b"partial-payload"
            fake_hdr = struct.pack(
                "<IBBHIIQIIII",
                0x31524241, 3, 0, 0, next_id, len(recs), 1, 64, 64, 0, 0,
            )
            with session.open("ab") as fh:
                fh.write(fake_hdr + payload[:5])
            cli("--continue", "-p", "after torn record")
            assert_source_only()
            recs3 = parse_records(session)
            assert recs3[: len(prefix)] == prefix, (len(prefix), len(recs3))
            assert len(recs3) > len(prefix), (len(prefix), len(recs3))
            assert any("original prod note" in str(m.get("content", "")) for m in server.turns[-1])
            assert any("after torn record" in str(m.get("content", "")) for m in server.turns[-1])

            # Live-writer flock: continuation must fail cleanly, then succeed after release.
            with session.open("r+b") as lock_fh:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = cli("--continue", "-p", "locked writer", expect=1)
                assert "in use" in locked.stderr.lower() or "lock" in locked.stderr.lower(), locked.stderr
                assert_source_only()
            cli("--continue", "-p", "after unlock")
            assert_source_only()
            assert any("after unlock" in str(m.get("content", "")) for m in server.turns[-1])
            print(
                f"[PASS] {abra.name} production CLI scenarios: fsync EIO, tool records, tail garbage, torn write, "
                f"lock retry ({len(files())} session files)"
            )
        finally:
            server.shutdown()
            server.server_close()
    assert not tmp_path.exists(), "production fixture root was not cleaned"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--x64", default=str(REPO / "build/vapor_harness_x64"))
    ap.add_argument("--a64", default=str(REPO / "build/vapor_harness_a64"))
    ap.add_argument("--qemu", default="qemu-aarch64")
    ap.add_argument("--campaigns", default=",".join(CAMPAIGNS))
    ap.add_argument("--seeds", default=",".join(DEFAULT_SEEDS))
    ap.add_argument("--steps", type=int, default=32)
    ap.add_argument("--deep-steps", default="128,256")
    ap.add_argument("--deep-seed-count", type=int, default=1)
    ap.add_argument("--abra", default=str(REPO / "build/abra_x64"))
    ap.add_argument("--abra-a64")
    ap.add_argument("--require-prod", action="store_true")
    ap.add_argument("--skip-prod", action="store_true")
    args = ap.parse_args()

    campaigns = [c.strip() for c in args.campaigns.split(",") if c.strip()]
    seeds = [s.strip() for s in args.seeds.split(",") if s.strip()]
    deep_steps = [int(s) for s in args.deep_steps.split(",") if s.strip()]
    assert set(campaigns) <= set(CAMPAIGNS), campaigns
    for path in (args.x64, args.a64):
        assert Path(path).is_file(), f"missing harness binary: {path}"

    with tempfile.TemporaryDirectory(prefix='vapor-ownership-') as root:
        marker = Path(root) / 'session.abra'
        marker.write_text('already in use')
        for cmd in ([args.x64], [args.qemu, args.a64]):
            assert run(cmd + ['--workdir', root]).returncode != 0
            assert marker.read_text() == 'already in use'
            nested = Path(root)
            while len(str(nested)) <= 512:
                nested /= 'nested-' * 10
                nested.mkdir(exist_ok=True)
            wd = nested / 'fresh'
            assert run(cmd + ['--workdir', str(wd)]).returncode == 0
            assert not wd.exists()

    check_campaign_matrix(
        args.x64, args.a64, args.qemu, campaigns, seeds, args.steps, deep_steps, args.deep_seed_count
    )
    check_shrink_replay(args.x64, args.a64, args.qemu)
    if not args.skip_prod:
        exercise_production(args.abra, args.require_prod)
        if args.abra_a64:
            exercise_production(args.abra_a64, args.require_prod, [args.qemu])
    print("PASS vapor_prod.py")


if __name__ == "__main__":
    if sys.argv[1:2] == ['--fail-sync']:
        exec_sync_failure(sys.argv[2:])
    main()
