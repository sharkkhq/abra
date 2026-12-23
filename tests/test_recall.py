#!/usr/bin/env python3
"""Branch-local virtual session recall through the real CLI tool dispatcher."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = body["messages"]
        Provider.requests.append(messages)
        non_system = [m for m in messages if m.get("role") != "system"]
        last = non_system[-1]
        user_messages = [m for m in messages if m.get("role") == "user"]
        prompt = last["content"] if last["role"] == "user" else user_messages[-1]["content"]
        calls = {
            "seed": [
                ("read", {"path": "session:1-5", "offset": 2, "limit": 1}),
                ("read", {"path": "session:3", "offset": 1, "limit": 10}),
                ("read", {"paths": ["ordinary.txt", "session:2"]}),
                ("grep", {"pattern": "needle", "path": "session:1-5", "case_insensitive": True}),
                ("grep", {"pattern": "tool_calls", "path": "session:2"}),
            ],
            "probe-errors": [
                ("read", {"path": "session:0"}),
                ("read", {"path": "session:2-1"}),
                ("read", {"path": "session:184"}),
                ("read", {"path": "session:not-a-range"}),
                ("grep", {"pattern": "[", "path": "session:1"}),
                ("grep", {"pattern": "NEEDLE", "path": ""}),
            ],
        }.get(prompt, [])
        current_start = max(i for i, m in enumerate(non_system)
                            if m.get("role") == "user" and m.get("content") == prompt)
        tool_index = len([m for m in non_system[current_start + 1:] if m.get("role") == "tool"])
        if "contains NEEDLE" in prompt and last["role"] == "user":
            call = ("read", {"path": "huge.txt"})
            delta = dict(tool_calls=[dict(index=0, id="seed-huge", type="function",
                         function=dict(name=call[0], arguments=json.dumps(call[1])))])
            chunk = dict(choices=[dict(delta=delta, finish_reason="tool_calls")])
        elif calls and tool_index < len(calls):
            turn = len(user_messages)
            call = calls[tool_index]
            delta = dict(tool_calls=[dict(index=0, id=f"recall-{turn}-{tool_index}", type="function",
                         function=dict(name=call[0], arguments=json.dumps(call[1])))])
            chunk = dict(choices=[dict(delta=delta, finish_reason="tool_calls")])
        else:
            chunk = dict(choices=[dict(delta=dict(content="DONE_RECALL"), finish_reason="stop")])
        payload = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def tool_results(messages):
    return [m for m in messages if m.get("role") == "tool"]


def run(cmd, home, cwd, *args):
    env = dict(HOME=str(home), PATH=os.environ["PATH"])
    proc = subprocess.run([*cmd, "--no-plugins", *args], cwd=cwd, env=env,
                          text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return proc


def exercise(cmd, root):
    home = root / "home"
    project = root / "project"
    home.mkdir()
    project.mkdir()
    (project / ".git").mkdir()
    (project / "ordinary.txt").write_text("ordinary file content\n")
    (project / "huge.txt").write_text("界" * 100000)
    config = home / ".abra"
    config.mkdir()
    (config / "providers.toml").write_text(
        'version = 1\nactive = "fixture"\n[[provider]]\nname = "fixture"\n'
        'wire = "openai-compat"\ndefault_model = "mock"\napi_key = "local"\n'
        f'base_url = "http://127.0.0.1:{Provider.server_port}/v1"\n'
    )

    run(cmd, home, project, "-p", "contains NEEDLE in user evidence\n第二行\nthird")
    Provider.requests.clear()
    run(cmd, home, project, "--continue", "-p", "seed")
    requests = Provider.requests[:]
    assert len(requests) >= 6, len(requests)
    results = [m for req in requests for m in tool_results(req)]
    by_text = [m["content"] for m in results]

    paged = next(x for x in by_text if "[showing lines 2-2" in x)
    assert "1: [user] 2: 第二行" in paged and "contains NEEDLE" not in paged, paged
    # The saved tool message includes the path, range and truncation marker.
    assert " of 11] [continue: session:1-5 offset=3 limit=1]" in paged, paged

    huge = next(x for x in by_text if "[continue: session:3@" in x)
    assert huge.startswith("3: [tool] 1: huge.txt\n3: [tool] 2: [lines 1-1 of 1]\n3: [tool] 3: 界")
    assert huge.count("3: [tool]") == 3 and "offset=3 limit=10" in huge, huge[-120:]
    assert huge.encode("utf-8")[-1:] == b"\n"

    mixed = next(x for x in by_text if x.startswith("ordinary.txt\n[lines 1-1 of 1]"))
    assert "ordinary file content" in mixed and "=== session:2 ===" in mixed, mixed
    assert "tool_calls" in mixed and '"name":"read"' in mixed, mixed

    ranged = next(x for x in by_text if "contains NEEDLE" in x and "[showing lines" not in x)
    assert "1: [user]" in ranged and "second branch" not in ranged, ranged
    calls = next(x for x in by_text if "2: [assistant]" in x and "tool_calls:" in x)
    assert '"name":"read"' in calls, calls

    Provider.requests.clear()
    run(cmd, home, project, "--continue", "-p", "probe-errors")
    errors = [m["content"] for m in tool_results(Provider.requests[-1]) if m['tool_call_id'].startswith('recall-3-')]
    assert sum("Error: invalid session history range" in text for text in errors) >= 3, errors
    assert sum("Error: session message range does not exist" in text for text in errors) >= 1, errors
    assert any("No matches found in session history" in text for text in errors), errors
    assert any(text == "No matches found.\n" for text in errors), errors

    Provider.requests.clear()
    run(cmd, home, project, "-p", "second branch")
    assert "contains NEEDLE" not in str(Provider.requests), Provider.requests


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: test_recall.py ABRA [QEMU ...]")
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(("127.0.0.1", 0), Provider) as server:
        Provider.server_port = server.server_port
        Provider.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(cmd, Path(tmp))
        finally:
            server.shutdown()
    print("PASS branch-local session recall:", *cmd)


if __name__ == "__main__":
    main()
