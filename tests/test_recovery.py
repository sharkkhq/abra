"""Focused provider recovery and Code Mode discovery regressions."""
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


class Provider(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        body = json.loads(raw)
        self.server.requests.append((self.path, body, self.headers.get('Retry-After')))
        mode = self.server.mode
        count = len(self.server.requests)
        if mode == 'quota':
            self.reply(429, b'{"error":{"code":"insufficient_quota","message":"Monthly quota exhausted. Resets Friday."}}', {'Retry-After': '0'})
            return
        if mode == 'retry-after':
            if count == 1:
                self.reply(429, b'{"error":{"message":"slow down"}}', {'Retry-After': '1'})
            else:
                self.sse_text('after-retry')
            return
        if mode == 'retry-503':
            if count == 1:
                self.reply(503, b'{"error":{"message":"busy"}}', {'Retry-After': '0'})
            else:
                self.sse_text('after-503')
            return
        if mode in ('reject-400', 'reject-401'):
            status = 400 if mode == 'reject-400' else 401
            self.reply(status, b'{"error":{"message":"private bad request"}}')
            return
        if mode == 'empty-once':
            if count == 1:
                self.reply(200, b'')
            else:
                self.sse_text('after-empty')
            return
        if mode == 'empty-always':
            self.reply(200, b'')
            return
        if mode == 'partial':
            part = (b'data: ' + json.dumps({'choices': [
                {'delta': {'content': 'partial'}, 'finish_reason': 'stop'}]}).encode() + b'\n\n')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(part) + 500))
            self.end_headers()
            self.wfile.write(part)
            self.wfile.flush()
            self.close_connection = True
            return
        if mode == 'overflow-single':
            self.reply(400, json.dumps({'error': {
                'message': "This model's maximum context length is 8192 tokens.",
                'code': 'context_length_exceeded'}}).encode())
            return
        if mode == 'overflow-session':
            last = body['messages'][-1].get('content', '')
            if str(last).endswith('second') and self.server.overflowed == 0:
                self.server.overflowed = 1
                self.server.overflow_size = len(raw)
                self.reply(400, json.dumps({'error': {
                    'message': 'prompt is too long for this model',
                    'code': 'context_length_exceeded'}}).encode())
                return
            if str(last).endswith('first'):
                self.sse_text('one' * 4096)
            elif str(last).endswith('second'):
                self.server.retry_body = body
                self.sse_text('two')
            else:
                self.sse_text('other')
            return
        self.sse_text(body['messages'][-1].get('content', '') or 'ok')

    def reply(self, status, payload, headers=None):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def sse_text(self, text):
        chunk = {'choices': [{'delta': {'content': text}, 'finish_reason': 'stop'}]}
        data = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def base_args(mock):
    return ['--provider', 'openai', '--base-url', f'http://127.0.0.1:{mock.server_port}/v1',
            '--api-key', 'fixture', '--no-session', '--no-plugins']


def run(cmd, root, mock, *flags, timeout=15):
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    return subprocess.run([*cmd, *base_args(mock), *flags], cwd=root, env=env,
                          text=True, capture_output=True, timeout=timeout)


