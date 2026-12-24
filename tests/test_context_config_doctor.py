"""Focused tests for cache-stable prompt construction, canonical instruction
deduplication, richer /context, visible inspectable folds, config validation,
transactional reload, and `abra doctor`."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from test_server import api
from test_steering import Terminal


class MockProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        obj = json.loads(raw)
        msgs = obj['messages']
        self.server.prompts.append(msgs[0]['content'])
        last = msgs[-1]
        if last['role'] == 'user':
            call = dict(index=0, id=f'r-{len(self.server.prompts)}', type='function',
                        function=dict(name='read', arguments=json.dumps(dict(path='big.txt'))))
            delta, reason = dict(tool_calls=[call]), 'tool_calls'
        else:
            delta, reason = dict(content='Done.'), 'stop'
        chunk = dict(choices=[dict(delta=delta, finish_reason=reason)],
                     usage=dict(prompt_tokens=300, completion_tokens=5,
                                prompt_tokens_details=dict(cached_tokens=200)))
        body = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_doctor(cmd, cwd, env, *extra):
    return subprocess.run([*cmd, 'doctor', *extra], cwd=cwd, env=env,
                          text=True, capture_output=True, timeout=10)


def test_doctor_and_dedup(cmd, root):
    home = root / 'home'
    proj = root / 'proj'
    sub = proj / 'sub'
    (home / '.abra').mkdir(parents=True)
    (proj / '.abra').mkdir(parents=True)
    sub.mkdir(parents=True)
    env = dict(HOME=str(home), PATH=os.environ['PATH'])

    # Canonical instruction deduplication: global & project identical (CRLF vs LF + trailing spaces)
    (home / '.abra' / 'AGENTS.md').write_bytes(b'Rule One\r\nRule Two\r\n')
    (proj / 'AGENTS.md').write_bytes(b'  Rule One\nRule Two  \n\n')
    (sub / 'AGENTS.md').write_text('Submodule specific rule\n')
    (sub / '.abra').mkdir(parents=True)
    (sub / 'alive.txt').write_text('ok\n')
    (sub / '.abra' / 'NOTES.md').write_text('[alive.txt] kept\n[deleted.txt] stale\n')

    r1 = run_doctor(cmd, sub, env, '--json')
    assert r1.returncode == 0, (r1.returncode, r1.stdout, r1.stderr)
    data1 = json.loads(r1.stdout)
    assert data1['errors'] == 0, data1
    prompt_check = next(c for c in data1['checks'] if c['check'] == 'prompt')
    assert 'instructions=2' in prompt_check['detail'], prompt_check
    assert 'deduped=1' in prompt_check['detail'], prompt_check
    assert 'stale_notes_filtered=1' in prompt_check['detail'], prompt_check

    # Cache-stable prefix hash across repeated runs and CRLF normalization
    r2 = run_doctor(cmd, sub, env, '--json')
    assert r2.returncode == 0
    prompt_check2 = next(c for c in json.loads(r2.stdout)['checks'] if c['check'] == 'prompt')
    assert prompt_check['detail'] == prompt_check2['detail'], (prompt_check, prompt_check2)

    # Human-readable doctor output
    rh = run_doctor(cmd, sub, env)
    assert rh.returncode == 0 and '[OK] settings:' in rh.stdout and 'Doctor:' in rh.stdout, rh.stdout

    # Config validation failures caught by doctor
    settings = home / '.abra' / 'settings.toml'
    for bad, expect in [
        ('[unknown]\nfoo = 1\n', 'unknown section'),
        ('[subagents]\nmax_parallel = -5\n', 'max_parallel'),
        ('[subagents]\nenabled = "yes"\n', 'boolean'),
        ('[code_mode]\nchai = false\ninsist = true\n', 'insist'),
        ('[code_mode]\nbogus = true\n', 'unknown key'),
        ('[[broken\n', 'syntax error'),
    ]:
        settings.write_text(bad)
        rb = run_doctor(cmd, sub, env, '--json')
        assert rb.returncode == 1, (bad, rb.returncode, rb.stdout)
        dj = json.loads(rb.stdout)
        assert dj['errors'] >= 1, (bad, dj)
        sc = next(c for c in dj['checks'] if c['check'] == 'settings')
        assert sc['status'] == 'FAIL' and expect in sc['detail'], (bad, sc)

    # Restore valid settings
    settings.write_text('[code_mode]\nchai = true\ninsist = false\n\n[subagents]\nenabled = true\nmax_parallel = 2\n')
    rg = run_doctor(cmd, sub, env, '--json')
    assert rg.returncode == 0 and json.loads(rg.stdout)['errors'] == 0, rg.stdout

    for value in ('[2]', '{limit=2}'):
        settings = home / '.abra' / 'settings.toml'
        settings.write_text(f'[subagents]\nmax_parallel = {value}\n')
        invalid = run_doctor(cmd, sub, env, '--json')
        assert invalid.returncode == 1 and 'max_parallel' in invalid.stdout
        settings.unlink()

    # Invalid providers.toml / mcp.toml caught by doctor
    (home / '.abra' / 'mcp.toml').write_text('[[broken\n')
    rm = run_doctor(cmd, sub, env, '--json')
    assert rm.returncode == 1, rm.stdout
    mc = next(c for c in json.loads(rm.stdout)['checks'] if c['check'] == 'mcp')
    assert mc['status'] == 'FAIL', mc
    (home / '.abra' / 'mcp.toml').unlink()


def test_transactional_reload_rpc(cmd, root):
    home = root / 'rpc_home'
    (home / '.abra').mkdir(parents=True)
    settings = home / '.abra' / 'settings.toml'
    settings.write_text('[subagents]\nenabled = true\nmax_parallel = 3\n')
    env = dict(HOME=str(home), PATH=os.environ['PATH'])

    proc = subprocess.Popen([*cmd, '--mode', 'rpc', '--no-session', '--no-plugins'],
                            cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        def send(obj):
            proc.stdin.write(json.dumps(obj) + '\n')
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())

        ok1 = send(dict(id='1', type='reload'))
        assert ok1['success'] is True, ok1

        # Corrupt settings.toml -> reload must fail transactionally with diagnostic
        settings.write_text('[subagents]\nmax_parallel = -1\n')
        bad = send(dict(id='2', type='reload'))
        assert bad['success'] is False and 'max_parallel' in bad.get('data', bad.get('error', '')), bad

        # Fix settings.toml -> reload succeeds again
        settings.write_text('[subagents]\nenabled = false\nmax_parallel = 1\n')
        ok2 = send(dict(id='3', type='reload'))
        assert ok2['success'] is True, ok2

        bye = send(dict(id='4', type='shutdown'))
        assert bye['success'] is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_richer_context_and_folds(cmd, root, mock):
    work = root / 'ctx_work'
    (work / '.abra').mkdir(parents=True)
    (work / 'AGENTS.md').write_text('Shared instruction block\n')
    (work / '.abra' / 'AGENTS.md').write_text('Shared instruction block\r\n')
    (work / 'big.txt').write_text(''.join(f'LINE_{i:04d} = "payload_data_{i}"\n' for i in range(180)))
    env = dict(HOME=str(work), PATH=os.environ['PATH'])
    args = ['--no-plugins', '--readonly', '--provider', 'openai', '--api-key', 'k',
            '--base-url', f'http://127.0.0.1:{mock.server_port}/v1']

    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'tok', *args],
                            cwd=work, env=env, stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().split()[-1]
        sid = api(url, 'tok', 'sessions', {'contextWindow': 16000}, status=201)['id']
        path = f'sessions/{sid}'

        # Run 2 turns so prompt + tool output exist
        api(url, 'tok', path + '/prompt', {'message': 'first turn'})
        api(url, 'tok', path + '/prompt', {'message': 'second turn'})

        # Verify system prompt was cache-stable across turns and deduplicated
        assert len(mock.prompts) >= 4
        assert mock.prompts[0] == mock.prompts[1] == mock.prompts[2] == mock.prompts[3]
        assert mock.prompts[0].count('Shared instruction block') == 1

        # Trigger compact / fold and inspect richer /context JSON
        compact = api(url, 'tok', path + '/compact', {})
        assert compact['systemBytes'] > 0
        assert compact['staticPrefixBytes'] > 0
        assert compact['messagesBytes'] > 0
        assert len(compact['promptHash']) == 12
        assert compact['instructionsLoaded'] == 1
        assert compact['instructionsDeduped'] == 1
        assert compact['foldCount'] >= 1, compact
        assert len(compact['folds']) == compact['foldCount']
        f0 = compact['folds'][0]
        assert f0['ref'].startswith('session:') and f0['origBytes'] > f0['keptBytes'], f0

        info = api(url, 'tok', path + '/context')
        assert info['promptHash'] == compact['promptHash']
        assert info['foldCount'] == compact['foldCount']
        assert info['folds'] == compact['folds']
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # TUI /context, /context folds, /context fold <ord>
    tty = Terminal([*cmd, *args, '--standalone', '--context-window', '16000', 'hello'], work)
    try:
        tty.expect(b'Done.')
        tty.expect(b'Follow up')
        tty.send(b'/compact\r')
        tty.expect(b'Context ~')
        tty.expect(b'Breakdown:')
        tty.expect(b'Prompt cache:')
        tty.expect(b'Folds (')
        tty.send(b'/context folds\r')
        tty.expect(b'session:3')
        tty.send(b'/context fold 3\r')
        tty.expect(b'LINE_0179')
    finally:
        tty.close()


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), MockProvider) as mock:
        mock.prompts = []
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            test_doctor_and_dedup(cmd, Path(tmp))
            test_transactional_reload_rpc(cmd, Path(tmp))
            test_richer_context_and_folds(cmd, Path(tmp), mock)
        finally:
            mock.shutdown()
    print('PASS context/config/doctor:', *cmd)
