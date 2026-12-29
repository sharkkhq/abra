"""Measure real streaming boundaries, warm sessions, usage and HTTP retries locally."""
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


class Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        obj = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        messages = obj['messages']
        assert 'request_metrics' not in str(messages)
        if self.server.retry:
            self.server.retry = False
            self.send_error(429)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        self.wfile.write(b': keepalive\n\n')

        def emit(delta, finish=None, **usage):
            data = dict(choices=[dict(delta=delta, finish_reason=finish)], usage=usage)
            self.wfile.write(('data: ' + json.dumps(data) + '\n\n').encode())

        time.sleep(.04)
        if messages[-1]['role'] == 'user' and messages[-1]['content'].endswith('call'):
            emit(dict(tool_calls=[dict(index=0, id='r', type='function', function=dict(name='read', arguments='{'))]))
            time.sleep(.04)
            emit(dict(tool_calls=[dict(index=0, function=dict(arguments='"path":"sample"}'))]), 'tool_calls',
                 prompt_tokens=100, completion_tokens=20, prompt_tokens_details=dict(cached_tokens=65),
                 completion_tokens_details=dict(reasoning_tokens=3))
            time.sleep(.06)  # Simulate a late trailer after the tool call is complete.
        else:
            emit(dict(content='text'), 'stop', prompt_tokens=140, completion_tokens=1)
        self.wfile.write(b'data: [DONE]\n\n')


