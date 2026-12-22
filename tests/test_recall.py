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
        self.server.requests.append(messages)
        non_system = [m for m in messages if m.get("role") != "system"]
        last = non_system[-1]
        user_messages = [m for m in non_system if m.get("role") == "user"]
        prompt = last["content"] if last["role"] == "user" else user_messages[-1]["content"]
        calls = {
            "seed": [
                ("read", {"path": "session:1-3"}),
                ("read", {"path": "session:2-3", "offset": 2, "limit": 1}),
                ("read", {"paths": ["ordinary.txt", "session:1"]}),
                ("grep", {"pattern": "NEEDLE", "path": "session:", "case_insensitive": True}),
            ],
            "probe-errors": [
                ("read", {"path": "session:0"}),
                ("read", {"path": "session:2-1"}),
                ("read", {"path": "session:184"}),
                ("read", {"path": "session:not-a-range"}),
                ("grep", {"pattern": "[", "path": "session:"}),
                ("grep", {"pattern": "NEEDLE", "path": ""}),
            ],
        }.get(prompt, [])
        current_start = max(i for i, m in enumerate(non_system)
                            if m.get("role") == "user" and m.get("content") == prompt)
        tool_index = len([m for m in non_system[current_start + 1:] if m.get("role") == "tool"])
        if calls and tool_index < len(calls):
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
                          text=True, capture_output=True, timeout=20)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return proc


def exercise(cmd, root):
    home = root / "home"
    project = root / "project"
    home.mkdir()
    project.mkdir()
    (project / ".git").mkdir()
    (project / "ordinary.txt").write_text("ordinary file content\n")
    config = home / ".abra"
    config.mkdir()
    (config / "providers.toml").write_text(
        'version = 1\nactive = "fixture"\n[[provider]]\nname = "fixture"\n'
        'wire = "openai-compat"\ndefault_model = "mock"\napi_key = "local"\n'
        f'base_url = "http://127.0.0.1:{Provider.server_port}/v1"\n'
    )
    run(cmd, home, project, "-p", "contains NEEDLE in user evidence")
    Provider.requests.clear()
    run(cmd, home, project, "--continue", "-p", "seed")
    requests = Provider.requests[:]
    assert len(requests) >= 5, len(requests)
    results = [m for req in requests for m in tool_results(req)]
    by_text = [m["content"] for m in results]
    range_text = next(x for x in by_text if "=== session:" not in x and "1: [user]" in x)
    assert "contains NEEDLE in user evidence" in range_text, range_text
    assert "2: [assistant] DONE_RECALL" in range_text, range_text
    assert "3: [user] seed" in range_text, range_text
    paged = next(x for x in by_text if "[showing messages 2-2 of 2]" in x)
    assert "3: [user] seed" in paged and "2: [assistant]" not in paged, paged
    mixed = next(x for x in by_text if "=== ordinary.txt ===" in x)
    assert "ordinary file content" in mixed and "1: [user]" in mixed and "=== session:1 ===" in mixed, mixed
    grep = next(x for x in by_text if "1: [user]" in x and "NEEDLE" in x and "[showing messages" not in x)
    assert "contains NEEDLE in user evidence" in grep, grep

    Provider.requests.clear()
    run(cmd, home, project, "--continue", "-p", "probe-errors")
    errors = [m["content"] for req in Provider.requests for m in tool_results(req)]
    assert sum("Error: invalid session history range" in text for text in errors) >= 2, errors
    assert sum("Error: session message range does not exist" in text for text in errors) >= 1, errors
    assert any("No matches found in session history" in text for text in errors), errors
    assert any(text == "No matches found.\n" for text in errors), errors

    Provider.requests.clear()
    run(cmd, home, project, "-p", "new branch secret")
    assert "contains NEEDLE in user evidence" not in str(Provider.requests), Provider.requests
    assert '"content": "seed"' not in str(Provider.requests), Provider.requests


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
