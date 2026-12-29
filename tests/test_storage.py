"""Isolated storage accounting and artifact-GC contract tests."""
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import tempfile
import time

ABRA_HDR_MAGIC = 0x0000003141524241
ABRA_REC_MAGIC = 0x31524241


def write_session(path, payloads, tail=b"", entry_count=None):
    """Write a small ABRA1 journal with optional torn tail/count."""
    now_ms = int(time.time() * 1000)
    count = len(payloads) if entry_count is None else entry_count
    header = struct.pack("<QHHII I QQQQ8s", ABRA_HDR_MAGIC, 1, 0, count,
                         len(payloads) if payloads else 0, 0, now_ms, now_ms, 0, 0, b"project!")
    records = []
    for index, payload in enumerate(payloads, 1):
        prefix = struct.pack("<IBB H II Q II", ABRA_REC_MAGIC, 2, 0, 0, index, index - 1,
                             now_ms, len(payload), len(payload)) + b"\0" * 8
        records.append(prefix + payload)
    path.write_bytes(header + b"".join(records) + tail)
    return len(header + b"".join(records) + tail), sum(map(len, payloads)), 64 + 40 * len(payloads) + len(tail)


def run(command, home, *args, ok=0):
    env = dict(os.environ, HOME=str(home))
    proc = subprocess.run([*command, *args], env=env, text=True, capture_output=True, timeout=10)
    assert proc.returncode == ok, (args, proc.returncode, proc.stdout, proc.stderr)
    return dict(line.split("=", 1) for line in proc.stdout.splitlines())


def owned_name(index, pid=None):
    if pid is None:
        pid = 9_000_000
    return f"bash-{pid}-{index:016x}.log"


def manifest(directory, name, data, pid=9_000_000, born_ns=None, flags=0, extra=""):
    now = time.time_ns() if born_ns is None else born_ns
    path = directory / name
    path.write_bytes(data)
    (directory / f"{name}.manifest").write_text(f"{pid} {now} {len(data)} {flags}{extra}\n")
    return path


def exercise(command):
    with tempfile.TemporaryDirectory(prefix="abra-storage-test-") as tmp:
        home = Path(tmp)
        sessions = home / ".abra" / "sessions" / "project1"
        sessions.mkdir(parents=True)
        total, payload, metadata = write_session(sessions / "first.abra", [b"hello", b"world!"])
        torn_total, torn_payload, torn_meta = write_session(
            sessions / "torn.abra", [b"ok"], tail=b"partial", entry_count=9)
        overrun = bytearray((sessions / "torn.abra").read_bytes())
        # Replace the first record's disk_len at record-header offset 28 with an impossible extent.
        struct.pack_into("<I", overrun, 64 + 28, 0xFFFFFFFF)
        (sessions / "overrun.abra").write_bytes(overrun)
        (sessions / "broken.abra").write_bytes(b"not an abra journal")
        (sessions / "short.abra").write_bytes(b"ABRA")
        (sessions / "note.txt").write_text("user content")

        report = run(command, home, "storage")
        assert report["sessions.count"] == "3", report
        assert report["sessions.bytes"] == str(total + torn_total + len(overrun)), report
        assert report["sessions.payload_bytes"] == str(payload + torn_payload), report
        assert report["sessions.metadata_bytes"] == str(metadata + torn_meta + len(overrun)), report

        artifacts = home / ".abra" / "artifacts"
        artifacts.mkdir(mode=0o700)
        old = time.time_ns() - 10_000_000_000
        keep = manifest(artifacts, owned_name(1), b"old", born_ns=old)
        pinned = manifest(artifacts, owned_name(2), b"pin", born_ns=old, flags=1)
        live = manifest(artifacts, owned_name(3, os.getpid()), b"live", pid=os.getpid(), born_ns=old)
        unique = manifest(artifacts, owned_name(4), b"unique")
        invented = manifest(artifacts, "invented.log", b"invented", born_ns=old)
        pid_mismatch = manifest(artifacts, owned_name(5), b"mismatch", pid=9_000_001, born_ns=old)
        junk = manifest(artifacts, owned_name(6), b"junk", born_ns=old, extra=" trailing")
        bad_flags = manifest(artifacts, owned_name(7), b"flags", born_ns=old, flags=2)
        malformed = artifacts / "bad.manifest"
        malformed.write_text("broken")
        orphan = manifest(artifacts, owned_name(8), b"gone")
        orphan.unlink()
        partial = manifest(artifacts, owned_name(9), b'short')
        Path(f'{partial}.manifest').write_text('9000000 1 5 ')
        unowned = artifacts / owned_name(10)
        unowned.write_text('abc')
        link = manifest(artifacts, owned_name(11), b'abc')
        link.unlink()
        link.symlink_to(unowned)
        artifacts.chmod(0o755)
        run(command, home, 'storage', 'gc', '--max-bytes', '0', ok=1)
        artifacts.chmod(0o700)

        before = {p: p.read_bytes() for p in sessions.iterdir() if p.is_file()}
        plain = run(command, home, "storage", "gc")
        assert plain["artifacts.temporary.count"] == "4", plain
        assert plain["artifacts.removed_bytes"] == "0", plain
        assert keep.exists() and pinned.exists() and live.exists() and unique.exists()
        assert not Path(f"{orphan}.manifest").exists()

        dry = run(command, home, "storage", "gc", "--dry-run", "--older-than", "1", "--max-bytes", "0")
        assert dry["artifacts.temporary.count"] == "4", dry
        assert dry["artifacts.reclaimable_bytes"] == "3", dry
        assert dry["artifacts.removed_bytes"] == "0", dry

        made = run(command, home, "storage", "gc", "--older-than", "1", "--max-bytes", "5")
        assert made["artifacts.removed_bytes"] == "3", made
        budget = run(command, home, "storage", "gc", "--older-than", "1", "--keep-bytes", "0")
        assert budget["artifacts.removed_bytes"] == "0", budget
        assert not keep.exists() and unique.exists()
        assert all(p.exists() for p in [pinned, live, invented, pid_mismatch, junk, bad_flags, malformed])
        assert {p: p.read_bytes() for p in sessions.iterdir() if p.is_file()} == before
        run(command, home, 'storage', 'pin', unique.name)
        assert run(command, home, 'storage', 'gc', '--max-bytes', '0')['artifacts.removed_bytes'] == '0'
        run(command, home, 'storage', 'unpin', unique.name)
        run(command, home, 'storage', 'pin', '../' + pinned.name, ok=64)
        assert run(command, home, 'storage', 'gc', '--max-bytes', '0')['artifacts.removed_bytes'] == '6'
        assert not unique.exists() and pinned.exists()
        assert partial.read_bytes() == b'short' and link.is_symlink() and link.read_text() == 'abc'

        run(command, home, "storage", "gc", "--nonsense", ok=64)
        run(command, home, "storage", "--dry-run", ok=64)
        run(command, home, "storage", "--max-bytes", "0", ok=64)
        run(command, home, "storage", "gc", "--max-bytes", "1", "--keep-bytes", "1", ok=64)
        run(command, home, "storage", "gc", "--older-than", "1", "--older-than", "2", ok=64)


