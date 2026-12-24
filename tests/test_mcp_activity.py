"""The agent's activity pipe and MCP stdout must each carry whole records."""
import fcntl
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from test_activity import Provider, setup
from test_mcp_parallel import content, line, next_reply, rpc


def copilot():
    def update(kind, **data):
        params = dict(sessionId='peer', update=dict(sessionUpdate=kind, **data))
        print(json.dumps(dict(jsonrpc='2.0', method='session/update', params=params)), flush=True)

    for raw in sys.stdin:
        req = json.loads(raw)
        result = {}
        if req['method'] == 'initialize':
            result = dict(protocolVersion=1, agentCapabilities={})
        elif req['method'] == 'session/new':
            server, = req['params']['mcpServers']
            result = dict(sessionId='peer')
        elif req['method'] == 'session/prompt':
            # A third read was rejected by the peer without reaching MCP.
            # Delayed notifications replay that rejection first.
            runner = json.loads(os.environ['ABRA_TEST_RUNNER'])
            calls = [dict(jsonrpc='2.0', id=0, method='initialize'),
                     rpc(1, 'read', path='file-0'), rpc(2, 'read', path='file-1')]
            subprocess.run([*runner, *server['args']], input=b''.join(map(line, calls)),
                           capture_output=True, check=True, timeout=8)
            for name in ['denied', 'file-1', 'file-0']:
                update('tool_call', title='abra-read', rawInput=dict(path=name), toolCallId=name, status='pending')
                update('tool_call_update', toolCallId=name, status='failed' if name == 'denied' else 'completed',
                       rawOutput={'message': 'MCP error -32001: Request timed out'} if name == 'denied' else 'duplicate')
            update('agent_message_chunk', content=dict(type='text', text='done'))
            result = dict(stopReason='end_turn')
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)


def mirrored(cmd, work):
    peer = work / 'copilot'
    peer.write_text('#!/bin/sh\nexec python3 "$ABRA_TEST_PEER" --peer\n')
    peer.chmod(0o755)
    env = dict(HOME=str(work), PATH=f'{work}:{os.environ["PATH"]}', ABRA_TEST_RUNNER=json.dumps(cmd),
               ABRA_TEST_PEER=str(Path(__file__).resolve()))
    proc = subprocess.run([*cmd, '--no-session', '--provider', 'copilot-oauth', '--mode', 'json', 'test'],
                          cwd=work, env=env, text=True, capture_output=True, timeout=15, check=True)
    results = [e for e in map(json.loads, proc.stdout.splitlines()) if e['type'] == 'tool_result']
    metrics, = [e for e in map(json.loads, proc.stdout.splitlines()) if e['type'] == 'request_metrics']
    assert metrics['scope'] == 'acp_turn' and metrics['tool_calls'] == 3, metrics
    assert metrics['sent_ms'] <= metrics['first_tool_ms'] <= metrics['tool_ready_ms'] <= metrics['duration_ms']
    assert metrics['first_byte_ms'] <= metrics['first_text_ms'] <= metrics['duration_ms']
    assert metrics['reasoning_tokens'] is None and not metrics['warm']
    assert len(results) == 3 and sum(e['isError'] for e in results) == 1, str(results)[:250]
    assert 'MCP error -32001: Request timed out' in proc.stdout and 'duplicate' not in proc.stdout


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


def backpressure(cmd, work):
    rd, wr = os.pipe()
    out, retained = os.pipe()
    fcntl.fcntl(rd, fcntl.F_SETPIPE_SZ, 4096)
    proc = subprocess.Popen([*cmd, 'mcp', '--activity-pipe', f'/proc/{os.getpid()}/fd/{wr}'],
                            stdin=subprocess.PIPE, stdout=retained, cwd=work,
                            env={'HOME': str(work), 'PATH': os.environ['PATH']})
    try:
        with os.fdopen(out, 'rb') as reader:
            pending = bytearray()
            # Leave activity unread through a worker response, a barrier and ping.
            for req in [dict(jsonrpc='2.0', id=0, method='initialize'),
                        rpc(1, 'read', path='file-0'),
                        rpc(2, 'write', path='saved', content='ok'),
                        dict(jsonrpc='2.0', id=3, method='ping')]:
                proc.stdin.write(line(req))
                proc.stdin.flush()
                reply = next_reply(reader, pending, time.monotonic() + 5)
                assert reply['id'] == req['id'] and not reply['result'].get('isError')
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0 and os.get_blocking(retained)
    finally:
        os.close(rd)
        os.close(wr)
        os.close(retained)
        if proc.poll() is None:
            proc.kill()
            proc.wait()


