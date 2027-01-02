"""The agent's activity pipe and MCP stdout must each carry whole records."""
import fcntl
import http.server
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import time

from test_activity import Provider, setup
from test_mcp_parallel import content, line, next_reply, rpc
from test_steering import Terminal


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
            text = ''.join(b.get('text', '') for b in req['params'].get('prompt', [])).strip()
            runner = json.loads(os.environ['ABRA_TEST_RUNNER'])
            if text.endswith('soft-cards'):
                calls = [dict(jsonrpc='2.0', id=0, method='initialize'),
                         rpc(1, 'bash', command='exit 2'),
                         rpc(2, 'read', path='missing.txt'),
                         rpc(3, 'subagent')]
                subprocess.run([*runner, *server['args']], input=b''.join(map(line, calls)),
                               capture_output=True, check=True, timeout=8)
                update('agent_message_chunk', content=dict(type='text', text='SOFT_DONE'))
                result = dict(stopReason='end_turn')
            elif text.endswith('hard-cards'):
                calls = [dict(jsonrpc='2.0', id=0, method='initialize'),
                         rpc(1, 'bash', command='exit 127')]
                subprocess.run([*runner, *server['args']], input=b''.join(map(line, calls)),
                               capture_output=True, check=True, timeout=8)
                update('tool_call', title='abra-read', rawInput=dict(path='denied'), toolCallId='denied', status='pending')
                update('tool_call_update', toolCallId='denied', status='failed',
                       rawOutput={'message': 'MCP error -32001: Request timed out'})
                update('agent_message_chunk', content=dict(type='text', text='HARD_DONE'))
                result = dict(stopReason='end_turn')
            else:
                # A third read was rejected by the peer without reaching MCP.
                # Delayed notifications replay that rejection first.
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
            # Blocking collect waits for a running background job without polling.
            server.release.clear()
            job = start([task])
            wait_req = rpc('wait-collect', 'subagent', job=job, action='collect')
            wait_req['params']['_meta'] = dict(progressToken='collect-tok')
            send(wait_req, rpc('read-during-wait', 'read', path='build.sh'))
            assert reply()['id'] == 'read-during-wait'
            assert 'running 0/1' in content(control(job, 'status'))
            # Cancelling a waiting collect detaches the waiter without killing the job.
            send(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId='wait-collect')))
            send(rpc('detached', 'wait', job=job), rpc('status', 'wait', job=job, action='status'))
            status = reply()
            assert status['id'] == 'status' and 'running 0/1' in content(status), status
            send(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId='detached')),
                 rpc('wait-collect-2', 'wait', job=job))
            assert 'running 0/1' in content(control(job, 'status'))
            server.release.set()
            collected = reply()
            assert collected['id'] == 'wait-collect-2' and 'Parser ready.' in content(collected), collected
            send(rpc('again', 'wait', job=job))
            assert 'error' in reply()
            assert 'error' in control(job, 'status')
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


