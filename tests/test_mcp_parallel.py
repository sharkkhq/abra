#!/usr/bin/env python3
"""Deterministic MCP stdio pipeline integration test."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time


LIMIT = 20


def rpc(i, name, **args):
    return dict(jsonrpc='2.0', id=i, method='tools/call', params=dict(name=name, arguments=args))


def line(obj):
    return json.dumps(obj, ensure_ascii=True, separators=(',', ':')).encode() + b'\n'


def content(reply):
    return reply['result']['content'][0]['text']


def next_reply(stream, pending, deadline):
    while b'\n' not in pending:
        ready, _, _ = select.select([stream], [], [], max(0, deadline - time.monotonic()))
        assert ready, 'MCP reply timeout'
        chunk = os.read(stream.fileno(), 65536)
        assert chunk, 'MCP stdout closed'
        pending.extend(chunk)
    raw, _, rest = pending.partition(b'\n')
    pending[:] = rest
    return json.loads(raw)


def test(cmd, work):
    home, root = work / 'home', work / 'repo'
    home.mkdir()
    root.mkdir()
    (root / 'source').write_text('before\nneedle\n')
    large = ('0123456789abcdef' * 3072).encode()
    (root / 'large').write_bytes(large)
    env = dict(HOME=str(home), PATH=os.environ['PATH'])
    proc = subprocess.Popen([*cmd, 'mcp', '--cwd', str(root)], cwd=root, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    gates, pending, deadline = [], bytearray(), time.monotonic() + LIMIT
    try:
        init = [dict(jsonrpc='2.0', id='init', method='initialize',
                     params={'protocolVersion': '2025-06-18'}),
                dict(jsonrpc='2.0', id=2, method='tools/list', params={}),
                rpc(3, 'write', path='state', content='old')]
        proc.stdin.write(b''.join(map(line, init)))
        proc.stdin.flush()
        setup = [next_reply(proc.stdout, pending, deadline) for _ in init]
        assert setup[0]['result']['protocolVersion'] == '2025-06-18'
        assert setup[2]['result']['isError'] is False

        shell_ids = list(range(10, 27))
        messages = []
        for i, ident in enumerate(shell_ids):
            os.mkfifo(root / f'gate-{i}')
            gates.append(os.open(root / f'gate-{i}', os.O_RDWR | os.O_NONBLOCK))
            command = f'touch entered-{i}; read x < gate-{i}; printf shell-{i}'
            messages.append(rpc(ident, 'bash', command=command))
        escaped = 'quoted " slash \\ id'
        messages += [rpc(escaped, 'read', path='source'),
                     rpc('grep', 'grep', pattern='needle', path='source'),
                     dict(jsonrpc='2.0', method='notifications/initialized'),
                     dict(jsonrpc='2.0', id='bad', method='tools/call', params={})]
        wire = b''.join(map(line, messages))[:-1]
        for off in range(0, len(wire), 7):
            proc.stdin.write(wire[off:off + 7])
            proc.stdin.flush()

        for i in range(17):
            while not (root / f'entered-{i}').exists():
                assert time.monotonic() < deadline, f'entered-{i} timeout'
                time.sleep(.01)
        got = {}
        for _ in range(2):
            reply = next_reply(proc.stdout, pending, deadline)
            got[reply['id']] = reply
        assert 'needle' in content(got[escaped])
        assert 'needle' in content(got['grep'])

        os.write(gates[8], b'go\n')
        reply = next_reply(proc.stdout, pending, deadline)
        assert reply['id'] == 18 and 'shell-8' in content(reply)
        got[18] = reply

        # EOF completes the deliberately partial final request and preserves
        # the open pipe for collecting every outstanding result.
        proc.stdin.close()
        for i, fd in enumerate(gates):
            if i != 8:
                os.write(fd, b'go\n')
        wanted = set(shell_ids) | {escaped, 'grep', 'bad'}
        for _ in range(len(wanted) - len(got)):
            reply = next_reply(proc.stdout, pending, deadline)
            assert reply['id'] not in got, reply
            got[reply['id']] = reply
        assert got.keys() == wanted and 'error' in got['bad']
        assert all(not got[i]['result']['isError'] for i in shell_ids)
        assert proc.wait(timeout=LIMIT) == 0, proc.stderr.read().decode(errors='replace')
        assert not pending and not proc.stdout.read()

        phase = [dict(jsonrpc='2.0', id='init2', method='initialize', params={}),
                 rpc('fail', 'bash', command='printf failed; exit 7'),
                 rpc('timeout', 'bash', command='printf started; sleep 4', timeout=1),
                 rpc('success', 'bash', command='printf success'),
                 rpc(1000, 'read', path='state'),
                 rpc('write', 'write', path='state', content='middle'),
                 rpc('edit', 'edit', path='state', old_text='middle', new_text='after'),
                 rpc('last', 'read', path='state'),
                 rpc('large', 'read', path='large')]
        run = subprocess.run([*cmd, 'mcp', '--cwd', str(root)], cwd=root, env=env,
                             input=b''.join(map(line, phase))[:-1], capture_output=True,
                             timeout=LIMIT, check=True)
        rows = [json.loads(raw) for raw in run.stdout.splitlines()]
        by_id = {row['id']: row for row in rows}
        order = [row['id'] for row in rows]
        assert len(order) == len(by_id) == len(phase)
        assert 'failed' in content(by_id['fail']) and by_id['fail']['result']['isError']
        assert '[timed out after 1s]' in content(by_id['timeout'])
        assert content(by_id['success']).startswith('success')
        assert 'old' in content(by_id[1000]) and 'after' in content(by_id['last'])
        assert order.index('timeout') < order.index('write') < order.index('edit') < order.index('last')
        assert large in content(by_id['large']).encode()
    finally:
        for fd in gates:
            try: os.write(fd, b'go\n')
            except OSError: pass
            os.close(fd)
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=2)


if __name__ == '__main__':
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(command, Path(tmp))
    print('PASS pipelined MCP tool execution:', *command)
