#!/usr/bin/env python3
"""Compile and run the native TUI performance & correctness benchmark suite."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAPPHIRE = Path(os.environ.get("SAPPHIRE", Path.home() / "Sharkk/sapphire/sapphire"))
HYDRO = Path(os.environ.get("HYDRO", Path.home() / "Sharkk/sapphire/hydro"))
SAPPHIRE_STD = Path(os.environ.get("SAPPHIRE_STD", Path.home() / "Sharkk/sapphire/std"))
CHAI_DIR = Path(os.environ.get("CHAI_DIR", Path.home() / "Sharkk/chai"))
QEMU_A64 = os.environ.get("QEMU_A64", "qemu-aarch64")
BUILD_DIR = ROOT / "build"


def run(cmd: list[str], cwd: Path = ROOT) -> None:
    subprocess.run(cmd, cwd=str(cwd), check=True)


def build_bench(arch: str) -> Path:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    hydro_flags = [
        "-t", "portable",
        "-I", str(ROOT),
        "-I", str(ROOT / "abra"),
        "-I", str(ROOT / "src"),
        "-I", str(CHAI_DIR),
        "-S", str(SAPPHIRE_STD),
    ]
    run(["make", "abra/buf.asm", "abra/progress.asm", "abra/shades.asm", "abra/markdown.asm", "abra/tui.asm"])
    mod_asm = BUILD_DIR / "tui_bench_mod.asm"
    run([str(HYDRO), "compile", *hydro_flags, str(ROOT / "bench/tui_bench.hydro"), "-o", str(mod_asm)])
    target = "sysv_x64" if arch == "x64" else "aapcs64"
    out_bin = BUILD_DIR / f"tui_bench_{arch}"
    tmp_bin = BUILD_DIR / f"tui_bench_{arch}.tmp"
    run([str(SAPPHIRE), "build", "--opt", "max", "--target", target, "-o", str(tmp_bin), str(ROOT / "bench/tui_bench.asm")])
    tmp_bin.chmod(0o755)
    tmp_bin.replace(out_bin)
    return out_bin


def populate_fixture_dir(d: Path) -> None:
    names = [
        "café.md",
        "CAFÉ_NOTES.md",
        "日本語.txt",
        "🚀launch.hydro",
        "src_tui.hydro",
        "über_config.toml",
    ] + [f"file_{i:02d}.txt" for i in range(16)]
    for name in names:
        (d / name).write_text("fixture\n", encoding="utf-8")


def execute_bench(binary: Path, arch: str) -> dict[str, dict[str, object]]:
    with tempfile.TemporaryDirectory(prefix="abra-tui-bench-") as tmp:
        fixture = Path(tmp)
        populate_fixture_dir(fixture)
        cmd = [str(binary)] if arch == "x64" else [QEMU_A64, str(binary)]
        proc = subprocess.run(
            cmd,
            cwd=str(fixture),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            sys.stderr.write(proc.stderr)
            raise SystemExit(f"tui_bench_{arch} failed with exit code {proc.returncode}")
        metrics: dict[str, dict[str, object]] = {}
        for line in proc.stderr.splitlines():
            if line.startswith("METRIC "):
                rest = line[len("METRIC "):]
                kv, unit = rest.split(" ", 1)
                name, val = kv.split("=", 1)
                metrics[name] = {"value": int(val), "unit": unit}
        return metrics


def interactive_bench(arch: str) -> dict[str, dict[str, object]]:
    # The integration fixtures provide a real PTY and a loopback-only model.
    sys.path.insert(0, str(ROOT / 'tests'))
    from test_server import Provider
    from test_steering import Terminal

    metrics = {}
    binary = BUILD_DIR / f'abra_{arch}'
    cmd = ([shutil.which(QEMU_A64)] if arch == 'a64' else []) + [str(binary)]
    with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(('127.0.0.1', 0), Provider) as model:
        home = Path(tmp)
        config = home / '.abra'
        config.mkdir()
        (config / 'road.json').write_text('{}')
        (config / 'road.json').chmod(0o600)
        road = home / 'silphroad'
        road.write_text("#!/bin/sh\necho 'Address: 10.10.0.1'\necho 'fixture  10.10.0.2  Direct'\n")
        road.chmod(0o700)
        threading.Thread(target=model.serve_forever, daemon=True).start()
        started = time.perf_counter_ns()
        tty = Terminal([*cmd, '--standalone', '--provider', 'openai', '--api-key', 'fixture',
                        '--base-url', f'http://127.0.0.1:{model.server_port}/v1'], home, path=tmp)

        def elapsed(name, since):
            metrics[name] = {'value': (time.perf_counter_ns() - since) // 1000, 'unit': 'us'}

        def usage():
            proc = Path('/proc') / str(tty.proc.pid)
            ticks = (proc / 'stat').read_text().split()
            rss = (proc / 'statm').read_text().split()[1]
            return int(ticks[13]) + int(ticks[14]), int(rss) * os.sysconf('SC_PAGE_SIZE') // 1024

        try:
            tty.expect(b'\x1b[?25h')
            elapsed('startup_to_cursor', started)
            tty.send(b'benchmark\r')
            tty.expect(b'reply benchmark')
            tty.expect(b'Follow up')
            for name, marker in [('resume', b'Resume conversation'), ('model', b'Select Model'),
                                 ('road', b'Silph Road / Machines')]:
                started = time.perf_counter_ns()
                tty.send(f'/{name}\r'.encode())
                tty.expect(marker)
                tty.expect(b'Esc cancel')
                elapsed(name + '_picker', started)
                tty.send(b'\x03')
                tty.expect(b'Follow up')
            tty.expect(b'\x1b[?25h')
            _, initial_rss = usage()
            for i in range(10):
                tty.send(f'/new sample-{i}\r'.encode())
                tty.expect(f'sample-{i}'.encode())
                tty.expect(b'\x1b[?25h')
            tty.redraw(108)
            ticks, rss = usage()
            metrics['additional_tab_rss'] = {'value': (rss - initial_rss) // 10, 'unit': 'KiB/tab'}
            time.sleep(1)
            metrics['idle_11_tabs'] = {'value': usage()[0] - ticks, 'unit': 'CPU ticks/s'}
            tty.send(b'/quit\r')
            tty.expect(b'\x1b[?1006l')
        finally:
            tty.close()
            model.shutdown()
    return metrics


def main() -> int:
    arches = ["x64"]
    if "--both" in sys.argv and shutil.which(QEMU_A64):
        arches.append("a64")
    run(['make', '-s', 'cli'])
    results: dict[str, dict[str, dict[str, object]]] = {}
    for arch in arches:
        binary = build_bench(arch)
        metrics = execute_bench(binary, arch)
        metrics.update(interactive_bench(arch))
        results[arch] = metrics
        print(f"=== TUI Benchmark ({arch}) ===")
        for name, item in metrics.items():
            print(f"  {name:30s} {item['value']:>8} {item['unit']}")
    if "--json" in sys.argv:
        print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
