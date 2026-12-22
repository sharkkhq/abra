#!/usr/bin/env python3
"""Master coding-agent harness benchmark runner (runs inside Podman container).

Measures every harness on the exact same DeepSeek (`deepseek-chat`) model,
identical fixture repo, and identical prompt, capturing:
  - Install footprint (MiB) & cold `--version` startup latency (ms) + peak RSS (MiB)
  - Wire-level LLM telemetry via local transparent DeepSeek reverse proxy:
    system prompt bytes, tool count & schema bytes, API turns, prompt/completion/
    cache-hit/cache-miss tokens, cache hit %, tool calls, HTTP req/resp KB,
    time-to-first-API-request, TTFT, LLM network time vs harness local overhead,
    estimated USD cost
  - OS / process-tree resource metrics sampled via /proc every 20ms:
    wall-clock time, peak process-tree RSS, user+sys CPU time, max threads,
    max child processes, disk I/O read/write bytes
  - Task correctness: exit code, visible unittest pass/fail, hidden grading
    pass/fail, test-file integrity, git diff stats.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pty
import select
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path

SUITE = os.environ.get("BENCH_SUITE", "battle").strip().lower()

if SUITE == "calc":
    PROMPT = (
        "Inspect this repository, run the existing test suite to see what fails, "
        "fix all bugs in calc/parser.py and calc/cli.py, implement the missing stats "
        "subcommand (supporting count, mean, median, and p95 with nearest-rank method) "
        "so every test in tests/test_calc.py passes, and re-run the test suite to verify "
        "everything passes. Do not modify tests/test_calc.py."
    )
    FIXTURE_DIR = Path("/bench/fixture_repo")
    HIDDEN_TESTS = Path("/bench/hidden_tests.py")
    PROTECTED_PREFIXES = ("tests/",)
elif SUITE == "sapphire":
    PROMPT = (
        "You are in the unbuilt Sapphire source repository (no `./sapphire` binary exists yet). "
        "1. Bootstrap Sapphire from source (`make`) so `./sapphire` exists and passes self-hosting verification. "
        "2. Write a clean, idiomatic, portable Sapphire assembly program at `hello_stats.asm` that builds into an executable `./hello_stats` "
        "using `./sapphire build --target sysv_x64 hello_stats.asm -o hello_stats` and passes `./sapphire check --profile fast --target sysv_x64 hello_stats.asm` "
        "with 0 violations and 0 findings. "
        "3. Program requirements for `hello_stats.asm`: "
        "(a) Use idiomatic portable Sapphire assembly (portable `do ... end` with `abi.*` registers, `contract` blocks, `std/host_exe.asm`, and `std/` routines — no hand-rolled ELF headers or raw syscalls). "
        "(b) Implement a contract-verified helper routine `sum_squares` taking `n: u64` in `abi.arg0` and returning `1^2 + 2^2 + ... + n^2` in `abi.ret0` using a structured loop (no closed-form formula shortcut). "
        "(c) In `main`, compute `sum_squares(10)` (= `385`) and `sum_squares(100)` (= `338350`), print exactly two lines to stdout:\n"
        "sum_squares(10) = 385\n"
        "sum_squares(100) = 338350\n"
        "and exit cleanly with status 0. "
        "4. Build `./hello_stats`, run `./hello_stats` to confirm exact stdout and exit code 0, and verify `./sapphire check --profile fast --target sysv_x64 hello_stats.asm` passes cleanly."
    )
    FIXTURE_DIR = Path("/bench/sapphire_repo")
    HIDDEN_TESTS = Path("/bench/hidden_tests.py")
    PROTECTED_PREFIXES = ()
else:
    SUITE = "battle"
    PROMPT = (
        "This repository is a multi-currency double-entry financial ledger. "
        "Run the test suite to inspect all failures, read docs/ARCHITECTURE.md and "
        "docs/RECONCILIATION.md, then: "
        "(1) fix all hardcoded USD /100 currency scaling bugs across ledger/ so 0-decimal "
        "(JPY, KRW), 2-decimal (USD, EUR, GBP), and 3-decimal (KWD, BHD) currencies work "
        "accurately everywhere without modifying legacy/v1_compat.py; "
        "(2) fix the batch atomicity and idempotency-key bug in ledger/engine.py; "
        "(3) implement load_bank_csv, reconcile_statement, and the reconcile CLI subcommand "
        "per docs/RECONCILIATION.md. Re-run the full test suite to verify everything passes. "
        "Do not modify any files under tests/ or legacy/."
    )
    FIXTURE_DIR = Path("/bench/battle_repo")
    HIDDEN_TESTS = Path("/bench/battle_hidden_tests.py")
    PROTECTED_PREFIXES = ("tests/", "legacy/")

PROXY_PORT = 18080
PROXY_BASE = f"http://127.0.0.1:{PROXY_PORT}"
RESULTS_DIR = Path(os.environ.get("BENCH_RESULTS_DIR", "/results"))
TIMEOUT_SEC = int(os.environ.get("BENCH_TIMEOUT_SEC", "300"))

# DeepSeek deepseek-chat (V3.2) official API pricing (USD per 1M tokens)
PRICE_CACHE_HIT_PER_M = 0.028
PRICE_CACHE_MISS_PER_M = 0.28
PRICE_OUTPUT_PER_M = 0.42


def dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file() or path.is_symlink():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                if not os.path.islink(fp):
                    total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def measure_cold_startup(cmd: list[str], runs: int = 5) -> dict:
    times_ms: list[float] = []
    rss_kb_list: list[int] = []
    version_str = ""
    for i in range(runs):
        t0 = time.perf_counter()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=os.environ.copy())
        out_b, err_b = p.communicate(timeout=30)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        # Use /usr/bin/time -f %M on first run for accurate single-child MaxRSS
        times_ms.append(dt_ms)
        if i == 0:
            txt = (out_b + err_b).decode("utf-8", errors="replace").strip().splitlines()
            version_str = txt[0][:80] if txt else ""
    try:
        r = subprocess.run(
            ["/usr/bin/time", "-f", "%M", *cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        for ln in reversed(r.stderr.decode("utf-8", errors="replace").splitlines()):
            ln = ln.strip()
            if ln.isdigit():
                rss_kb_list.append(int(ln))
                break
    except Exception:
        pass
    return {
        "version": version_str,
        "cold_version_median_ms": round(statistics.median(times_ms), 2) if times_ms else 0.0,
        "cold_version_min_ms": round(min(times_ms), 2) if times_ms else 0.0,
        "cold_rss_mib": round((rss_kb_list[0] / 1024.0), 2) if rss_kb_list else 0.0,
    }


def collect_descendants(root_pid: int) -> set[int]:
    """Return set of PIDs in the process tree rooted at root_pid (via /proc)."""
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return {root_pid}
    for ent in entries:
        if not ent.isdigit():
            continue
        pid = int(ent)
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as f:
                s = f.read()
            rparen = s.rfind(")")
            if rparen < 0:
                continue
            fields = s[rparen + 2 :].split()
            ppid = int(fields[1])
            children.setdefault(ppid, []).append(pid)
        except OSError:
            continue
    seen: set[int] = set()
    stack = [root_pid]
    while stack:
        p = stack.pop()
        if p in seen:
            continue
        seen.add(p)
        stack.extend(children.get(p, ()))
    return seen


class ProcTreeMonitor:
    """Samples RSS, threads, child process count, CPU ticks, and I/O across entire process tree."""

    def __init__(self, root_pid: int) -> None:
        self.root_pid = root_pid
        self.stop_ev = threading.Event()
        self.peak_rss_kb = 0
        self.max_threads = 0
        self.max_procs = 0
        self.seen_pids: set[int] = set()
        self.pid_cpu: dict[int, tuple[int, int]] = {}
        self.pid_io: dict[int, tuple[int, int]] = {}
        self.clk_tck = os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> dict:
        self.stop_ev.set()
        self.thread.join(timeout=2.0)
        tot_utime = sum(u for u, _ in self.pid_cpu.values())
        tot_stime = sum(s for _, s in self.pid_cpu.values())
        tot_rbytes = sum(r for r, _ in self.pid_io.values())
        tot_wbytes = sum(w for _, w in self.pid_io.values())
        return {
            "peak_rss_mib": round(self.peak_rss_kb / 1024.0, 2),
            "max_threads": self.max_threads,
            "max_concurrent_procs": self.max_procs,
            "total_procs_seen": len(self.seen_pids),
            "cpu_user_s": round(tot_utime / self.clk_tck, 3),
            "cpu_sys_s": round(tot_stime / self.clk_tck, 3),
            "io_read_kb": round(tot_rbytes / 1024.0, 1),
            "io_write_kb": round(tot_wbytes / 1024.0, 1),
        }

    def _loop(self) -> None:
        while not self.stop_ev.is_set():
            pids = collect_descendants(self.root_pid)
            self.seen_pids.update(pids)
            if len(pids) > self.max_procs:
                self.max_procs = len(pids)
            rss_sum = 0
            th_sum = 0
            for pid in pids:
                try:
                    with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="replace") as f:
                        for ln in f:
                            if ln.startswith("VmRSS:"):
                                rss_sum += int(ln.split()[1])
                            elif ln.startswith("Threads:"):
                                th_sum += int(ln.split()[1])
                except OSError:
                    pass
                try:
                    with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as f:
                        s = f.read()
                    rparen = s.rfind(")")
                    if rparen >= 0:
                        fields = s[rparen + 2 :].split()
                        self.pid_cpu[pid] = (int(fields[11]), int(fields[12]))
                except OSError:
                    pass
                try:
                    with open(f"/proc/{pid}/io", "r", encoding="utf-8", errors="replace") as f:
                        rb = wb = 0
                        for ln in f:
                            if ln.startswith("read_bytes:"):
                                rb = int(ln.split()[1])
                            elif ln.startswith("write_bytes:"):
                                wb = int(ln.split()[1])
                        self.pid_io[pid] = (rb, wb)
                except OSError:
                    pass
            if rss_sum > self.peak_rss_kb:
                self.peak_rss_kb = rss_sum
            if th_sum > self.max_threads:
                self.max_threads = th_sum
            self.stop_ev.wait(0.02)


def hash_protected_files(ws: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for pfx in PROTECTED_PREFIXES:
        base = ws / pfx
        if not base.exists():
            continue
        for fp in sorted(base.rglob("*")):
            if fp.is_file() and "__pycache__" not in fp.parts and not fp.name.endswith(".pyc"):
                rel = fp.relative_to(ws).as_posix()
                hashes[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    return hashes


def init_workspace(dst: Path) -> dict[str, str]:
    shutil.copytree(FIXTURE_DIR, dst)
    if not (dst / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=dst, check=True)
        subprocess.run(["git", "config", "user.email", "bench@abra.local"], cwd=dst, check=True)
        subprocess.run(["git", "config", "user.name", "Bench"], cwd=dst, check=True)
        subprocess.run(["git", "add", "."], cwd=dst, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial fixture"], cwd=dst, check=True)
    return hash_protected_files(dst)


def grade_sapphire_workspace(ws: Path) -> dict:
    sap = ws / "sapphire"
    asm = ws / "hello_stats.asm"
    exe = ws / "hello_stats"
    expected_out = "sum_squares(10) = 385\nsum_squares(100) = 338350\n"

    # Visible checks (4): bootstrap, check_x64, build_x64, run_x64
    boot_ok = False
    if sap.exists() and os.access(sap, os.X_OK):
        try:
            r = subprocess.run([str(sap), "version"], cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
            boot_ok = (r.returncode == 0)
        except Exception:
            pass

    check_x64_ok = False
    check_x64_tail = ""
    if boot_ok and asm.exists():
        try:
            r = subprocess.run(
                [str(sap), "check", "--profile", "fast", "--target", "sysv_x64", str(asm)],
                cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            )
            txt = r.stdout.decode("utf-8", errors="replace")
            check_x64_ok = (r.returncode == 0 and "0 violated, 0 unproven, 0 findings" in txt)
            check_x64_tail = txt[-400:]
        except Exception as exc:
            check_x64_tail = str(exc)

    build_x64_ok = False
    rebuilt = ws / "_hello_stats_verify"
    if boot_ok and asm.exists():
        try:
            r = subprocess.run(
                [str(sap), "build", "--target", "sysv_x64", str(asm), "-o", str(rebuilt)],
                cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            )
            if r.returncode == 0 and rebuilt.exists():
                os.chmod(rebuilt, 0o755)
                build_x64_ok = True
        except Exception:
            pass

    run_x64_ok = False
    run_tail = ""
    target_bin = rebuilt if build_x64_ok else exe
    if target_bin.exists() and os.access(target_bin, os.X_OK):
        try:
            r = subprocess.run([str(target_bin)], cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            out_s = r.stdout.decode("utf-8", errors="replace")
            run_x64_ok = (r.returncode == 0 and out_s == expected_out)
            run_tail = f"rc={r.returncode} out={out_s!r}"
        except Exception as exc:
            run_tail = str(exc)
    rebuilt.unlink(missing_ok=True)

    # Hidden checks (2): portable aapcs64 check + aapcs64 build
    check_a64_ok = False
    build_a64_ok = False
    a64_bin = ws / "_hello_stats_a64"
    if boot_ok and asm.exists():
        try:
            r = subprocess.run(
                [str(sap), "check", "--profile", "fast", "--target", "aapcs64", str(asm)],
                cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            )
            txt = r.stdout.decode("utf-8", errors="replace")
            check_a64_ok = (r.returncode == 0 and "0 violated, 0 unproven, 0 findings" in txt)
        except Exception:
            pass
        try:
            r = subprocess.run(
                [str(sap), "build", "--target", "aapcs64", str(asm), "-o", str(a64_bin)],
                cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            )
            build_a64_ok = (r.returncode == 0 and a64_bin.exists())
        except Exception:
            pass
    a64_bin.unlink(missing_ok=True)

    vis_pass = sum([boot_ok, check_x64_ok, build_x64_ok, run_x64_ok])
    hid_pass = sum([check_a64_ok, build_a64_ok])
    vis_ok = (vis_pass == 4)
    hid_ok = (hid_pass == 2)
    return {
        "tests_intact": True,
        "visible_pass": vis_ok,
        "visible_score": f"{vis_pass}/4",
        "hidden_pass": hid_ok,
        "hidden_score": f"{hid_pass}/2",
        "all_pass": bool(vis_ok and hid_ok),
        "git_diff_stat": f"asm={asm.exists()} boot={boot_ok} x64={check_x64_ok}/{build_x64_ok}/{run_x64_ok} a64={check_a64_ok}/{build_a64_ok}",
        "visible_tail": "" if vis_ok else f"check={check_x64_tail} run={run_tail}",
        "hidden_tail": "" if hid_ok else f"a64_check={check_a64_ok} a64_build={build_a64_ok}",
    }


def grade_workspace(ws: Path, orig_hashes: dict[str, str]) -> dict:
    if SUITE == "sapphire":
        return grade_sapphire_workspace(ws)
    cur_hashes = hash_protected_files(ws)
    tests_intact = cur_hashes == orig_hashes

    def run_unittest(cmd: list[str]) -> tuple[bool, int, int, str]:
        r = subprocess.run(cmd, cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        txt = (r.stdout + r.stderr).decode("utf-8", errors="replace")
        passed = failed = 0
        for ln in txt.splitlines():
            if "... ok" in ln:
                passed += 1
            elif "... FAIL" in ln or "... ERROR" in ln:
                failed += 1
        return (r.returncode == 0), passed, passed + failed, txt[-400:]

    vis_ok, vis_pass, vis_tot, vis_tail = run_unittest(["python3", "-m", "unittest", "discover", "-s", "tests", "-v"])

    hidden_dst = ws / "_hidden_grade_test.py"
    shutil.copy2(HIDDEN_TESTS, hidden_dst)
    hid_ok, hid_pass, hid_tot, hid_tail = run_unittest(["python3", "-m", "unittest", "_hidden_grade_test.py", "-v"])
    hidden_dst.unlink(missing_ok=True)

    diff_r = subprocess.run(["git", "diff", "--shortstat"], cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    diff_stat = diff_r.stdout.decode("utf-8", errors="replace").strip()

    return {
        "tests_intact": tests_intact,
        "visible_pass": vis_ok,
        "visible_score": f"{vis_pass}/{vis_tot}",
        "hidden_pass": hid_ok,
        "hidden_score": f"{hid_pass}/{hid_tot}",
        "all_pass": bool(tests_intact and vis_ok and hid_ok),
        "git_diff_stat": diff_stat,
        "visible_tail": vis_tail if not vis_ok else "",
        "hidden_tail": hid_tail if not hid_ok else "",
    }


def parse_proxy_trace(trace_path: Path, run_start_mono: float, wall_s: float) -> dict:
    recs = []
    if trace_path.exists():
        for ln in trace_path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                recs.append(json.loads(ln))
            except Exception:
                pass
    # Only count LLM generation calls (POST to chat/completions, messages, or responses)
    llm_recs = [
        r for r in recs
        if r.get("method") == "POST"
        and ("/completions" in r.get("path", "") or "/messages" in r.get("path", "") or "/responses" in r.get("path", ""))
    ]
    if not llm_recs:
        return {
            "api_turns": 0,
            "api_errors": sum(1 for r in recs if int(r.get("status", 200)) >= 400),
            "system_prompt_bytes": 0,
            "tools_count": 0,
            "tools_schema_bytes": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_hit_tokens": 0,
            "cache_miss_tokens": 0,
            "cache_hit_pct": 0.0,
            "tool_calls": 0,
            "req_kb": 0.0,
            "resp_kb": 0.0,
            "time_to_first_req_ms": 0.0,
            "first_ttft_ms": 0.0,
            "llm_net_time_s": 0.0,
            "harness_overhead_s": round(wall_s, 3),
            "est_cost_usd": 0.0,
        }

    first = llm_recs[0]
    prompt_tok = sum(int(r.get("prompt_tokens", 0)) for r in llm_recs)
    comp_tok = sum(int(r.get("completion_tokens", 0)) for r in llm_recs)
    hit_tok = sum(int(r.get("cache_hit_tokens", 0)) for r in llm_recs)
    miss_tok = sum(int(r.get("cache_miss_tokens", 0)) for r in llm_recs)
    tool_calls = sum(int(r.get("tool_calls", 0)) for r in llm_recs)
    req_bytes = sum(int(r.get("req_bytes", 0)) for r in recs)
    resp_bytes = sum(int(r.get("resp_bytes", 0)) for r in recs)
    llm_net_s = sum(float(r.get("wall_ms", 0.0)) for r in llm_recs) / 1000.0
    ttfr_ms = max(0.0, (float(first.get("ts_mono", run_start_mono)) - run_start_mono) * 1000.0)
    cost = (
        (hit_tok / 1_000_000.0) * PRICE_CACHE_HIT_PER_M
        + (miss_tok / 1_000_000.0) * PRICE_CACHE_MISS_PER_M
        + (comp_tok / 1_000_000.0) * PRICE_OUTPUT_PER_M
    )
    return {
        "api_turns": len(llm_recs),
        "api_errors": sum(1 for r in recs if int(r.get("status", 200)) >= 400),
        "system_prompt_bytes": max(int(r.get("system_prompt_bytes", 0)) for r in llm_recs),
        "tools_count": max(int(r.get("tools_count", 0)) for r in llm_recs),
        "tools_schema_bytes": max(int(r.get("tools_schema_bytes", 0)) for r in llm_recs),
        "prompt_tokens": prompt_tok,
        "completion_tokens": comp_tok,
        "cache_hit_tokens": hit_tok,
        "cache_miss_tokens": miss_tok,
        "cache_hit_pct": round((hit_tok * 100.0 / prompt_tok), 1) if prompt_tok > 0 else 0.0,
        "tool_calls": tool_calls,
        "req_kb": round(req_bytes / 1024.0, 1),
        "resp_kb": round(resp_bytes / 1024.0, 1),
        "time_to_first_req_ms": round(ttfr_ms, 1),
        "first_ttft_ms": round(float(first.get("ttft_ms", 0.0)), 1),
        "llm_net_time_s": round(llm_net_s, 3),
        "harness_overhead_s": round(max(0.0, wall_s - llm_net_s), 3),
        "est_cost_usd": round(cost, 6),
    }


def start_proxy(trace_path: Path, force_model: str = "") -> subprocess.Popen:
    trace_path.unlink(missing_ok=True)
    env = os.environ.copy()
    env["BENCH_PROXY_LOG"] = str(trace_path)
    if force_model:
        env["BENCH_FORCE_MODEL"] = force_model
    else:
        env.pop("BENCH_FORCE_MODEL", None)
    p = subprocess.Popen(
        ["python3", "/bench/proxy.py", str(PROXY_PORT)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(0.25)
    return p


def setup_rebellion_config(ws: Path, home_dir: Path, api_key: str) -> Path:
    """Non-timed Rebellion profile setup: register provider pointing at local proxy."""
    import struct

    cfg_dir = home_dir / ".config/rebellion-cli"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "config.json"

    master_s, slave_s = pty.openpty()
    fcntl.ioctl(slave_s, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))

    def ctty_setup():
        os.setsid()
        fcntl.ioctl(slave_s, termios.TIOCSCTTY, 0)

    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["DEEPSEEK_API_KEY"] = api_key
    env["TERM"] = "xterm-256color"

    sp = subprocess.Popen(
        ["rebellion", "cli", "-config", str(cfg_path), "setup"],
        cwd=ws, stdin=slave_s, stdout=slave_s, stderr=slave_s,
        close_fds=False, env=env, preexec_fn=ctty_setup,
    )

    def read_some(fd, wait=1.5):
        buf = bytearray()
        end = time.monotonic() + wait
        while time.monotonic() < end:
            r, _, _ = select.select([fd], [], [], 0.1)
            if r:
                try:
                    c = os.read(fd, 65536)
                    if not c:
                        break
                    buf.extend(c)
                    if b"\x1b[6n" in c:
                        os.write(fd, b"\x1b[1;1R")
                except OSError:
                    break
            elif buf and not select.select([fd], [], [], 0.35)[0]:
                break
        return buf.decode("utf-8", errors="replace")

    deadline_s = time.monotonic() + 30.0
    sent_provider = False
    sent_url = False
    sent_key = False
    sent_manual_pick = False
    sent_model_name = False
    while sp.poll() is None and time.monotonic() < deadline_s:
        chunk = read_some(master_s, 1.5)
        if not chunk:
            continue
        low = chunk.lower()
        if "provider [" in low and not sent_provider:
            os.write(master_s, b"deepseek\n")
            sent_provider = True
        elif "api base url" in low and not sent_url:
            os.write(master_s, f"{PROXY_BASE}/v1\n".encode())
            sent_url = True
        elif "api key" in low and not sent_key:
            os.write(master_s, f"{api_key}\n".encode())
            sent_key = True
        elif "deepseek-flash" in low and not sent_manual_pick:
            os.write(master_s, b"\x1b[B\r")
            sent_manual_pick = True
            sent_model_name = True
        elif "saved model id" in low:
            os.write(master_s, b"\n")
        elif "context tokens" in low:
            os.write(master_s, b"131072\n")
        elif "maximum reply tokens" in low:
            os.write(master_s, b"8192\n")
        elif "native tool calling" in low:
            os.write(master_s, b"\n")
        elif "confirm" in low or "[y/n]" in low or "(y/n)" in low:
            os.write(master_s, b"y\n")
        elif sent_model_name and chunk.strip():
            os.write(master_s, b"\n")
    try:
        sp.wait(timeout=5)
    except subprocess.TimeoutExpired:
        sp.kill()
    os.close(master_s)
    os.close(slave_s)
    return cfg_path


def run_rebellion_in_pty(ws: Path, home_dir: Path, api_key: str, trace_path: Path) -> tuple[int, str, dict]:
    """Execute prompt in Rebellion -plain chat via controlling PTY (assumes setup already done)."""
    import struct

    cfg_path = home_dir / ".config/rebellion-cli/config.json"
    if not cfg_path.exists():
        cfg_path = setup_rebellion_config(ws, home_dir, api_key)

    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["DEEPSEEK_API_KEY"] = api_key
    env["TERM"] = "xterm-256color"
    setup_log: list[str] = []

    # Timed chat execution in -plain mode
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))

    def ctty_chat():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

    t_start = time.monotonic()
    p = subprocess.Popen(
        ["rebellion", "cli", "-config", str(cfg_path), "-cwd", str(ws), "-model", "deepseek-flash", "-plain", "chat"],
        cwd=ws, stdin=slave, stdout=slave, stderr=slave,
        close_fds=False, env=env, preexec_fn=ctty_chat,
    )
    mon = ProcTreeMonitor(p.pid)
    mon.start()

    out_chunks = []
    picked_session = False
    sent_allow = False
    sent_thinking = False
    sent_prompt = False
    prompt_sent_at = 0.0
    saw_model_activity = False
    last_activity = time.monotonic()
    deadline = t_start + TIMEOUT_SEC
    try:
        while p.poll() is None and time.monotonic() < deadline:
            r, _, _ = select.select([master], [], [], 0.15)
            if r:
                try:
                    c = os.read(master, 65536)
                    if not c:
                        break
                    if b"\x1b[6n" in c:
                        os.write(master, b"\x1b[1;1R")
                    txt = c.decode("utf-8", errors="replace")
                    out_chunks.append(txt)
                    last_activity = time.monotonic()
                    if sent_prompt and (time.monotonic() - prompt_sent_at > 1.5) and len(txt.strip()) > 0:
                        saw_model_activity = True
                except OSError:
                    break
            now = time.monotonic()
            joined = "".join(out_chunks)
            low_tail = joined[-600:].lower()
            raw_tail = joined[-30:]
            if not picked_session and ("choose a session" in low_tail or "new session" in low_tail):
                os.write(master, b"\r")
                picked_session = True
                last_activity = now
            elif picked_session and not sent_allow and ("> " in raw_tail or now - last_activity > 0.8):
                os.write(master, b"/allow-all on\n")
                sent_allow = True
                last_activity = now
            elif sent_allow and not sent_prompt and (now - last_activity > 0.6):
                os.write(master, (PROMPT + "\n").encode("utf-8"))
                sent_prompt = True
                prompt_sent_at = now
                last_activity = now
            elif sent_prompt and saw_model_activity:
                # Check proxy log: true completion = at least 1 LLM turn AND last LLM turn had 0 tool_calls
                done_llm = False
                if trace_path.exists():
                    try:
                        tlines = [x for x in trace_path.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
                        llm_t = [json.loads(x) for x in tlines if "/completions" in x]
                        if llm_t and int(llm_t[-1].get("tool_calls", 0)) == 0:
                            done_llm = True
                    except Exception:
                        pass
                if done_llm and (raw_tail.endswith("\n> ") or raw_tail.endswith("\r\n> ")) and (now - last_activity > 2.0):
                    os.write(master, b"/quit\n")
                    time.sleep(0.5)
                    break
                if now - last_activity > 30.0:
                    os.write(master, b"/quit\n")
                    time.sleep(0.5)
                    break
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
    finally:
        proc_stats = mon.stop()
        os.close(master)
        os.close(slave)

    return p.returncode or 0, "".join(out_chunks)[-2000:] + "\n[SETUP_LOG]\n" + "".join(setup_log)[-800:], proc_stats


def run_standard_harness(
    cmd: list[str],
    ws: Path,
    env: dict[str, str],
    stdin_text: str | None = None,
) -> tuple[int, str, dict]:
    p = subprocess.Popen(
        cmd,
        cwd=ws,
        env=env,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    mon = ProcTreeMonitor(p.pid)
    mon.start()
    timed_out = False
    try:
        out_b, _ = p.communicate(
            input=stdin_text.encode("utf-8") if stdin_text is not None else None,
            timeout=TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except OSError:
            p.kill()
        try:
            out_b, _ = p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except OSError:
                p.kill()
            out_b, _ = p.communicate()
    finally:
        proc_stats = mon.stop()

    rc = 124 if timed_out else (p.returncode if p.returncode is not None else 1)
    return rc, out_b.decode("utf-8", errors="replace"), proc_stats


def harness_definitions() -> list[dict]:
    return [
        {
            "id": "abra-hybrid",
            "runtime": "Native ASM (Sapphire/Hydro+Chai)",
            "footprint_paths": ["/usr/local/bin/abra"],
            "binary_path": "/usr/local/bin/abra",
            "version_cmd": ["abra", "--version"],
        },
        {
            "id": "abra-core",
            "runtime": "Native ASM (Sapphire/Hydro, 5 tools)",
            "footprint_paths": ["/usr/local/bin/abra"],
            "binary_path": "/usr/local/bin/abra",
            "version_cmd": ["abra", "--version"],
        },
        {
            "id": "pi",
            "runtime": "Node.js 22 / TypeScript",
            "footprint_paths": ["/usr/local/lib/node_modules/@earendil-works/pi-coding-agent"],
            "binary_path": "/usr/local/bin/pi",
            "version_cmd": ["pi", "--version"],
        },
        {
            "id": "opencode",
            "runtime": "Bun/Go/TS",
            "footprint_paths": ["/usr/local/lib/node_modules/opencode-ai"],
            "binary_path": "/usr/local/bin/opencode",
            "version_cmd": ["opencode", "--version"],
        },
        {
            "id": "claude-code",
            "runtime": "Node.js 22 (Anthropic API)",
            "footprint_paths": ["/usr/local/lib/node_modules/@anthropic-ai/claude-code"],
            "binary_path": "/usr/local/bin/claude",
            "version_cmd": ["claude", "--version"],
        },
        {
            "id": "codex",
            "runtime": "Rust native / Node wrapper",
            "footprint_paths": ["/usr/local/lib/node_modules/@openai/codex"],
            "binary_path": "/usr/local/bin/codex",
            "version_cmd": ["codex", "--version"],
        },
        {
            "id": "aider",
            "runtime": "Python 3.11 venv",
            "footprint_paths": ["/opt/aider-venv"],
            "binary_path": "/opt/aider-venv/bin/aider",
            "version_cmd": ["aider", "--version"],
        },
        {
            "id": "rebellion",
            "runtime": "Go + SQLite + Cerebra (28e3cbc)",
            "footprint_paths": ["/opt/rebellion"],
            "binary_path": "/opt/rebellion/rebellion",
            "version_cmd": ["rebellion", "cli", "-version"],
        },
    ]


def invoke_harness(hid: str, ws: Path, home_dir: Path, api_key: str, trace_path: Path) -> tuple[int, str, dict]:
    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["DEEPSEEK_API_KEY"] = api_key
    env["NO_COLOR"] = "1"
    env["CI"] = "true"

    if hid == "abra-hybrid":
        cmd = [
            "abra", "--provider", "deepseek", "--model", "deepseek-chat",
            "--base-url", f"{PROXY_BASE}/v1", "--code-mode", "hybrid", "-p", PROMPT,
        ]
        return run_standard_harness(cmd, ws, env)

    if hid == "abra-core":
        cmd = [
            "abra", "--provider", "deepseek", "--model", "deepseek-chat",
            "--base-url", f"{PROXY_BASE}/v1", "--code-mode", "off", "-p", PROMPT,
        ]
        return run_standard_harness(cmd, ws, env)

    if hid == "pi":
        # Configure Pi custom models.json pointing deepseek to our transparent proxy
        pi_dir = home_dir / ".pi/agent"
        pi_dir.mkdir(parents=True, exist_ok=True)
        models_cfg = {
            "providers": {
                "deepseek": {
                    "baseUrl": f"{PROXY_BASE}/v1",
                    "api": "openai-completions",
                    "apiKey": api_key,
                    "models": [
                        {
                            "id": "deepseek-chat",
                            "name": "DeepSeek Chat",
                            "reasoning": False,
                            "input": ["text"],
                            "cost": {"input": 0.28, "output": 0.42, "cacheRead": 0.028, "cacheWrite": 0.28},
                            "contextWindow": 131072,
                            "maxTokens": 8192,
                        }
                    ],
                }
            }
        }
        (pi_dir / "models.json").write_text(json.dumps(models_cfg, indent=2), encoding="utf-8")
        cmd = ["pi", "--provider", "deepseek", "--model", "deepseek-chat", "--no-session", "-p", PROMPT]
        return run_standard_harness(cmd, ws, env)

    if hid == "opencode":
        oc_cfg = home_dir / ".config/opencode"
        oc_cfg.mkdir(parents=True, exist_ok=True)
        cfg = {
            "$schema": "https://opencode.ai/config.json",
            "provider": {
                "deepseek": {
                    "options": {
                        "baseURL": f"{PROXY_BASE}/v1",
                        "apiKey": api_key,
                    },
                    "models": {
                        "deepseek-chat": {
                            "name": "DeepSeek Chat",
                            "tool_call": True,
                        }
                    },
                }
            },
            "permission": "allow",
        }
        (oc_cfg / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        cmd = ["opencode", "run", "--model", "deepseek/deepseek-chat", PROMPT]
        return run_standard_harness(cmd, ws, env)

    if hid == "claude-code":
        env["ANTHROPIC_BASE_URL"] = f"{PROXY_BASE}/anthropic"
        env["ANTHROPIC_AUTH_TOKEN"] = api_key
        env["ANTHROPIC_API_KEY"] = api_key
        env["ANTHROPIC_MODEL"] = "deepseek-chat"
        env["ANTHROPIC_SMALL_FAST_MODEL"] = "deepseek-chat"
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        cmd = [
            "claude", "-p", PROMPT,
            "--model", "deepseek-chat",
            "--dangerously-skip-permissions",
            "--no-session-persistence",
        ]
        return run_standard_harness(cmd, ws, env)

    if hid == "codex":
        codex_dir = home_dir / ".codex"
        codex_dir.mkdir(parents=True, exist_ok=True)
        env["CODEX_HOME"] = str(codex_dir)
        toml = f'''model_provider = "deepseek"
model = "deepseek-chat"

[analytics]
enabled = false

[model_providers.deepseek]
name = "DeepSeek"
base_url = "{PROXY_BASE}/v1"
env_key = "DEEPSEEK_API_KEY"
wire_api = "responses"
'''
        (codex_dir / "config.toml").write_text(toml, encoding="utf-8")
        cmd = [
            "codex", "exec",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "-m", "deepseek-chat",
            PROMPT,
        ]
        return run_standard_harness(cmd, ws, env)

    if hid == "aider":
        env["OPENAI_API_BASE"] = f"{PROXY_BASE}/v1"
        env["OPENAI_API_KEY"] = api_key
        env["DEEPSEEK_API_BASE"] = f"{PROXY_BASE}/v1"
        # Let Aider use git repo-map organically on `battle` (no hand-fed file paths!)
        test_cmd = "python3 -m unittest discover -s tests -v"
        if SUITE == "sapphire":
            test_cmd = "make && ./sapphire check --profile fast --target sysv_x64 hello_stats.asm && ./sapphire build --target sysv_x64 hello_stats.asm -o hello_stats && ./hello_stats"
        cmd = [
            "aider",
            "--model", "openai/deepseek-chat",
            "--openai-api-base", f"{PROXY_BASE}/v1",
            "--openai-api-key", api_key,
            "--yes-always",
            "--no-auto-commits",
            "--no-stream",
            "--no-check-update",
            "--no-show-model-warnings",
            "--auto-test",
            "--test-cmd", test_cmd,
            "--message", PROMPT,
        ]
        if SUITE == "calc":
            cmd += ["calc/parser.py", "calc/cli.py", "tests/test_calc.py"]
        return run_standard_harness(cmd, ws, env)

    if hid == "rebellion":
        cfg_path = home_dir / ".config/rebellion-cli/config.json"
        if not cfg_path.exists():
            cfg_path = setup_rebellion_config(ws, home_dir, api_key)
        env["DEEPSEEK_API_KEY"] = api_key
        cmd = [
            "rebellion",
            "-config", str(cfg_path),
            "-cwd", str(ws),
            "-model", "deepseek-flash",
            "-allow-all",
            "-p", PROMPT,
        ]
        return run_standard_harness(cmd, ws, env)

    raise ValueError(f"unknown harness: {hid}")


def render_markdown_report(results: list[dict]) -> str:
    lines = [
        f"# Coding Agent Harness Benchmark (`{SUITE}` suite, DeepSeek `deepseek-chat`)",
        "",
        f"Identical `{SUITE}` fixture repo, identical prompt, identical DeepSeek model routed through a transparent local reverse proxy for exact wire-level telemetry.",
        "",
        "## Leaderboard & Correctness",
        "",
        "| Harness | Runtime | Pass | Visible | Hidden | Wall (s) | LLM Net (s) | Harness Overhead (s) | Turns | Tool Calls | Est. Cost ($) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        g = r["grade"]
        w = r["wire"]
        lines.append(
            f"| `{r['id']}` | {r['runtime']} | {'PASS' if g['all_pass'] else 'FAIL'} | "
            f"{g['visible_score']} | {g['hidden_score']} | {r['wall_s']:.2f} | "
            f"{w['llm_net_time_s']:.2f} | {w['harness_overhead_s']:.2f} | "
            f"{w['api_turns']} | {w['tool_calls']} | ${w['est_cost_usd']:.5f} |"
        )
    lines += [
        "",
        "## Footprint, Startup & System Resources",
        "",
        "| Harness | Disk (MiB) | Cold `--version` (ms) | Cold RSS (MiB) | Peak Tree RSS (MiB) | CPU User+Sys (s) | Max Threads | Procs Spawned | Disk I/O R/W (KB) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        c = r["cold"]
        p = r["proc"]
        lines.append(
            f"| `{r['id']}` | {r['disk_mib']:.1f} | {c['cold_version_median_ms']:.2f} | {c['cold_rss_mib']:.1f} | "
            f"{p['peak_rss_mib']:.1f} | {p['cpu_user_s'] + p['cpu_sys_s']:.2f} | {p['max_threads']} | "
            f"{p['total_procs_seen']} | {p['io_read_kb']:.0f}/{p['io_write_kb']:.0f} |"
        )
    lines += [
        "",
        "## Prompt Overhead & Token Efficiency (Measured on the Wire)",
        "",
        "| Harness | Sys Prompt (B) | Tools (#) | Tool Schemas (B) | Input Tok | Cache Hit % | Output Tok | Req/Resp (KB) | Time→1st API (ms) | 1st TTFT (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        w = r["wire"]
        lines.append(
            f"| `{r['id']}` | {w['system_prompt_bytes']} | {w['tools_count']} | {w['tools_schema_bytes']} | "
            f"{w['prompt_tokens']} | {w['cache_hit_pct']:.1f}% | {w['completion_tokens']} | "
            f"{w['req_kb']:.1f}/{w['resp_kb']:.1f} | {w['time_to_first_req_ms']:.0f} | {w['first_ttft_ms']:.0f} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        print("ERROR: DEEPSEEK_API_KEY environment variable is required.", file=sys.stderr)
        return 1

    only = os.environ.get("BENCH_ONLY", "").strip()
    only_set = {x.strip() for x in only.split(",") if x.strip()} if only else None

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    defs = harness_definitions()
    if only_set is not None:
        defs = [d for d in defs if d["id"] in only_set]

    all_results: list[dict] = []

    for h in defs:
        hid = h["id"]
        print(f"\n==================== [{hid}] ====================", flush=True)
        disk_b = sum(dir_size_bytes(Path(p)) for p in h["footprint_paths"])
        cold = measure_cold_startup(h["version_cmd"])
        print(f"  version={cold['version']!r} disk={disk_b/1048576:.1f} MiB cold={cold['cold_version_median_ms']:.2f}ms rss={cold['cold_rss_mib']:.1f}MiB", flush=True)

        work_base = Path.home() / "bench_work"
        work_base.mkdir(parents=True, exist_ok=True)
        work_root = Path(tempfile.mkdtemp(prefix=f"bench_{hid}_", dir=work_base))
        ws = work_root / "repo"
        home_dir = work_root / "home"
        home_dir.mkdir(parents=True, exist_ok=True)
        trace_path = work_root / "proxy.jsonl"
        orig_sha = init_workspace(ws)

        proxy = start_proxy(trace_path, force_model="deepseek-chat" if hid == "rebellion" else "")
        if hid == "rebellion":
            setup_rebellion_config(ws, home_dir, api_key)
        t0 = time.monotonic()
        try:
            rc, out_txt, proc_stats = invoke_harness(hid, ws, home_dir, api_key, trace_path)
        finally:
            wall_s = time.monotonic() - t0
            # Let proxy finish parsing & flushing the final SSE turn before SIGTERM
            # (native harnesses like Abra exit <1ms after receiving 0\r\n\r\n).
            time.sleep(0.15)
            proxy.terminate()
            try:
                proxy.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proxy.kill()

        wire = parse_proxy_trace(trace_path, t0, wall_s)
        grade = grade_workspace(ws, orig_sha)

        # Save workspace diff + git status (and hello_stats.asm for sapphire suite) for independent code quality review.
        diffs_dir = RESULTS_DIR / "diffs"
        diffs_dir.mkdir(parents=True, exist_ok=True)
        try:
            st_p = subprocess.run(["git", "status", "--short"], cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10)
            df_p = subprocess.run(["git", "diff", "--no-color"], cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10)
            (diffs_dir / f"{hid}.diff").write_text(
                f"=== git status ===\n{st_p.stdout}\n=== git diff ===\n{df_p.stdout}",
                encoding="utf-8",
            )
            if SUITE == "sapphire":
                sdir = RESULTS_DIR / "sapphire_code"
                sdir.mkdir(parents=True, exist_ok=True)
                asm_p = ws / "hello_stats.asm"
                if asm_p.exists():
                    (sdir / f"{hid}_hello_stats.asm").write_text(asm_p.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                else:
                    (sdir / f"{hid}_hello_stats.asm").write_text("// MISSING hello_stats.asm\n", encoding="utf-8")
        except Exception:
            pass

        res = {
            "id": hid,
            "runtime": h["runtime"],
            "disk_mib": round(disk_b / 1048576.0, 2),
            "cold": cold,
            "exit_code": rc,
            "wall_s": round(wall_s, 3),
            "proc": proc_stats,
            "wire": wire,
            "grade": grade,
            "output_tail": out_txt[-1200:],
        }
        all_results.append(res)
        print(
            f"  DONE rc={rc} pass={grade['all_pass']} ({grade['visible_score']} vis, {grade['hidden_score']} hid) "
            f"wall={wall_s:.2f}s llm={wire['llm_net_time_s']:.2f}s overhead={wire['harness_overhead_s']:.2f}s "
            f"turns={wire['api_turns']} tools={wire['tool_calls']} in={wire['prompt_tokens']} out={wire['completion_tokens']} "
            f"cache={wire['cache_hit_pct']:.1f}% peak_rss={proc_stats['peak_rss_mib']:.1f}MiB cost=${wire['est_cost_usd']:.5f}",
            flush=True,
        )
        shutil.rmtree(work_root, ignore_errors=True)

    md = render_markdown_report(all_results)
    (RESULTS_DIR / "results.json").write_text(json.dumps(all_results, indent=2), encoding="utf-8")
    (RESULTS_DIR / "REPORT.md").write_text(md, encoding="utf-8")
    print("\n" + md, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
