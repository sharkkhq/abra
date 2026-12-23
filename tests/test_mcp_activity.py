"""The agent's activity pipe and MCP stdout must each carry whole records."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


def test(cmd, work):
    expected = {f'file-{i}': chr(65 + i) * 48000 for i in range(8)}
    for name, body in expected.items():
        (work / name).write_text(body)
    calls = [('initialize', {})] + [('tools/call', dict(name='read', arguments={'path': name})) for name in expected]
    wire = ''.join(json.dumps(dict(jsonrpc='2.0', id=i, method=m, params=p)) + '\n'
                   for i, (m, p) in enumerate(calls))
    rd, wr = os.pipe()
    frames = []
    with os.fdopen(rd, 'rb') as reader:
        drain = threading.Thread(target=lambda: frames.extend(reader), daemon=True)
        drain.start()
        try:
            proc = subprocess.run([*cmd, 'mcp', '--activity-pipe', f'/proc/{os.getpid()}/fd/{wr}'],
                                  cwd=work, env={'HOME': str(work), 'PATH': os.environ['PATH']},
                                  input=wire, capture_output=True, text=True, check=True, timeout=15)
        finally:
            os.close(wr)
        drain.join(5)
        assert not drain.is_alive(), 'activity writer leaked'
    replies = list(map(json.loads, proc.stdout.splitlines()))
    assert sorted(r['id'] for r in replies) == list(range(len(calls)))
    for reply in replies:
        if reply['id']:
            path = calls[reply['id']][1]['arguments']['path']
            assert expected[path] in reply['result']['content'][0]['text']
    assert frames.pop(0) == b'{}\n'
    started, done = {}, set()
    for e in map(json.loads, frames):
        key = e['toolCallId']
        if e['sessionUpdate'] == 'tool_call':
            assert key not in started
            started[key] = e['target']
        else:
            assert key not in done and started[key] == e['target']
            assert e['status'] == 'completed' and expected[e['target']] in e['rawOutput']
            done.add(key)
    assert done == started.keys() and sorted(started.values()) == sorted(expected)


if __name__ == '__main__':
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(command, Path(tmp))
    print('PASS MCP activity framing:', *command)
