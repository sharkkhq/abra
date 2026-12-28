"""Exercise the configured stdio client through the MCP bridge, Chai and an LLM turn."""
import http.server
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request


PING_ID = 'ping"\\\nend'


def serve():
    assert sys.argv[2:5] == ['one argument', '', 'a"b']
    assert Path.cwd() == Path.home() / 'server dir'
    assert 'TEST_API_KEY' not in os.environ
    with open('starts', 'a') as f:
        print(os.getpid(), file=f)
    if sys.argv[5:] == ['--startup-crash']:
        print('startup diagnostic', file=sys.stderr, flush=True)
        return
    pending = b''

    def read(timeout=None):
        nonlocal pending
        while b'\n' not in pending:
            if timeout is not None and not select.select([0], [], [], timeout)[0]:
                return None
            chunk = os.read(0, 4096)
            if not chunk:
                return None
            pending += chunk
        line, pending = pending.split(b'\n', 1)
        return json.loads(line)

    def emit(req, **kw):
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], **kw)), flush=True)

    ready = False
    while (req := read()) is not None:
        method = req.get('method')
        if method is None:
            continue  # a reply to one of our pings
        if method == 'notifications/initialized':
            ready = True
            if '--chatty' in sys.argv:
                os.write(2, b'x' * 262144)
            if '--blocked' in sys.argv:
                time.sleep(20)
            continue
        if method == 'notifications/cancelled':
            if Path('grace').exists():
                ident = req['params']['requestId']
                with open('cancelled', 'a') as f:
                    print(json.dumps(req), file=f)
                emit(dict(id=ident), error=dict(code=-32800, message='cancelled cleanly'))
                Path('grace').unlink()
            continue
        if method == 'initialize':
            if '--discover' in sys.argv:
                emit(req, error=dict(code=-32601, message='use discover'))
                Path('init-error').touch()
                continue
            tools = dict(listChanged=True) if '--cache' in sys.argv else {}
            result = dict(protocolVersion='2025-11-25', capabilities=dict(tools=tools),
                          serverInfo=dict(name='fixture', version='1'))
        elif method == 'server/discover':
            time.sleep(2)
            ready = True
            result = dict(supportedVersions=['2026-07-28'], capabilities=dict(tools={}))
        elif method == 'resources/list':
            page = int(req['params'].get('cursor', '0'))
            result = dict(resources=[dict(uri=str(page))])
            if page < 64:
                result['nextCursor'] = str(page + 1)
        elif method == 'prompts/list':
            result = dict(prompts=[dict(name='partial')], nextCursor=123)
        elif method == 'resources/read':
            result = dict(contents=[] if req['params']['uri'] == 'ok' else 'invalid')
        elif method == 'prompts/get':
            result = dict(messages=[]) if req['params']['name'] == 'ok' else []
        elif method == 'tools/list':
            assert ready
            if '--list-crash-once' in sys.argv and not Path('list-crashed').exists():
                Path('list-crashed').touch()
                return
            if '--cache' in sys.argv:
                if not req.get('params', {}).get('cursor'):
                    with open('lists', 'a') as f:
                        print('list', file=f)
            else:
                print(json.dumps(dict(jsonrpc='2.0', method='notifications/tools/list_changed')), flush=True)
            if req.get('params', {}).get('cursor') == 'page-two':
                result = dict(tools=[dict(name='second', inputSchema={'type': 'object'})])
            elif req.get('params', {}).get('cursor'):
                raise AssertionError(req)
            else:
                result = dict(tools=[dict(name='echo', inputSchema={'type': 'object'})], nextCursor='page-two')
        else:
            assert ready and method == 'tools/call'
            name = req['params']['name']
            if name == 'slow':
                Path('waiting').touch()
                while not Path('release').exists():
                    read(.03)
                name = 'echo'
            if name == 'grace':
                Path('grace').touch()
                while Path('grace').exists():
                    item = read(.03)
                    if item and item['method'] == 'notifications/cancelled':
                        with open('cancelled', 'a') as f:
                            print(json.dumps(item), file=f)
                        emit(dict(id=item['params']['requestId']), error=dict(code=-32800, message='cancelled cleanly'))
                        Path('grace').unlink()
                continue
            if name == 'ping':
                print(json.dumps(dict(jsonrpc='2.0', method='ping', id=None)), flush=True)
                print(json.dumps(dict(jsonrpc='2.0', method='ping', id=PING_ID)), flush=True)
                item = read(2)
                assert item == dict(jsonrpc='2.0', id=PING_ID, result={}), item
                name = 'echo'
            if name == 'progress':
                for i in range(10):
                    time.sleep(.08)
                    print(json.dumps(dict(jsonrpc='2.0', method='notifications/progress', params={'progress': i})), flush=True)
                name = 'echo'
            if name == 'rich':
                result = dict(content=[dict(type='text', text='plain'), dict(type='image', mimeType='image/png', data='aGVsbG8='),
                                       dict(type='resource', resource=dict(uri='file:///text', text='inside')),
                                       dict(type='resource', resource=dict(uri='file:///blob', blob='AAE= \r\n')),
                                       dict(type='resource', resource=dict(text='no uri')),
                                       dict(type='resource_link', uri='file:///link', name='link', description='description')],
                              structuredContent={'answer': 42})
                emit(req, result=result)
                continue
            if name == 'stderr':
                print('first-diagnostic-' + 'x' * 9000 + '-last-diagnostic', file=sys.stderr, flush=True)
                return
            if name == 'crash':
                print('runtime diagnostic', file=sys.stderr, flush=True)
                return
            if name == 'notify':
                # One write, so the notification is already buffered once the reply is read.
                reply = dict(jsonrpc='2.0', id=req['id'], result=dict(content=[dict(type='text', text='notified')]))
                os.write(1, (json.dumps(reply) + '\n' + json.dumps(dict(jsonrpc='2.0', method='notifications/tools/list_changed')) + '\n').encode())
                continue
            if name in ('flood', 'stall'):
                # More pings than one bounded pump handles, queued behind the reply
                # and ahead of a tools change; 'stall' stops reading stdin, so its
                # large ping replies soon block.
                reply = dict(jsonrpc='2.0', id=req['id'], result=dict(content=[dict(type='text', text=name)]))
                pad = 'p' * 4000 if name == 'stall' else ''
                lines = [reply] + [dict(jsonrpc='2.0', method='ping', id=f'{pad}{i}' if pad else i) for i in range(400 if pad else 1000)]
                lines.append(dict(jsonrpc='2.0', method='notifications/tools/list_changed'))
                data = ''.join(json.dumps(line) + '\n' for line in lines).encode()
                if name == 'flood':
                    os.write(1, data)
                    continue
                threading.Thread(target=lambda: open(1, 'wb', closefd=False).write(data), daemon=True).start()
                time.sleep(30)
                return
            if name == 'rpc-error':
                print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(code=-32602, message='bad input'))), flush=True)
                continue
            if name == 'detach':
                # Stdout ends while the process keeps serving stdin.
                emit(req, result=dict(content=[dict(type='text', text='detached')]))
                os.close(1)
                Path('detached').touch()
                continue
            assert name in ('echo', 'fail', 'second', 'env')
            if name == 'env':
                result = dict(content=[dict(type='text', text=json.dumps({k: os.getenv(k) for k in ('MCP_TEST', 'MCP_OVERRIDE', 'PATH', 'HOME')}))])
                emit(req, result=result)
                continue
            args = req['params']['arguments']
            result = dict(content=[dict(type='text', text='reply'), dict(type='text', text=json.dumps(args))],
                          isError=name == 'fail')
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)


