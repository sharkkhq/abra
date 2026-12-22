"""Real process exits and journal replay. All files and inference stay local."""
import http.server
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
from test_server import api


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        msgs = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages']
        self.server.last = [m for m in msgs if m['role'] != 'system']
        last = msgs[-1]
        def call(i, name, **args):
            return dict(index=i, id=f'id-{i}', type='function', function=dict(name=name, arguments=json.dumps(args)))
        if last['role'] == 'user' and last['content'].endswith('interrupt batch'):
            delta = dict(tool_calls=[call(0, 'write', path='one', content='done'),
                                     call(1, 'bash', command='echo once >> effect; echo ready > started; read answer < release'),
                                     call(2, 'write', path='three', content='never')])
        elif last['role'] == 'user' and last['content'].endswith(('checkpoint write', 'provider fails')):
            delta = dict(tool_calls=[call(0, 'write', path='survived', content='durable')])
        elif last['role'] == 'tool' and (self.server.root / 'survived').exists():
            if 'provider fails' in msgs[-3]['content']:
                self.send_error(400, 'fixture failure')
                return
            self.server.waiting.set()
            self.server.release.wait(10)
            return
        else:
            delta = dict(content='ack')
        chunk = dict(choices=[dict(delta=delta, finish_reason='tool_calls' if 'tool_calls' in delta else 'stop')],
                     usage=dict(prompt_tokens=42, completion_tokens=8))
        body = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check_interrupted(cmd, root, env, mock):
    for name in ('release', 'started'):
        os.mkfifo(root / name)
    started, release = [os.open(root / name, os.O_RDWR | os.O_NONBLOCK) for name in ('started', 'release')]
    proc = subprocess.Popen([*cmd, '-p', 'interrupt batch'], cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert select.select([started], [], [], 8)[0] and os.read(started, 64) == b'ready\n'
        proc.kill()
        proc.wait(timeout=5)
    finally:
        os.write(release, b'go\n')
        os.close(release)
        os.close(started)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    resumed = subprocess.run([*cmd, '--continue', '-p', 'check state'], cwd=root, env=env, capture_output=True, timeout=8, check=True)
    assert b'unknown' in resumed.stderr
    results = [m for m in mock.last if m['role'] == 'tool']
    assert [m['tool_call_id'] for m in results] == ['id-0', 'id-1', 'id-2'], results
    assert 'Wrote' in results[0]['content'] and 'unknown' in results[1]['content'] and 'before dispatch' in results[2]['content']
    assert (root / 'effect').read_text() == 'once\n' and not (root / 'three').exists()


def check_worker(cmd, root, env, mock, proc, req):
    # A single worker dies after a completed mutation; its parent stays alive.
    mock.waiting.clear()
    mock.release = threading.Event()
    tasks = Path(f'/proc/{proc.pid}/task/{proc.pid}/children')
    existing = set(tasks.read_text().split())
    sid = req('sessions', {'title': 'worker'}, status=201)['id']
    path = 'sessions/' + sid
    req(path + '/prompt', {'message': 'checkpoint write', 'async': True}, status=202)
    assert mock.waiting.wait(6)
    child, = set(tasks.read_text().split()) - existing
    os.kill(int(child), 9)
    assert 'event: error' in req(path + '/events', stream=True)
    mock.release.set()
    assert req(path)['messages'][-1]['role'] == 'tool'
    assert req(path)['interrupted']
    file, = root.rglob(sid + '.abra')
    # GET leaves no writer behind. A second reader must see external commits.
    subprocess.run([*cmd, '--session', str(file), '-p', 'external continuation'], cwd=root, env=env, capture_output=True, timeout=10, check=True)
    assert req(path)['messages'][-2]['content'] == 'external continuation'
    req(path + '/prompt', {'message': 'refresh'})
    assert mock.last[-3]['content'] == 'external continuation'
    other = root / 'other'
    other.mkdir()
    (other / '.git').mkdir()
    req(path, {'cwd': str(other)}, method='PATCH', status=400)
    assert req(path)['cwd'] == str(root)
    for temp in (True, False):
        target = 'sessions/' + req('sessions', {'ephemeral': temp}, status=201)['id']
        req(target + '/prompt', {'message': 'provider fails'}, status=500)
        partial = req(target)
        assert partial['interrupted'] and 'Wrote' in partial['messages'][-1]['content']
        req(target + '/prompt', {'message': 'verify'})
        assert mock.last[-2]['role'] == 'tool'


def check_restart(cmd, root, env, mock):
    mock.root = root
    mock.waiting = threading.Event()
    mock.release = threading.Event()
    def start():
        p = subprocess.Popen([*cmd[:-1], 'serve', '--no-plugins', '--port', '0', '--token', 'test-only'],
                             cwd=root, env=env, stderr=subprocess.PIPE, text=True, start_new_session=True)
        url = p.stderr.readline().strip().split()[-1]
        return p, lambda *a, **kw: api(url, 'test-only', *a, **kw)
    p, req = start()
    try:
        session = req('sessions', {'title': 'continuity'}, status=201)
        path = 'sessions/' + session['id']
        private = req('sessions', {'ephemeral': True}, status=201)
        req('sessions/' + private['id'] + '/prompt', {'message': 'never save me'})
        req(path + '/prompt', {'message': 'baseline'})
        checkpoint = req(path + '/save', {})
        file, = root.rglob(checkpoint['id'])
        data = file.read_bytes()
        assert req(path + '/save', {}) == checkpoint and file.read_bytes() == data
        req(path + '/prompt', {'message': 'checkpoint write', 'async': True}, status=202)
        assert b'checkpoint write' in file.read_bytes()
        assert mock.waiting.wait(6) and (root / 'survived').read_text() == 'durable'
        # Crash the entire service so no cooperative final commit is possible.
        os.killpg(p.pid, 9)
        p.wait(timeout=5)
        mock.release.set()
        p, req = start()
        req('sessions/' + private['id'], status=404)
        assert any(s['id'] == session['id'] and s['cold'] for s in req('sessions'))
        restored = req(path)
        assert restored['interrupted'] and restored['title'] == 'continuity', restored
        assert [m['role'] for m in restored['messages']] == ['user', 'assistant', 'user', 'assistant', 'tool']
        assert 'Wrote' in restored['messages'][-1]['content']
        assert req(path + '/prompt', {'message': 'continue'})['text'] == 'ack'
        assert not req(path)['interrupted'] and mock.last[:-1] == restored['messages']
        pin = f"{checkpoint['id']}@{checkpoint['leaf']}"
        assert req(path + '/history/' + pin)['messages'] == restored['messages'][:2]
        req(path, method='DELETE')
        assert file.exists()
        check_worker(cmd, root, env, mock, p, req)
        assert not any(b'never save me' in f.read_bytes() for f in (root / '.abra/sessions').rglob('*.abra'))
    finally:
        mock.release.set()
        p.terminate()
        p.wait(timeout=5)


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve()), '--no-plugins']
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as mock:
        root = Path(tmp)
        env = dict(HOME=tmp, PATH='/usr/bin')
        (root / '.abra').mkdir()
        (root / '.abra/providers.toml').write_text('version = 1\nactive = "fixture"\n[[provider]]\nname = "fixture"\n'
            f'wire = "openai-compat"\nbase_url = "http://127.0.0.1:{mock.server_port}/v1"\napi_key = "local-only"\ndefault_model = "example"\n')
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            check_interrupted(cmd, root, env, mock)
            check_restart(cmd, root, env, mock)
        finally:
            mock.shutdown()
    print('PASS interrupted tool reconciliation:', *cmd)
