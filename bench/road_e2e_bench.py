#!/usr/bin/env python3
"""Comprehensive, reproducible interactive & Silph Road end-to-end benchmark.

Measures all acceptance metrics against the real Abra binary (`build/abra_x64`)
and optional Silph Road binary:
  1. Abra PTY typing latency (30 samples each):
     - Idle session (P50, P95, P99)
     - Active quiet streaming turn (P50, P95, P99) — target <8 ms P95, <16 ms P99
  2. Cached tab switch latency (10 switches, P50/P95) — target <16 ms
  3. Cached `/road` machine picker latency (with 500 ms slow mock silphroad,
     P50/P95) — target <50 ms
  4. Warm remote Road session opening, streaming delta display latency
     (mock provider SSE send -> PTY display, P50/P95), and forced server
     restart/reconnect integrity (zero lost/duplicated prompts, zero lost drafts).
"""

from __future__ import annotations

import argparse
from collections import Counter
import errno
import http.server
import json
import math
import os
import platform
import re
import select
import shutil
import socketserver
import subprocess
import sys
import tempfile
import termios
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ABRA = ROOT / "build" / (
    "abra_a64" if platform.machine() in ("aarch64", "arm64") else "abra_x64"
)
DEFAULT_SILPHROAD = ROOT.parent / "silphroad" / "build" / "silphroad"

ANSI_RE = re.compile(
    rb"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-9;?]*[ -/]*[@-~]|[@-Z\\-_])"
)

ROAD_IP = "10.42.1.5"
ROAD_PORT = 7742


def percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile over a non-empty list of floats."""
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (p / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(samples_ms: list[float]) -> dict[str, Any]:
    return {
        "n": len(samples_ms),
        "min_ms": round(min(samples_ms), 3) if samples_ms else 0.0,
        "p50_ms": round(percentile(samples_ms, 50), 3),
        "p95_ms": round(percentile(samples_ms, 95), 3),
        "p99_ms": round(percentile(samples_ms, 99), 3),
        "max_ms": round(max(samples_ms), 3) if samples_ms else 0.0,
    }


def strip_ansi(data: bytes) -> bytes:
    return ANSI_RE.sub(b"", data)


class Terminal:
    """Minimal PTY driver for measuring real Abra TUI latency."""

    def __init__(
        self,
        cmd: list[str],
        cwd: Path,
        path: str | None = None,
        rows: int = 32,
        cols: int = 108,
    ):
        self.fd, slave = os.openpty()
        termios.tcsetwinsize(slave, (rows, cols))
        env = {
            "HOME": str(cwd),
            "PATH": path or os.environ["PATH"],
            "TERM": "xterm-256color",
            "COLORTERM": "",
            "no_proxy": "*",
            "NO_PROXY": "*",
        }
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
        )
        os.close(slave)
        self.screen = b""

    def send(self, data: bytes) -> None:
        os.write(self.fd, data)

    def drain(self, quiet_ms: float = 15.0, max_ms: float = 200.0) -> bytes:
        """Drain available PTY bytes until quiet for `quiet_ms`."""
        buf = self.screen
        self.screen = b""
        deadline = time.monotonic() + max_ms / 1000.0
        quiet_s = quiet_ms / 1000.0
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            r, _, _ = select.select([self.fd], [], [], min(quiet_s, rem))
            if not r:
                break
            try:
                chunk = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            buf += chunk
        return buf

    def expect(self, marker: bytes, timeout: float = 8.0) -> bytes:
        end = time.monotonic() + timeout
        while marker not in self.screen:
            rem = end - time.monotonic()
            if rem <= 0:
                raise TimeoutError(
                    f"Timed out waiting for {marker!r}; tail={self.screen[-400:]!r}"
                )
            r, _, _ = select.select([self.fd], [], [], rem)
            if not r:
                raise TimeoutError(
                    f"Timed out waiting for {marker!r}; tail={self.screen[-400:]!r}"
                )
            chunk = os.read(self.fd, 65536)
            if not chunk:
                raise EOFError(
                    f"PTY EOF while waiting for {marker!r}; tail={self.screen[-400:]!r}"
                )
            self.screen += chunk
        output, _, self.screen = self.screen.partition(marker)
        return output

    def expect_clean(self, marker: bytes, timeout: float = 8.0) -> tuple[bytes, int]:
        """Read until `marker` appears in ANSI-stripped output; return (raw, perf_ns)."""
        end = time.monotonic() + timeout
        raw = b""
        while True:
            if marker in strip_ansi(raw):
                return raw, time.perf_counter_ns()
            rem = end - time.monotonic()
            if rem <= 0:
                raise TimeoutError(
                    f"Timed out waiting for clean {marker!r}; tail={strip_ansi(raw)[-300:]!r}"
                )
            r, _, _ = select.select([self.fd], [], [], rem)
            if not r:
                raise TimeoutError(
                    f"Timed out waiting for clean {marker!r}; tail={strip_ansi(raw)[-300:]!r}"
                )
            chunk = os.read(self.fd, 65536)
            if not chunk:
                raise EOFError(f"PTY EOF waiting for clean {marker!r}")
            raw += chunk

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
        deadline = time.monotonic() + 5.0
        try:
            while self.proc.poll() is None and time.monotonic() < deadline:
                if select.select([self.fd], [], [], 0.05)[0]:
                    try:
                        if not os.read(self.fd, 65536):
                            break
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        break
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass


class BenchProvider(socketserver.ThreadingTCPServer):
    """Local OpenAI-compatible SSE provider supporting quiet streaming & timestamped deltas."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), BenchProviderHandler)
        self.lock = threading.Lock()
        self.prompts: list[str] = []
        self.quiet_started = threading.Event()
        self.quiet_stop = threading.Event()
        self.delta_tokens: list[str] = []
        self.delta_send_ns: dict[str, int] = {}
        self.delta_interval_s = 0.04


class BenchProviderHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_sse_chunk(self, content: str, finish_reason: str | None = None) -> None:
        delta = {"content": content} if content else {}
        chunk = {"choices": [{"delta": delta, "finish_reason": finish_reason}]}
        payload = f"data: {json.dumps(chunk)}\n\n".encode()
        self.wfile.write(payload)
        self.wfile.flush()

    def _send_sse_done(self) -> None:
        done = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        self.wfile.write(f"data: {json.dumps(done)}\n\ndata: [DONE]\n\n".encode())
        self.wfile.flush()

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n).decode())
        msgs = body.get("messages", [])
        user_text = msgs[-1].get("content", "").splitlines()[-1] if msgs else ""
        with self.server.lock:
            self.server.prompts.append(user_text)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        try:
            if user_text == "quiet-stream":
                self._send_sse_chunk("Streaming started.\n")
                self.server.quiet_started.set()
                tick = 0
                while not self.server.quiet_stop.wait(timeout=0.18):
                    tick += 1
                    self._send_sse_chunk(f" tick{tick}")
                self._send_sse_chunk("\nStreaming complete.")
                self._send_sse_done()
            elif user_text == "stream-latency":
                self._send_sse_chunk("LATENCY_BEGIN ")
                time.sleep(0.05)
                for i in range(20):
                    tok = f"TOK{i:02d}"
                    with self.server.lock:
                        self.server.delta_tokens.append(tok)
                        self.server.delta_send_ns[tok] = time.perf_counter_ns()
                    self._send_sse_chunk(tok + " ")
                    time.sleep(self.server.delta_interval_s)
                self._send_sse_chunk("LATENCY_END")
                self._send_sse_done()
            else:
                self._send_sse_chunk("echo:" + user_text)
                self._send_sse_done()
        except (BrokenPipeError, ConnectionResetError):
            pass


def api(
    base: str,
    token: str,
    path: str,
    body: dict[str, Any] | None = None,
    method: str | None = None,
) -> Any:
    data = None if body is None else json.dumps(body).encode()
    headers: dict[str, str] = {"Authorization": "Bearer " + token} if token else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{base}/v1/{path}",
        data=data,
        headers=headers,
        method=method or ("POST" if body is not None else "GET"),
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        raw = res.read()
        return json.loads(raw) if raw else {}