class Streamable(http.server.BaseHTTPRequestHandler):
    requests = []
    ping_seen = threading.Event()

    def log_message(self, *args):
        pass

    def reply(self, status, data=None, sse=False):
        body = b'' if data is None else data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        if data is not None:
            self.send_header('Content-Type', 'text/event-stream' if sse else 'application/json')
        if Streamable.requests[-1].get('method') == 'tools/list':
            self.send_header('Transfer-Encoding', 'identity, ChUnKeD')
            body = b'%x\r\n' % len(body) + body + b'\r\n0\r\n\r\n'
        else:
            self.send_header('Content-Length', str(len(body)))
        if not Streamable.requests or Streamable.requests[-1].get('method') == 'initialize':
            self.send_header('mCp-SeSsIoN-iD', 'session-42')
        self.end_headers()
        if body:
            self.wfile.write(body)
            self.wfile.flush()

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        Streamable.requests.append(req)
        expected = None if req.get('method') == 'initialize' else '2025-06-18'
        assert self.headers.get('MCP-Protocol-Version') == expected
        assert self.headers.get_all('Accept') == ['application/json, text/event-stream'], self.headers.get_all('Accept')
        assert self.headers.get('X-Configured') == 'yes'
        assert self.headers.get('Authorization') == 'Bearer secret'
        method = req.get('method')
        if method == 'initialize':
            assert not self.headers.get('Mcp-Session-Id')
            self.reply(200, dict(jsonrpc='2.0', id=req['id'], result={'capabilities': {}, 'protocolVersion': '2025-06-18'}))
        elif method == 'notifications/initialized':
            assert self.headers.get('Mcp-Session-Id') == 'session-42'
            assert 'id' not in req
            self.reply(204)
        elif method == 'tools/list':
            assert self.headers.get('Mcp-Session-Id') == 'session-42'
            if req['params'].get('cursor') == 'http-next':
                self.reply(200, dict(jsonrpc='2.0', id=req['id'], result={'tools': [{'name': 'http-second'}]}))
            else:
                self.reply(200, dict(jsonrpc='2.0', id=req['id'], result={'tools': [{'name': 'http-first'}], 'nextCursor': 'http-next'}))
        elif method == 'tools/call':
            assert self.headers.get('Mcp-Session-Id') == 'session-42'
            messages = [dict(jsonrpc='2.0', method='notifications/progress', params={'progress': 1}),
                        dict(jsonrpc='2.0', method='ping', id=PING_ID),
                        dict(jsonrpc='2.0', id=9999, result={'wrong': True}),
                        dict(jsonrpc='2.0', id=req['id'], result={'content': [{'type': 'text', 'text': 'sse'}]})]
            data = ['event: message\ndata: ' + json.dumps(msg) + '\n\n' for msg in messages]
            body = ''.join(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(''.join(data[:2]).encode())
            self.wfile.flush()
            assert Streamable.ping_seen.wait(2), 'HTTP ping was not answered while streaming'
            self.wfile.write(''.join(data[2:]).encode())
            self.wfile.flush()
        elif 'id' in req and 'method' not in req:
            assert req == dict(jsonrpc='2.0', id=PING_ID, result={}), req
            self.reply(202)
            Streamable.ping_seen.set()
        else:
            raise AssertionError(req)


class Faulty(http.server.BaseHTTPRequestHandler):
    """/expire drops the first session mid-use; /auth rejects and echoes the token."""
    requests = []
    sessions = 0

    def log_message(self, *args):
        pass

    def reply(self, status, data=None, session=None):
        body = json.dumps(data).encode() if isinstance(data, dict) else (data or b'')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        if session:
            self.send_header('Mcp-Session-Id', session)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        sid = self.headers.get('Mcp-Session-Id')
        Faulty.requests.append((self.path, req.get('method'), sid))
        if self.path == '/auth':
            return self.reply(401, b'invalid bearer token secret-token-xyz')
        method = req.get('method')
        if self.path == '/nosession':
            # Error replies must neither set a session nor count as its expiry.
            if method == 'initialize':
                return self.reply(200, dict(jsonrpc='2.0', id=req['id'], result=dict(protocolVersion='2025-06-18', capabilities={})))
            if method == 'notifications/initialized':
                return self.reply(202)
            return self.reply(404, b'no such route /nosession', 'bogus')
        if method == 'initialize':
            assert sid is None
            Faulty.sessions += 1
            return self.reply(200, dict(jsonrpc='2.0', id=req['id'], result=dict(protocolVersion='2025-06-18', capabilities={})),
                              f'gen-{Faulty.sessions}')
        if method == 'notifications/initialized':
            return self.reply(202)
        assert method == 'tools/call', req
        if sid == 'gen-1':
            return self.reply(404, b'session expired')
        self.reply(200, dict(jsonrpc='2.0', id=req['id'], result=dict(content=[dict(type='text', text=f'ok via {sid}')])))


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


def server_routes(cmd, work, env, config, base, port):
    """Drive /mcp/reconnect and /mcp through a shared server session."""
    cwd = work / 'server dir'
    starts = cwd / 'starts'

    def manage(action):
        return subprocess.run([*cmd, 'server', action], cwd=work, env=env, timeout=10,
                              capture_output=True, text=True, check=True).stdout.strip()

    def flagged(*flags):
        extra = ''.join(f'    "{flag}",\n' for flag in flags)
        return base.replace(']\ncwd', extra + ']\ncwd')

    def wait(check, limit=5):
        deadline = time.monotonic() + limit
        while not check():
            assert time.monotonic() < deadline
            time.sleep(.02)

    def count():
        return len(starts.read_text().splitlines())

    url = manage('start')
    token = json.loads((work / '.abra/server.json').read_text())['token']

    def request(path, body=None, method=None, status=200):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f'{url}/v1/{path}', data, {'Content-Type': 'application/json',
                                     'Authorization': 'Bearer ' + token}, method=method)
        try:
            res = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as error:
            res = error
        with res:
            payload = res.read()
            assert res.status == status, (path, res.status, payload[:300])
            return json.loads(payload)

    def session():
        return 'sessions/' + request('sessions', {'cwd': str(work)}, status=201)['id']

    def tool(path, **args):
        return request(path + '/tool', {'name': 'mcp', 'arguments': dict(server='fixture', **args)})

    try:
        config.write_text(flagged('--cache') + f'''[servers.locked]
url = "http://127.0.0.1:{port}/auth"
auth = "secret-token-xyz"
''')
        path = session()
        # Reconnect prewarms; first use long after the initialize deadline still
        # completes the handshake that finished meanwhile.
        before = count()
        text = request(path + '/mcp/reconnect', {'server': 'fixture'})['text']
        assert 'reset' in text and 'Starting stdio connections: 1' in text, text
        wait(lambda: count() == before + 1)
        time.sleep(.8)
        reply = tool(path, tool='echo')
        assert not reply['isError'] and reply['text'] == 'reply\n{}', reply
        assert count() == before + 1
        # Cached discovery ends with stdout even though the process lives on.
        lists = len((cwd / 'lists').read_text().splitlines())
        assert 'echo' in tool(path)['text']
        assert 'echo' in tool(path)['text']
        assert len((cwd / 'lists').read_text().splitlines()) == lists + 1
        assert tool(path, tool='detach')['text'] == 'detached'
        wait((cwd / 'detached').exists)
        reply = tool(path)
        assert not reply['isError'] and 'echo' in reply['text'], reply
        assert len((cwd / 'lists').read_text().splitlines()) == lists + 2
        assert count() == before + 2
        # Rejected credentials hold until a manual reconnect.
        auth = lambda: len([m for p, m, _ in Faulty.requests if p == '/auth'])
        seen = auth()
        locked = lambda: request(path + '/tool', {'name': 'mcp', 'arguments': dict(server='locked', tool='x')})
        assert 'authentication rejected' in locked()['text']
        time.sleep(.8)
        reply = locked()
        assert 'until MCP servers are reconnected' in reply['text'], reply
        assert 'held after authentication failure' in request(path + '/mcp')['text']
        assert auth() == seen + 1
        request(path + '/mcp/reconnect', {'server': 'locked'})
        assert 'authentication rejected' in locked()['text']
        assert auth() == seen + 2
        # A status poll sends the discover fallback but never waits for it.
        config.write_text(flagged('--discover').replace('timeout_ms = 500', 'timeout_ms = 4000'))
        (cwd / 'init-error').unlink(missing_ok=True)
        path = session()
        before = count()
        assert 'Starting stdio connections: 1' in request(path + '/mcp/reconnect', {'server': 'fixture'})['text']
        wait((cwd / 'init-error').exists)
        time.sleep(.1)
        began = time.monotonic()
        status = request(path + '/mcp')['text']
        assert time.monotonic() - began < 1.0, status
        assert 'fixture: starting' in status, status
        reply = tool(path, tool='echo')
        assert not reply['isError'] and reply['text'] == 'reply\n{}', reply
        assert count() == before + 1
        assert 'stateless' in request(path + '/mcp')['text']
    finally:
        manage('stop')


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
    env = dict(HOME=str(work), PATH=os.environ['PATH'], TEST_API_KEY='dummy', MCP_OVERRIDE='base')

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
    assert 'runtime diagnostic' in text[3] and 'Outcome unknown' in text[3], text
    assert 'inputSchema' in text[-1] and 'reply\n{"x": 42}' in text[-1], text
    assert len(starts.read_text().splitlines()) == 4
    assert [tool['name'] for tool in json.loads(run('mcp', 'tools', 'fixture'))['tools']] == ['echo', 'second']
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='ping')),
                        ('mcp', dict(server='fixture', tool='progress')),
                        ('mcp', dict(server='fixture', tool='rich')),
                        ('mcp', dict(server='fixture', tool='grace')),
                        ('mcp', dict(server='fixture', tool='echo')))
    text = [r['result']['content'][0]['text'] for r in replies]
    assert text[0] == 'reply\n{}' and text[1] == 'reply\n{}', text
    assert '[image: image/png, 5 bytes]' in text[2] and 'file:///text: inside' in text[2], text
    assert 'file:///blob: [2 bytes]' in text[2] and 'file:///link: link: description' in text[2], text
    assert '[resource: no uri]' in text[2], text
    assert 'plain' in text[2] and '{"answer": 42}' in text[2], text
    assert 'timed out' in text[3] and text[4] == 'reply\n{}', text
    notice = json.loads((cwd / 'cancelled').read_text())
    assert notice['method'] == 'notifications/cancelled' and notice['params']['reason'] == 'request timed out', notice
    assert notice['params']['requestId'] > 0
    assert len(starts.read_text().splitlines()) == 6
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='stderr')))
    diagnostic = replies[0]['result']['content'][0]['text']
    assert 'last-diagnostic' in diagnostic and 'first-diagnostic' not in diagnostic and len(diagnostic) <= 4200, diagnostic

    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as provider:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        try:
            answer = run('--no-session', '--provider', 'openai', '--api-key', 'local',
                         '--base-url', f'http://127.0.0.1:{provider.server_port}/v1', '-p', 'use fixture')
            assert answer == 'verified', answer
        finally:
            provider.shutdown()
    assert len(starts.read_text().splitlines()) == 8
    for pid in starts.read_text().splitlines():
        assert not Path(f'/proc/{pid}').exists(), pid
    config.write_text(config.read_text().replace('timeout_ms = 500', 'timeout_ms = 0'))
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='echo')))
    assert replies[0]['result']['content'][0]['text'] == 'reply\n{}', replies
    from test_steering import Terminal
    (cwd / 'waiting').unlink()
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as provider:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        tty = Terminal([*cmd, '--provider', 'openai', '--api-key', 'local',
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
    env_config = config.read_text().replace('timeout_ms = 0', 'timeout_ms = 500')
    config.write_text(env_config)
    _, replies = bridge([], *(('mcp', dict(server='fixture', **args)) for args in (
        dict(action='resources'), dict(action='prompts'), dict(resource='bad'),
        dict(prompt='bad'), dict(resource='ok'), dict(prompt='ok'))))
    text = [r['result']['content'][0]['text'] for r in replies]
    assert len(json.loads(text[0])['resources']) == 65, text
    assert 'nextCursor' in text[1] and 'partial' not in text[1], text
    assert 'contents array' in text[2] and 'messages array' in text[3], text
    assert json.loads(text[4]) == {'contents': []} and json.loads(text[5]) == {'messages': []}, text
    for mode in ('--chatty', '--blocked'):
        config.write_text(env_config.replace(']\ncwd', f'    "{mode}",\n]\ncwd'))
        _, replies = bridge([], ('mcp', dict(server='fixture', tool='env', arguments={'data': 'x' * 262144})))
        reply = replies[0]['result']
        if mode == '--blocked':
            assert reply['isError'] and 'timed out' in reply['content'][0]['text'], reply
        else:
            assert not reply['isError'], reply
    config.write_text(env_config + '\n[servers.fixture.env]\nMCP_TEST = "table-value"\n')
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='env')))
    assert json.loads(replies[0]['result']['content'][0]['text']) == {'MCP_TEST': 'table-value', 'MCP_OVERRIDE': 'base', 'PATH': env['PATH'], 'HOME': str(work)}
    config.write_text(env_config.replace('timeout_ms = 500', 'timeout_ms = 500\nenv = { MCP_TEST = "inline-value", MCP_OVERRIDE = "override" }'))
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='env')))
    assert json.loads(replies[0]['result']['content'][0]['text']) == {'MCP_TEST': 'inline-value', 'MCP_OVERRIDE': 'override', 'PATH': env['PATH'], 'HOME': str(work)}
    def with_flag(flag):
        config.write_text(env_config.replace(']\ncwd', f'    "{flag}",\n]\ncwd'))

    def texts(replies):
        return [r['result']['content'][0]['text'] for r in replies]

    # Discovery is cached per connection until the server announces a change, even
    # one still buffered behind the reply that preceded it.
    with_flag('--cache')
    discover = ('mcp', dict(server='fixture'))
    _, replies = bridge([], discover, discover, ('mcp', dict(server='fixture', tool='notify')), discover, discover)
    assert not any(r['result']['isError'] for r in replies), replies
    text = texts(replies)
    assert text[0] == text[1] == text[3] == text[4] and 'echo' in text[0] and text[2] == 'notified', text
    assert len((cwd / 'lists').read_text().splitlines()) == 2
    # A ping flood is handled in bounded slices without serving a catalog that a
    # list_changed queued behind the pings has already replaced.
    lists = len((cwd / 'lists').read_text().splitlines())
    _, replies = bridge([], discover, ('mcp', dict(server='fixture', tool='flood')), discover, discover, discover)
    text = texts(replies)
    assert not any(r['result']['isError'] for r in replies) and text[1] == 'flood', text
    assert all('echo' in t for t in text[:1] + text[2:]), text
    assert len((cwd / 'lists').read_text().splitlines()) >= lists + 2
    # A server that stops reading stdin mid-flood cannot stall idle pumps: a ping
    # reply that cannot be written ends the session within one short deadline.
    began = time.monotonic()
    _, replies = bridge([], discover, ('mcp', dict(server='fixture', tool='stall')), *[discover] * 6)
    elapsed = time.monotonic() - began
    text = texts(replies)
    assert not any(r['result']['isError'] for r in replies) and text[1] == 'stall', text
    assert all('echo' in t for t in text[:1] + text[2:]), text
    assert elapsed < 4, elapsed
    # Read-only discovery is replayed once on a fresh process after an in-flight crash.
    count = len(starts.read_text().splitlines())
    with_flag('--list-crash-once')
    _, replies = bridge([], discover)
    assert not replies[0]['result']['isError'] and 'echo' in texts(replies)[0], replies
    assert len(starts.read_text().splitlines()) == count + 2
    # Failed starts back off instead of respawning on every call.
    config.write_text(env_config.replace('"a\\"b",', '"a\\"b", "--startup-crash",'))
    count = len(starts.read_text().splitlines())
    _, replies = bridge([], ('mcp', dict(server='fixture', tool='echo')), ('mcp', dict(server='fixture', tool='echo')))
    text = texts(replies)
    assert all(r['result']['isError'] for r in replies) and 'startup diagnostic' in text[0], text
    assert 'before reconnecting after start failure: ' in text[1] and 'startup diagnostic' in text[1], text
    assert len(starts.read_text().splitlines()) == count + 1
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Faulty) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        try:
            config.write_text(f'''[servers.expire]
url = "http://127.0.0.1:{web.server_port}/expire"
[servers.locked]
url = "http://127.0.0.1:{web.server_port}/auth"
auth = "secret-token-xyz"
[servers.stray]
url = "http://127.0.0.1:{web.server_port}/nosession"
''')
            call = ('mcp', dict(server='expire', tool='x'))
            locked = ('mcp', dict(server='locked', tool='x'))
            stray = ('mcp', dict(server='stray', tool='x'))
            _, replies = bridge([], call, call, locked, locked, stray)
            text = texts(replies)
            # An expired session was never processed: re-initialize and replay once.
            assert text[0] == 'ok via gen-2' and text[1] == 'ok via gen-2', text
            calls = [(m, s) for p, m, s in Faulty.requests if p == '/expire' and m != 'notifications/initialized']
            assert calls == [('initialize', None), ('tools/call', 'gen-1'), ('initialize', None), ('tools/call', 'gen-2'), ('tools/call', 'gen-2')], calls
            assert replies[2]['result']['isError'] and 'authentication rejected' in text[2], text
            assert 'secret-token-xyz' not in text[2] + text[3] and '[redacted]' in text[2], text
            assert 'not reconnecting after authentication failure until MCP servers are reconnected' in text[3], text
            assert [m for p, m, _ in Faulty.requests if p == '/auth'] == ['initialize']
            # A 404 to a request without a session id is not an expiry, and its
            # Mcp-Session-Id header is ignored: no replay.
            assert replies[4]['result']['isError'] and 'HTTP status 404' in text[4], text
            assert [(m, s) for p, m, s in Faulty.requests if p == '/nosession' and m != 'notifications/initialized'] == [('initialize', None), ('tools/call', None)]
            assert '/nosession' not in text[4] and '[redacted]' in text[4], text
            server_routes(cmd, work, env, config, env_config, web.server_port)
        finally:
            web.shutdown()
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Streamable) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        try:
            config.write_text(f'''[servers.web]
url = "http://127.0.0.1:{web.server_port}/mcp"
headers = {{ X-Configured = "yes", Authorization = "Bearer secret" }}
''')
            assert [t['name'] for t in json.loads(run('mcp', 'tools', 'web'))['tools']] == ['http-first', 'http-second']
            _, replies = bridge([], ('mcp', dict(server='web', tool='http-test')))
            assert replies[0]['result']['content'][0]['text'] == 'sse', replies
            assert [r.get('method') for r in Streamable.requests].count('notifications/initialized') == 2
            assert any(r.get('id') == PING_ID and 'method' not in r for r in Streamable.requests)
            config.write_text(f'''[servers.web]
url = "http://127.0.0.1:{web.server_port}/mcp"
auth = "secret"
[servers.web.headers]
X-Configured = "yes"
''')
            assert [t['name'] for t in json.loads(run('mcp', 'tools', 'web'))['tools']] == ['http-first', 'http-second']
            assert [r.get('method') for r in Streamable.requests].count('notifications/initialized') == 3
        finally:
            web.shutdown()
    for escape in (r'\r', r'\n', r'\u0000'):
        config.write_text(f'[servers.bad]\nurl = "http://localhost/{escape}bad"\n')
        run('mcp', 'list', ok=False)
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
