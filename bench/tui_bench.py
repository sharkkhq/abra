#!/usr/bin/env python3
"""Compile and run the native TUI performance & correctness benchmark suite."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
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


def main() -> int:
    arches = ["x64"]
    if "--both" in sys.argv and shutil.which(QEMU_A64):
        arches.append("a64")
    results: dict[str, dict[str, dict[str, object]]] = {}
    for arch in arches:
        binary = build_bench(arch)
        metrics = execute_bench(binary, arch)
        results[arch] = metrics
        print(f"=== TUI Benchmark ({arch}) ===")
        for name, item in metrics.items():
            print(f"  {name:30s} {item['value']:>8} {item['unit']}")
    if "--json" in sys.argv:
        print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