def exercise_server_gc(command):
    with tempfile.TemporaryDirectory(prefix="abra-server-storage-test-") as tmp:
        home = Path(tmp)
        (home / ".abra").mkdir(mode=0o700)
        artifacts = home / ".abra" / "artifacts"
        artifacts.mkdir(mode=0o700)
        sessions = home / ".abra" / "sessions" / "project1"
        sessions.mkdir(parents=True)
        journal = sessions / "first.abra"
        write_session(journal, [b"keep this journal"])
        journal_before = journal.read_bytes(), journal.stat().st_mtime_ns

        now = time.time_ns()
        old = now - 25 * 3600 * 1_000_000_000
        recent = now - 3600 * 1_000_000_000
        reap = manifest(artifacts, owned_name(1), b"reap", born_ns=old)
        keep = manifest(artifacts, owned_name(2), b"recent", born_ns=recent)
        pinned = manifest(artifacts, owned_name(3), b"pinned", born_ns=old, flags=1)
        live = manifest(artifacts, owned_name(4, os.getpid()), b"live", pid=os.getpid(), born_ns=old)
        unowned = artifacts / owned_name(5)
        unowned.write_bytes(b"unowned")
        expected = {p.name: p.read_bytes() for p in artifacts.iterdir() if p != reap and p.name != f"{reap.name}.manifest"}

        proc = subprocess.Popen([*command, "serve", "--token", "local", "--port", "0"],
                               cwd=home, env=dict(os.environ, HOME=str(home)), stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 3
            assert select.select([proc.stderr], [], [], max(0, deadline - time.monotonic()))[0], "server did not bind"
            banner = proc.stderr.readline().strip()
            assert banner.startswith("Abra server listening on http://"), banner
            while (reap.exists() or Path(f"{reap}.manifest").exists()) and time.monotonic() < deadline:
                assert proc.poll() is None, proc.returncode
                time.sleep(0.02)
            assert proc.poll() is None, proc.returncode
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
            proc.stderr.close()

        assert not reap.exists() and not Path(f"{reap}.manifest").exists()
        assert all(p.exists() for p in [keep, pinned, live, unowned])
        assert {p.name: p.read_bytes() for p in artifacts.iterdir()} == expected
        assert (journal.read_bytes(), journal.stat().st_mtime_ns) == journal_before


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: test_storage.py <command...> /path/to/binary")
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    exercise(command)
    exercise_server_gc(command)
    with tempfile.TemporaryDirectory(prefix='abra-real-spill-') as tmp:
        home = Path(tmp)
        wire = json.dumps(dict(jsonrpc='2.0', id=0, method='initialize', params=dict(protocolVersion='2025-06-18'))) + '\n'
        wire += json.dumps(dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(name='bash', arguments=dict(command='seq 1 5000')))) + '\n'
        out = subprocess.run([*command, 'mcp'], input=wire, env={'HOME': tmp, 'PATH': os.environ['PATH']},
                             cwd=tmp, text=True, capture_output=True, timeout=10, check=True)
        artifact, = list((home / '.abra/artifacts').glob('*.log'))
        assert artifact.name in out.stdout and artifact.stat().st_mode & 0o077 == 0
        assert artifact.read_text().endswith('4999\n5000\n')
        run(command, home, 'storage', 'pin', artifact.name)
        run(command, home, 'storage', 'gc', '--max-bytes', '0')
        assert artifact.exists()
        run(command, home, 'storage', 'unpin', artifact.name)
        run(command, home, 'storage', 'gc', '--max-bytes', '0')
        assert not list(artifact.parent.iterdir())
    print("PASS storage accounting and artifact GC:", *command)


if __name__ == "__main__":
    main()
