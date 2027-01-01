#!/usr/bin/env python3
"""Deterministic MCP stdio pipeline integration test."""
import json
import os
from pathlib import Path
import resource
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
        bash = next(t for t in setup[1]['result']['tools'] if t['name'] == 'bash')
        assert {'expected_exit_codes', 'background'} <= bash['inputSchema']['properties'].keys()
        wait = next(t for t in setup[1]['result']['tools'] if t['name'] == 'wait')
        assert {'job', 'action', 'pid', 'path', 'timeout'} <= wait['inputSchema']['properties'].keys()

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
                 rpc('lookup', 'bash', command='command -v abra_missing_example'),
                 rpc('search', 'bash', command='grep -E "absent|other$" source'),
                 rpc('redirect', 'bash', command='test -f source > absent/output'),
                 rpc('syntax', 'bash', command='test -f source &&'),
                 rpc('missing', 'bash', command='grep needle absent'),
                 rpc('required', 'bash', command='test -f source && false'),
                 rpc('probe', 'bash', command='printf absent; exit 75', expected_exit_codes=[0, 7, 75]),
                 rpc('invalid', 'bash', command='touch invalid', expected_exit_codes=[1, '7']),
                 rpc('reserved', 'bash', command='touch invalid', expected_exit_codes=[127]),
                 rpc('timeout', 'bash', command='(sleep 1.05; touch late) & wait', timeout=1),
                 rpc('exit124', 'bash', command='(sleep .1; touch expected) >/dev/null 2>&1 & exit 124'),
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
        for key in ('lookup', 'search'):
            assert not by_id[key]['result']['isError'] and '[exit 1 |' in content(by_id[key])
        assert not by_id['probe']['result']['isError'] and 'absent\n[exit 75 |' in content(by_id['probe'])
        for key in ('missing', 'required', 'redirect', 'syntax', 'timeout', 'exit124', 'invalid', 'reserved'):
            assert by_id[key]['result']['isError'], by_id[key]
        assert not (root / 'invalid').exists()
        assert '[timed out after 1s]' in content(by_id['timeout'])
        assert not (root / 'late').exists() and (root / 'expected').exists()
        assert '[exit 124' in content(by_id['exit124']) and 'timed out' not in content(by_id['exit124'])
        for key, outcome in [('fail', 'command_failed'), ('success', 'completed'),
                             ('timeout', 'timed_out'), ('exit124', 'command_failed')]:
            assert by_id[key]['result']['_meta']['abra/outcome'] == outcome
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
            proc.kill()
            proc.wait(timeout=2)


def waits(cmd, root):
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    pending, deadline = bytearray(), time.monotonic() + LIMIT
    os.mkfifo(root / 'gate')
    with subprocess.Popen([*cmd, 'mcp'], cwd=root, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, start_new_session=True) as proc:
        def send(*calls):
            proc.stdin.write(b''.join(map(line, calls)))
            proc.stdin.flush()

        def receive(key):
            reply = next_reply(proc.stdout, pending, deadline)
            assert reply['id'] == key, reply
            return reply

        def wait(key, **args):
            send(rpc(key, 'wait', **args))
            return receive(key)

        def start(key, command):
            send(rpc(key, 'bash', background=True, command=command))
            token = content(receive(key)).split()[0]
            assert token.startswith('job='), token
            return int(token[4:])

        try:
            send(dict(jsonrpc='2.0', id=0, method='initialize'))
            receive(0)
            job = start('start', 'read x < gate; printf released')
            assert 'running' in content(wait('status', job=job, action='status'))
            assert 'error' in wait('mixed', job=job, path='gate')
            assert 'error' in wait('invalid', job=job, timeout=0)
            before = time.monotonic()
            send(rpc('snapshot', 'wait', job=job, timeout=1), rpc('ordered', 'write', path='after-wait', content='ok'))
            assert 'running' in content(receive('snapshot'))
            assert time.monotonic() - before >= .9
            assert not receive('ordered')['result']['isError']
            send(rpc('collect', 'wait', job=job), rpc('other', 'bash', command='printf independent'))
            assert 'independent' in content(receive('other'))
            with (root / 'gate').open('r+b', buffering=0) as gate:
                gate.write(b'go\n')
                result = receive('collect')
            assert not result['result']['isError'] and 'released' in content(result)
            assert 'error' in wait('again', job=job)

            failed = wait('failure', job=start('fail', 'printf broken; exit 7'))
            assert failed['result']['isError'] and 'broken' in content(failed) and '[exit 7' in content(failed)
            assert failed['result']['_meta']['abra/outcome'] == 'command_failed'
            job = start('cancel-me', 'read x < gate')
            send(rpc('waiting', 'wait', job=job), rpc('stop', 'wait', job=job, action='cancel'))
            assert 'cancelled' in content(receive('waiting')) and 'cancelled' in content(receive('stop'))
            assert 'error' in wait('collected', job=job)
            job = start('block', 'read x < gate')
            assert 'cancelled' in content(wait('cancel', job=job, action='cancel'))
            assert 'cancelled' in content(wait('cancelled', job=job))

            with subprocess.Popen(['cat'], stdin=subprocess.PIPE) as child:
                assert 'error' in wait('both', pid=child.pid, path='gate')
                send(rpc('exit', 'wait', pid=child.pid), rpc('exists', 'wait', path='ready'),
                     rpc('missing', 'wait', path='absent', timeout=1))
                missing = receive('missing')
                assert missing['result']['isError'] and missing['result']['_meta']['abra/outcome'] == 'timed_out', missing
                (root / 'ready').touch()
                assert not receive('exists')['result']['isError']
            assert not receive('exit')['result']['isError']
            for args in [dict(pid=0), dict(pid=-1), dict(pid=2**32 + 1), dict(path='gate\0bad'), dict(path='gate', timeout=-1)]:
                assert wait('bad', **args)['result']['_meta']['abra/outcome'] == 'validation_failed'
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
            assert not pending and not proc.stdout.read()
        finally:
            if proc.poll() is None:
                proc.kill()