def tool_cards(cmd, work):
    """Routine MCP errors stay non-red; real MCP and ACP failures render red."""
    calls = [dict(jsonrpc='2.0', id=0, method='initialize'),
             rpc(1, 'bash', command='exit 2'),
             rpc(2, 'read', path='missing.txt'),
             rpc(3, 'subagent'),
             rpc(4, 'bash', command='exit 127')]
    rd, wr = os.pipe()
    frames = []
    with os.fdopen(rd, 'rb') as reader:
        drain = threading.Thread(target=lambda: frames.extend(reader), daemon=True)
        drain.start()
        try:
            proc = subprocess.run([*cmd, 'mcp', '--subagents', '--activity-pipe', f'/proc/{os.getpid()}/fd/{wr}'],
                                  cwd=work, env={'HOME': str(work), 'PATH': os.environ['PATH']},
                                  input=b''.join(map(line, calls)), capture_output=True, check=True, timeout=15)
        finally:
            os.close(wr)
        drain.join(5)
        assert not drain.is_alive(), 'activity writer leaked'
    replies = {r['id']: r for r in map(json.loads, proc.stdout.splitlines())}
    for req_id, outcome in [(1, 'command_failed'), (2, 'tool_failed'), (3, 'validation_failed'), (4, 'command_failed')]:
        res = replies[req_id]['result']
        assert res['isError'] and res['_meta']['abra/outcome'] == outcome, (req_id, res)
    updates = [e for e in map(json.loads, frames[1:]) if e.get('sessionUpdate') == 'tool_call_update']
    by_call = {(e['name'], e['target']): e for e in updates}
    assert by_call[('bash', 'exit 2')]['detailOnly'] is True
    assert by_call[('read', 'missing.txt')]['detailOnly'] is True
    assert by_call[('subagent', '')]['detailOnly'] is True
    assert not by_call[('bash', 'exit 127')].get('detailOnly'), by_call[('bash', 'exit 127')]

    peer = work / 'copilot'
    peer.write_text(
        '#!/bin/sh\n'
        f'export ABRA_TEST_RUNNER={shlex.quote(json.dumps(cmd))}\n'
        f'exec python3 {shlex.quote(str(Path(__file__).resolve()))} --peer\n'
    )
    peer.chmod(0o755)
    path = f'{work}:{os.environ["PATH"]}'

    def check_soft(rows):
        soft_group = next(r for r in rows if '1 bash' in r and '1 read' in r and '1 subagent' in r)
        assert 'failed' not in soft_group and '\x1b[31m' not in soft_group, soft_group
        for needle in ('bash  exit 2', 'read  missing.txt', 'subagent'):
            row = next(r for r in rows if needle in r and '1 ' + needle.split()[0] not in r)
            assert '○ ' in row and '\x1b[31m' not in row and '× ' not in row, (needle, row)

    def check_hard(rows):
        hard_group = next(r for r in rows if '1 bash' in r and '1 read' in r and 'subagent' not in r)
        assert '\x1b[31m · 2 failed\x1b[0m' in hard_group, hard_group
        for needle in ('bash  exit 127', 'read  denied'):
            row = next(r for r in rows if needle in r)
            assert '\x1b[31m× ' in row, (needle, row)

    args = [*cmd, '--no-plugins', '--provider', 'copilot-oauth', '--subagents', '--session', 'cards.abra']
    tty = Terminal(args, work, path=path)
    try:
        tty.expect(b'\x1b[?25h')
        tty.send(b'soft-cards\r')
        tty.expect(b'SOFT_DONE')
        tty.expect('Auto · GitHub Copilot OAuth'.encode())
        tty.expect(b'\x1b[?25h')
        tty.send(b'\x0f')
        check_soft(tty.redraw(108, raw=True))
        tty.send(b'hard-cards\r')
        tty.expect(b'HARD_DONE')
        tty.expect('Auto · GitHub Copilot OAuth'.encode())
        tty.expect(b'\x1b[?25h')
        tty.send(b'\x0f')
        rows = tty.redraw(108, raw=True)
        check_soft(rows)
        check_hard(rows)
    finally:
        tty.close()

    replayed = Terminal(args, work, path=path)
    try:
        replayed.expect(b'HARD_DONE')
        replayed.expect(b'\x1b[?25h')
        collapsed = replayed.redraw(108)
        soft_row = next(i for i, r in enumerate(collapsed, 1) if '1 bash' in r and '1 read' in r and '1 subagent' in r)
        replayed.send(f'\x1b[<0;3;{soft_row}M\x1b[<0;3;{soft_row}m\x0f'.encode())
        rows = replayed.redraw(108, raw=True)
        check_soft(rows)
        check_hard(rows)
    finally:
        replayed.close()