def test(cmd, root, mock):
    env = dict(HOME=str(root), PATH=os.environ['PATH'])
    (root / 'sample').write_text('private source\n')
    args = ['--provider', 'openai', '--base-url', f'http://127.0.0.1:{mock.server_port}/v1', '--api-key', 'fixture-key']
    mock.retry = True
    def run(*flags):
        return subprocess.run([*cmd, *args, '--no-session', *flags], cwd=root, env=env, text=True,
                              capture_output=True, check=True, timeout=12)
    result = run('--mode', 'json', 'call')
    tool, = [e for e in map(json.loads, result.stdout.splitlines()) if e['type'] == 'tool_result']
    assert tool['outcome'] == 'completed' and not tool['isError']
    first, last = [e for e in map(json.loads, result.stdout.splitlines()) if e['type'] == 'request_metrics']
    assert first['scope'] == 'generation' and first['retries'] == 1 and first['http_status'] == 200, first
    assert first['first_text_ms'] is None and first['tool_calls'] == 1
    assert first['sent_ms'] <= first['first_byte_ms'] < first['first_tool_ms'] < first['tool_ready_ms'] <= first['duration_ms'], first
    assert first['duration_ms'] - first['tool_ready_ms'] >= 40, first
    assert first['uncached_tokens'] == 35 and first['cached_tokens'] == 65 and first['reasoning_tokens'] == 3
    assert last['first_tool_ms'] is None and last['tool_ready_ms'] is None and last['reasoning_tokens'] is None
    assert last['first_byte_ms'] < last['first_text_ms'] <= last['duration_ms'] and last['retries'] == 0, last
    assert 'private source' not in str(first) and 'fixture-key' not in result.stdout
    (root / 'sample').write_bytes(b'abc\xffdef')
    corrupt = run('--mode', 'json', 'call')
    tool, = [e for e in map(json.loads, corrupt.stdout.splitlines()) if e['type'] == 'tool_result']
    assert tool['isError'] and tool['outcome'] == 'tool_failed' and 'UTF-8' in tool['output'], tool
    (root / 'sample').write_text('private source\n')
    assert run('-p', 'simple').stdout.strip() == 'text'
    assert 'request_metrics' in run('--verbose', '-p', 'simple').stderr
    # P2: Correlated TurnMetrics JSONL sink (zero prompt/tool/credential leakage)
    mlog = root / 'turn_metrics.jsonl'
    mres = subprocess.run([*cmd, *args, '--no-session', '-p', 'secret-prompt-body'], cwd=root,
                          env=dict(env, ABRA_METRICS_LOG=str(mlog)), text=True, capture_output=True, check=True, timeout=12)
    assert mres.stdout.strip() == 'text'
    lines = [json.loads(line) for line in mlog.read_text().splitlines() if line.strip()]
    assert len(lines) == 1 and lines[0]['turn_id'] >= 1 and lines[0]['submit_to_composer_ready_ms'] is not None, lines
    assert 'secret-prompt-body' not in mlog.read_text() and 'fixture-key' not in mlog.read_text()
    proc = subprocess.Popen([*cmd, 'serve', '--token', 'local', '--port', '0', *args], cwd=root, env=env,
                            stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().split()[-1]
        path = 'sessions/' + api(url, 'local', 'sessions', {'ephemeral': True}, status=201)['id']
        stream = api(url, 'local', path + '/prompt', {'message': 'call'}, stream=True)
        assert stream.count('event: request_metrics\n') == 2 and 'event: done' in stream, stream[:500]
        assert 'event: phase\n' in stream and '"phase":"executing_tools"' in stream and '"phase":"waiting_for_provider"' in stream, stream[:800]
        assert '"outcome":"completed"' in stream
        assert 'request_metrics' not in str(api(url, 'local', path)['messages'])
        for name, args, outcome, failed in [('grep', dict(path='sample', pattern='absent'), 'no_match', False),
                                             ('bash', dict(command='exit 124'), 'command_failed', True),
                                             ('bash', {}, 'validation_failed', True),
                                             ('read', dict(paths=['absent']), 'tool_failed', True),
                                             ('read', dict(ranges=[dict(path='absent')]), 'tool_failed', True),
                                             ('read', dict(ranges=[{}]), 'validation_failed', True),
                                             ('read', dict(path='absent'), 'tool_failed', True)]:
            reply = api(url, 'local', path + '/tool', dict(name=name, arguments=args))
            assert reply['outcome'] == outcome and reply['isError'] == failed, reply
    finally:
        proc.terminate()
        proc.wait(timeout=5)
    usage_path = root / '.abra' / 'usage.jsonl'
    assert usage_path.exists()
    assert (usage_path.stat().st_mode & 0o777) == 0o600
    raw_usage = usage_path.read_text()
    assert 'private source' not in raw_usage and 'secret-prompt-body' not in raw_usage and 'fixture-key' not in raw_usage
    usage = [json.loads(line) for line in raw_usage.splitlines() if line.strip()]
    assert len(usage) == 9, usage
    expected_keys = {
        'unix_ms', 'provider', 'model', 'reported_model', 'status',
        'input_tokens', 'fresh_tokens', 'cached_tokens', 'output_tokens',
        'tool_calls', 'duration_ms',
    }
    for rec in usage:
        assert set(rec.keys()) == expected_keys, rec
        assert isinstance(rec['unix_ms'], int) and rec['unix_ms'] > 0, rec
        assert rec['provider'] == first['provider'], rec
        assert isinstance(rec['model'], str) and len(rec['model']) > 0, rec
        assert rec['reported_model'] is None or isinstance(rec['reported_model'], str), rec
        assert rec['status'] == 'completed', rec
        assert isinstance(rec['duration_ms'], int) and rec['duration_ms'] >= 0, rec
    first_usage, second_usage = usage[0], usage[1]
    assert first_usage['input_tokens'] == 100 and first_usage['fresh_tokens'] == 35 and first_usage['cached_tokens'] == 65, first_usage
    assert first_usage['output_tokens'] == 20 and first_usage['tool_calls'] == 1, first_usage
    assert second_usage['input_tokens'] == 140 and second_usage['fresh_tokens'] == 140 and second_usage['cached_tokens'] == 0, second_usage
    assert second_usage['output_tokens'] == 1 and second_usage['tool_calls'] == 0, second_usage


if __name__ == '__main__':
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Mock) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            test(command, Path(tmp), server)
        finally:
            server.shutdown()
    print('PASS request timings:', *command)