class DelegationProvider(Provider):
    def do_POST(self):
        try:
            super().do_POST()
        except (BrokenPipeError, ConnectionResetError):
            # Cancelled children close their streams before the gate opens.
            if not self.server.release.is_set():
                raise


def delegation(cmd, work, server):
    setup(work, server)
    (work / '.abra/settings.toml').write_text('[subagents]\nmax_parallel = 2\n')
    (work / '.abra/mcp.toml').write_text('[servers.fixture]\ncommand = "false"\n')
    rd, wr = os.pipe()
    proc = subprocess.Popen([*cmd, 'mcp', '--subagents', '--activity-pipe', f'/proc/{os.getpid()}/fd/{wr}'],
                            cwd=work, env={'HOME': str(work), 'PATH': os.environ['PATH']},
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    pending, events = bytearray(), bytearray()
    deadline = time.monotonic() + 25

    def send(*calls):
        proc.stdin.write(b''.join(map(line, calls)))
        proc.stdin.flush()

    def reply():
        return next_reply(proc.stdout, pending, deadline)

    try:
        with os.fdopen(rd, 'rb') as activity:
            task = dict(prompt='Check parser', model='fixture/example', readonly=True)
            batch = rpc('batch', 'subagent', tasks=[task, task])
            token = 'review-"1'
            batch['params']['_meta'] = dict(progressToken=token)
            send(dict(jsonrpc='2.0', id=0, method='initialize'), batch)
            assert reply()['id'] == 0
            children = set()
            while len(children) < 2:
                event = next_reply(activity, events, deadline)
                if event.get('activity') == 'subagent':
                    children.add(event['id'])
            send(rpc(1, 'read', path='build.sh'), dict(jsonrpc='2.0', id=2, method='ping'))
            assert {reply()['id'], reply()['id']} == {1, 2}
            send(rpc('list', 'mcp'))
            assert 'fixture' in content(reply())
            write = rpc(3, 'write', path='after', content='ok')
            write['params']['_meta'] = dict(progressToken=0)
            send(write)
            updates = [reply(), reply()]
            assert all(u['method'] == 'notifications/progress' and u['params']['progress'] > 0 for u in updates)
            assert {u['params']['progressToken'] for u in updates} == {token, 0}
            assert not (work / 'after').exists()
            send(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId='batch')))
            assert reply()['id'] == 3
            while children:
                event = next_reply(activity, events, deadline)
                if event.get('activity') == 'failed':
                    pid = event['id']
                    children.remove(pid)
                    while Path(f'/proc/{pid}').exists():
                        assert time.monotonic() < deadline, f'leaked subagent {pid}'
                        time.sleep(.01)
            def start(tasks):
                send(rpc('start', 'subagent', tasks=tasks, background=True))
                text = content(reply())
                assert 'running 0/' in text, text
                return int(text.split()[0].split('=')[1])

            def control(job, action):
                send(rpc('control', 'subagent', job=job, action=action))
                return reply()

            def until(job, state):
                while time.monotonic() < deadline:
                    text = content(control(job, 'status'))
                    if state in text:
                        return text
                    time.sleep(.02)
                raise AssertionError(text)

            job = start([task, dict(task, prompt='Quick review')])
            send(rpc('overlap', 'subagent', tasks=[task], background=True))
            assert 'parallelism' in reply()['error']['message']
            send(rpc('write', 'write', path='independent', content='ok'))
            assert reply()['id'] == 'write'
            partial = until(job, 'running 1/2')
            assert '=== [2]' in partial and 'Quick review complete.' in partial, partial
            assert 'cancelled 1/2' in content(control(job, 'cancel'))
            assert '=== [2]' in content(control(job, 'collect'))
            assert 'error' in control(job, 'status')
            job = start([dict(task, prompt='invalid\0prompt')])
            assert 'embedded NUL' in until(job, 'failed 1/1')
            assert control(job, 'collect')['result']['isError']
            job = start([task])
            server.release.set()
            assert 'Parser ready.' in until(job, 'completed 1/1')
            assert 'Parser ready.' in content(control(job, 'collect'))
            assert 'error' in control(job, 'collect')
            send(rpc(4, 'subagent', tasks=[task]))
            assert 'Parser ready.' in content(reply())
            server.release.clear()
            start([dict(task, description='Disconnect test')])
            while True:
                event = next_reply(activity, events, deadline)
                if event.get('activity') == 'subagent' and event.get('data') == 'Disconnect test · fixture/example':
                    child = Path(f"/proc/{event['id']}")
                    break
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
            while child.exists():
                assert time.monotonic() < deadline, 'background child survived disconnect'
                time.sleep(.01)
    finally:
        server.release.set()
        os.close(wr)
        if proc.poll() is None:
            proc.stdout.close()
            proc.wait(timeout=5)
        server.shutdown()


