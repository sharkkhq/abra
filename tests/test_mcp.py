"""Exercise the configured stdio client through the MCP bridge, Chai and an LLM turn."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


def serve():
    assert sys.argv[2:] == ['one argument', '', 'a"b']
    assert Path.cwd() == Path.home() / 'server dir'
    assert 'TEST_API_KEY' not in os.environ
    with open('starts', 'a') as f:
        print(os.getpid(), file=f)
    ready = False
    for line in sys.stdin:
        req = json.loads(line)
        method = req['method']
        if method == 'notifications/initialized':
            ready = True
            continue
        if method == 'initialize':
            result = dict(protocolVersion='2025-11-25', capabilities=dict(tools={}),
                          serverInfo=dict(name='fixture', version='1'))
        elif method == 'tools/list':
            assert ready
            print(json.dumps(dict(jsonrpc='2.0', method='notifications/tools/list_changed')))
            result = dict(tools=[dict(name='echo', inputSchema={'type': 'object'})])
        else:
            assert ready and method == 'tools/call'
            name = req['params']['name']
            if name == 'slow':
                Path('waiting').touch()
                while not Path('release').exists():
                    print('{"jsonrpc":"2.0","method":"notifications/progress"}', flush=True)
                    time.sleep(.03)
                name = 'echo'
            if name == 'crash':
                return
            if name == 'rpc-error':
                print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(code=-32602, message='bad input'))), flush=True)
                continue
            assert name in ('echo', 'fail')
            args = req['params']['arguments']
            result = dict(content=[dict(type='text', text='reply'), dict(type='text', text=json.dumps(args))],
                          isError=name == 'fail')
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        schemas = {t['function']['name']: t['function'] for t in payload['tools']}
        assert 'mcp' in schemas and 'arguments' in schemas['mcp']['parameters']['properties']
        messages = payload['messages']
        assert 'fixture' in messages[0]['content'] and 'server dir' not in messages[0]['content']
        results = [m['content'] for m in messages if m['role'] == 'tool']
        if messages[-1]['content'].endswith('stall'):
            calls = [dict(index=i, id=f'call-{i}', type='function', function=dict(name=name, arguments=json.dumps(args)))
                     for i, (name, args) in enumerate([('mcp', dict(server='fixture', tool='slow')),
                                                      ('write', dict(path='stale', content='unexpected'))])]
            choice = dict(delta=dict(tool_calls=calls), finish_reason='tool_calls')
        elif messages[-1]['content'] == 'correction':
            assert 'reply' in results[0] and 'Skipped' in results[1], messages
            choice = dict(delta=dict(content='steered'), finish_reason='stop')
        elif len(results) < 2:
            args = {'server': 'fixture'}
            if results:
                assert json.loads(results[0])['tools'][0]['name'] == 'echo'
                args.update(tool='echo', arguments={'nested': [1, True, None]})
            call = dict(index=0, id=f'call-{len(results)}', type='function',
                        function=dict(name='mcp', arguments=json.dumps(args)))
            choice = dict(delta=dict(tool_calls=[call]), finish_reason='tool_calls')
        else:
            assert results[1] == 'reply\n{"nested": [1, true, null]}'
            choice = dict(delta=dict(content='verified'), finish_reason='stop')
        body = ('data: ' + json.dumps(dict(choices=[choice])) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test(cmd, work):
    root = work / '.abra'
    root.mkdir()
    cwd = work / 'server dir'
    cwd.mkdir()
    starts = cwd / 'starts'
    config = root / 'mcp.toml'
    config.write_text(f'''[servers.fixture]
command = "python3"
args = [
    "{Path(__file__).resolve()}", "--server", "one argument", "", "a\\"b",
]
cwd = "{cwd}"
exposure = "codemode"
timeout_ms = 500
[servers.secret]
command = "false"
exposure = "hidden"
[servers.disabled]
enabled = false
''')
    env = dict(HOME=str(work), PATH=os.environ['PATH'], TEST_API_KEY='dummy')

    def run(*args, wire='', ok=True):
        proc = subprocess.run([*cmd, *args], env=env, cwd=work, input=wire, text=True,
                              capture_output=True, timeout=10)
        assert (proc.returncode == 0) == ok, (proc.returncode, proc.stderr, proc.stdout[:200])
        return proc.stdout.strip()

    def bridge(flags, *calls):
        reqs = [('initialize', {}), ('tools/list', {})]
        reqs.extend(('tools/call', dict(name=name, arguments=args)) for name, args in calls)
        wire = ''.join(json.dumps(dict(jsonrpc='2.0', id=i, method=m, params=p)) + '\n'
                       for i, (m, p) in enumerate(reqs))
        replies = [json.loads(line) for line in run('mcp', *flags, wire=wire).splitlines()]
        assert len(replies) == len(reqs)
        return [t['name'] for t in replies[1]['result']['tools']], replies[2:]

    assert run('mcp', 'list') == 'fixture'
    for flag in ('--no-mcp', '--readonly'):
        names, replies = bridge([flag], ('mcp', {'server': 'fixture'}))
        assert 'mcp' not in names and 'error' in replies[0]
    names, replies = bridge([], ('mcp', {}), ('mcp', {'server': 'secret'}),
                            ('mcp', {'server': 'fixture', 'tool': 'echo', 'arguments': []}))
    assert 'mcp' in names and replies[0]['result']['content'][0]['text'] == 'fixture'
    assert all(reply['result']['isError'] for reply in replies[1:])
    assert not starts.exists()
    assert json.loads(run('mcp', 'tools', 'fixture'))['tools'][0]['name'] == 'echo'
    calls = [('mcp', dict(server='fixture', tool=name)) for name in
             ['fail', 'rpc-error', 'slow', 'crash', 'echo']]
    calls.append(('chai', dict(code='print(api("fixture"))\nprint(tools.mcp("fixture", "echo", \'{"x":42}\'))')))
    _, replies = bridge(['--code-mode', 'hybrid'], *calls)
    assert [r['result']['isError'] for r in replies] == [True, True, True, True, False, False], replies
    text = [r['result']['content'][0]['text'] for r in replies]
    assert 'bad input' in text[1] and 'timed out' in text[2], text
    assert 'inputSchema' in text[-1] and 'reply\n{"x": 42}' in text[-1], text
    assert len(starts.read_text().splitlines()) == 4

    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as provider:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        try:
            answer = run('--no-session', '--provider', 'openai', '--api-key', 'local',
                         '--base-url', f'http://127.0.0.1:{provider.server_port}/v1', '-p', 'use fixture')
            assert answer == 'verified', answer
        finally:
            provider.shutdown()
    assert len(starts.read_text().splitlines()) == 5
    for pid in starts.read_text().splitlines():
        assert not Path(f'/proc/{pid}').exists(), pid
    config.write_text(config.read_text().replace('timeout_ms = 500', 'timeout_ms = 0'))
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='echo')))
    assert replies[0]['result']['content'][0]['text'] == 'reply\n{}', replies
    from test_steering import Terminal
    (cwd / 'waiting').unlink()
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as provider:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        tty = Terminal([*cmd, '--standalone', '--provider', 'openai', '--api-key', 'local',
                        '--base-url', f'http://127.0.0.1:{provider.server_port}/v1', 'stall'], work)
        try:
            deadline = time.monotonic() + 5
            while not (cwd / 'waiting').exists():
                assert time.monotonic() < deadline
                time.sleep(.01)
            tty.send(b'correction\r')
            tty.expect(b'queued 1')
            (cwd / 'release').touch()
            assert b'[aborted]' not in tty.expect(b'steered', 3)
            assert not (work / 'stale').exists()
        finally:
            tty.close()
            provider.shutdown()
    config.write_text('[servers.bad]\ncommand = "broken"\nargs = [true]\n')
    run('mcp', 'list', ok=False)


if __name__ == '__main__':
    if sys.argv[1] == '--server':
        serve()
    else:
        command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
        with tempfile.TemporaryDirectory() as tmp:
            test(command, Path(tmp))
        print('PASS configured MCP client:', *command)