def wait_for_road_ready(base_url: str, token: str, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            api(base_url, token, "health")
            return
        except (urllib.error.URLError, OSError):
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Road endpoint {base_url}/v1/health did not become ready")
        time.sleep(0.05)


def measure_typing_samples(
    tty: Terminal, count: int = 30, chars: bytes = b"zqxvjw"
) -> list[float]:
    """Measure single-character PTY echo latency (ms) with clean composer resets."""
    samples_ms: list[float] = []
    # Warm up 2 keystrokes so any lazy allocator/buffer is primed.
    for _ in range(2):
        tty.drain(quiet_ms=10)
        tty.send(b"z")
        tty.expect_clean(b"z", timeout=4.0)
        tty.send(b"\x15")
        tty.drain(quiet_ms=15)

    for i in range(count):
        ch = chars[i % len(chars) : i % len(chars) + 1]
        tty.drain(quiet_ms=12, max_ms=120)
        t0 = time.perf_counter_ns()
        tty.send(ch)
        _, t1 = tty.expect_clean(ch, timeout=4.0)
        samples_ms.append((t1 - t0) / 1e6)
        # Clear composer line before next sample.
        tty.send(b"\x15")
        tty.drain(quiet_ms=12, max_ms=120)
    return samples_ms


def bench_typing_and_tabs(abra_bin: Path) -> dict[str, Any]:
    """Benchmarks 1 (idle + active quiet streaming typing) and 2 (cached tab switch)."""
    with BenchProvider() as provider, tempfile.TemporaryDirectory(
        prefix="abra-bench-local-"
    ) as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        home = Path(tmp)
        cfg = home / ".abra"
        cfg.mkdir()
        (cfg / "road.json").write_text("{}\n")
        (cfg / "road.json").chmod(0o600)

        tty = Terminal(
            [
                str(abra_bin),
                "--no-plugins",
                "--provider",
                "openai",
                "--api-key",
                "fixture",
                "--base-url",
                f"http://127.0.0.1:{provider.server_address[1]}/v1",
            ],
            home,
        )
        try:
            tty.expect(b"What would you like")
            tty.expect(b"\x1b[?25h")

            # 1a. Idle session typing latency (30 samples)
            idle_samples = measure_typing_samples(tty, count=30)

            # 1b. Active quiet streaming turn typing latency (30 samples)
            provider.quiet_started.clear()
            provider.quiet_stop.clear()
            tty.send(b"quiet-stream\r")
            assert provider.quiet_started.wait(timeout=6.0), "quiet-stream did not start"
            tty.expect(b"Streaming started.", timeout=6.0)
            streaming_samples = measure_typing_samples(tty, count=30)
            provider.quiet_stop.set()
            tty.expect(b"Streaming complete.", timeout=8.0)
            tty.expect(b"Follow up", timeout=6.0)

            # 2. Cached tab switch latency (10 switches between 2 populated tabs)
            tty.send(b"alpha-tab-marker\r")
            tty.expect(b"echo:alpha-tab-marker", timeout=6.0)
            tty.expect(b"Follow up", timeout=6.0)

            tty.send(b"/new beta\r")
            tty.expect(b"What would you like", timeout=6.0)
            tty.send(b"beta-tab-marker\r")
            tty.expect(b"echo:beta-tab-marker", timeout=6.0)
            tty.expect(b"Follow up", timeout=6.0)

            # Warm up both tab caches once
            tty.send(b"\x1b1")
            tty.expect(b"echo:alpha-tab-marker", timeout=6.0)
            tty.send(b"\x1b2")
            tty.expect(b"echo:beta-tab-marker", timeout=6.0)

            tab_samples: list[float] = []
            for i in range(10):
                if i % 2 == 0:
                    key, marker = b"\x1b1", b"echo:alpha-tab-marker"
                else:
                    key, marker = b"\x1b2", b"echo:beta-tab-marker"
                tty.drain(quiet_ms=15, max_ms=120)
                t0 = time.perf_counter_ns()
                tty.send(key)
                tty.expect(marker, timeout=4.0)
                t1 = time.perf_counter_ns()
                tab_samples.append((t1 - t0) / 1e6)

            tty.send(b"/quit\r")
            tty.expect(b"\x1b[?1006l", timeout=5.0)
        finally:
            provider.quiet_stop.set()
            tty.close()
            subprocess.run(
                [str(abra_bin), "server", "stop"],
                env={"HOME": str(home), "PATH": os.environ["PATH"]},
                capture_output=True,
                timeout=10,
                check=False,
            )
            provider.shutdown()

    return {
        "typing_idle": summarize(idle_samples),
        "typing_streaming": summarize(streaming_samples),
        "cached_tab_switch": summarize(tab_samples),
    }


def write_mock_silphroad(
    script_path: Path,
    peer_ip: str = ROAD_IP,
    peer_port: int = ROAD_PORT,
    delay_s: float = 0.0,
) -> None:
    sleep_line = f"sleep {delay_s}\n" if delay_s > 0 else ""
    script_path.write_text(
        "#!/bin/sh\n"
        f"{sleep_line}"
        'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
        f'  echo \'{{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{{"slot":4,"address":"{peer_ip}","name":"workstation","path":"direct","rtt_ms":6}},{{"slot":9,"address":"10.42.1.9","name":"buildbox","path":"relay","rtt_ms":38}}]}}\'\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
        f'  echo \'{{"available":true,"services":[{{"slot":4,"address":"{peer_ip}","name":"abra","protocol":"tcp","port":{peer_port}}}]}}\'\n'
        "  exit 0\n"
        "fi\n"
        'echo "Address: 10.42.1.1"\n'
        f'echo "workstation  {peer_ip}  Direct"\n'
    )
    script_path.chmod(0o700)


def bench_cached_road_picker(abra_bin: Path, iterations: int = 10) -> dict[str, Any]:
    """Benchmark 3: Cached `/road` machine picker latency with 500ms slow mock silphroad."""
    with tempfile.TemporaryDirectory(prefix="abra-bench-roadpicker-") as tmp:
        home = Path(tmp)
        tools = home / "bin"
        tools.mkdir()
        sr = tools / "silphroad"
        path = f"{tools}:{os.environ['PATH']}"

        # Fast initial run to populate ~/.abra/road.json cache
        write_mock_silphroad(sr, delay_s=0.0)
        tty = Terminal([str(abra_bin), "--no-plugins"], home, path=path)
        try:
            tty.expect(b"What would you like")
            tty.send(b"/road\r")
            tty.expect(b"Silph Road / Machines", timeout=6.0)
            tty.expect(b"workstation", timeout=6.0)
            tty.expect(b"Esc cancel", timeout=6.0)
            # Persist road.json cache immediately (matching test_road.py)
            tty.send(b"*")
            tty.expect("★".encode(), timeout=4.0)
            tty.send(b"\x1b")
            tty.expect(b"What would you like", timeout=6.0)

            # Verify cache populated
            road_json = json.loads((home / ".abra" / "road.json").read_text())
            assert road_json.get("cache"), "road.json cache was not populated"

            # Swap in slow 500ms mock silphroad
            write_mock_silphroad(sr, delay_s=0.5)

            samples_ms: list[float] = []
            for _ in range(iterations):
                tty.drain(quiet_ms=20, max_ms=150)
                t0 = time.perf_counter_ns()
                tty.send(b"/road\r")
                out = tty.expect(b"Silph Road / Machines", timeout=2.0)
                if b"workstation" not in out:
                    tty.expect(b"workstation", timeout=2.0)
                t1 = time.perf_counter_ns()
                samples_ms.append((t1 - t0) / 1e6)
                tty.send(b"\x1b")
                tty.expect(b"What would you like", timeout=4.0)

            tty.send(b"/quit\r")
            tty.expect(b"\x1b[?1006l", timeout=5.0)
        finally:
            tty.close()
            subprocess.run(
                [str(abra_bin), "server", "stop"],
                env={"HOME": str(home), "PATH": path},
                capture_output=True,
                timeout=10,
                check=False,
            )

    return summarize(samples_ms)


def bench_warm_remote_and_reconnect(
    abra_bin: Path, listen_ip: str = ROAD_IP
) -> dict[str, Any]:
    """Benchmark 4: Warm remote session open, SSE delta display latency, & restart integrity."""
    token = os.urandom(32).hex()
    with BenchProvider() as provider, tempfile.TemporaryDirectory(
        prefix="abra-bench-remote-"
    ) as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        host_home = Path(tmp) / "host"
        client_home = Path(tmp) / "client"
        tools = Path(tmp) / "bin"
        host_home.mkdir()
        client_home.mkdir()
        tools.mkdir()

        host_cfg = host_home / ".abra" / "road.json"
        host_cfg.parent.mkdir()
        host_cfg.write_text(
            json.dumps(
                {
                    "interface": "lo",
                    "listen": {"address": listen_ip, "token": token},
                }
            )
        )
        host_cfg.chmod(0o600)

        prov_toml = host_home / ".abra" / "providers.toml"
        prov_toml.write_text(
            'version = 1\nactive = "fixture"\n[[provider]]\n'
            'name = "fixture"\nwire = "openai-compat"\n'
            f'base_url = "http://127.0.0.1:{provider.server_address[1]}/v1"\n'
            'api_key = "local-only"\ndefault_model = "example"\n'
        )
        prov_toml.chmod(0o600)

        owner = Terminal(
            [str(abra_bin), "--no-plugins"],
            host_home,
        )
        host_env = {"HOME": str(host_home), "PATH": os.environ["PATH"]}
        try:
            owner.expect(b"What would you like", timeout=8.0)
            wait_for_road_ready(f"http://{listen_ip}:{ROAD_PORT}", token)

            info = json.loads((host_home / ".abra" / "server.json").read_text())
            local_url = f"http://127.0.0.1:{info['port']}"
            sess = api(local_url, info["token"], "sessions")[0]
            sess_id = sess["id"]

            # Seed one message so the remote session has real history to render
            owner.send(b"warm-seed-prompt\r")
            owner.expect(b"echo:warm-seed-prompt", timeout=8.0)
            owner.expect(b"Follow up", timeout=6.0)

            # Continuously drain owner's PTY so broadcast renders never backpressure it
            owner_stop = threading.Event()
            owner_reconnected = threading.Event()

            def drain_owner() -> None:
                buf = b""
                while not owner_stop.is_set():
                    try:
                        r, _, _ = select.select([owner.fd], [], [], 0.05)
                    except (OSError, ValueError):
                        break
                    if not r:
                        continue
                    try:
                        chunk = os.read(owner.fd, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf = (buf + chunk)[-4096:]
                    if b"Reconnected" in buf:
                        owner_reconnected.set()

            owner_thread = threading.Thread(target=drain_owner, daemon=True)
            owner_thread.start()

            sr = tools / "silphroad"
            write_mock_silphroad(sr, peer_ip=listen_ip, peer_port=ROAD_PORT, delay_s=0.0)
            client_path = f"{tools}:{os.environ['PATH']}"

            client_cfg = client_home / ".abra" / "road.json"
            client_cfg.parent.mkdir()
            client_cfg.write_text(
                json.dumps(
                    {
                        "interface": "lo",
                        "peers": {listen_ip: {"token": token, "port": ROAD_PORT}},
                    }
                )
            )
            client_cfg.chmod(0o600)

            # 4a. Measure warm remote session open latency (1 warmup + 5 measured opens)
            open_samples_ms: list[float] = []
            for run_idx in range(6):
                cli = Terminal(
                    [str(abra_bin), "--no-plugins"], client_home, path=client_path
                )
                try:
                    cli.expect(b"What would you like", timeout=8.0)
                    cli.drain(quiet_ms=15, max_ms=120)
                    t_open0 = time.perf_counter_ns()
                    cli.send(b"/road workstation\r")
                    cli.expect(b"Shared sessions", timeout=8.0)
                    cli.send(sess_id.encode() + b"\r")
                    cli.expect(b"echo:warm-seed-prompt", timeout=8.0)
                    t_open1 = time.perf_counter_ns()
                    if run_idx > 0:
                        open_samples_ms.append((t_open1 - t_open0) / 1e6)
                    cli.send(b"/exit\r")
                    cli.proc.wait(timeout=5.0)
                finally:
                    cli.close()

            # 4b & 4c. Streaming delta display latency + forced server restart integrity
            tty = Terminal(
                [str(abra_bin), "--no-plugins"], client_home, path=client_path
            )
            try:
                tty.expect(b"What would you like", timeout=8.0)
                tty.send(b"/road workstation\r")
                tty.expect(b"Shared sessions", timeout=8.0)
                tty.send(sess_id.encode() + b"\r")
                tty.expect(b"echo:warm-seed-prompt", timeout=8.0)
                tty.drain(quiet_ms=30, max_ms=200)

                # 4b. Measure streaming delta display latency (20 SSE tokens)
                with provider.lock:
                    provider.delta_tokens.clear()
                    provider.delta_send_ns.clear()
                tty.send(b"stream-latency\r")
                delta_recv_ns: dict[str, int] = {}
                acc = b""
                deadline = time.monotonic() + 10.0
                expected_tokens = [f"TOK{i:02d}" for i in range(20)]
                pending = set(expected_tokens)
                while pending or b"LATENCY_END" not in strip_ansi(acc):
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError(
                            f"Timed out waiting for stream tokens; missing={sorted(pending)}"
                        )
                    r, _, _ = select.select([tty.fd], [], [], rem)
                    if not r:
                        raise TimeoutError(
                            f"Timed out waiting for stream tokens; missing={sorted(pending)}"
                        )
                    chunk = os.read(tty.fd, 65536)
                    now_ns = time.perf_counter_ns()
                    acc += chunk
                    clean = strip_ansi(acc)
                    for tok in list(pending):
                        if tok.encode() in clean:
                            delta_recv_ns[tok] = now_ns
                            pending.remove(tok)
                tty.screen = b""
                tty.drain(quiet_ms=40, max_ms=200)

                delta_samples_ms: list[float] = []
                with provider.lock:
                    for tok in expected_tokens:
                        if tok in provider.delta_send_ns and tok in delta_recv_ns:
                            dt = (delta_recv_ns[tok] - provider.delta_send_ns[tok]) / 1e6
                            delta_samples_ms.append(max(0.0, dt))

                # 4c. Forced server restart/reconnect integrity check
                # Type a draft before restart, force host `abra server restart`,
                # allow silent recovery (do not require a reconnect banner),
                # finish & submit draft, plus one post-reconnect prompt.
                tty.send(b"draft-before-")
                tty.expect(b"draft-before-", timeout=5.0)
                owner_reconnected.clear()

                subprocess.run(
                    [str(abra_bin), "server", "restart"],
                    env=host_env,
                    capture_output=True,
                    timeout=10,
                    check=True,
                )
                # Wait briefly for the restarted server descriptor & optional reconnect notice;
                # silent recovery is valid as long as draft, next prompt, and execution counts hold.
                owner_reconnected.wait(timeout=3.0)

                tty.send(b"after-restart\r")
                tty.expect(b"echo:draft-before-after-restart", timeout=15.0)

                tty.send(b"post-reconnect-check\r")
                tty.expect(b"echo:post-reconnect-check", timeout=10.0)

                tty.send(b"/exit\r")
                tty.proc.wait(timeout=5.0)
            finally:
                tty.close()

            expected_prompts = [
                "warm-seed-prompt",
                "stream-latency",
                "draft-before-after-restart",
                "post-reconnect-check",
            ]
            with provider.lock:
                received_prompts = list(provider.prompts)

            missing_prompts = [p for p in expected_prompts if p not in received_prompts]
            unexpected_prompts = [p for p in received_prompts if p not in expected_prompts]
            dup_count = len(received_prompts) - len(set(received_prompts))
            draft_preserved = "draft-before-after-restart" in received_prompts
            exact_multiset = Counter(received_prompts) == Counter(expected_prompts)
        finally:
            if "owner_stop" in locals():
                owner_stop.set()
            if "owner_thread" in locals():
                owner_thread.join(timeout=2.0)
            owner.close()
            subprocess.run(
                [str(abra_bin), "server", "stop"],
                env=host_env,
                capture_output=True,
                timeout=10,
                check=False,
            )
            provider.shutdown()

    return {
        "warm_session_open": summarize(open_samples_ms),
        "streaming_delta_display": summarize(delta_samples_ms),
        "reconnect_integrity": {
            "expected_prompts": len(expected_prompts),
            "received_prompts": len(received_prompts),
            "lost_prompts": len(missing_prompts),
            "unexpected_prompts": len(unexpected_prompts),
            "duplicated_prompts": dup_count,
            "draft_preserved": draft_preserved,
            "pass": (exact_multiset and draft_preserved),
        },
    }


def probe_silphroad(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {"present": False, "path": str(path) if path else None}
    proc = subprocess.run(
        [str(path), "--version"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    out = (proc.stdout or proc.stderr).strip().splitlines()
    return {
        "present": True,
        "path": str(path),
        "version_output": out[0] if out else "",
    }


def setup_netem(delay_ms: int) -> dict[str, Any]:
    """Probe and optionally apply `tc netem` delay on loopback inside user netns."""
    tc = shutil.which("tc")
    if not tc:
        return {"available": False, "applied_delay_ms": 0, "reason": "tc not found"}
    if delay_ms <= 0:
        # Still probe whether netem works in this netns
        probe = subprocess.run(
            [tc, "qdisc", "add", "dev", "lo", "root", "netem", "delay", "1ms"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0:
            subprocess.run(
                [tc, "qdisc", "del", "dev", "lo", "root"],
                capture_output=True,
                check=False,
            )
            return {"available": True, "applied_delay_ms": 0}
        return {
            "available": False,
            "applied_delay_ms": 0,
            "reason": probe.stderr.strip(),
        }
    res = subprocess.run(
        [tc, "qdisc", "add", "dev", "lo", "root", "netem", "delay", f"{delay_ms}ms"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0:
        return {"available": True, "applied_delay_ms": delay_ms}
    return {
        "available": False,
        "applied_delay_ms": 0,
        "reason": res.stderr.strip(),
    }


def evaluate_checks(results: dict[str, Any]) -> list[dict[str, Any]]:
    t_idle = results["typing_idle"]
    t_stream = results["typing_streaming"]
    tabs = results["cached_tab_switch"]
    picker = results["cached_road_picker"]
    remote = results["remote_road"]
    open_m = remote["warm_session_open"]
    delta_m = remote["streaming_delta_display"]
    integ = remote["reconnect_integrity"]

    return [
        {
            "metric": "PTY typing (idle, n=30)",
            "measured": f"P50={t_idle['p50_ms']:.2f}ms  P95={t_idle['p95_ms']:.2f}ms  P99={t_idle['p99_ms']:.2f}ms",
            "budget": "P95 < 8.0ms, P99 < 16.0ms",
            "pass": t_idle["p95_ms"] < 8.0 and t_idle["p99_ms"] < 16.0,
        },
        {
            "metric": "PTY typing (streaming, n=30)",
            "measured": f"P50={t_stream['p50_ms']:.2f}ms  P95={t_stream['p95_ms']:.2f}ms  P99={t_stream['p99_ms']:.2f}ms",
            "budget": "P95 < 8.0ms, P99 < 16.0ms",
            "pass": t_stream["p95_ms"] < 8.0 and t_stream["p99_ms"] < 16.0,
        },
        {
            "metric": "Cached tab switch (n=10)",
            "measured": f"P50={tabs['p50_ms']:.2f}ms  P95={tabs['p95_ms']:.2f}ms",
            "budget": "P95 < 16.0ms",
            "pass": tabs["p95_ms"] < 16.0,
        },
        {
            "metric": "Cached /road picker (500ms mock)",
            "measured": f"P50={picker['p50_ms']:.2f}ms  P95={picker['p95_ms']:.2f}ms",
            "budget": "P95 < 50.0ms",
            "pass": picker["p95_ms"] < 50.0,
        },
        {
            "metric": "Warm remote Road session open",
            "measured": f"P50={open_m['p50_ms']:.2f}ms  P95={open_m['p95_ms']:.2f}ms",
            "budget": "report (info)",
            "pass": open_m["n"] >= 5,
        },
        {
            "metric": "Remote SSE delta -> PTY display",
            "measured": f"P50={delta_m['p50_ms']:.2f}ms  P95={delta_m['p95_ms']:.2f}ms (n={delta_m['n']})",
            "budget": "P95 < 33.0ms" if results["environment"]["netem"].get("applied_delay_ms", 0) == 0 else "report (netem)",
            "pass": delta_m["n"] == 20 and (
                results["environment"]["netem"].get("applied_delay_ms", 0) > 0
                or delta_m["p95_ms"] < 33.0
            ),
        },
        {
            "metric": "Restart/reconnect integrity",
            "measured": (
                f"lost={integ['lost_prompts']}  dup={integ['duplicated_prompts']}  "
                f"draft={'ok' if integ['draft_preserved'] else 'LOST'}"
            ),
            "budget": "0 lost, 0 dup, draft ok",
            "pass": bool(integ["pass"]),
        },
    ]


def print_table(results: dict[str, Any], checks: list[dict[str, Any]]) -> None:
    env = results["environment"]
    print("Abra Interactive & Road End-to-End Benchmark")
    print(f"  binary:    {env['abra_binary']}")
    if env["silphroad"]["present"]:
        ver = env["silphroad"].get("version_output") or "present"
        print(f"  silphroad: {env['silphroad']['path']} ({ver})")
    netem = env["netem"]
    netem_str = (
        f"available, delay={netem['applied_delay_ms']}ms"
        if netem["available"]
        else f"unavailable ({netem.get('reason', 'n/a')})"
    )
    print(f"  netns:     {'yes' if env['in_netns'] else 'no'}  |  tc netem: {netem_str}")
    print()

    m_w = max(len(c["metric"]) for c in checks)
    v_w = max(len(c["measured"]) for c in checks)
    b_w = max(len(c["budget"]) for c in checks)
    header = f"{'Metric':<{m_w}}  {'Measured':<{v_w}}  {'Budget':<{b_w}}  Result"
    print(header)
    print("-" * len(header))
    for c in checks:
        status = "PASS" if c["pass"] else "FAIL"
        print(f"{c['metric']:<{m_w}}  {c['measured']:<{v_w}}  {c['budget']:<{b_w}}  {status}")
    print()
    overall = "ALL PASS" if all(c["pass"] for c in checks) else "FAILED"
    print(f"Overall: {overall}")


def run_suite(args: argparse.Namespace, in_netns: bool) -> int:
    os.environ["no_proxy"] = "*"
    os.environ["NO_PROXY"] = "*"
    abra_bin = Path(args.abra).resolve()
    if not abra_bin.exists():
        raise SystemExit(f"Abra binary not found: {abra_bin}")
    silphroad_path = Path(args.silphroad).resolve() if args.silphroad else (
        DEFAULT_SILPHROAD if DEFAULT_SILPHROAD.exists() else None
    )

    # Probe netem availability before running; apply delay only around the remote Road bench
    netem_info = (
        setup_netem(0)
        if in_netns
        else {"available": False, "applied_delay_ms": 0, "reason": "not in netns"}
    )

    if args.picker_runs <= 0:
        raise SystemExit("--picker-runs must be a positive integer")
    local_results = bench_typing_and_tabs(abra_bin)
    picker_results = bench_cached_road_picker(abra_bin, iterations=args.picker_runs)

    if args.netem_ms > 0:
        if not in_netns:
            raise SystemExit("--netem-ms requires running inside a user network namespace (remove --no-netns)")
        netem_info = setup_netem(args.netem_ms)
        if netem_info.get("applied_delay_ms", 0) != args.netem_ms:
            raise SystemExit(f"Failed to apply --netem-ms={args.netem_ms}: {netem_info.get('reason', 'unknown error')}")
    try:
        listen_ip = ROAD_IP if in_netns else "127.0.0.1"
        remote_results = bench_warm_remote_and_reconnect(abra_bin, listen_ip=listen_ip)
    finally:
        if in_netns and netem_info.get("applied_delay_ms", 0) > 0:
            subprocess.run(
                ["tc", "qdisc", "del", "dev", "lo", "root"],
                capture_output=True,
                check=False,
            )

    results: dict[str, Any] = {
        "environment": {
            "abra_binary": str(abra_bin),
            "silphroad": probe_silphroad(silphroad_path),
            "in_netns": in_netns,
            "netem": netem_info,
        },
        **local_results,
        "cached_road_picker": picker_results,
        "remote_road": remote_results,
    }
    checks = evaluate_checks(results)
    results["checks"] = checks
    results["all_pass"] = all(c["pass"] for c in checks)

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print_table(results, checks)
    return 0 if results["all_pass"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Abra interactive & Silph Road end-to-end latency benchmark"
    )
    parser.add_argument(
        "--abra",
        default=str(DEFAULT_ABRA),
        help="Path to abra_x64 binary (default: build/abra_x64)",
    )
    parser.add_argument(
        "--silphroad",
        default=None,
        help="Optional path to silphroad binary",
    )
    parser.add_argument(
        "--netem-ms",
        type=int,
        default=0,
        help="Optional tc netem loopback delay in ms inside user netns (default: 0)",
    )
    parser.add_argument(
        "--picker-runs",
        type=int,
        default=10,
        help="Number of cached /road picker samples (default: 10)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON report",
    )
    parser.add_argument(
        "--no-netns",
        action="store_true",
        help="Run directly without unshare -Urnm user network namespace",
    )
    parser.add_argument(
        "--in-netns",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if not args.in_netns and not args.no_netns and shutil.which("unshare") and shutil.which("ip"):
        # Re-exec inside an isolated user+network+mount namespace so we can bind
        # arbitrary Road subnet IP 10.42.1.5 and optionally use tc netem on lo.
        probe = subprocess.run(
            ["unshare", "-Urnm", "sh", "-ec", "ip link set lo up"],
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            reexec = [
                "unshare",
                "-Urnm",
                "sh",
                "-ec",
                f"mount -t sysfs sysfs /sys 2>/dev/null || true; "
                f"ip link set lo up; "
                f"ip addr add {ROAD_IP}/32 dev lo; "
                f'exec "$@"',
                "road-e2e-bench",
                sys.executable,
                __file__,
                "--in-netns",
                *sys.argv[1:],
            ]
            return subprocess.run(reexec, check=False).returncode

    return run_suite(args, in_netns=args.in_netns)


if __name__ == "__main__":
    raise SystemExit(main())