def cancel_one(cmd, work):
    rd, wr = os.pipe()
    proc = subprocess.Popen([*cmd, 'mcp', '--activity-pipe', f'/proc/{os.getpid()}/fd/{wr}'],
                            cwd=work, env={'HOME': str(work), 'PATH': os.environ['PATH']},
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        with os.fdopen(rd, 'rb') as activity:
            pending = bytearray()
            deadline = time.monotonic() + 8
            proc.stdin.write(line(dict(jsonrpc='2.0', id=0, method='initialize')))
            proc.stdin.write(line(rpc('abc', 'bash', command='exec sleep 30')))
            proc.stdin.flush()
            assert next_reply(activity, pending, deadline) == {}
            start = next_reply(activity, pending, deadline)
            shell = next_reply(activity, pending, deadline)
            assert start['sessionUpdate'] == 'tool_call' and shell['activity'] == 'shell'
            proc.stdin.write(line(rpc(1, 'read', path='file-1')))
            # An ordered call must not prevent a cancellation from reaching a
            # worker in front of it. A cancelled queued write must never run.
            proc.stdin.write(line(rpc(2, 'write', path='cancelled', content='bad')))
            proc.stdin.write(line(rpc(3, 'write', path='after', content='ok')))
            proc.stdin.write(line(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId=2))))
            proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":"a\\u0062c"}}\n')
            # Drain activity concurrently with the large read result.
            os.close(wr)
            wr = -1
            frames = []
            drain = threading.Thread(target=lambda: frames.extend(activity), daemon=True)
            drain.start()
            stdout, _ = proc.communicate(timeout=8)
            drain.join(5)
            assert proc.returncode == 0 and not drain.is_alive()
            assert [r['id'] for r in map(json.loads, stdout.splitlines())] == [0, 1, 3]
            assert not (work / 'cancelled').exists() and (work / 'after').read_text() == 'ok'
            events = list(map(json.loads, frames))
            assert any(e.get('activity') == 'failed' and e['id'] == shell['id'] for e in events)
            assert any(e.get('toolCallId') == start['toolCallId'] and e['status'] == 'failed'
                       and e['outcome'] == 'cancelled' for e in events)
    finally:
        if wr >= 0:
            os.close(wr)
        if proc.poll() is None:
            proc.kill()
            proc.wait()


if __name__ == '__main__':
    if sys.argv[1] == '--peer':
        sys.exit(copilot())
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(command, Path(tmp))
        backpressure(command, Path(tmp))
        cancel_one(command, Path(tmp))
        mirrored(command, Path(tmp))
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), DelegationProvider) as server:
        delegation(command, Path(tmp), server)
    print('PASS MCP activity framing:', *command)