def test_provider_recovery(cmd, root, mock):
    def set_mode(mode):
        mock.mode = mode
        mock.requests = []
        mock.overflowed = 0
        mock.overflow_size = 0
        mock.retry_body = None

    set_mode('quota')
    result = run(cmd, root, mock, '-p', 'hello')
    assert result.returncode != 0 and 'Resets Friday' in result.stderr and len(mock.requests) == 1

    set_mode('retry-after')
    started = time.monotonic()
    result = run(cmd, root, mock, '--mode', 'json', 'hello')
    elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stderr
    events = [e for e in map(json.loads, result.stdout.splitlines()) if e.get('type') == 'request_metrics']
    assert events and events[0]['retries'] == 1, events
    assert 'after-retry' in result.stdout
    assert len(mock.requests) == 2 and elapsed >= 0.8, (len(mock.requests), elapsed)

    set_mode('retry-503')
    result = run(cmd, root, mock, '-p', 'hello')
    assert result.returncode == 0 and result.stdout.strip() == 'after-503', result.stderr
    assert len(mock.requests) == 2

    for mode in ('reject-400', 'reject-401'):
        set_mode(mode)
        result = run(cmd, root, mock, '-p', 'hello')
        assert result.returncode != 0
        assert 'private bad request' in result.stderr
        assert len(mock.requests) == 1, mode

    set_mode('empty-once')
    result = run(cmd, root, mock, '-p', 'hello')
    assert result.returncode == 0 and result.stdout.strip() == 'after-empty', result.stderr
    assert len(mock.requests) == 2

    set_mode('empty-always')
    result = run(cmd, root, mock, '-p', 'hello')
    assert result.returncode != 0 and 'empty provider response' in result.stderr, result.stderr
    assert len(mock.requests) == 2, len(mock.requests)

    # A partial streamed reply must never be retried.
    set_mode('partial')
    result = run(cmd, root, mock, '-p', 'hello')
    assert result.returncode != 0
    assert len(mock.requests) == 1, len(mock.requests)

    # Context overflow without a safe older-turn cut is terminal and not retried.
    set_mode('overflow-single')
    result = run(cmd, root, mock, '-p', 'hello')
    assert result.returncode != 0 and 'maximum context length' in result.stderr, result.stderr
    assert len(mock.requests) == 1, len(mock.requests)

    # Overflow recovery folds earlier output but never drops user instructions.
    set_mode('overflow-session')
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local', '--no-plugins',
                             *base_args(mock)], cwd=root, env=env, stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().split()[-1]
        session = 'sessions/' + api(url, 'local', 'sessions', {'ephemeral': True}, status=201)['id']
        assert api(url, 'local', session + '/prompt', {'message': 'first'})['text'] == 'one' * 4096
        reply = api(url, 'local', session + '/prompt', {'message': 'second'})
        assert reply['text'] == 'two', reply
        assert len(mock.requests) == 3, len(mock.requests)
        assert mock.overflow_size > 1, mock.overflow_size
        retried = mock.retry_body['messages']
        assert len(json.dumps(mock.retry_body)) < mock.overflow_size
        assert retried[-1]['content'].endswith('second')
        assert retried[-2]['content'].startswith('[read session:2]')
        assert retried[-3]['content'].endswith('first')
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_codemode_discovery(cmd, root):
    code = (
        "a1 = api()\na2 = api()\nprint('STABLE=' + str(a1 == a2))\n"
        "print('ORDER=' + str(a1.index('tools.read') < a1.index('tools.edit') < a1.index('search_tools')))\n"
        "print('READ=' + api('read'))\n"
        "print('TYPO=' + api('raed'))\n"
        "print('NONE=' + api('no_such_tool'))\n"
        "print('COUNT=' + str(len(list_tools())))\n"
        "print('FOUND=' + search_tools('read')[0])\n"
    )
    calls = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list', 'params': {}},
        {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
         'params': {'name': 'chai', 'arguments': {'code': code}}},
    ]
    wire = ''.join(json.dumps(c) + '\n' for c in calls)
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    proc = subprocess.run([*cmd, 'mcp', '--code-mode', 'hybrid'], cwd=root, env=env,
                          input=wire, text=True, capture_output=True, timeout=15, check=True)
    rows = [json.loads(line) for line in proc.stdout.splitlines() if line]
    assert len(rows) == 4, rows
    tools1 = rows[1]['result']['tools']
    tools2 = rows[2]['result']['tools']
    chai1 = next(t for t in tools1 if t['name'] == 'chai')
    chai2 = next(t for t in tools2 if t['name'] == 'chai')
    assert chai1 == chai2, (chai1, chai2)
    assert 'api()' in chai1['description'] and 'tools.*' in chai1['description']
    schema = chai1['inputSchema']
    assert schema['required'] == ['code']
    props = schema['properties']
    assert list(props) == ['code', 'timeout', 'max_output_tokens'], props
    text = rows[3]['result']['content'][0]['text']
    assert not rows[3]['result'].get('isError'), text
    assert 'STABLE=True' in text and 'ORDER=True' in text, text
    assert 'READ=tools.read(path: str, offset: int = 1, limit: int = 2000) -> str' in text, text
    assert 'Read a file or directory.' in text
    assert 'Did you mean:' in text and 'tools.read' in text.split('TYPO=', 1)[1].split('NONE=', 1)[0]
    assert 'No tool matches' in text and 'api("")' in text.split('NONE=', 1)[1]
    assert 'COUNT=' in text and 'FOUND=tools.read' in text, text


if __name__ == '__main__':
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as mock:
        mock.requests = []
        mock.mode = 'ok'
        mock.overflowed = 0
        mock.overflow_size = 0
        mock.retry_body = None
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            root = Path(tmp)
            test_provider_recovery(command, root, mock)
            test_codemode_discovery(command, root)
        finally:
            mock.shutdown()
    print('PASS provider recovery and Code Mode discovery:', *command)
