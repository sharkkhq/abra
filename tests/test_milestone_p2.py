#!/usr/bin/env python3
"""End-to-end regression tests for Milestone P2 (Abra-P2.1 & Abra-P2.2)."""
import fcntl
import http.client
import http.server
import json
import os
import pty
import select
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import api

ROOT = Path(__file__).resolve().parent.parent
CMD = (
    [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    if len(sys.argv) > 1
    else [str(ROOT / ("build/abra_a64" if os.uname().machine in ("aarch64", "arm64") else "build/abra_x64"))]
)


class LargeStreamProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n))
        msgs = body.get("messages", [])
        last = msgs[-1]["content"] if msgs else ""
        if isinstance(last, list):
            last = " ".join(p.get("text", "") for p in last if isinstance(p, dict))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        # Emit >12 KiB across many frames so ABRA_MAX_REPLAY_BYTES=4096 evicts early IDs
        for i in range(40):
            piece = f"chunk-{i:02d}-" + ("x" * 300) + " "
            chunk = {"choices": [{"delta": {"content": piece}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.005)
        tail = {"choices": [{"delta": {"content": "FINAL_MARKER"}, "finish_reason": "stop"}]}
        self.wfile.write(f"data: {json.dumps(tail)}\n\n".encode())
        self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class PtySession:
    def __init__(self, argv, env, cwd):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 120, 0, 0))
        self.proc = subprocess.Popen(
            argv,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=cwd,
            env=env,
            close_fds=True,
        )
        os.close(slave)
        self.buf = b""

    def read_until(self, needles, timeout=8.0):
        if isinstance(needles, bytes):
            needles = [needles]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(n in self.buf for n in needles):
                return True
            r, _, _ = select.select([self.master], [], [], 0.05)
            if r:
                try:
                    data = os.read(self.master, 8192)
                except OSError:
                    break
                if not data:
                    break
                self.buf += data
        return all(n in self.buf for n in needles)

    def send(self, data):
        os.write(self.master, data)

    def close(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        try:
            os.close(self.master)
        except OSError:
            pass


def start_mock_unix_ipc(sock_path, snapshot_obj):
    if os.path.exists(sock_path):
        os.unlink(sock_path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(8)
    srv.settimeout(0.2)
    stop = threading.Event()
    received = []

    def loop():
        payload = (json.dumps(snapshot_obj) + "\n").encode()
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(1.0)
                cmd = b""
                while b"\n" not in cmd and len(cmd) < 256:
                    ch = conn.recv(256)
                    if not ch:
                        break
                    cmd += ch
                received.append(cmd.decode("utf-8", errors="replace").strip())
                conn.sendall(payload)
            finally:
                conn.close()
        srv.close()

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return stop, t, received


def test_unix_socket_discovery_and_degraded_ui():
    print("  [1/2] Unix socket Road discovery + degraded-path & outdated-peer UI...")
    with tempfile.TemporaryDirectory() as tmp:
        sock_path = os.path.join(tmp, "control.sock")
        poison_log = os.path.join(tmp, "poison_called")
        fake_bin = os.path.join(tmp, "bin")
        os.makedirs(fake_bin, exist_ok=True)
        fake_sr = os.path.join(fake_bin, "silphroad")
        with open(fake_sr, "w") as f:
            f.write(f"#!/bin/sh\necho \"$@\" >> {poison_log}\nexit 1\n")
        os.chmod(fake_sr, 0o755)

        snap = {
            "event": "snapshot",
            "address": "10.10.0.1",
            "hub_connected": True,
            "presence_fresh": True,
            "degraded": True,
            "degraded_reason": "backup_hub",
            "active_hub": "198.51.100.2:51820",
            "available": True,
            "peers": [
                {
                    "slot": 2,
                    "name": "alpha",
                    "address": "10.10.0.2",
                    "path": "relay",
                    "rtt_ms": 42,
                    "degraded": True,
                    "degraded_reason": "backup_hub",
                    "capabilities_known": True,
                    "capabilities": ["services", "ping", "tcp_relay"],
                },
                {
                    "slot": 3,
                    "name": "legacy-box",
                    "address": "10.10.0.3",
                    "path": "direct",
                    "rtt_ms": 9,
                    "degraded": False,
                    "degraded_reason": "",
                    "capabilities_known": False,
                    "capabilities": [],
                },
            ],
            "services": [
                {"slot": 2, "address": "10.10.0.2", "service": "abra", "port": 7742}
            ],
        }
        stop, th, received = start_mock_unix_ipc(sock_path, snap)
        home = os.path.join(tmp, "home")
        os.makedirs(home, exist_ok=True)
        env = os.environ.copy()
        env["HOME"] = home
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
        env["SILPHROAD_CONTROL_SOCK"] = sock_path
        env["TERM"] = "xterm-256color"

        p = PtySession(
            [*CMD, "--no-plugins", "--provider", "openai", "--base-url", "http://127.0.0.1:1/v1", "--api-key", "k"],
            env=env,
            cwd=tmp,
        )
        try:
            assert p.read_until(b"/ commands", timeout=8.0), f"TUI did not start: {p.buf[-400:]!r}"
            p.send(b"/road\r")
            ok = p.read_until([b"alpha", b"backup hub", b"legacy-box", b"outdated client"], timeout=8.0)
            assert ok, f"Missing expected P2.1 /road picker labels. buf={p.buf[-1200:]!r}"
            assert "events --once" in received, f"Expected Unix socket query, got {received!r}"
            if os.path.exists(poison_log):
                calls = [ln.strip() for ln in open(poison_log).read().splitlines() if ln.strip()]
                bad = [c for c in calls if "--once" in c or c.startswith("status") or c.startswith("services")]
                assert not bad, f"Discovery subprocesses should NOT be spawned when Unix socket succeeds: {bad!r}"
        finally:
            p.close()
            stop.set()
            th.join(timeout=2)
    print("        PASS")


def test_replay_eviction_410_and_resync():
    print("  [2/2] Explicit replay eviction (HTTP 410) and seamless client resync...")
    with tempfile.TemporaryDirectory() as tmp:
        prov = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LargeStreamProvider)
        prov_port = prov.server_address[1]
        pt = threading.Thread(target=prov.serve_forever, daemon=True)
        pt.start()

        home = os.path.join(tmp, "home")
        os.makedirs(home, exist_ok=True)
        env = os.environ.copy()
        env["HOME"] = home
        env["ABRA_MAX_REPLAY_BYTES"] = "4096"
        env["TERM"] = "xterm-256color"

        token = "p2-test-token"
        srv_proc = subprocess.Popen(
            [
                *CMD, "serve", "--token", token, "--port", "0",
                "--no-plugins",
                "--provider", "openai", "--base-url", f"http://127.0.0.1:{prov_port}/v1",
                "--api-key", "test-key",
            ],
            cwd=tmp,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        url = srv_proc.stderr.readline().split()[-1]
        srv_port = int(url.rsplit(":", 1)[1])
        try:
            # Create session and run a large streaming turn, capturing real SSE event IDs
            sess = api(url, token, "sessions", {"ephemeral": False}, status=201)
            sid = sess["id"]

            stream = api(url, token, f"sessions/{sid}/prompt", {"message": "generate big stream"}, stream=True)
            assert "FINAL_MARKER" in stream, f"missing FINAL_MARKER in stream"
            ids = [int(ln[4:].strip()) for ln in stream.splitlines() if ln.startswith("id: ")]
            assert len(ids) >= 5, f"expected multiple SSE event IDs, got {ids[:10]}"
            early_id = ids[0]
            late_id = ids[-1]

            # Request /events with the genuine early SSE id (which was evicted by ABRA_MAX_REPLAY_BYTES=4096)
            conn = http.client.HTTPConnection("127.0.0.1", srv_port, timeout=5)
            conn.request(
                "GET",
                f"/v1/sessions/{sid}/events",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Last-Event-ID": str(early_id),
                },
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 410, f"Expected HTTP 410 for evicted cursor {early_id}, got {resp.status}: {body}"
            assert body.get("error") == "event_expired", f"Unexpected error: {body}"
            assert body.get("resync") is True, f"Expected resync:true, got {body}"
            assert body.get("firstEvent", 0) > early_id, f"Expected firstEvent > {early_id}, got {body}"
            assert body.get("lastEvent", 0) == late_id, f"Expected lastEvent == {late_id}, got {body}"

            # Confirm a retained late cursor still succeeds (200)
            conn2 = http.client.HTTPConnection("127.0.0.1", srv_port, timeout=5)
            conn2.request(
                "GET",
                f"/v1/sessions/{sid}/events",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Last-Event-ID": str(body["firstEvent"]),
                },
            )
            resp2 = conn2.getresponse()
            resp2.read()
            conn2.close()
            assert resp2.status == 200, f"Expected 200 for retained firstEvent, got {resp2.status}"

            # Also verify a TUI client attached to this server completes a big turn cleanly without failing
            tui = PtySession(
                [*CMD, "--connect", url, "--token", token, "--no-plugins"],
                env=env,
                cwd=tmp,
            )
            try:
                assert tui.read_until(b"/ commands", timeout=8.0), f"Remote TUI did not start: {tui.buf[-400:]!r}"
                tui.send(b"hello big\r")
                ok = tui.read_until([b"FINAL_MARKER", b"Follow up"], timeout=12.0)
                assert ok, f"Remote TUI did not complete big turn cleanly: {tui.buf[-800:]!r}"
                assert b"Event stream expired. Could not refresh tab." not in tui.buf
            finally:
                tui.close()
        finally:
            srv_proc.terminate()
            try:
                srv_proc.wait(timeout=3)
            except Exception:
                srv_proc.kill()
            prov.shutdown()
    print("        PASS")


if __name__ == "__main__":
    print("Running Milestone P2 tests...")
    test_unix_socket_discovery_and_degraded_ui()
    test_replay_eviction_410_and_resync()
    print("ALL MILESTONE P2 TESTS PASSED")