def wait_cap_delegation(cmd, work, server):
    setup(work, server)
    (work / '.abra/settings.toml').write_text('[subagents]\nmax_parallel = 2\n')
    rd, wr = os.pipe()
    env = {'HOME': str(work), 'PATH': os.environ['PATH'], 'ABRA_BRIDGE_GENERATION': '77777'}
    proc = subprocess.Popen([*cmd, 'mcp', '--subagents', '--wait-cap-ms', '300',
                             '--activity-pipe', f'/proc/{os.getpid()}/fd/{wr}'],
                            cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    pending, events = bytearray(), bytearray()
    deadline = time.monotonic() + 25
    job_frames = []

    def send(*calls):
        proc.stdin.write(b''.join(map(line, calls)))
        proc.stdin.flush()

    def reply():
        return next_reply(proc.stdout, pending, deadline)

    def drain_jobs(predicate):
        while time.monotonic() < deadline:
            if predicate(job_frames):
                return job_frames[-1]
            event = next_reply(activity_file, events, deadline)
            if event.get('bridge') == 'jobs':
                job_frames.append(event)
        raise AssertionError(f'bridge jobs predicate timed out: {job_frames}')

    try:
        with os.fdopen(rd, 'rb') as activity_file:
            task = dict(prompt='Check parser', model='fixture/example', readonly=True)
            send(dict(jsonrpc='2.0', id=0, method='initialize'))
            assert reply()['id'] == 0

            # 1. Capped collect on an explicit background job returns a renewable
            # running snapshot well before a large caller timeout, keeping the job alive.
            server.release.clear()
            send(rpc('bg-start', 'subagent', tasks=[task], background=True))
            started = content(reply())
            assert 'running 0/1' in started, started
            job = int(started.split()[0].split('=')[1])
            drain_jobs(lambda fs: any(f['running'] == 1 and f['uncollected'] == 0 for f in fs))

            before = time.monotonic()
            send(rpc('bg-collect-cap', 'subagent', job=job, action='collect', timeout=60))
            snap = reply()
            elapsed = time.monotonic() - before
            assert snap['id'] == 'bg-collect-cap' and not snap['result']['isError'], snap
            assert elapsed < 5.0 and 'running 0/1' in content(snap), (elapsed, snap)
            assert f'wait(job={job})' in content(snap), snap

            # Job finishes while detached -> bridge reports uncollected=1 and readyJobs=[job].
            server.release.set()
            drain_jobs(lambda fs: any(f['running'] == 0 and f['uncollected'] == 1 and f['readyJobs'] == [job] for f in fs))
            send(rpc('bg-collect-done', 'wait', job=job))
            collected = reply()
            assert collected['id'] == 'bg-collect-done' and not collected['result']['isError']
            assert 'Parser ready.' in content(collected), collected
            drain_jobs(lambda fs: fs and fs[-1]['running'] == 0 and fs[-1]['uncollected'] == 0 and fs[-1]['readyJobs'] == [])

            # 2. Synchronous subagent cancelled BEFORE cap -> kills worker (preserves cancellation).
            server.release.clear()
            send(rpc('sync-cancel', 'subagent', tasks=[task]))
            child_pid = None
            while child_pid is None:
                ev = next_reply(activity_file, events, deadline)
                if ev.get('bridge') == 'jobs':
                    job_frames.append(ev)
                elif ev.get('activity') == 'subagent':
                    child_pid = ev['id']
            send(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId='sync-cancel')))
            while Path(f'/proc/{child_pid}').exists():
                assert time.monotonic() < deadline, f'cancelled auto_bg subagent leaked {child_pid}'
                time.sleep(.01)
            drain_jobs(lambda fs: fs and fs[-1]['running'] == 0 and fs[-1]['uncollected'] == 0 and fs[-1]['waiters'] == 0)

            # 3. Synchronous subagent exceeding cap -> promotes to background with running snapshot.
            server.release.clear()
            send(rpc('sync-promote', 'subagent', tasks=[task]))
            promoted = reply()
            assert promoted['id'] == 'sync-promote' and not promoted['result']['isError'], promoted
            ptxt = content(promoted)
            assert 'running 0/1' in ptxt and 'Still running; call wait(job=' in ptxt, ptxt
            pjob = int(ptxt.split()[0].split('=')[1])
            # Once promoted, cancelling a waiter only detaches without killing the job.
            send(rpc('wait-detach', 'wait', job=pjob))
            drain_jobs(lambda fs: fs and fs[-1]['waiters'] == 1)
            send(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId='wait-detach')))
            drain_jobs(lambda fs: fs and fs[-1]['waiters'] == 0 and fs[-1]['running'] == 1)
            server.release.set()
            drain_jobs(lambda fs: fs and fs[-1]['running'] == 0 and fs[-1]['uncollected'] == 1 and pjob in fs[-1]['readyJobs'])
            send(rpc('collect-promoted', 'wait', job=pjob))
            done = reply()
            assert done['id'] == 'collect-promoted' and not done['result']['isError'] and 'Parser ready.' in content(done), done
            assert done['result'].get('_meta', {}).get('abra/outcome') == 'completed', done
            drain_jobs(lambda fs: fs and fs[-1]['running'] == 0 and fs[-1]['uncollected'] == 0)

            proc.stdin.close()
            assert proc.wait(timeout=5) == 0

            # 4. Synchronous subagent completing before a generous cap preserves outcome metadata.
            fast_calls = [dict(jsonrpc='2.0', id=0, method='initialize'), rpc('fast', 'subagent', tasks=[task])]
            fast_run = subprocess.run([*cmd, 'mcp', '--subagents', '--wait-cap-ms', '5000'], cwd=work,
                                      env={'HOME': str(work), 'PATH': os.environ['PATH']},
                                      input=b''.join(map(line, fast_calls)), capture_output=True, check=True, timeout=15)
            fast_replies = {r['id']: r for r in map(json.loads, fast_run.stdout.splitlines())}
            fast = fast_replies['fast']
            assert not fast['result']['isError'] and 'Parser ready.' in content(fast), fast
            assert fast['result'].get('_meta', {}).get('abra/outcome') == 'completed', fast

            # 5. Invalid --wait-cap-ms CLI values are rejected with exit code 2.
            for bad in (['--wait-cap-ms'], ['--wait-cap-ms', 'abc'], ['--wait-cap-ms', '-5']):
                bad_run = subprocess.run([*cmd, 'mcp', *bad], cwd=work,
                                         env={'HOME': str(work), 'PATH': os.environ['PATH']},
                                         input=b'', capture_output=True, timeout=5)
                assert bad_run.returncode == 2, (bad, bad_run.returncode, bad_run.stderr)
    finally:
        server.release.set()
        os.close(wr)
        if proc.poll() is None:
            proc.stdout.close()
            proc.wait(timeout=5)
        server.shutdown()


if __name__ == '__main__':
    if sys.argv[1] == '--peer':
        sys.exit(copilot())
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(command, Path(tmp))
        backpressure(command, Path(tmp))
        cancel_one(command, Path(tmp))
        mirrored(command, Path(tmp))
        tool_cards(command, Path(tmp))
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), DelegationProvider) as server:
        delegation(command, Path(tmp), server)
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), DelegationProvider) as server:
        wait_cap_delegation(command, Path(tmp), server)
    print('PASS MCP activity framing:', *command)
