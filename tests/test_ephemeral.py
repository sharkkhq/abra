"""Explicit --connect --no-session creates only ephemeral remote tabs. No real providers."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from test_server import api
from test_steering import Terminal


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        chunk = dict(choices=[dict(delta=dict(content='ack'), finish_reason='stop')],
                     usage=dict(prompt_tokens=7, completion_tokens=2))
        body = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def wait_until(check, timeout=5):
    end = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < end, 'condition not reached'
        time.sleep(0.02)


def exercise(cmd, root, provider):
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    config = root / '.abra'
    config.mkdir()
    (config / 'providers.toml').write_text('version = 1\nactive = "fixture"\n[[provider]]\n'
        'name = "fixture"\nwire = "openai-compat"\napi_key = "local-only"\ndefault_model = "example"\n'
        f'base_url = "http://127.0.0.1:{provider.server_port}/v1"\n')
    server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'test-only'],
                              cwd=root, env=env, stderr=subprocess.PIPE, text=True)
    try:
        banner = server.stderr.readline().strip()
        assert 'listening on' in banner, banner
        url = banner.split()[-1]

        def request(path, body=None, method=None, status=200, stream=False):
            return api(url, 'test-only', path, body, method, status, stream)

        def journals():
            return list((config / 'sessions').rglob('*.abra')) if (config / 'sessions').exists() else []

        durable = request('sessions')[0]['id']
        assert request(f'sessions/{durable}/prompt', {'message': 'durable-secret'})['text'] == 'ack'
        durable_files = journals()
        assert len(durable_files) == 1 and b'durable-secret' in durable_files[0].read_bytes()
        durable_ids = {s['id'] for s in request('sessions')}

        # Explicit normal --connect still enumerates existing durable tabs and
        # never deletes them on quit.
        tty = Terminal([*cmd, '--no-plugins', '--connect', url, '--token', 'test-only'], root)
        try:
            tty.expect(b'ack')
            tty.expect(b'Follow up')
            tty.send(b'/quit\r')
            assert tty.proc.wait(timeout=5) == 0
        finally:
            tty.close()
        assert {s['id'] for s in request('sessions')} == durable_ids
        assert request(f'sessions/{durable}')['messages'][-1]['content'] == 'ack'

        # Explicit --no-session must skip existing enumeration, create only
        # ephemeral sessions, and reclaim every tab on graceful quit.
        tty = Terminal([*cmd, '--no-plugins', '--connect', url, '--token', 'test-only', '--no-session'], root)
        try:
            startup = tty.expect(b'What would you like')
            assert b'durable-secret' not in startup
            created = wait_until(lambda: [s['id'] for s in request('sessions') if s['id'] not in durable_ids])
            assert len(created) == 1 and created[0] != durable
            first = created[0]
            assert all(first not in f.name for f in journals())
            tty.send(b'ephemeral one\r')
            tty.expect(b'ack')
            tty.expect(b'Follow up')
            assert request(f'sessions/{first}')['messages'][-1]['content'] == 'ack'
            assert all(first not in f.name and b'ephemeral one' not in f.read_bytes() for f in journals())

            # /new (tab_create) uses another ephemeral remote session.
            tty.send(b'/new second\r')
            tty.expect(b'What would you like')
            tabs = wait_until(lambda: (lambda ids: ids if len(ids) == 2 else None)(
                [s['id'] for s in request('sessions') if s['id'] not in durable_ids]))
            assert first in tabs
            second = next(i for i in tabs if i != first)
            tty.send(b'ephemeral two\r')
            tty.expect(b'ack')
            tty.expect(b'Follow up')
            assert request(f'sessions/{second}')['messages'][-1]['content'] == 'ack'
            assert all(second not in f.name and b'ephemeral two' not in f.read_bytes() for f in journals())

            # Closing a non-final tab deletes it; closing the last tab deletes
            # and recreates it ephemerally (tab_close last-tab path).
            tty.send(b'/tab close 2\r')
            tty.expect(b'Follow up')
            live = wait_until(lambda: {s['id'] for s in request('sessions') if s['id'] not in durable_ids} == {first})
            assert live
            tty.send(b'/tab close 1\r')
            tty.expect(b'What would you like')
            live = wait_until(lambda: {s['id'] for s in request('sessions') if s['id'] not in durable_ids} - {first})
            assert len(live) == 1 and not (live & durable_ids), live
            third, = live
            assert all(third not in f.name for f in journals())
            tty.send(b'ephemeral three\r')
            tty.expect(b'ack')
            tty.expect(b'Follow up')
            assert request(f'sessions/{third}')['messages'][-1]['content'] == 'ack'
            assert all(third not in f.name and b'ephemeral three' not in f.read_bytes() for f in journals())

            tty.send(b'/quit\r')
            assert tty.proc.wait(timeout=5) == 0
        finally:
            tty.close()
        assert {s['id'] for s in request('sessions')} == durable_ids
        assert request(f'sessions/{durable}')['messages'][-1]['content'] == 'ack'
        assert durable_files[0].exists() and b'durable-secret' in durable_files[0].read_bytes()
        assert all(b'ephemeral ' not in f.read_bytes() for f in journals())

        # One-shot explicit --connect also reclaims its ephemeral session.
        one = subprocess.run([*cmd, '--no-plugins', '--connect', url, '--token', 'test-only',
                              '--no-session', '-p', 'oneshot secret'], cwd=root, env=env,
                             capture_output=True, text=True, timeout=10)
        assert one.returncode == 0 and 'ack' in one.stdout, (one.returncode, one.stderr)
        assert {s['id'] for s in request('sessions')} == durable_ids
        assert all(b'oneshot secret' not in f.read_bytes() for f in journals())
    finally:
        server.terminate()
        server.wait(timeout=5)


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as mock:
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            exercise(cmd, Path(tmp), mock)
        finally:
            mock.shutdown()
    print('PASS explicit --connect --no-session ephemeral tabs:', *cmd)
