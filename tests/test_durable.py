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
        finally:
            mock.shutdown()
    print('PASS interrupted tool reconciliation:', *cmd)