def pressure(cmd, root):
    # Large requests, CRLF, and a slow reader. Make real descriptor exhaustion
    # possible without imposing a concurrency policy on the implementation.
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    init = dict(jsonrpc='2.0', id=0, method='initialize')
    calls = [init] + [rpc(i, 'read', path='repo/large', padding=' ' * 18000) for i in range(1, 25)]
    with (root / 'requests').open('w+b') as f:
        f.write(b''.join(map(line, calls)).replace(b'\n', b'\r\n'))
        f.seek(0)
        proc = subprocess.run([*cmd, 'mcp'], cwd=root, env=env, stdin=f, capture_output=True, timeout=LIMIT,
                              preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (12, 12)), check=True)
    replies = list(map(json.loads, proc.stdout.splitlines()))
    assert sorted(r['id'] for r in replies) == list(range(len(calls)))
    assert all(len(content(r)) >= 48000 for r in replies if r['id'])


def teardown(cmd, root):
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    os.mkfifo(root / 'blocked')
    for crash in [False, True]:
        with subprocess.Popen([*cmd, 'mcp'], cwd=root, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as proc:
            try:
                deadline = time.monotonic() + LIMIT
                pending = bytearray()
                marker = root / 'owners'
                marker.unlink(missing_ok=True)
                proc.stdin.write(line(dict(jsonrpc='2.0', id=0, method='initialize')))
                if not crash:
                    proc.stdin.write(line(rpc(1, 'read', path='blocked')))
                key = 'worker-"\\'
                proc.stdin.write(line(rpc(key, 'bash', command='echo $$ $PPID > owners; exec sleep 30')))
                proc.stdin.flush()
                assert next_reply(proc.stdout, pending, deadline)['id'] == 0
                while not marker.exists() or not marker.stat().st_size:
                    assert time.monotonic() < deadline
                    time.sleep(.01)
                shell, worker = map(int, marker.read_text().split())
                assert os.getpgid(shell) == worker and worker != proc.pid
                if crash:
                    os.kill(worker, signal.SIGKILL)
                    failure = next_reply(proc.stdout, pending, deadline)
                    assert failure['id'] == key and failure['error']['code'] == -32603
                    proc.stdin.write(line(dict(jsonrpc='2.0', id=2, method='ping')))
                    proc.stdin.close()
                    assert next_reply(proc.stdout, pending, deadline)['id'] == 2
                else:
                    proc.stdout.close()
                assert proc.wait(timeout=5) == (0 if crash else 1)
                for pid in (worker, shell):
                    while Path(f'/proc/{pid}').exists():
                        assert time.monotonic() < deadline, f'leaked PID {pid}'
                        time.sleep(.01)
            finally:
                if proc.poll() is None:
                    proc.kill()


if __name__ == '__main__':
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(command, Path(tmp))
        waits(command, Path(tmp))
        pressure(command, Path(tmp))
        teardown(command, Path(tmp))
    print('PASS pipelined MCP tool execution:', *command)
