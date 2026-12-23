#!/usr/bin/env python3
"""Offline regression tests for TUI model routing across providers."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from test_steering import Terminal


class MockProvider:
    def __init__(self, name, wire):
        self.name = name
        self.wire = wire
        self.requests = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.endswith('/models'):
                    body = json.dumps({'data': [{'id': 'subq-savant-latest'}]}).encode()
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
                index = len(owner.requests)
                owner.requests.append((self.path, body, self.headers.get('Authorization')))
                text = f'{owner.name}:{self.path}:{body.get("model", "")}#{index}'
                if owner.wire == 'openai-responses':
                    events = [
                        {'type': 'response.output_text.delta', 'delta': text},
                        {'type': 'response.completed', 'response': {
                            'model': 'subq-savant-snapshot',
                            'usage': {'input_tokens': 1, 'output_tokens': 1},
                            'status': 'completed',
                        }},
                    ]
                    payload = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events)
                    payload += 'data: [DONE]\n\n'
                else:
                    chunk = {'choices': [{'delta': {'content': text}, 'finish_reason': 'stop'}],
                             'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}
                    payload = f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'
                data = payload.encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.server.server_port}'


def write_providers(root, deepseek, subq):
    config = root / '.abra'
    config.mkdir(parents=True, exist_ok=True)
    (config / 'providers.toml').write_text(
        'version = 1\n'
        'active = "deepseek"\n'
        '[[provider]]\n'
        'name = "deepseek"\n'
        'wire = "openai-compat"\n'
        f'base_url = "{deepseek.base_url}/v1"\n'
        'api_key = "deepseek-local"\n'
        'default_model = "deepseek-flash"\n'
        '[[provider]]\n'
        'name = "alias"\n'
        'wire = "openai-responses"\n'
        f'base_url = "{subq.base_url}/v1"\n'
        'api_key = "alias-local"\n'
        'default_model = "subq-savant-latest"\n'
        '[[provider]]\n'
        'name = "subq"\n'
        'wire = "openai-responses"\n'
        f'base_url = "{subq.base_url}/v1"\n'
        'api_key = "subq-local"\n'
        'default_model = "subq-savant-latest"\n'
    )


def assert_deepseek_request(provider, index=0):
    path, body, auth = provider.requests[index]
    assert path == '/v1/chat/completions', (path, body)
    assert body['model'] == 'deepseek-flash', body
    assert 'Selected model: deepseek/deepseek-flash' in body['messages'][0]['content']
    assert auth == 'Bearer deepseek-local', auth


def assert_subq_request(provider, index=0):
    path, body, auth = provider.requests[index]
    assert path == '/v1/responses', (path, body)
    assert body['model'] == 'subq-savant-latest', body
    assert auth == 'Bearer subq-local', auth
    instructions = body['instructions']
    stale = ('DeepSeek', 'deepseek-flash', 'deepseek/deepseek-flash')
    assert not any(identity in instructions for identity in stale), instructions
    assert 'Selected model: subq/subq-savant-latest' in instructions, instructions


def run_mode(cmd, root, deepseek, subq, mode):
    write_providers(root, deepseek, subq)
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    if mode == 'standalone':
        agent = root / '.abra/agents/review.md'
        agent.parent.mkdir()
        agent.write_text('---\nname: review\nmodel: subq/subq-savant-latest\n---\nReview code.\n')
        for flags in (['--agent', 'review'], ['--model', 'subq/subq-savant-latest', '--api-key', 'subq-local']):
            subprocess.run([*cmd, '--no-session', '--no-plugins', *flags, '-p', 'probe'],
                           env=env, cwd=root, capture_output=True, check=True, timeout=10)
            assert_subq_request(subq)
            subq.requests.clear()
        for flags in (['--provider', 'unknown'], ['--provider', 'deepseek', '--model', 'subq/subq-savant-latest', '--api-key', 'local']):
            rejected = subprocess.run([*cmd, '--no-session', '--no-plugins', *flags, '-p', 'probe'],
                                      env=env, cwd=root, capture_output=True, timeout=10)
            assert rejected.returncode == 2 and not deepseek.requests and not subq.requests
        result = subprocess.run([*cmd, '--no-plugins', '--no-session', '--mode', 'json',
                                 '--model', 'subq/subq-savant-latest', 'identity'],
                                env=env, cwd=root, text=True, capture_output=True, check=True, timeout=10)
        metrics, = [e for e in map(json.loads, result.stdout.splitlines()) if e['type']=='request_metrics']
        assert metrics['provider']=='subq' and metrics['model']=='subq-savant-latest', metrics
        assert metrics['reported_model']=='subq-savant-snapshot', metrics
        assert_subq_request(subq)
        subq.requests.clear()
        # Reopen with a saved selection and a conflicting active provider.
        saved = root / '.abra/last-model'
        saved.write_text('subq/subq-savant-latest')
        tty = Terminal([*cmd, '--no-plugins', '--standalone'], root)
        try:
            tty.expect(b'What would you like')
            tty.send(b'Who are you?\r')
            tty.expect(b'subq:/v1/responses:subq-savant-latest#0')
            assert_subq_request(subq)
            assert not deepseek.requests
        finally:
            tty.close()
            saved.unlink()
            subq.requests.clear()
    server = None
    args = [*cmd, '--no-plugins']
    if mode == 'standalone':
        args.append('--standalone')
    elif mode == 'connect':
        server = subprocess.Popen(
            [*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'routing-local'],
            cwd=root, env=env, stderr=subprocess.PIPE, text=True,
        )
        banner = server.stderr.readline().strip()
        url = banner.split()[-1]
        args += ['--connect', url, '--token', 'routing-local']
    elif mode == 'override':
        config = root / '.abra/providers.toml'
        config.write_text(config.read_text().replace('deepseek-local', 'saved-key'))
        args += ['--provider', 'deepseek', '--base-url', deepseek.base_url+'/v1', '--api-key', 'deepseek-local']
    elif mode != 'managed':
        raise ValueError(mode)

    tty = Terminal(args, root)
    try:
        tty.expect(b'DeepSeek Flash')
        tty.send(b'before switch\r')
        tty.expect(b'deepseek:/v1/chat/completions:deepseek-flash#0', 10)
        tty.expect(b'Follow up')
        assert_deepseek_request(deepseek)
        if mode == 'managed':
            assert (root / '.abra/server.json').exists()

        tty.send(b'/model\rsubq/subq-savant-latest\r')
        tty.expect(b'Switched model -> subq/subq-savant-latest', 10)

        tty.send(b'after switch\r')
        tty.expect(b'subq:/v1/responses:subq-savant-latest#0', 10)
        tty.expect(b'Follow up')
        assert_subq_request(subq)
        assert len(deepseek.requests) == 1, deepseek.requests

        tty.send(b'follow up one\r')
        tty.expect(b'subq:/v1/responses:subq-savant-latest#1', 10)
        tty.expect(b'Follow up')
        assert_subq_request(subq, 1)
        tty.send(b'follow up two\r')
        tty.expect(b'subq:/v1/responses:subq-savant-latest#2', 10)
        assert_subq_request(subq, 2)
        if mode == 'override':
            tty.expect(b'Follow up')
            tty.send(b'/model deepseek/deepseek-flash\r')
            tty.expect(b'Switched model -> DeepSeek/DeepSeek Flash')
            tty.send(b'back to launch provider\r')
            tty.expect(b'deepseek:/v1/chat/completions:deepseek-flash#1', 10)
            assert_deepseek_request(deepseek, 1)
            return
        if mode == 'connect':
            # A local resolution would strip 'subq/' and select the earlier alias.
            subprocess.run([*args, '--model', 'subq/subq-savant-latest', '-p', 'remote'],
                           cwd=root, env=env, timeout=10, check=True, capture_output=True)
            assert_subq_request(subq, 3)
        assert len(deepseek.requests) == 1, deepseek.requests
    finally:
        tty.close()
        if server:
            server.terminate()
            server.wait(timeout=5)
        if mode in ('managed', 'override'):
            subprocess.run([*cmd, 'server', 'stop'], cwd=root, env=env,
                           timeout=10, capture_output=True)


def main(cmd):
    for mode in ('standalone', 'connect', 'managed', 'override'):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with MockProvider('deepseek', 'openai-compat') as deepseek, \
                    MockProvider('subq', 'openai-responses') as subq:
                run_mode(cmd, root, deepseek, subq, mode)
                print(f'PASS {mode}: DeepSeek -> subq route persists across followups', flush=True)


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('usage: python3 tests/test_model_routing.py [qemu args] build/abra_x64')
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    main(cmd)
