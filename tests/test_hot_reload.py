#!/usr/bin/env python3
"""Offline regression tests for hot-reload across server, workers, clients, and Road trust."""
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from test_steering import Terminal


class MockProvider:
    def __init__(self, tag, delay=0.0):
        self.tag = tag
        self.delay = delay
        self.gate = threading.Event()
        self.started = threading.Event()
        if delay == 0.0:
            self.gate.set()
        self.requests = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.endswith('/models'):
                    body = json.dumps({'data': [{'id': f'{owner.tag}-model', 'context_length': 131072, 'supports_tools': True}]}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length))
                owner.requests.append((self.path, body, self.headers.get('Authorization')))
                owner.started.set()
                owner.gate.wait(timeout=10)
                text = f'{owner.tag}:{body.get("model", "")}#{len(owner.requests)-1}'
                chunk = {'choices': [{'delta': {'content': text}, 'finish_reason': 'stop'}],
                         'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}
                payload = f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'.encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.server.server_port}'


def api(url, token, path, body=None, method=None, status=200):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Authorization': 'Bearer ' + token}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url + '/v1/' + path, data=data, headers=headers,
                                 method=method or ('POST' if data is not None else 'GET'))
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.status == status, (path, r.status)
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read()
        assert e.code == status, (path, e.code, raw)
        return json.loads(raw)


def write_providers(home, entries, active):
    lines = ['version = 1', f'active = "{active}"']
    for name, url, key, model in entries:
        lines += [
            '[[provider]]',
            f'name = "{name}"',
            'wire = "openai-compat"',
            f'base_url = "{url}/v1"',
            f'api_key = "{key}"',
            f'default_model = "{model}"',
        ]
    (home / '.abra').mkdir(parents=True, exist_ok=True)
    tmp = home / '.abra/providers.toml.tmp'
    tmp.write_text('\n'.join(lines) + '\n')
    tmp.chmod(0o600)
    tmp.replace(home / '.abra/providers.toml')


