#!/usr/bin/env python3
"""End-to-end regression tests for Milestone P0 (P0.2, P0.3, P0.4, P0.5)."""
import http.server
import json
import os
import re
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_steering import Terminal


class MockProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n))
        msgs = body.get("messages", [])
        last = msgs[-1]["content"] if msgs else ""
        if isinstance(last, list):
            last = " ".join(p.get("text", "") for p in last if isinstance(p, dict))
        with self.server.lock:
            self.server.prompts.append(last)
        delay = getattr(self.server, "delay_s", 0.0)
        if delay > 0:
            time.sleep(delay)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        text = "reply:" + last.splitlines()[-1]
        if getattr(self.server, "split_deltas", False):
            half = max(1, len(text) // 2)
            for part, reason in [(text[:half], None), (text[half:], "stop")]:
                chunk = {"choices": [{"delta": {"content": part}, "finish_reason": reason}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                if reason is None:
                    time.sleep(0.25)
        else:
            chunk = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class CountingProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, target):
        self.target = target
        self.lock = threading.Lock()
        self.prompt_conns = 0
        self.prompt_reqs = 0
        self.events_reqs = 0
        self.drop_first_prompt_after_delta = threading.Event()
        super().__init__(addr, ProxyHandler)


class ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            up = socket.create_connection(self.server.target, timeout=5)
        except OSError:
            return
        with up:
            self.request.settimeout(0.1)
            up.settimeout(0.1)
            stop = threading.Event()
            seen_prompt_conn = False
            drop_this = False
            buf = bytearray()

            def c2u():
                nonlocal seen_prompt_conn, drop_this
                try:
                    while not stop.is_set():
                        try:
                            chunk = self.request.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            stop.set()
                            break
                        buf.extend(chunk)
                        while b"\r\n" in buf:
                            idx = buf.index(b"\r\n")
                            line = bytes(buf[:idx])
                            del buf[: idx + 2]
                            if b"POST /v1/sessions/" in line and b"/prompt " in line:
                                with self.server.lock:
                                    self.server.prompt_reqs += 1
                                    if not seen_prompt_conn:
                                        seen_prompt_conn = True
                                        self.server.prompt_conns += 1
                                if self.server.drop_first_prompt_after_delta.is_set():
                                    self.server.drop_first_prompt_after_delta.clear()
                                    drop_this = True
                            elif b"GET /v1/sessions/" in line and b"/events " in line:
                                with self.server.lock:
                                    self.server.events_reqs += 1
                        up.sendall(chunk)
                except OSError:
                    stop.set()

            def u2c():
                nonlocal drop_this
                seen_delta = False
                try:
                    while not stop.is_set():
                        try:
                            chunk = up.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            stop.set()
                            break
                        if drop_this and b"event: delta" in chunk and not seen_delta:
                            seen_delta = True
                            # Forward the first delta, then sever TCP before done!
                            cut = chunk.find(b"\n\n", chunk.find(b"event: delta"))
                            if cut != -1:
                                self.request.sendall(chunk[: cut + 2])
                            stop.set()
                            break
                        self.request.sendall(chunk)
                except OSError:
                    stop.set()

            t1 = threading.Thread(target=c2u, daemon=True)
            t2 = threading.Thread(target=u2c, daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()


def start_server(cmd, root, port, provider_port):
    env = dict(PATH=os.environ["PATH"], HOME=str(root))
    proc = subprocess.Popen(
        [
            *cmd,
            "serve",
            "--no-plugins",
            "--port",
            str(port),
            "--token",
            "p0-tok",
            "--provider",
            "openai",
            "--base-url",
            f"http://127.0.0.1:{provider_port}/v1",
            "--api-key",
            "mock",
        ],
        cwd=root,
        env=env,
        stderr=subprocess.PIPE,
        text=True,
    )
    line = proc.stderr.readline().strip()
    assert line.endswith(f"http://127.0.0.1:{port}"), f"unexpected server startup: {line}"
    return proc


def test_p02_phases_and_p05_reuse(cmd):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockProvider) as prov:
            prov.lock = threading.Lock()
            prov.prompts = []
            prov.delay_s = 0.45
            prov.split_deltas = False
            threading.Thread(target=prov.serve_forever, daemon=True).start()

            with socket.create_server(("127.0.0.1", 0)) as s:
                srv_port = s.getsockname()[1]
            srv = start_server(cmd, root, srv_port, prov.server_port)
            try:
                with CountingProxy(("127.0.0.1", 0), ("127.0.0.1", srv_port)) as proxy:
                    threading.Thread(target=proxy.serve_forever, daemon=True).start()
                    url = f"http://127.0.0.1:{proxy.server_address[1]}"
                    tty = Terminal([*cmd, "--connect", url, "--token", "p0-tok"], root)
                    try:
                        tty.expect(b"What would you like")
                        # P0.2: Verify immediate Sending... and server phase Waiting for provider
                        tty.send(b"phase-check\r")
                        tty.expect(b"Sending...", timeout=3)
                        tty.expect(b"Waiting for provider", timeout=5)
                        tty.expect(b"reply:phase-check", timeout=8)
                        tty.expect(b"Follow up", timeout=5)

                        # P0.5: Send 4 more prompts and verify persistent connection reuse
                        prov.delay_s = 0.0
                        for i in range(4):
                            tty.send(f"reuse-{i}\r".encode())
                            tty.expect(f"reply:reuse-{i}".encode(), timeout=8)
                            tty.expect(b"Follow up", timeout=5)

                        with proxy.lock:
                            assert proxy.prompt_reqs == 5, f"expected 5 prompt reqs, got {proxy.prompt_reqs}"
                            assert proxy.prompt_conns == 1, f"expected 1 pooled stream conn for 5 prompts, got {proxy.prompt_conns}"

                        # P0.3: Drop mid-stream after first delta over explicit HTTP and verify automatic /events resume
                        prov.split_deltas = True
                        proxy.drop_first_prompt_after_delta.set()
                        tty.send(b"resume-me\r")
                        tty.expect(b"reply:resume-me", timeout=10)
                        tty.expect(b"Follow up", timeout=5)
                        with proxy.lock:
                            assert proxy.events_reqs >= 1, f"expected /events resume, got {proxy.events_reqs}"
                        with prov.lock:
                            assert sum(1 for p in prov.prompts if "resume-me" in p) == 1, prov.prompts
                    finally:
                        tty.close()
                    proxy.shutdown()
            finally:
                srv.terminate()
                srv.wait(timeout=5)
            prov.shutdown()
    print("PASS P0.2 (Sending... + Waiting for provider), P0.3 (HTTP /events resume), P0.5 (5 prompts on 1 TCP conn)")


def test_p04_enter_during_reconnect(cmd):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockProvider) as prov:
            prov.lock = threading.Lock()
            prov.prompts = []
            prov.delay_s = 0.0
            prov.split_deltas = False
            threading.Thread(target=prov.serve_forever, daemon=True).start()

            with socket.create_server(("127.0.0.1", 0)) as s:
                srv_port = s.getsockname()[1]
            srv = start_server(cmd, root, srv_port, prov.server_port)
            url = f"http://127.0.0.1:{srv_port}"
            tty = Terminal([*cmd, "--connect", url, "--token", "p0-tok"], root)
            try:
                tty.expect(b"What would you like")
                tty.send(b"before-drop\r")
                tty.expect(b"reply:before-drop", timeout=8)
                tty.expect(b"Follow up", timeout=5)

                # Kill server and trigger background reconnect
                srv.terminate()
                srv.wait(timeout=5)
                tty.send(b"trigger-disconnect\r")
                tty.expect(b"Attempting to reconnect...", timeout=8)

                # P0.4: Press Enter during reconnect -> must queue and auto-dispatch once reconnected!
                tty.send(b"queued-during-reconnect\r")
                tty.expect(b"message queued", timeout=5)

                # Bring server back up; queued message must auto-send with zero extra Enter!
                srv = start_server(cmd, root, srv_port, prov.server_port)
                tty.expect(b"Reconnected.", timeout=10)
                tty.expect(b"reply:queued-during-reconnect", timeout=10)
                tty.expect(b"Follow up", timeout=5)

                with prov.lock:
                    q_count = sum(1 for p in prov.prompts if "queued-during-reconnect" in p)
                    assert q_count == 1, f"expected exactly 1 execution, got {q_count}: {prov.prompts}"
            finally:
                tty.close()
                srv.terminate()
                srv.wait(timeout=5)
            prov.shutdown()
    print("PASS P0.4 (Enter during reconnect queues with requestId and auto-dispatches once reconnected)")


if __name__ == "__main__":
    cmd = sys.argv[1:] if len(sys.argv) > 1 else ["/home/sky/projects/abra/build/abra_a64"]
    test_p02_phases_and_p05_reuse(cmd)
    test_p04_enter_during_reconnect(cmd)
    print("ALL MILESTONE P0 TESTS PASSED")
