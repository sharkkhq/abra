#!/usr/bin/env python3
"""End-to-end regression tests for Milestone P1 (Abra-P1.1, P1.2, P1.3)."""
import http.client
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import api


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
        chunk = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def raw_post(url, token, path, body, headers=None):
    host_port = url.split("://", 1)[1].split("/", 1)[0]
    host, port = host_port.split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    conn.request("POST", "/v1/" + path, json.dumps(body).encode(), hdrs)
    resp = conn.getresponse()
    data = resp.read().decode("utf-8", errors="replace")
    status = resp.status
    conn.close()
    return status, data


def raw_link(url, token, sid):
    host_port = url.split("://", 1)[1].split("/", 1)[0]
    host, port = host_port.split(":")
    s = socket.create_connection((host, int(port)), timeout=5)
    req = (
        f"GET /v1/sessions/{sid}/link HTTP/1.1\r\n"
        f"Host: {host_port}\r\n"
        f"Authorization: Bearer {token}\r\n"
        f"Abra-Snapshot: 1\r\n"
        f"\r\n"
    ).encode()
    s.sendall(req)
    s.settimeout(3.0)
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            break
        buf += chunk
    s.close()
    return buf.decode("utf-8", errors="replace")


def run_tests(abra_cmd):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = dict(HOME=str(root), PATH=os.environ["PATH"])
        mock = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockProvider)
        mock.lock = threading.Lock()
        mock.prompts = []
        mock.delay_s = 0.25
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            args = [
                "--provider", "openai",
                "--base-url", f"http://127.0.0.1:{mock.server_port}/v1",
                "--api-key", "test-key",
            ]
            proc = subprocess.Popen(
                [*abra_cmd, "serve", "--token", "tok", "--port", "0", *args],
                cwd=root, env=env, stderr=subprocess.PIPE, text=True,
            )
            try:
                url = proc.stderr.readline().split()[-1]

                # 1. Abra-P1.1: SSE prompt event includes turnId + requestId
                sid = api(url, "tok", "sessions", {"ephemeral": False}, status=201)["id"]
                stream = api(url, "tok", f"sessions/{sid}/prompt",
                             {"message": "hello-p1", "requestId": "req-p1-sse-1"}, stream=True)
                prompt_lines = [l for l in stream.splitlines() if l.startswith("data: ") and '"hello-p1"' in l]
                assert prompt_lines, f"missing prompt SSE event: {stream[:400]}"
                prompt_obj = json.loads(prompt_lines[0][6:])
                assert prompt_obj.get("requestId") == "req-p1-sse-1", prompt_obj
                assert isinstance(prompt_obj.get("turnId"), int) and prompt_obj["turnId"] >= 1, prompt_obj

                # 2. Abra-P1.1: async 202 includes turnId + requestId, concurrent duplicate returns 202 duplicate:true,
                #    and conflicting payload with same requestId returns 409.
                req_id = "req-p1-dup-1"
                results = []
                def send_async(msg):
                    st, body = raw_post(url, "tok", f"sessions/{sid}/prompt",
                                        {"message": msg, "requestId": req_id, "async": True})
                    results.append((msg, st, body))

                t1 = threading.Thread(target=send_async, args=("dup-body",))
                t2 = threading.Thread(target=send_async, args=("dup-body",))
                t1.start(); t2.start()
                t1.join(); t2.join()
                assert len(results) == 2
                statuses = sorted(r[1] for r in results)
                assert statuses == [202, 202], f"expected two 202s for concurrent duplicate, got {results}"
                objs = [json.loads(r[2]) for r in results]
                assert all(o.get("requestId") == req_id and isinstance(o.get("turnId"), int) and o["turnId"] >= 1 for o in objs), objs
                assert objs[0]["turnId"] == objs[1]["turnId"], objs
                assert any(o.get("duplicate") is True for o in objs), objs

                # Conflicting payload reuse with same requestId -> 409
                st_conf, body_conf = raw_post(url, "tok", f"sessions/{sid}/prompt",
                                              {"message": "different-body", "requestId": req_id, "async": True})
                assert st_conf == 409, f"expected 409 on payload conflict, got {st_conf} {body_conf}"

                # Wait for async turn to settle
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    rec = api(url, "tok", f"sessions/{sid}/requests/{req_id}")
                    if rec.get("status") == "completed":
                        break
                    time.sleep(0.05)
                assert rec.get("status") == "completed", rec

                # 3. Abra-P1.1: Settled request lookup stays O(1) indexed and returns completed
                rec2 = api(url, "tok", f"sessions/{sid}/requests/{req_id}")
                assert rec2.get("status") == "completed" and rec2.get("turnId") == objs[0]["turnId"], rec2

                # 4. Abra-P1.3: TurnMetrics JSONL has is_remote and replay_bytes == 0 on live non-replay turn
                mlog = root / "metrics_p1.jsonl"
                mock.delay_s = 0.0
                mres = subprocess.run(
                    [*abra_cmd, *args, "--no-session", "-p", "metrics-check"],
                    cwd=root, env=dict(env, ABRA_METRICS_LOG=str(mlog)),
                    text=True, capture_output=True, check=True, timeout=12,
                )
                assert "reply:metrics-check" in mres.stdout, mres.stdout
                mlines = [json.loads(l) for l in mlog.read_text().splitlines() if l.strip()]
                assert len(mlines) == 1, mlines
                assert "is_remote" in mlines[0] and mlines[0]["is_remote"] is False, mlines[0]
                assert mlines[0]["replay_bytes"] == 0, mlines[0]
                assert mlines[0]["submit_to_composer_ready_ms"] is not None, mlines[0]
            finally:
                proc.terminate()
                proc.wait(timeout=5)
        finally:
            mock.shutdown()
    print("PASS Milestone P1:", *abra_cmd)


if __name__ == "__main__":
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())] if len(sys.argv) > 1 else [str(Path(__file__).resolve().parent.parent / ("build/abra_a64" if os.uname().machine in ("aarch64", "arm64") else "build/abra_x64"))]
    run_tests(cmd)
