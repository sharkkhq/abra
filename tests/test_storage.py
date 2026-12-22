"""Isolated storage accounting and artifact-GC contract tests."""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

ABRA_HDR_MAGIC = 0x0000003141524241
ABRA_REC_MAGIC = 0x31524241


def write_session(path, payloads):
    """Write a small valid ABRA1 journal without invoking project code."""
    now_ms = int(time.time() * 1000)
    header = struct.pack("<QHHII I QQQQ8s", ABRA_HDR_MAGIC, 1, 0, len(payloads), len(payloads), 0,
                         now_ms, now_ms, 0, 0, b"project!")
    assert len(header) == 64
    records = []
    for index, payload in enumerate(payloads, 1):
        prefix = struct.pack("<IBB H II Q II", ABRA_REC_MAGIC, 2, 0, 0, index, index - 1,
                             now_ms, len(payload), len(payload))
        # CRC is not inspected by storage accounting; append the remaining fields.
        prefix += b"\0" * 8
        assert len(prefix) == 40
        records.append(prefix + payload)
    path.write_bytes(header + b"".join(records))
    return 64 + sum(40 + len(p) for p in payloads), sum(map(len, payloads)), 64 + 40 * len(payloads)


def run(binary, home, *args, ok=0):
    env = dict(os.environ, HOME=str(home))
    proc = subprocess.run([binary, *args], env=env, text=True, capture_output=True, timeout=10)
    assert proc.returncode == ok, (args, proc.returncode, proc.stdout, proc.stderr)
    return dict(line.split("=", 1) for line in proc.stdout.splitlines())


def manifest(directory, name, data, pid=0, born_ns=None, flags=0):
    now = time.time_ns() if born_ns is None else born_ns
    path = directory / name
    path.write_bytes(data)
    (directory / f"{name}.manifest").write_text(f"{pid} {now} {len(data)} {flags}\n")
    return path


def exercise(binary):
    with tempfile.TemporaryDirectory(prefix="abra-storage-test-") as tmp:
        home = Path(tmp)
        sessions = home / ".abra" / "sessions" / "project1"
        sessions.mkdir(parents=True)
        total, payload, metadata = write_session(sessions / "first.abra", [b"hello", b"world!"])
        write_session(sessions / "broken.abra", [b"x"])
        (sessions / "broken.abra").write_bytes(b"not an abra journal")
        (sessions / "note.txt").write_text("user content")

        report = run(binary, home, "storage")
        assert report["sessions.count"] == "1", report
        assert report["sessions.bytes"] == str(total), report
        assert report["sessions.payload_bytes"] == str(payload), report
        assert report["sessions.metadata_bytes"] == str(metadata), report

        artifacts = home / ".abra" / "artifacts"
        artifacts.mkdir()
        old = time.time_ns() - 10_000_000_000
        keep = manifest(artifacts, "bash-old.log", b"old", born_ns=old)
        pinned = manifest(artifacts, "bash-pin.log", b"pin", born_ns=old, flags=1)
        live = manifest(artifacts, "bash-live.log", b"live", pid=os.getpid(), born_ns=old)
        unique = manifest(artifacts, "unique.bin", b"unique")
        untracked = artifacts / "untracked.log"
        untracked.write_bytes(b"do not touch")
        malformed = artifacts / "bad.manifest"
        malformed.write_text("broken")
        orphan = manifest(artifacts, "orphan.log", b"gone")
        orphan.unlink()

        before = {p: p.read_bytes() for p in sessions.iterdir() if p.is_file()}
        dry = run(binary, home, "storage", "gc", "--dry-run", "--older-than", "1", "--max-bytes", "0")
        # max-bytes=0 means age-only eligibility; live and pinned remain protected.
        assert int(dry["artifacts.temporary.count"]) == 4, dry
        assert int(dry["artifacts.reclaimable_bytes"]) == 3, dry
        assert dry["artifacts.removed_bytes"] == "0", dry
        assert keep.exists() and unique.exists() and pinned.exists() and live.exists()

        made = run(binary, home, "storage", "gc", "--older-than", "1", "--max-bytes", "5")
        assert made["artifacts.mode"] == "1", made
        assert made["artifacts.removed_bytes"] == "3", made
        # A keep-bytes alias must be accepted, but age still protects recent output.
        budget = run(binary, home, "storage", "gc", "--older-than", "1", "--keep-bytes", "0")
        assert budget["artifacts.removed_bytes"] == "0", budget
        assert not keep.exists() and unique.exists()
        assert pinned.exists() and live.exists() and untracked.exists() and malformed.exists()
        assert not Path(f"{orphan}.manifest").exists()
        assert {p: p.read_bytes() for p in sessions.iterdir() if p.is_file()} == before

        run(binary, home, "storage", "gc", "--nonsense", ok=64)
        run(binary, home, "storage", "--dry-run", ok=64)
        run(binary, home, "storage", "--max-bytes", "0", ok=64)
        run(binary, home, "storage", "gc", "--max-bytes", "1", "--keep-bytes", "1", ok=64)
        run(binary, home, "storage", "gc", "--older-than", "1", "--older-than", "2", ok=64)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_storage.py /path/to/storage-test-binary")
    exercise(str(Path(sys.argv[1]).resolve()))
    print("PASS storage accounting and artifact GC")


if __name__ == "__main__":
    main()