def test_server_hot_reload(cmd):
    with MockProvider('alpha') as alpha, MockProvider('beta') as beta, tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / 'home'
        proj = root / 'workspace' / 'sub'
        proj.mkdir(parents=True)
        write_providers(home, [('alpha', alpha.base_url, 'key-a', 'alpha-model')], 'alpha')
        (root / 'workspace' / 'AGENTS.md').write_text('ANCESTOR_RULE_V1\n')
        (proj / 'AGENTS.md').write_text('PROJ_RULE_V1\n')
        env = dict(os.environ, HOME=str(home))
        srv = subprocess.Popen(
            [*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'tok'],
            cwd=proj, env=env, stderr=subprocess.PIPE, text=True,
        )
        try:
            url = srv.stderr.readline().strip().split()[-1]
            # Open a global /v1/events SSE feed to verify event: config delivery.
            host, port = url.split('://')[1].split(':')
            feed = socket.create_connection((host, int(port)), timeout=5)
            feed.sendall(f'GET /v1/events HTTP/1.1\r\nHost: {host}:{port}\r\nAuthorization: Bearer tok\r\n\r\n'.encode())
            feed.settimeout(3)
            hdrs = feed.recv(4096)
            assert b'200 OK' in hdrs, hdrs

            # 1. Initial state: only alpha is configured.
            provs = api(url, 'tok', 'providers')
            assert [p['id'] for p in provs] == ['alpha'], provs
            models = api(url, 'tok', 'models')
            assert any(m['id'] == 'alpha/alpha-model' for m in models), models
            sid = api(url, 'tok', 'sessions', {'title': 'hot', 'cwd': str(proj)}, status=201)['id']
            r0 = api(url, 'tok', f'sessions/{sid}/prompt', {'message': 'hi 0'})
            assert 'alpha:alpha-model#0' in r0['text'], r0
            sys0 = alpha.requests[-1][1]['messages'][0]['content']
            assert 'ANCESTOR_RULE_V1' in sys0 and 'PROJ_RULE_V1' in sys0, sys0

            # 2. Hot-reload providers.toml (add beta, switch active to beta) without restart!
            write_providers(home, [
                ('alpha', alpha.base_url, 'key-a', 'alpha-model'),
                ('beta', beta.base_url, 'key-b', 'beta-model'),
            ], 'beta')
            provs2 = api(url, 'tok', 'providers')
            assert [p['id'] for p in provs2] == ['alpha', 'beta'], provs2
            models2 = api(url, 'tok', 'models')
            assert any(m['id'] == 'beta/beta-model' for m in models2), models2
            # Feed should receive event: config!
            ev = feed.recv(4096)
            assert b'event: config' in ev, ev

            # New session picks up beta as default without restart.
            sid2 = api(url, 'tok', 'sessions', {'title': 'hot2', 'cwd': str(proj)}, status=201)['id']
            r1 = api(url, 'tok', f'sessions/{sid2}/prompt', {'message': 'hi 1'})
            assert 'beta:beta-model#0' in r1['text'], r1
            assert beta.requests[-1][2] == 'Bearer key-b'

            # 3. Malformed TOML rollback preserves previous valid config & returns 400 on /v1/reload.
            (home / '.abra/settings.toml').write_text('not valid = [toml\n')
            err = api(url, 'tok', 'reload', {}, status=400)
            assert 'error' in err, err
            # Previous providers still work!
            provs3 = api(url, 'tok', 'providers')
            assert [p['id'] for p in provs3] == ['alpha', 'beta'], provs3

            # 4. Fix settings.toml -> hot-reload succeeds and applies new settings (disable chai + subagents).
            (home / '.abra/settings.toml').write_text('[code_mode]\nchai = false\n[subagents]\nenabled = false\n')
            ok = api(url, 'tok', 'reload', {}, status=200)
            assert ok.get('ok') is True, ok
            caps = api(url, 'tok', 'capabilities')
            assert caps.get('codeMode') is False and caps.get('subagents') is False, caps

            # 5. Hot-reload ancestor AGENTS.md + project AGENTS.override.md + .agents/skills/ on existing session!
            (root / 'workspace' / 'AGENTS.md').write_text('ANCESTOR_RULE_V2\n')
            (proj / 'AGENTS.override.md').write_text('OVERRIDE_RULE_V2\n')
            sk = proj / '.agents/skills/hot-skill'
            sk.mkdir(parents=True)
            (sk / 'SKILL.md').write_text('---\nname: hot-skill\ndescription: Hot reloaded skill\n---\nbody\n')
            r2 = api(url, 'tok', f'sessions/{sid2}/prompt', {'message': 'hi 2'})
            assert 'beta:beta-model#1' in r2['text'], r2
            sys2 = beta.requests[-1][1]['messages'][0]['content']
            assert 'ANCESTOR_RULE_V2' in sys2 and 'OVERRIDE_RULE_V2' in sys2 and 'hot-skill' in sys2, sys2

            # 6. Busy worker completes its in-flight turn safely while config reloads, then next turn reloads.
            beta.gate.clear()
            beta.started.clear()
            res_holder = {}
            def run_slow():
                res_holder['r'] = api(url, 'tok', f'sessions/{sid2}/prompt', {'message': 'in-flight'})
            t = threading.Thread(target=run_slow)
            t.start()
            assert beta.started.wait(5), 'in-flight turn did not reach provider'
            (home / '.abra/MEMORY.md').write_text('HOT_MEMORY_AFTER_BUSY\n')
            assert api(url, 'tok', 'reload', {}, status=200).get('ok') is True
            beta.gate.set()
            t.join(timeout=10)
            assert 'beta:beta-model#2' in res_holder['r']['text'], res_holder
            # Next turn must fork a fresh worker with HOT_MEMORY_AFTER_BUSY in system prompt.
            r4 = api(url, 'tok', f'sessions/{sid2}/prompt', {'message': 'after-busy'})
            assert 'beta:beta-model#3' in r4['text'], r4
            assert 'HOT_MEMORY_AFTER_BUSY' in beta.requests[-1][1]['messages'][0]['content']

            # 7. Validated model cache preservation: malformed copilot-models preserves valid cache; deletion clears it.
            write_providers(home, [
                ('beta', beta.base_url, 'key-b', 'beta-model'),
                ('github-copilot', 'acp://copilot', '', 'auto'),
            ], 'beta')
            (home / '.abra/providers.toml').write_text(
                (home / '.abra/providers.toml').read_text().replace('wire = "openai-compat"\nbase_url = "acp://copilot/v1"',
                                                                    'wire = "copilot-oauth"\nbase_url = "acp://copilot"')
            )
            cache = home / '.abra/copilot-models'
            cache.write_text('good-seat-model\t0\t128000\n')
            assert api(url, 'tok', 'reload', {}, status=200).get('ok') is True
            m_good = [m['id'] for m in api(url, 'tok', 'models')]
            assert 'github-copilot/good-seat-model' in m_good, m_good
            # Corrupt cache -> previous valid cache preserved!
            cache.write_text('bad model with spaces\n')
            assert api(url, 'tok', 'reload', {}, status=200).get('ok') is True
            m_kept = [m['id'] for m in api(url, 'tok', 'models')]
            assert 'github-copilot/good-seat-model' in m_kept, m_kept
            # Delete cache -> cleared cleanly!
            cache.unlink()
            assert api(url, 'tok', 'reload', {}, status=200).get('ok') is True
            m_del = [m['id'] for m in api(url, 'tok', 'models')]
            assert 'github-copilot/good-seat-model' not in m_del, m_del

            feed.close()
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def test_tui_hot_reload_and_client_invalidation(cmd):
    with MockProvider('alpha') as alpha, MockProvider('beta') as beta, tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_providers(root, [('alpha', alpha.base_url, 'key-a', 'alpha-model')], 'alpha')
        tty = Terminal([*cmd, '--no-plugins'], root)
        try:
            tty.expect(b'What would you like', 10)
            # Edit providers.toml externally while TUI is open (first edit after startup!).
            write_providers(root, [
                ('alpha', alpha.base_url, 'key-a', 'alpha-model'),
                ('beta', beta.base_url, 'key-b', 'beta-model'),
            ], 'alpha')
            # Give server maintenance tick time to detect and push event: config over LINK.
            time.sleep(0.45)
            tty.send(b'/model beta/beta-model\r')
            tty.expect(b'Switched model -> beta/beta-model', 10)
            tty.send(b'ping beta\r')
            tty.expect(b'beta:beta-model#0', 10)
            tty.expect(b'Follow up', 10)
            # Malformed settings.toml -> /reload aborts and keeps previous config.
            (root / '.abra/settings.toml').write_text('bad = [toml\n')
            tty.send(b'/reload\r')
            tty.expect(b'Reload aborted (previous config kept)', 10)
            # Fix settings.toml -> /reload succeeds.
            (root / '.abra/settings.toml').write_text('[subagents]\nenabled = true\n')
            tty.send(b'/reload\r')
            tty.expect(b'Reloaded system prompt, configuration & project context.', 10)
            tty.send(b'/quit\r')
            assert tty.proc.wait(timeout=5) == 0
        finally:
            tty.close()
            subprocess.run([*cmd, 'server', 'stop'], env=dict(os.environ, HOME=str(root)), timeout=10)


def main(cmd):
    test_server_hot_reload(cmd)
    print('PASS server/worker/cache/SSE hot-reload:', ' '.join(cmd))
    test_tui_hot_reload_and_client_invalidation(cmd)
    print('PASS TUI hot-reload & LINK config invalidation:', ' '.join(cmd))


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(f'usage: {sys.argv[0]} <abra-cmd...>')
    main([os.path.abspath(sys.argv[1]), *sys.argv[2:]])
