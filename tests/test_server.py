"""Concurrent clients and the authenticated HTTP/SSE API. No real providers."""
import concurrent.futures
import http.client
import http.server
import json
import os
from pathlib import Path
import select
import socket
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from test_queue import follow_up
from test_steering import Terminal

SKILL = Path(__file__).resolve().parents[1] / 'skills/abra'


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.last_messages = req['messages']
        text = req['messages'][-1]['content'].splitlines()[-1]
        if text in ('hold', 'heartbeat'):
            self.server.started.set()
            self.server.release.wait(timeout=25 if text == 'heartbeat' else 10)
        elif text in ('flood', 'replay-many', 'replay-single', 'replay-live'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            def emit(delta):
                chunk = dict(choices=[dict(delta=dict(content=delta), finish_reason=None)])
                self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
                self.wfile.flush()
            if text == 'flood':
                for i in range(100):
                    emit('x' * 32768 if i < 99 else 'END_FLOOD')
            elif text == 'replay-many':
                for i in range(32):
                    emit(f'{i:02}:' + 'm' * 49152)
                    time.sleep(.025)
            elif text == 'replay-single':
                emit('SINGLE:' + 's' * (1024 * 1024 + 123))
            else:
                for i in range(24):
                    emit(f'{i:02}:' + 'l' * 65536)
                    time.sleep(.025)
                self.server.replay_ready.set()
                self.server.replay_release.wait(15)
                emit('LIVE_ONE')
                time.sleep(.05)
                emit('LIVE_TWO')
            done_chunk = dict(choices=[dict(delta=dict(), finish_reason='stop')],
                              usage=dict(prompt_tokens=11, completion_tokens=100))
            self.wfile.write(('data: ' + json.dumps(done_chunk) + '\n\ndata: [DONE]\n\n').encode())
            self.wfile.flush()
            return
        elif text == 'cancel':
            self.server.cancelling.set()
            self.connection.settimeout(6)
            if not self.connection.recv(1):
                self.server.cancelled.set()
            return
        chunk = dict(choices=[dict(delta=dict(content='reply ' + text), finish_reason='stop')],
                     usage=dict(prompt_tokens=11, completion_tokens=2))
        body = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def api(url, token, path, body=None, method=None, status=200, stream=False, timeout=5, cursor=None):
    headers = {'Content-Type': 'application/json'}
    if cursor is not None:
        headers['Last-Event-ID'] = cursor
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if stream:
        headers['Accept'] = 'text/event-stream'
    data = None if body is None else json.dumps(body).encode()
    try:
        res = urllib.request.urlopen(urllib.request.Request(url + '/v1/' + path, data, headers, method=method), timeout=timeout)
    except urllib.error.HTTPError as error:
        res = error
    with res:
        data = res.read()
        assert res.status == status, (path, res.status, data[:160])
        return data.decode() if stream else json.loads(data)


class RoadProxy(socketserver.StreamRequestHandler):
    """Cut one idle link and truncate prompt SSE after the first complete event."""
    def handle(self):
        request = self.rfile.readline()
        if not request:
            return
        lines = []
        while line := self.rfile.readline():
            if line == b'\r\n':
                break
            lines.append(line)
        headers = dict(line.decode().strip().split(': ', 1) for line in lines)
        self.server.paths.append(request.split()[1])
        body = self.rfile.read(int(headers.get('Content-Length', 0)))
        with socket.create_connection(('10.10.0.3', 7742)) as peer:
            # This fault proxy forwards a single request per connection.
            lines = [line for line in lines if not line.lower().startswith(b'connection:')]
            # First attachment simulates an older host without inline snapshots.
            if b'/link ' in request and self.server.cut:
                lines = [line for line in lines if not line.lower().startswith(b'abra-snapshot:')]
            peer.sendall(request + b''.join(lines) + b'Connection: close\r\n\r\n' + body)
            if b'/prompt ' in request:
                self.server.prompts.append(json.loads(body))
                data = b''
                while b'\n\n' not in data:
                    chunk = peer.recv(4096)
                    assert chunk
                    data += chunk
                self.wfile.write(data.split(b'\n\n', 1)[0] + b'\n\nevent: delta\ndata: {')
                return
            if b'/events ' in request:
                self.server.cursors.append(headers.get('Last-Event-ID'))
                self.server.following.set()
            if b'/abort ' in request:
                self.server.abort_cursor = headers.get('Last-Event-ID')
            if request.startswith(b'GET /v1/sessions HTTP'):
                assert self.server.index_ready.wait(10)
            if b'?recentMs=1800000' in request:
                assert self.server.journal_ready.wait(10)
            if b'/link ' in request and self.server.cut:
                self.server.cut = False
                assert self.server.link_ready.wait(10)
                self.wfile.write(peer.recv(4096))
                assert self.server.disconnect.wait(10)
                return
            if b'/link ' in request:
                self.server.relinked.set()
            while data := peer.recv(16384):
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    # /exit detaches the client before the server finishes streaming.
                    return


def sse_frames(data):
    frames = []
    for frame in data.split(b'\n\n'):
        if not frame or frame.startswith(b':'):
            continue
        fields = dict(line.split(b': ', 1) for line in frame.splitlines() if b': ' in line)
        frames.append((fields[b'event'].decode(), json.loads(fields[b'data']),
                       int(fields[b'id']) if b'id' in fields else None, frame))
    return frames


def open_events(url, path, token, cursor=None, catchup=False):
    headers = {'Authorization': 'Bearer ' + token}
    if catchup:
        headers['Abra-Catchup'] = '1'
    if cursor is not None:
        headers['Last-Event-ID'] = str(cursor)
    return urllib.request.urlopen(urllib.request.Request(url + '/v1/' + path + '/events', headers=headers), timeout=12)


def wait_road(url, timeout):
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url + '/road/info', timeout=3) as res:
                assert res.read() == b'Abra Road v1'
            return
        except urllib.error.URLError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)


def road_sockets(state, address='192.168.50.3'):
    local = f'{socket.inet_aton(address)[::-1].hex().upper()}:{7742:04X}'
    rows = Path('/proc/net/tcp').read_text().splitlines()[1:]
    return {r[9] for r in map(str.split, rows) if r[1] == local and r[3] == state}


def wait_socket_change(predicate, timeout):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, 'timed out waiting for Road socket change'
        time.sleep(.05)


def road_rebind(watcher, identity, tty):
    listener, links = road_sockets('0A'), road_sockets('01')
    assert listener and links
    # Only change the observed ifindex, not the namespace's loopback transport.
    index = '/sys/class/net/roadtest/ifindex'
    subprocess.run(['mount', '--bind', '/sys/class/net/roadtest/mtu', index], check=True)
    try:
        watcher.write(b'{"event":"snapshot"}\n')
        wait_socket_change(lambda: road_sockets('0A') - listener, 3)
        assert road_sockets('01') & links, 'ifindex-only rebind disconnected live lease'
        identity.write_text('{"address":"192.168.50.3","road":"456"}')
        watcher.write(b'{"event":"connectivity_changed"}\n')
        wait_socket_change(lambda: not road_sockets('01') & links, 3)
        tty.expect(b'Attempting to reconnect', timeout=3)
        tty.expect(b'Reconnected to Road session.', timeout=12)
        wait_socket_change(lambda: road_sockets('01'), 5)
    finally:
        subprocess.run(['umount', index], check=True)


def road_pairing(cmd, root):
    # The isolated loopback carries both ends of this tunnel fixture.
    subprocess.run(['ip', 'link', 'set', 'lo', 'down'], check=True)
    subprocess.run(['ip', 'link', 'set', 'lo', 'name', 'roadtest'], check=True)
    subprocess.run(['ip', 'link', 'set', 'roadtest', 'up'], check=True)
    subprocess.run(['ip', 'addr', 'add', '192.168.50.3/32', 'dev', 'roadtest'], check=True)
    status = root / 'silphroad'
    status.write_text("#!/bin/sh\necho 'Address: 192.168.50.3'\necho 'studio  192.168.50.3  Direct'\n")
    status.chmod(0o700)
    path = str(root) + ':' + os.environ['PATH']
    env = dict(HOME=str(root), PATH=path)
    def manage(*args, answer=None):
        return subprocess.run([*cmd, *args], env=env, cwd=root, input=answer, text=True,
                              capture_output=True, timeout=10, check=True).stdout
    owner = Terminal([*cmd, '--no-plugins'], root, path)
    try:
        owner.expect(b'What would you like')
        url = 'http://192.168.50.3:7742'
        wait_road(url, 6)
        info = json.loads((root / '.abra/server.json').read_text())
        api(url, info['token'], 'sessions', status=401)
        api(url, '', 'road', {}, status=401)
        session = api(f'http://127.0.0.1:{info["port"]}', info['token'], 'sessions',
                      {'messages': [dict(role='user', content='persisted on Road')]}, status=201)
        with tempfile.TemporaryDirectory() as home:
            # Both clients share one simulated tunnel. Only the host should bind it.
            config = Path(home, '.abra/road.json')
            config.parent.mkdir()
            config.write_text('{}')
            config.chmod(0o600)
            subprocess.run([*cmd, 'server', 'start'], env=dict(HOME=home, PATH=path), cwd=home,
                           capture_output=True, check=True, timeout=10)
            config.unlink()
            tty = Terminal([*cmd, '--no-plugins'], home, path)
            def connect():
                tty.send(b'/road\r')
                tty.expect(b'Silph Road / Machines')
                tty.expect(b'Direct  Abra')
                tty.send(b'studio\r')
            try:
                tty.expect(b'What would you like')
                subprocess.run(['ip', 'addr', 'add', '10.10.0.5/32', 'dev', 'roadtest'], check=True)
                original = status.read_text()
                with socket.socket() as silent:
                    silent.bind(('10.10.0.5', 7742))
                    silent.listen()
                    status.write_text(original + "echo 'slow  10.10.0.5  Relay'\n")
                    tty.send(b'/road\r')
                    tty.expect(b'Silph Road / Machines', timeout=1)
                    tty.expect(b'Direct  Abra', timeout=1)
                    tty.send(b'slow\r')
                    tty.expect(b'Esc to cancel')
                    tty.send(b'\x1b')
                    assert b'\x1b[?1049' not in tty.expect(b'What would you like', timeout=1)
                    tty.send(b'/road\r')
                    tty.expect(b'Relay  no response')
                    tty.send(b'slow\r')
                    assert b'\x1b[?1049' not in tty.expect(b'No Abra response', timeout=1)
                status.write_text(original)
                connect()
                assert b'\x1b[?1049' not in tty.expect(b'Waiting for Road approval')
                owner.expect(b'Always allow')
                owner.send(b'\r')  # Deny is the default.
                owner.expect(b'Road access updated')
                assert b'\x1b[?1049' not in tty.expect(b'Cannot open Road sessions')
                connect()
                tty.expect(b'Waiting for Road approval')
                owner.expect(b'Always allow')
                owner.send(b'\x1b[A\x1b[A\r')
                tty.expect(b'Shared sessions')
                assert 'No trusted' in manage('road', 'trusted')
                tty.send(b'\x1b')
                tty.expect(b'New chat')
                connect()
                tty.expect(b'Waiting for Road approval')
                owner.expect(b'Always allow')
                assert 'Road access updated' in manage('road', 'approve', answer='a\n')
                owner.send(b'\x1b')
                tty.expect(b'Shared sessions')
                key = manage('road', 'trusted').split()[0]
                assert len(key) == 64
                tty.send(b'\x1b')
                tty.expect(b'New chat')
                connect()
                tty.expect(b'Shared sessions')
                tty.send(session['id'].encode() + b'\r')
                tty.expect(b'persisted on Road')
                tty.expect('\x1b[0;35m● remote'.encode())
                events = root / 'events'
                os.mkfifo(events)
                identity = root / 'identity'
                identity.write_text('{"address":"192.168.50.3","road":"123"}')
                status.write_text(f'''#!/bin/sh
if [ "$*" = "events --json" ]; then exec cat "{events}"; fi
if [ "$*" = "status --json" ]; then exec cat "{identity}"; fi
''' + original)
                with open(events, 'r+b', buffering=0) as watcher:
                    manage('server', 'restart')
                    tty.expect(b'Reconnected to Road session.', timeout=12)
                    assert key in manage('road', 'trusted')
                    road_rebind(watcher, identity, tty)
                # EOF on the event pipe must leave five-second discovery running.
                subprocess.run(['ip', 'addr', 'add', '192.168.50.4/32', 'dev', 'roadtest'], check=True)
                status.write_text(status.read_text().replace('192.168.50.3', '192.168.50.4'))
                identity.write_text('{"address":"192.168.50.4","road":"456"}')
                wait_road('http://192.168.50.4:7742', 9)
                tty.expect(b'Attempting to reconnect', timeout=12)
                tty.expect(b'Reconnected to Road session.', timeout=15)
                wait_socket_change(lambda: road_sockets('01', '192.168.50.4'), 8)
                links = road_sockets('01', '192.168.50.4')
                assert 'Road access updated' in manage('road', 'revoke', key)
                wait_socket_change(lambda: not road_sockets('01', '192.168.50.4') & links, 1)
                tty.expect(b'Attempting to reconnect')
                tty.expect(b'\x1b[1;95m')
                tty.send(b'\x1b')
                tty.expect(b'Disconnected.', timeout=10)
                tty.expect('\x1b[0;91m● remote'.encode())
                tty.send(b'/exit\r')
                tty.expect(b'\x1b[?1049l')
                assert tty.proc.wait(timeout=5) == 0
                assert 'No trusted' in manage('road', 'trusted')
                assert not (root / '.abra/road.json').exists()
            finally:
                tty.close()
    finally:
        owner.close()
        manage('server', 'stop')


def road_heartbeats(road, token, provider, path):
    base = f'{road}/v1/{path}/'
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'text/event-stream',
               'Content-Type': 'application/json'}
    provider.release.clear()
    provider.started.clear()
    try:
        prompt = urllib.request.Request(base + 'prompt', b'{"message":"heartbeat"}', headers)
        link = urllib.request.Request(base + 'link', headers=headers)
        watch = urllib.request.Request(base + 'events', headers=headers)
        with (urllib.request.urlopen(prompt, timeout=20) as stream,
              urllib.request.urlopen(link, timeout=20) as linked,
              urllib.request.urlopen(watch, timeout=20) as watching):
            assert provider.started.wait(3)
            for response in (stream, linked, watching):
                for line in response:
                    if line == b': ping\n':
                        assert response.readline() == b'\n'
                        break
                else:
                    raise AssertionError('SSE closed before heartbeat')
            provider.release.set()
            assert b'event: done' in stream.read()
    finally:
        provider.release.set()
        provider.started.clear()


def road_browser(cmd, root, provider):
    # Isolated network namespace: no traffic to actual Road peers.
    os.environ['no_proxy'] = '*'
    token = os.urandom(32).hex()
    config = root / '.abra/road.json'
    config.parent.mkdir()
    config.write_text(json.dumps(dict(interface='lo', listen=dict(address='10.10.0.3', token=token))))
    config.chmod(0o600)
    skill = root / '.abra/skills/host-only'
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('---\nname: host-only\ndescription: On host\n---\nexpanded $ARGUMENTS')
    (root / 'copilot').symlink_to('/bin/false')
    (root / '.abra/copilot-models').write_text('host-reviewer\t0\n')
    (root / '.abra/providers.toml').write_text('version = 1\n[[provider]]\nname = "github-copilot"\n'
                                               'wire = "copilot-oauth"\nbase_url = "acp://copilot"\ndefault_model = "auto"\n')
    owner = Terminal([*cmd, '--no-plugins', '--provider', 'openai', '--base-url',
                      f'http://127.0.0.1:{provider.server_port}/v1', '--api-key', 'fake-local-only'], root,
                     str(root) + ':' + os.environ['PATH'])
    try:
        owner.expect(b'What would you like')
        info = json.loads((root / '.abra/server.json').read_text())
        url = f'http://127.0.0.1:{info["port"]}'
        road = 'http://10.10.0.3:7742'
        api(road, '', 'health', status=401)
        api(road, info['token'], 'sessions', status=401)
        api(road, token, 'shutdown', {}, status=404)
        api(road, token, 'sessions', {'local': {}}, status=403)
        api(road, '', 'directories', {}, status=401)
        (root / 'host project').mkdir()
        api(url, token, 'sessions', status=401)
        assert api(road, token, 'health')['pid'] == info['pid']
        def request(*args, **kw):
            return api(url, info['token'], *args, **kw)
        path = 'sessions/' + request('sessions')[0]['id']
        assert isinstance(api(road, token, path + '/mcp')['text'], str)
        assert isinstance(api(road, token, path + '/mcp/reconnect', {})['text'], str)
        owner.send(b'continued\r')
        owner.expect(b'reply continued')
        owner.expect(b'Follow up')
        with socketserver.ThreadingTCPServer(('10.10.0.3', 0), RoadProxy) as proxy, tempfile.TemporaryDirectory() as home:
            proxy.daemon_threads = True
            proxy.cut = True
            proxy.index_ready = threading.Event()
            proxy.link_ready = threading.Event()
            proxy.journal_ready = threading.Event()
            proxy.disconnect = threading.Event()
            proxy.relinked = threading.Event()
            proxy.following = threading.Event()
            proxy.prompts, proxy.cursors, proxy.paths = [], [], []
            threading.Thread(target=proxy.serve_forever, daemon=True).start()
            client = Path(home, '.abra/road.json')
            client.parent.mkdir()
            client.write_text(json.dumps(dict(interface='lo', peers={'10.10.0.3': dict(token=token, port=proxy.server_address[1])})))
            client.chmod(0o600)
            try:
                browse_peer(cmd, Path(home), owner, request, path, proxy, provider)
                assert [p['message'] for p in proxy.prompts] == ['from-road', 'on-peer', 'cancel', 'hold']
                assert proxy.prompts[1]['skill'] == 'host-only' and not proxy.prompts[0].get('cancelOnDisconnect')
                assert len(proxy.cursors) == 5 and all(c.isdigit() for c in proxy.cursors), proxy.cursors
                assert int(proxy.abort_cursor) >= int(proxy.cursors[2])
            finally:
                proxy.shutdown()
        road_heartbeats(road, token, provider, path)
    finally:
        owner.close()
        subprocess.run([*cmd, 'server', 'stop'], env=dict(HOME=str(root), PATH=os.environ['PATH']), timeout=10, check=True)


def browse_peer(cmd, root, owner, request, path, proxy, provider):
    with tempfile.TemporaryDirectory() as tools:
        status = Path(tools, 'silphroad')
        status.write_text("""#!/bin/sh
[ "$1" = status ] || exit 1
printf '%s\\n' 'Address: 10.10.0.1' 'Hub: Connected' '10.10.0.300  Direct' '10.10.0.2  Direct' 'studio  10.10.0.3   Relay '
""")
        status.chmod(0o700)
        tty = Terminal([*cmd, '--no-plugins'], root, tools + ':' + os.environ['PATH'])
        try:
            tty.expect(b'What would you like')
            config = root / '.abra/road.json'
            config.chmod(0o644)
            tty.send(b'/road\r')
            tty.expect(b'Silph Road / Machines')
            tty.send(b'studio\r')
            tty.expect(b'Cannot open Road sessions')
            config.chmod(0o600)
            tty.send(b'/road\r')
            tty.expect(b'Silph Road / Machines')
            rows = tty.expect(b'Relay')
            assert b'10.10.0.2' in rows and b'10.10.0.300' not in rows and b'10.10.0.1' not in rows
            assert b'studio' in rows
            tty.send(b'studio\r')
            index = tty.expect(b'Fetching the Road session index')
            tty.expect(b'\x1b[1;92m')
            proxy.index_ready.set()
            assert b'\x1b[?1049' not in index + tty.expect(b'Shared sessions')
            tty.send(path.split('/')[-1].encode() + b'\r')
            loading = tty.expect(b'Linking the event stream')
            assert '████'.encode() in loading
            sweep = tty.expect(b'Untangling packets...')
            assert b'Reticulating splines...' in sweep
            assert sweep.count(b'\x1b[1;92m') > 1
            assert sweep.count('█'.encode()) > 34
            proxy.link_ready.set()
            tty.expect(b'Replaying the remote journal')
            replay = tty.expect(b'Warming the caches...', timeout=3)
            assert b'Reticulating splines...' not in replay and replay.count(b'\x1b[1;92m') > 1
            proxy.journal_ready.set()
            tty.expect(b'10.10.0.3')
            tty.expect(b'reply continued')
            local = root / '.abra/allonsy.toml'
            local.write_text('git_guidance = "client only"\n')
            tty.send(b'/allonsy\r')
            tty.expect(b'Allonsy (remote host)')
            tty.send(b'reviewer\r\r')
            tty.expect(b'host-reviewer')
            tty.send(b'host-reviewer\r')
            tty.expect(b'Reviewer models')
            tty.send(b'\x03edit prompts\rgit guidance\r')
            tty.expect(b'In Git repositories')
            tty.send(b'\x15Remote Git guidance\r')
            tty.expect(b'Edit prompts')
            tty.send(b'allons-y!\r')
            tty.expect(b'Prompt: allons-y!')
            tty.send(b'\x15Host shortcut\r')
            tty.expect(b'Edit prompts')
            tty.send(b'\x03\x03')
            assert local.read_text() == 'git_guidance = "client only"\n'
            saved = request(path + '/allonsy')['toml']
            assert 'Remote Git guidance' in saved and 'Host shortcut' in saved and 'github-copilot/host-reviewer' in saved
            request(path + '/allonsy', {'previous': 'stale', 'toml': ''}, status=400)
            request(path + '/allonsy', {'previous': saved, 'toml': '[roles]\nreviewer = ["ghost"]'}, status=400)
            assert request(path + '/allonsy')['toml'] == saved
            tty.send(b'from-')
            tty.expect(b'from-')
            proxy.disconnect.set()
            # A valid lease can silently reopen the link without re-pairing.
            assert proxy.relinked.wait(6)
            tty.send(b'road\r')
            tty.expect(b'reply from-road')
            owner.expect(b'reply from-road')
            assert 'Remote Git guidance' in provider.last_messages[0]['content']
            tty.expect(b'Follow up')
            tty.send(b'/skill host-only on-peer\r')
            tty.expect(b'reply expanded on-peer')
            owner.expect(b'reply expanded on-peer')
            tty.expect(b'Follow up')
            body = 'ROAD_OUTPUT_' + 'abcdefgh' * 2000
            lazy = request('sessions', {'title': 'Lazy result', 'cwd': tools, 'ephemeral': True, 'messages': [
                dict(role='assistant', tool_calls=[dict(id='x', function=dict(name='read', arguments='{}'))]),
                dict(role='tool', tool_call_id='x', content=body)]}, status=201)
            prefix = ('/v1/sessions/' + lazy['id']).encode()
            tty.send(b'/resume\rLazy result\r')
            tty.expect(b'+ 1 read')
            tty.send(b'\x0f')
            tty.expect(b'16012 bytes')
            rows = tty.redraw(108)
            y = next(i for i, row in enumerate(rows, 1) if '16012 bytes' in row)
            assert [p for p in proxy.paths if p.startswith(prefix)] == [prefix + b'/link']
            tty.send(f'\x1b[<0;8;{y}M\x1b[<0;8;{y}m'.encode())
            tty.expect(b'ROAD_OUTPUT_')
            tty.send(b'\x1b1')
            tty.expect(b'reply from-road')
            tty.send(b'\x1b2')
            tty.expect(b'ROAD_OUTPUT_')
            reads = [p for p in proxy.paths if p.startswith(prefix)]
            assert len(reads) == 2 and reads[1].startswith(prefix + b'?output='), reads
            tty.send(b'/tab close\r')
            tty.expect(b'reply from-road')
            request('sessions/' + lazy['id'], method='DELETE')
            other = request('sessions', {'title': 'Other project', 'cwd': tools}, status=201)
            tty.send(b'/resume\rOther project\r')
            tty.expect(b'What would you like')
            tty.send(b'!printf "remote-dir=%s" "$PWD"\r')
            tty.expect(b'remote-dir=' + tools.encode())
            tty.send(b'/tab close\r')
            tty.expect(b'reply from-road')
            assert request('sessions/' + other['id'])['title'] == 'Other project'
            request('sessions/' + other['id'], method='DELETE')
            assert request(path)['msg_count'] == 6
            tty.send(b'/resume\r+ New session\r')
            tty.expect(b'Working directory')
            tty.send(b'host project\r')
            tty.expect(b'/host project')
            tty.send(b'\r')
            tty.expect(b'What would you like')
            project = Path(request(path)['cwd']) / 'host project'
            created, = [s for s in request('sessions') if s['cwd'] == str(project)]
            assert created['attached'] and created['durable']
            tty.send(b'!printf "picked=%s" "$PWD"\r')
            tty.expect(b'picked=' + os.fsencode(project))
            tty.send(b'/new Inherited\r')
            tty.expect(b'What would you like')
            tty.send(b'\x14')  # Ctrl+T before the new tab has run anything
            tty.expect(b'What would you like')
            tty.send(b'!printf "inherited=%s" "$PWD"\r')
            tty.expect(b'inherited=' + os.fsencode(project))
            assert any(s['title'] == 'Inherited' and s['cwd'] == str(project) for s in request('sessions'))
            tty.send(b'/tab close\r/tab close\r/tab close\r')
            tty.expect(b'reply from-road')
            tty.send(b'cancel\r')
            assert provider.cancelling.wait(5)
            assert request(path)['streaming']
            request(path + '/abort', {}, cursor=proxy.cursors[0], status=409)
            tty.send(b'\x1b')
            assert provider.cancelled.wait(5)
            tty.expect(b'[aborted]')
            owner.expect(b'cancelled')
            tty.send(b'/tab close\r')
            tty.expect(b'What would you like')
            tty.send(b'/quit\r')
            assert b'\x1b[?1049' not in tty.expect(b'New chat')
            assert request(path)['attached'] and not request(path)['busy']
            connected = status.read_text()
            status.write_text('#!/bin/sh\necho Disconnected\n')
            tty.send(b'/road\r')
            tty.expect(b'No active Silph Road peers')
            status.write_text(connected)
            proxy.following.clear()
            owner.send(b'hold\r')
            assert provider.started.wait(5)
            tty.send(b'/road\r')
            tty.expect(b'Silph Road / Machines')
            tty.send(b'studio\r')
            tty.expect(b'Shared sessions')
            tty.send(path.split('/')[-1].encode() + b'\r')
            opening = tty.expect('\x1b[0;35m● remote'.encode())
            # The inline snapshot must show the in-flight prompt before the
            # provider replies, then follow from its cursor without a second POST.
            assert opening.count(b'hold') == 1, opening[-1500:]
            assert proxy.following.wait(5), 'missing inline snapshot follow'
            provider.release.set()
            tty.expect(b'reply hold')
            owner.expect(b'reply hold')
            tty.expect(b'Follow up')
            assert sum(row.count('reply hold') for row in tty.redraw(108)) == 1
            provider.release.clear()
            provider.started.clear()
            proxy.following.clear()
            tty.send(b'hold\r')
            assert provider.started.wait(5)
            assert proxy.following.wait(5), 'missing truncated prompt follow'
            tty.send(b'/exit\r')
            tty.expect(b'\x1b[?1049l')
            assert tty.proc.wait(timeout=5) == 0
            assert request(path)['streaming']
            provider.release.set()
            owner.expect(b'reply hold')
        finally:
            provider.release.set()
            tty.close()


def shared_clients(cmd, root, provider):
    env = dict(PATH=os.environ['PATH'], HOME=str(root))
    def manage(action):
        return subprocess.run([*cmd, 'server', action], cwd=root, env=env, timeout=10, capture_output=True, text=True)

    args = [*cmd, '--no-plugins', '--readonly', '--provider', 'openai', '--base-url',
            f'http://127.0.0.1:{provider.server_port}/v1', '--api-key', 'fake-local-only']
    plugin = root / '.abra/plugins/fixture.py'
    plugin.parent.mkdir(parents=True, exist_ok=True)
    plugin.write_text((SKILL / 'references/plugins.md').read_text().split('```python\n')[1].split('```')[0])
    clients = []
    try:
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            def launch(i):
                tty = Terminal(args, root)
                clients.append(tty)
                tty.expect(b'What would you like', 12)
            list(pool.map(launch, range(12)))
        state = root / '.abra/server.json'
        assert state.stat().st_mode & 0o077 == 0
        info = json.loads(state.read_text())
        url = manage('status').stdout.strip()
        assert url == f'http://127.0.0.1:{info["port"]}'
        def request(*a, **kwargs):
            return api(url, info['token'], *a, **kwargs)
        assert request('health')['pid'] == info['pid']
        sessions = request('sessions')
        assert len(sessions) == 12 and len({s['id'] for s in sessions}) == 12, len(sessions)
        assert all(s['cwd'] == str(root) and s['readOnly'] and s['attached'] for s in sessions)
        assert 'fake-local-only' not in json.dumps(sessions)
        assert '/hello' in request('capabilities')['pluginCommands']
        scratch = 'sessions/' + request('sessions', {}, status=201)['id']
        mcp = request(scratch + '/mcp')
        assert isinstance(mcp['text'], str) and 'mcp' in mcp['text'].lower(), mcp
        request(scratch + '/mcp/reconnect', {'server': 42}, status=400)
        request(scratch + '/mcp/reconnect', [], status=400)
        assert isinstance(request(scratch + '/mcp/reconnect', {'server': ''})['text'], str)
        assert isinstance(request(scratch + '/mcp/reconnect', {})['text'], str)
        assert 'MCP server' in request(scratch + '/mcp/reconnect', {'server': 'missing'}, status=400)['error']
        assert request(scratch + '/mcp') == mcp
        assert request(scratch + '/command', {'line': '/hello ok'})['notices'] == [{'level': 'info', 'message': 'ok'}]
        assert request(scratch + '/tool', {'name': 'write', 'arguments': {'path': 'skill:abra', 'content': 'x'}})['isError']
        assert not (root / 'skill:abra').exists()
        request(scratch, method='DELETE')
        for i, tty in enumerate(clients):
            tty.send(f'client-{i:02}\r'.encode())
        for i, tty in enumerate(clients):
            tty.expect(f'reply client-{i:02}'.encode(), 12)
            tty.expect(b'Follow up')
        saved = [request('sessions/' + s['id']) for s in sessions]
        assert {m['messages'][-1]['content'] for m in saved} == {f'reply client-{i:02}' for i in range(12)}
        assert all(m['msg_count'] == 2 for m in saved)
        assert 'fake-local-only' not in json.dumps(saved)
        first = next(m for m in saved if m['messages'][-1]['content'] == 'reply client-00')
        path = 'sessions/' + first['id']
        request(path, {'readOnly': False}, method='PATCH', status=400)
        clients[0].send(b'draft')
        clients[0].expect(b'draft')
        assert request(path + '/prompt', {'message': 'from-web'})['text'] == 'reply from-web'
        clients[0].expect(b'reply from-web')
        clients[0].send(b'-intact\r')
        clients[0].expect(b'reply draft-intact')
        clients[0].expect(b'Follow up')
        assert request(path)['msg_count'] == 6

        def reconnected(first_waiting=False):
            nonlocal info, url
            for tty in clients:
                if not first_waiting or tty is not clients[0]:
                    tty.expect(b'Attempting to reconnect...', 12)
                tty.expect(b'Reconnected. Send a prompt to continue.', 12)
            previous = info
            info = json.loads(state.read_text())
            assert info['pid'] != previous['pid'] and info['token'] != previous['token']
            url = manage('status').stdout.strip()
            deadline = time.monotonic() + 4.0
            restored = request('sessions')
            while not all(s['attached'] for s in restored) and time.monotonic() < deadline:
                time.sleep(0.05)
                restored = request('sessions')
            assert {s['id'] for s in restored} == {s['id'] for s in sessions}
            assert all(s['attached'] for s in restored)
            assert request(path)['msg_count'] == 6

        clients[0].send(b'preserved')
        clients[0].expect(b'preserved')
        clients[1].send(b'/restart\r')
        reconnected()
        restarted = manage('restart')
        reconnected()
        assert restarted.returncode == 0 and restarted.stdout.strip() == url
        # A clean stop stays stopped while clients wait for a fresh descriptor.
        assert manage('stop').returncode == 0
        clients[0].expect(b'Attempting to reconnect...')
        assert manage('status').returncode != 0
        assert manage('restart').returncode == 0
        reconnected(first_waiting=True)
        # Simulate an unexpected exit leaving the previous descriptor in place.
        os.kill(info['pid'], 9)
        reconnected()
        clients[0].send(b'-recover\r')
        clients[0].expect(b'reply preserved-recover')
        clients[0].expect(b'Follow up')
        assert request(path)['msg_count'] == 8
        assert len(request('sessions')) == len(sessions)
        assert 'fake-local-only' not in (root / '.abra/live-local.json').read_text()

        # Join a live journal mid-turn, then take turns from both terminals.
        provider.started.clear()
        provider.release.clear()
        peer = Terminal(args, root)
        try:
            peer.expect(b'What would you like')
            clients[0].send(b'hold\r')
            assert provider.started.wait(5)
            peer.send(b'/resume\rclient-00\r')
            peer.expect(b'reply preserved-recover')
            assert request(path)['busy']
            opening = urllib.request.Request(url + '/v1/' + path + '/link', headers={
                'Authorization': 'Bearer ' + info['token'], 'Abra-Snapshot': 'recent', 'Abra-Compact': 'tools'})
            with urllib.request.urlopen(opening, timeout=3) as link:
                snapshot = json.loads(link.read(int(link.headers['Abra-Snapshot'])))
                assert snapshot['turnFrames'][0]['message'] == 'hold' and snapshot['turnCursor'] > 0
            joined = request('sessions', {'local': {'history': first['id']}, 'model': 'other', 'readOnly': False})
            assert joined['id'] == first['id'] and joined['model'] == first['model'] and joined['readOnly']
            request(path + '/prompt', {'message': 'overlap'}, status=409)
            request(path + '/mcp', status=409)
            request(path + '/mcp/reconnect', {}, status=409)
            provider.release.set()
            peer.expect(b'reply hold')
            clients[0].expect(b'reply hold')
            clients[0].expect(b'Follow up')
            clients[0].send(b'unsent')
            clients[0].expect(b'unsent')
            peer.send(b'from-peer\r')
            peer.expect(b'reply from-peer')
            peer.expect(b'Follow up')
            clients[0].expect(b'reply from-peer')
        finally:
            provider.release.set()
            peer.close()
        assert request(path)['attached']
        clients[0].send(b'-draft\r')
        clients[0].expect(b'reply unsent-draft')
        clients[0].expect(b'Follow up')
        assert request(path)['msg_count'] == 14
        peer = Terminal([*args, '--continue'], root)
        try:
            peer.expect(b'reply unsent-draft')
            peer.send(b'continued\r')
            peer.expect(b'reply continued')
            peer.expect(b'Follow up')
            clients[0].expect(b'reply continued')
            assert request(path)['msg_count'] == 16
        finally:
            peer.close()

        # Explicit journals use the same server worker and survive client exit.
        provider.started.clear()
        provider.release.clear()
        explicit = [*args, '--session', 'named.abra']
        peer = Terminal(explicit, root)
        try:
            peer.expect(b'What would you like')
            peer.send(b'hold\r')
            assert provider.started.wait(5)
            running, = [s for s in request('sessions') if s['busy']]
            assert running['attached'] and running['durable']
            peer.send(b'/exit\r')
            peer.expect(b'\x1b[?1049l')
            assert peer.proc.wait(timeout=5) == 0
            assert request('sessions/' + running['id'])['busy']
        finally:
            provider.release.set()
            peer.close()
        peer = Terminal(explicit, root)
        try:
            peer.expect(b'reply hold')
            assert (root / 'named.abra').is_file()
            assert 'named.abra' not in (root / '.abra/live-local.json').read_text()
        finally:
            peer.close()

        provider.cancelling.clear()
        provider.cancelled.clear()
        clients[0].send(b'cancel\r')
        assert provider.cancelling.wait(5)
        clients[0].send(b'next-draft')
        clients[0].expect(b'next-draft')
        assert manage('restart').returncode == 0
        clients[0].expect(b'Attempting to reconnect...')
        clients[0].expect(b'Reconnected. Send a prompt to continue.')
        assert provider.cancelled.wait(5)
        clients[0].send(b'-confirmed\r')
        clients[0].expect(b'reply next-draft-confirmed')
    finally:
        for tty in clients:
            tty.close()
        manage('stop')


def multi_client_swarm(cmd, root, provider):
    def manage(action):
        return subprocess.run([*cmd, 'server', action], cwd=root, capture_output=True, text=True,
                              env=dict(PATH=os.environ['PATH'], HOME=str(root)))

    args = [*cmd, '--no-plugins', '--provider', 'openai', '--base-url',
            f'http://127.0.0.1:{provider.server_port}/v1', '--api-key', 'fake-local-only']
    c1 = Terminal(args, root)
    peers = []
    try:
        c1.expect(b'What would you like')
        c1.send(b'seed\r')
        c1.expect(b'reply seed')
        c1.expect(b'Follow up')
        info = json.loads((root / '.abra/server.json').read_text())
        url = f'http://127.0.0.1:{info["port"]}'

        def request(path, body=None, **kwargs):
            return api(url, info['token'], path, body, **kwargs)

        sess, = [s for s in request('sessions') if s['cwd'] == str(root)]
        path = 'sessions/' + sess['id']

        # 1. Local `abra --continue` attaches to an already-busy turn and follows live.
        provider.started.clear()
        provider.release.clear()
        c1.send(b'hold\r')
        assert provider.started.wait(5)
        assert request(path)['streaming']

        c2 = Terminal([*args, '--continue'], root)
        peers.append(c2)
        c2.expect(b'Queue a message', timeout=8)
        assert b'Remote prompt failed' not in c2.screen

        # 2. Fan out to 3 more TUI clients (5 total) + 20 HTTP /events watchers simultaneously.
        for _ in range(3):
            p = Terminal([*args, '--continue'], root)
            peers.append(p)
            p.expect(b'Queue a message', timeout=8)

        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
            watchers = [pool.submit(request, path + '/events', stream=True, timeout=15) for _ in range(20)]
            # Wait briefly so watchers subscribe before releasing the turn.
            time.sleep(0.15)
            # Queue concurrent follow-ups from two different following clients while busy!
            peers[0].send(follow_up('from-c2'))
            peers[0].expect(b'queued 1', timeout=5)
            peers[1].send(follow_up('from-c3'))
            peers[1].expect(b'queued 1', timeout=5)

            provider.release.set()
            for w in watchers:
                ev = w.result()
                assert 'reply hold' in ev and 'event: done' in ev

        # Both queued prompts must complete (409 busy race recovers cleanly) and fan out to all 5 clients
        # in either order. Poll all PTYs concurrently so unread peers never stall on the 4 KiB PTY buffer.
        all_ttys = [c1, *peers]
        end = time.monotonic() + 12
        while any(
            b'reply hold' not in t.screen
            or b'reply from-c2' not in t.screen
            or b'reply from-c3' not in t.screen
            for t in all_ttys
        ):
            rem = end - time.monotonic()
            assert rem > 0, [
                (i, b'reply hold' in t.screen, b'reply from-c2' in t.screen, b'reply from-c3' in t.screen)
                for i, t in enumerate(all_ttys)
            ]
            ready, _, _ = select.select([t.fd for t in all_ttys], [], [], min(0.2, rem))
            for fd in ready:
                for t in all_ttys:
                    if t.fd == fd:
                        t.screen += os.read(fd, 65536)
                        break
        for tty in all_ttys:
            assert b'Remote prompt failed' not in tty.screen
            assert b'Prompt failed' not in tty.screen
            assert b'Shared server unavailable' not in tty.screen

        # 3. Detached-while-busy session: owner exits while turn is running, new `--continue` attaches cleanly.
        for tty in peers:
            tty.close()
        peers.clear()
        # All clients can see the last delta before the server commits its messages.
        assert 'event: done' in request(path + '/events', stream=True)
        before_msgs = request(path)['msg_count']
        assert before_msgs == 8  # seed, hold, and two follow-ups
        provider.started.clear()
        provider.release.clear()
        c1.send(b'hold\r')
        assert provider.started.wait(5)
        c1.send(b'/exit\r')
        c1.expect(b'\x1b[?1049l', timeout=8)
        assert c1.proc.wait(timeout=5) == 0
        assert request(path)['busy'] and not request(path)['attached']

        reattach = Terminal([*args, '--continue'], root)
        peers.append(reattach)
        reattach.expect(b'Queue a message', timeout=8)
        reattach.screen = b''
        provider.release.set()
        reattach.expect(b'reply hold', timeout=10)
        reattach.expect(b'Follow up', timeout=10)
        assert request(path)['msg_count'] == before_msgs + 2
        assert b'Remote prompt failed' not in reattach.screen
        assert b'Prompt failed' not in reattach.screen
    finally:
        provider.release.set()
        c1.close()
        for tty in peers:
            tty.close()
        manage('stop')


def managed_server(cmd, root):
    env = dict(PATH=os.environ['PATH'], HOME=str(root))
    def manage(action):
        return subprocess.run([*cmd, 'server', action], cwd=root, env=env, timeout=10,
                              capture_output=True, text=True, check=True).stdout.strip()

    def start():
        url = manage('start')
        token = json.loads((root / '.abra/server.json').read_text())['token']
        return lambda *a, **kw: api(url, token, *a, **kw)

    return start, lambda: manage('stop')


def empty_browser(cmd, root):
    project = root / 'project "one"'
    project.mkdir()
    other = root / 'another'
    other.mkdir()
    (root / 'not-a-directory').touch()
    (root / 'linked').symlink_to(project)
    start, stop = managed_server(cmd, root)
    req = start()
    try:
        page = req('directories', {})
        assert page['path'] == str(root) and page['recent'] == []
        assert [d for d in page['children'] if not d.startswith('.')] == [other.name, 'linked', project.name]
        assert req('directories', {'path': '/'})['parent'] == ''
        assert req('directories', {'path': str(project)})['parent'] == str(root)
        for invalid in ('relative', str(root) + '\x00suffix', str(root / 'not-a-directory')):
            req('directories', {'path': invalid}, status=400)
        tty = Terminal([*cmd, 'browse'], root)
        try:
            tty.expect(b'+ New session')
            tty.send(b'\r')
            tty.expect(b'Working directory')
            tty.send(b'\x1b')
            tty.expect(b'Shared sessions')
            assert req('sessions') == []
            tty.send(b'\rproject\r')
            tty.expect(os.fsencode(project))
            tty.send(b'\r!printf "picked=%s" "$PWD"\r')
            tty.expect(b'picked=' + os.fsencode(project))
            first, = req('sessions')
            assert first['cwd'] == str(project) and first['attached'] and first['durable']
            older = req('sessions', {'cwd': str(other), 'title': 'older'}, status=201)
            req('sessions', {'cwd': str(root), 'title': 'parent'}, status=201)
            req('sessions', {'cwd': str(other), 'title': 'newer'}, status=201)
            time.sleep(.01)
            req('sessions/' + older['id'], {'title': 'active again'}, method='PATCH')
            req('sessions/' + first['id'], {'title': 'changed'}, method='PATCH')
            assert req('directories', {})['recent'] == list(map(str, (other, root, project)))
            assert req('directories', {'path': str(root)})['recent'] == []
            tty.send(b'/resume\r')
            tty.expect(b'Shared sessions')
            menu = '\n'.join(tty.redraw(120)).split('Shared sessions', 1)[1]
            assert menu.index('parent') < menu.index(str(other)) < menu.index('active again') < menu.index('newer') < menu.index('changed'), menu
            assert menu.count(str(other)) == 1, menu
            tty.send(b'another\r')
            tty.expect(b'What would you like')
            deadline = time.monotonic() + 2.0
            while [s['title'] for s in req('sessions') if s['attached'] and s['cwd'] == str(other)] != ['active again']:
                assert time.monotonic() < deadline
                time.sleep(0.02)
            tty.send(b'/resume\r+ New session\r')
            tty.expect(b'Working directory')
            tty.send(b'\r!printf "picked=%s" "$PWD"\r')
            tty.expect(b'picked=' + os.fsencode(other))
            sessions = req('sessions')
            assert len(sessions) == 5 and sessions[-1]['cwd'] == str(other) and sessions[-1]['attached']
        finally:
            tty.close()
        stop()
        req = start()
        assert req('directories', {})['recent'] == list(map(str, (other, root, project)))
    finally:
        stop()


def restart_catalog(cmd, root):
    start, stop = managed_server(cmd, root)
    req = start()
    try:
        ids = [req('sessions', {'messages': [dict(role='user', content=str(i))]}, status=201)['id']
               for i in range(128)]
        stop()
        req = start()
        restored = req('sessions')
        assert {s['id'] for s in restored} == set(ids) and all(s['cold'] for s in restored)
        for i in (0, 63, 127):
            assert req('sessions/' + ids[i])['messages'] == [dict(role='user', content=str(i))]
    finally:
        stop()


def reconnect_remote(cmd, root, provider):
    env = dict(PATH=os.environ['PATH'], HOME=str(root))
    with socket.create_server(('127.0.0.1', 0)) as reserved:
        port = reserved.getsockname()[1]
    url = f'http://127.0.0.1:{port}'

    def start():
        proc = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', str(port), '--token', 'test-only',
                                 '--provider', 'openai', '--base-url', f'http://127.0.0.1:{provider.server_port}/v1',
                                 '--api-key', 'mock-value'], cwd=root, env=env, stderr=subprocess.PIPE, text=True)
        assert proc.stderr.readline().strip().endswith(url)
        return proc

    proc = start()
    tty = Terminal([*cmd, '--connect', url, '--token', 'test-only'], root)
    try:
        tty.expect(b'What would you like')
        tty.send(b'before\r')
        tty.expect(b'reply before')
        tty.expect(b'Follow up')
        proc.terminate()
        proc.wait(timeout=5)
        tty.send(b'do-not-retry\r')
        tty.expect(b'Attempting to reconnect...')
        proc = start()
        tty.expect(b'Reconnected. Send a prompt to continue.')
        tty.send(b'after\r')
        tty.expect(b'reply after')
        history = [m['content'] for m in provider.last_messages if m['role'] == 'user']
        assert history == ['before', 'after'], history
    finally:
        tty.close()
        proc.terminate()
        proc.wait(timeout=5)


def stream_identity(cmd, root):
    lookups = []

    class Peer(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body, content_type='application/json'):
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if '/requests/' in self.path:
                rid = self.path.rsplit('/', 1)[1]
                lookups.append(rid)
                data = dict(requestId=rid, turnId=7, status='completed')
            elif self.path.endswith('/sessions'):
                data = [dict(id='alpha', title='alpha')]
            elif '/sessions/alpha' in self.path:
                data = dict(title='alpha', messages=[dict(role='assistant', content=f'canonical-{len(lookups)}')])
            else:
                data = {}
            self.reply(json.dumps(data).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            prompt = dict(message=body['message'], requestId=body['requestId'], turnId=7)
            done = dict(ok=True, requestId=body['requestId'], turnId=7, text='foreign-answer')
            if body['message'] == 'wrong request':
                done['requestId'] = 'other'
            elif body['message'] == 'wrong turn':
                done['turnId'] = 8
            else:
                done = dict(ok=True, text='legacy-answer')
            frames = f'event: prompt\ndata: {json.dumps(prompt)}\nid: 1\n\nevent: done\ndata: {json.dumps(done)}\nid: 2\n\n'
            self.reply(frames.encode(), 'text/event-stream')

    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Peer) as peer:
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        tty = Terminal([*cmd, '--connect', f'http://127.0.0.1:{peer.server_port}', '--token', 'test-only'], root)
        try:
            tty.expect(b'canonical-0')
            for i, message in enumerate((b'wrong request', b'wrong turn'), 1):
                tty.send(message + b'\r')
                output = tty.expect(f'canonical-{i}'.encode())
                assert b'foreign-answer' not in output and len(lookups) == i, lookups
            tty.send(b'legacy\r')
            tty.expect(b'legacy-answer')
            assert len(lookups) == 2
        finally:
            tty.close()
            peer.shutdown()


def cached_tabs(cmd, root):
    """Hold each read until the TUI proves it has drawn the cached tab."""
    release = threading.Event()
    stop = threading.Event()
    requests = []
    cursors = []
    prompts = []

    class Peer(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def stream(self, frames):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            data = ''.join(f'data: {json.dumps(body)}\n' + (f'id: {i}\n' if i else '') + '\n'
                           for i, body in frames)
            self.wfile.write(data.encode())
            stop.wait(15)

        def do_POST(self):
            prompts.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.stream([(1, {'message': 'work'}), (2, {'text': 'visible before switch\n\n'})])

        def do_GET(self):
            requests.append(self.path)
            path = self.path.split('?')[0].split('/')[-1]
            if path == 'events':
                cursors.append(self.headers.get('Last-Event-ID'))
                if len(cursors) > 1:
                    self.send_error(409)
                    return
                assert self.headers.get('Abra-Catchup') == '1' and release.wait(6)
                tools = [(i, dict(sessionUpdate='tool_call', toolCallId=str(i), name='read', status='completed'))
                         for i in range(3, 1003)]
                self.stream([(None, {'catchup': True}), *tools, (None, {'catchup': False}),
                             (1003, {'text': 'caught up\n\n'})])
                return
            content = 'fresh snapshot' if len(cursors) > 1 and path == 'alpha' else 'body-' + path
            page = dict(title=path, messages=[dict(role='user', content=content)])
            if path == 'beta' and '?' not in self.path:
                assert release.wait(6)
                page['messages'].append(dict(role='assistant', content='refresh arrived'))
            data = json.dumps({'health': {}, 'sessions': [dict(id=i, title=i) for i in ('alpha', 'beta')]}.get(path, page)).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Peer) as peer:
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        tty = Terminal([*cmd, '--connect', f'http://127.0.0.1:{peer.server_port}', '--token', 'test-only'], root)
        try:
            tty.expect(b'body-alpha')
            tty.send(b'work\r')
            tty.expect(b'visible before switch')
            tty.send(b'\x1b2')
            tty.expect(b'body-beta')
            begin = time.monotonic()
            tty.send(b'\x1b1')
            tty.expect(b'visible before switch')
            switched = time.monotonic()
            release.set()
            output = tty.expect(b'caught up')
            assert b'1000 read' in output and b'999 read' not in output and output.count(b' read') == 1
            assert b'\x1b]9;4;' not in output  # No per-tool terminal progress pulses during replay.
            assert cursors == ['2'] and len(prompts) == 1 and sum('/alpha?' in p for p in requests) == 1
            print(f'Cached tab {(switched-begin)*1000:.2f} ms; 1000 tools {(time.monotonic()-switched)*1000:.2f} ms, {len(output)} PTY bytes')
            release.clear()
            tty.send(b'\x1b2')
            tty.expect(b'body-beta')
            tty.send(b'editable')
            tty.expect(b'editable')
            release.set()
            tty.expect(b'refresh arrived')
            tty.send(b'\x1b1')
            tty.expect(b'fresh snapshot')
            assert cursors == ['2', '1003'] and len(prompts) == 1
        finally:
            release.set()
            stop.set()
            tty.close()
            peer.shutdown()


def exercise(cmd, root, provider):
    env = dict(PATH=os.environ['PATH'], HOME=str(root))
    skill = root / 'project/.abra/skills/example'
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('---\nname: example\ndescription: test skill\n---\nexpanded $ARGUMENTS')
    (root / 'project/sample.txt').write_text('session relative read')
    with socket.create_server(('127.0.0.1', 0)) as occupied:
        port = occupied.getsockname()[1]
        proc = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--readonly', '--port', str(port),
                                 '--token', 'test-only', '--provider', 'openai', '--base-url',
                                 f'http://127.0.0.1:{provider.server_port}/v1', '--api-key', 'mock-value'],
                                env=env, cwd=root, stderr=subprocess.PIPE, text=True)
        try:
            banner = proc.stderr.readline().strip()
            assert 'already in use' in banner, banner
            url = banner.split()[-1]
            actual = int(url.split(':')[-1])
            assert actual and actual != port
            def request(*args, **kwargs):
                return api(url, 'test-only', *args, **kwargs)
            assert api(url, '', 'health')['port'] == actual
            api(url, '', 'sessions', status=401)
            defaults = request('capabilities')
            assert defaults['abort'] and [s['name'] for s in defaults['skills']] == ['abra']
            assert defaults['catalogETags'] and defaults['historyTail'] and defaults['historyRecent']
            assert request('health')['protocol'] == 1
            conn = http.client.HTTPConnection('127.0.0.1', actual, timeout=3)
            headers = {'Authorization': 'Bearer test-only', 'Connection': 'keep-alive'}
            conn.request('GET', '/v1/sessions', headers=headers)
            initial = conn.getresponse()
            assert initial.status == 200 and isinstance(json.loads(initial.read()), list)
            sock = conn.sock
            headers['If-None-Match'] = initial.headers['ETag']
            conn.request('GET', '/v1/sessions', headers=headers)
            unchanged = conn.getresponse()
            assert unchanged.status == 304 and unchanged.read() == b'' and conn.sock is sock and sock
            conn.request('GET', '/v1/sessions', headers={'If-None-Match': headers['If-None-Match']})
            assert conn.getresponse().status == 401
            conn.close()
            assert {tool['name'] for tool in request('tools')} == {'read', 'grep'}
            assert 'mock-value' not in json.dumps(request('providers'))
            request('sessions', {'readOnly': False}, status=400)
            request('sessions', {'cwd': '/does-not-exist'}, status=400)
            request('sessions', {'messages': [123]}, status=400)
            history = [dict(role='user', content=s) for s in ['first', 'a,}{"\\', 'last']]
            paged = 'sessions/' + request('sessions', {'messages': history}, status=201)['id']
            request(paged + '/allonsy', status=403)
            request(paged + '/allonsy', {'previous': '', 'toml': ''}, status=403)
            mcp = request(paged + '/mcp')
            assert set(mcp) == {'text'} and isinstance(mcp['text'], str) and 'mcp' in mcp['text'].lower(), mcp
            request(paged + '/mcp', {}, status=405)
            request(paged + '/mcp/reconnect', {}, status=403)
            request(paged + '/mcp/reconnect', method='GET', status=405)
            request('sessions/missing/mcp', status=404)
            request('sessions/missing/mcp/reconnect', {}, status=404)
            page = request(paged + '?tail=2')
            assert page['msg_count'] == 3 and page['messageOffset'] == 1 and page['messages'] == history[-2:]
            assert request(paged + '?tail=4')['messages'] == history
            request(paged + '?tail=0', status=400)
            epoch = page['historyEpoch']
            same = request(f'{paged}?since={epoch}:3')
            assert same['appendFrom'] == 3 and same['messages'] == []
            assert request(f'{paged}?since={epoch}:1')['messages'] == history[1:]
            assert 'appendFrom' not in request(f'{paged}?since=0:3')
            request(f'{paged}?since=bad', status=400)
            output = 'escaped "tool" text\n' * 512
            tool = 'sessions/' + request('sessions', {'ephemeral': True, 'messages': [
                dict(role='assistant', tool_calls=[dict(id='one', function=dict(name='read', arguments='{}'))]),
                dict(role='tool', tool_call_id='one', content=output)]}, status=201)['id']
            compact = urllib.request.Request(url + '/v1/' + tool, headers={**headers, 'Abra-Compact': 'tools'})
            with urllib.request.urlopen(compact, timeout=3) as response:
                body = response.read()
                assert len(body) < len(output)
                view = json.loads(body)
            result = view['messages'][1]
            assert result['content'] == '' and view['compactTools'] and result['outputBytes'] == len(output.encode())
            detail = f"{tool}?output={view['historyEpoch']}:{result['deferred']}"
            assert request(detail)['output'] == request(tool)['messages'][1]['content'] == output
            request(tool, {'reset': True}, method='PATCH')
            request(detail, status=409)
            request(tool, method='DELETE')
            request(paged, method='DELETE')
            large = [{'role': 'user', 'content': 'x' * (4 * 1024 * 1024 + 1)}]
            imported = request('sessions', {'messages': large}, status=201, timeout=15)
            target = 'sessions/' + imported['id']
            assert request(target, timeout=15)['messages'] == large
            request(target, method='DELETE')
            project = 'sessions/' + request('sessions', {'cwd': str(root / 'project')}, status=201)['id']
            caps = request(project + '/capabilities')
            assert {t['name'] for t in caps['tools']} == {'read', 'grep'}
            assert {'abra', 'example'} == {s['name'] for s in caps['skills']}, caps
            read = request(project + '/tool', {'name': 'read', 'arguments': {'path': 'sample.txt'}})
            assert not read['isError'] and 'session relative read' in read['text'], read
            assert request(project + '/tool', {'name': 'bash', 'arguments': {'command': 'true'}})['isError']
            request(project + '/command', {'line': '/example'}, status=403)
            result = request(project + '/prompt', {'skill': 'example', 'message': 'ok'})
            assert result['text'] == 'reply expanded ok'
            meta = result['response']
            assert meta['message'] == 1 and meta['responseModel'] and meta['wall_ms'] >= 0
            assert request(project + '?tail=1')['responses'] == [meta]
            saved = request(project + '/save', {})['id']
            assert request(project + '/history')[0]['id'] == saved
            messages = request(project + '/history/' + saved)['messages']
            assert messages == request(project)['messages'] and len(messages) == 2
            branch = request('sessions', {'messages': messages}, status=201)
            assert branch['msg_count'] == 2
            assert 'reply expanded ok' in request(project + '/events', stream=True)
            system = provider.last_messages[0]['content']
            assert system.count('read skill:abra') == 1 and 'abra.ui.' not in system
            def page(suffix):
                return request(project + '/tool', {'name': 'read', 'arguments': {'path': 'skill:abra' + suffix}})
            index = page('')['text']
            assert 'skill:abra/<topic>' in index and 'abra.ui.' not in index
            for ref in (SKILL / 'references').glob('*.md'):
                assert ref.stem in index
                text = page('/' + ref.stem)['text']
                if ref.stem == 'plugins':
                    assert 'abra.ui.select(title, items)' in text and '{{plugin_api}}' not in text
                else:
                    assert text == ref.read_text().strip()
            assert page('/../sample.txt')['isError']
            part = request(project + '/tool', {'name': 'read', 'arguments': {'path': 'skill:abra', 'offset': 2, 'limit': 1}})
            assert part['text'].startswith('2: ' + index.splitlines()[1])
            request(project + '/prompt', {'skill': 'abra', 'message': 'Explain extensions'})
            assert provider.last_messages[-1]['content'] == index + '\n\nExplain extensions'
            override = skill.parent / 'abra.md'
            override.write_text('Local override $1')
            time.sleep(.01)  # Separate the final two turns by more than the 1 ms window.
            request(project + '/prompt', {'skill': 'abra', 'message': 'wins'})
            assert provider.last_messages[-1]['content'] == 'Local override wins'
            assert page('')['text'] == index
            full = request(project)
            recent = request(project + '?recentMs=1')
            assert recent['messageOffset'] == 4 and recent['messages'] == full['messages'][4:]
            assert recent['responses'] == full['responses'][2:]
            assert request(project + '?from=4') == recent
            earlier = request(project + '?recentMs=1&before=4')
            assert earlier['messageOffset'] == 2 and earlier['messages'] == full['messages'][2:]
            assert request(project + '?recentMs=1800000') == full
            request(project + '?recentMs=0', status=400)
            request(project + '?recentMs=1&before=bad', status=400)
            override.unlink()
            request(project, {'reload': True}, method='PATCH')
            headers = {'Authorization': 'Bearer test-only'}
            with urllib.request.urlopen(urllib.request.Request(url + '/v1/events', headers=headers), timeout=3) as feed:
                assert feed.readline() == b': ready\n' and feed.readline() == b'\n'
                first = request('sessions', {'title': 'slow'}, status=201)['id']
                assert feed.readline() == b'event: session\n'
                change = json.loads(feed.readline().removeprefix(b'data: '))
                assert change['type'] == 'created' and change['id'] == first
            second = request('sessions', {'title': 'fast'}, status=201)['id']
            a, b = 'sessions/' + first, 'sessions/' + second
            scoped = urllib.request.Request(url + '/v1/events?session=' + first, headers=headers)
            with urllib.request.urlopen(scoped, timeout=3) as feed:
                assert feed.readline() == b': ready\n' and feed.readline() == b'\n'
                request(b, {'title': 'other'}, method='PATCH')
                request(a, {'title': 'slow'}, method='PATCH')
                assert feed.readline() == b'event: session\n'
                assert json.loads(feed.readline().removeprefix(b'data: '))['id'] == first
            with socket.create_connection(('127.0.0.1', actual)) as slow, concurrent.futures.ThreadPoolExecutor(24) as pool:
                slow.sendall(b'GET /v1/health HTTP/1.1\r\nHost: localhost\r\n')
                active = pool.submit(request, a + '/prompt', {'message': 'hold'}, stream=True, timeout=12)
                assert provider.started.wait(3), 'blocked by partial headers'
                assert request(a, timeout=1)['busy']
                request(a + '/prompt', {'message': 'overlap'}, status=409)
                request(a, {'reset': True}, method='PATCH', status=409)
                request(a, method='DELETE', status=409)
                for _ in range(8):
                    with urllib.request.urlopen(urllib.request.Request(url + '/v1/' + a + '/events', headers=headers), timeout=2) as dropped:
                        assert dropped.readline() == b'event: prompt\n'
                watcher = pool.submit(request, a + '/events', stream=True, timeout=12)
                assert request(b + '/prompt', {'message': 'fast'}, timeout=2)['text'] == 'reply fast'
                clients = [pool.submit(request, 'sessions', {'title': str(j)}, status=201) for j in range(32)]
                assert len({f.result()['id'] for f in clients}) == 32
                provider.release.set()
                # Transport comments aren't part of the replay log.
                events = active.result().replace(': ping\n\n', '')
                assert 'event: delta' in events and 'event: done' in events and 'reply hold' in events
                assert watcher.result().replace(': ping\n\n', '') == events == request(a + '/events', stream=True)
                frames = events.strip().split('\n\n')
                cursor = frames[0].splitlines()[-1].removeprefix('id: ')
                assert cursor.isdigit()
                resume = urllib.request.Request(url + '/v1/' + a + '/events', headers={**headers, 'Last-Event-ID': cursor})
                with urllib.request.urlopen(resume, timeout=3) as tail:
                    assert tail.read().decode() == '\n\n'.join(frames[1:]) + '\n\n'
                resume_q = urllib.request.Request(url + '/v1/' + a + '/events?after=' + cursor, headers=headers)
                with urllib.request.urlopen(resume_q, timeout=3) as tail_q:
                    assert tail_q.read().decode() == '\n\n'.join(frames[1:]) + '\n\n'
            assert request(a)['messages'][-1]['content'] == 'reply hold'
            assert request(b)['messages'][-1]['content'] == 'reply fast'
            # Slow listener backlog cap: stalled SSE client is dropped without cancelling
            # the turn and recovers seamlessly via ?after=<cursor>.
            with socket.create_connection(('127.0.0.1', actual), timeout=5) as slow:
                slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                payload = json.dumps({'message': 'flood', 'stream': True}).encode()
                req_raw = (
                    f'POST /v1/{b}/prompt HTTP/1.1\r\n'
                    f'Host: 127.0.0.1:{actual}\r\n'
                    f'Authorization: Bearer test-only\r\n'
                    f'Content-Type: application/json\r\n'
                    f'Accept: text/event-stream\r\n'
                    f'Content-Length: {len(payload)}\r\n'
                    f'Connection: close\r\n\r\n'
                ).encode() + payload
                slow.sendall(req_raw)
                buf = b''
                while b'\r\n\r\n' not in buf:
                    chunk = slow.recv(1024)
                    assert chunk
                    buf += chunk
                _, rest = buf.split(b'\r\n\r\n', 1)
                while b'\n\n' not in rest:
                    chunk = slow.recv(1024)
                    assert chunk
                    rest += chunk
                first_frame = rest.split(b'\n\n', 1)[0].decode()
                slow_cursor = first_frame.splitlines()[-1].removeprefix('id: ')
                assert slow_cursor.isdigit()
                # Stop reading on `slow`; wait for the turn to complete on the server.
                deadline = time.monotonic() + 10
                while request(b)['busy']:
                    assert time.monotonic() < deadline
                    time.sleep(0.05)
                # Drain buffered bytes: server must have dropped `slow` before `event: done`.
                slow.settimeout(2)
                dropped_tail = rest
                while True:
                    try:
                        chunk = slow.recv(16384)
                    except ConnectionResetError:
                        break
                    if not chunk:
                        break
                    dropped_tail += chunk
                assert b'event: done' not in dropped_tail
            recover_req = urllib.request.Request(url + '/v1/' + b + '/events?after=' + slow_cursor, headers=headers)
            with urllib.request.urlopen(recover_req, timeout=5) as recovered:
                recovered_body = recovered.read().decode()
            assert 'END_FLOOD' in recovered_body and 'event: done' in recovered_body
            replay_frames = sse_frames(recovered_body.encode())
            assert len(recovered_body.encode()) > 1024 * 1024
            replay_ids = [frame[2] for frame in replay_frames if frame[2] is not None]
            assert replay_ids == list(range(replay_ids[0], replay_ids[-1] + 1))
            assert replay_ids[0] == int(slow_cursor) + 1
            assert ''.join(frame[1]['text'] for frame in replay_frames if frame[0] == 'delta') == 'x' * (32768 * 99) + 'END_FLOOD'

            # Multiple retained frames and a single frame both exceed the listener backlog.
            many = 'sessions/' + request('sessions', {}, status=201)['id']
            live_many = sse_frames(request(many + '/prompt', {'message': 'replay-many'}, stream=True, timeout=15).encode())
            first_many = live_many[0][2]
            recovered = sse_frames(request(many + '/events?after=' + str(first_many), stream=True, timeout=15).encode())
            assert recovered == live_many[1:]
            assert sum(len(frame[3]) + 2 for frame in recovered) > 1024 * 1024
            assert len([frame for frame in recovered if frame[0] == 'delta']) == 32
            assert ''.join(frame[1]['text'] for frame in recovered if frame[0] == 'delta') == ''.join(
                f'{i:02}:' + 'm' * 49152 for i in range(32))
            assert [frame[2] for frame in recovered if frame[2] is not None] == list(range(first_many + 1, recovered[-1][2] + 1))

            single = 'sessions/' + request('sessions', {}, status=201)['id']
            live_single = sse_frames(request(single + '/prompt', {'message': 'replay-single'}, stream=True, timeout=15).encode())
            first_single = live_single[0][2]
            oversized = [frame for frame in live_single if frame[0] == 'delta']
            assert len(oversized) == 1 and len(oversized[0][3]) > 1024 * 1024, [(frame[0], len(frame[3])) for frame in live_single]
            assert oversized[0][1]['text'] == 'SINGLE:' + 's' * (1024 * 1024 + 123)
            assert sse_frames(request(single + '/events?after=' + str(first_single), stream=True, timeout=15).encode()) == live_single[1:]

            # Pause the provider after >1 MiB. A fast replay reader must cross the
            # catchup boundary while a slow reader is still in the retained prefix.
            live = 'sessions/' + request('sessions', {}, status=201)['id']
            provider.replay_ready.clear()
            provider.replay_release.clear()
            request(live + '/prompt', {'message': 'replay-live', 'async': True}, status=202)
            assert provider.replay_ready.wait(12)
            with open_events(url, live, 'test-only') as opening:
                assert opening.readline() == b'event: prompt\n'
                assert json.loads(opening.readline().removeprefix(b'data: '))['message'] == 'replay-live'
                cursor = int(opening.readline().removeprefix(b'id: '))
            with socket.socket() as slow, open_events(url, live, 'test-only', cursor, True) as fast:
                slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                slow.settimeout(12)
                slow.connect(('127.0.0.1', actual))
                slow.sendall((f'GET /v1/{live}/events?after={cursor} HTTP/1.1\r\nHost: localhost\r\n'
                              'Authorization: Bearer test-only\r\nAbra-Catchup: 1\r\nConnection: close\r\n\r\n').encode())
                raw = b''
                while b'\r\n\r\n' not in raw:
                    chunk = slow.recv(1024)
                    assert chunk
                    raw += chunk
                assert raw.startswith(b'HTTP/1.1 200 OK\r\n')
                _, raw = raw.split(b'\r\n\r\n', 1)
                assert fast.readline() == b'event: catchup\n'
                assert json.loads(fast.readline().removeprefix(b'data: ')) == {'catchup': True}
                assert fast.readline() == b'\n'
                prefix = []
                while True:
                    line = fast.readline()
                    assert line
                    if line == b'event: catchup\n':
                        assert json.loads(fast.readline().removeprefix(b'data: ')) == {'catchup': False}
                        assert fast.readline() == b'\n'
                        break
                    frame = line + fast.readline() + fast.readline() + fast.readline()
                    prefix.append(sse_frames(frame)[0])
                deltas = [frame for frame in prefix if frame[0] == 'delta']
                assert len(deltas) == 24 and all(frame[0] in ('delta', 'phase') for frame in prefix)
                assert ''.join(frame[1]['text'] for frame in deltas) == ''.join(
                    f'{i:02}:' + 'l' * 65536 for i in range(24))
                assert request(live)['busy']
                provider.replay_release.set()
                tail = fast.read()
                slow.settimeout(12)
                while True:
                    chunk = slow.recv(65536)
                    if not chunk:
                        break
                    raw += chunk
                slow_frames = sse_frames(raw)
                fast_frames = prefix + sse_frames(tail)
                catchup_end = len(prefix) + 1
                assert slow_frames[0][0:3] == ('catchup', {'catchup': True}, None)
                assert slow_frames[catchup_end][0:3] == ('catchup', {'catchup': False}, None)
                assert slow_frames[1:catchup_end] + slow_frames[catchup_end + 1:] == fast_frames
                assert [frame[1]['text'] for frame in slow_frames if frame[0] == 'delta'][-2:] == ['LIVE_ONE', 'LIVE_TWO']
                assert slow_frames[-1][0] == 'done'
                ids = [frame[2] for frame in slow_frames if frame[2] is not None]
                assert ids == list(range(cursor + 1, ids[-1] + 1))
            assert request(live + '/events?after=' + str(cursor), stream=True) == request(live + '/events', stream=True, cursor=str(cursor))
            request(live + '/prompt', {'message': 'after-expiry'})
            expired = request(live + '/events?after=' + str(cursor), status=410)
            assert expired['error'] == 'event_expired' and expired['resync'] is True
            assert cursor < expired['firstEvent'] <= expired['lastEvent']
            assert request(live + '/events', cursor=str(cursor), status=410) == expired
            assert request(live + '/events?after=bad', status=400) == {'error': 'invalid event cursor'}
            text = 'quoted "line"\nnext \\ line'
            stream = request(b + '/prompt', {'message': text, 'includeMessages': True}, stream=True)
            assert json.loads(stream.splitlines()[1][6:])['message'] == text
            assert 'event: messages' in stream
            request(b + '/prompt', {'message': 'bad', 'async': 'no'}, status=400)
            main = 'sessions/' + request('sessions')[0]['id']
            request(main + '/prompt', {'message': 'before-connect'})
            remote = Terminal([*cmd, '--connect', url, '--token', 'test-only'], root)
            try:
                remote.expect(b'reply before-connect')
                remote.send(b'/skill abra plugins: remote-test\r')
                remote.expect(b'reply remote-test')
                assert 'abra.ui.pick_model(' in provider.last_messages[-1]['content']
            finally:
                remote.close()
            request(b + '/prompt', {'message': 'cancel', 'async': True}, status=202)
            assert provider.cancelling.wait(3)
            request(b + '/abort', {})
            assert provider.cancelled.wait(3)
            assert 'cancelled' in request(b + '/events', stream=True)
            assert not request(b)['busy']
            assert request(b + '/prompt', {'message': 'again'})['text'] == 'reply again'

            # P0.3 + P1.1: Durable requestId admission, dedup, conflict rejection, lookup, and monotonic sessionRevision.
            rev0 = request(b)['sessionRevision']
            calls_before = len(provider.last_messages)
            r1 = request(b + '/prompt', {'message': 'idempotent-msg', 'requestId': 'req-p03-alpha'})
            assert r1['ok'] and r1['requestId'] == 'req-p03-alpha' and r1['turnId'] >= 1 and r1['sessionRevision'] > rev0
            calls_after_1 = len(provider.last_messages)
            assert calls_after_1 > calls_before
            # Lookup returns authoritative completed receipt
            lookup1 = request(b + '/requests/req-p03-alpha')
            assert lookup1['requestId'] == 'req-p03-alpha' and lookup1['status'] == 'completed' and lookup1['turnId'] == r1['turnId']
            # Unknown requestId returns 404
            unk = request(b + '/requests/req-does-not-exist', status=404)
            assert unk['status'] == 'unknown'
            # Matching duplicate returns settled status WITHOUT invoking provider again
            dup1 = request(b + '/prompt', {'message': 'idempotent-msg', 'requestId': 'req-p03-alpha'})
            assert dup1['ok'] and dup1.get('duplicate') and dup1['turnId'] == r1['turnId']
            assert len(provider.last_messages) == calls_after_1, 'duplicate requestId invoked provider twice!'
            # Conflicting payload reuse with same requestId returns 409 Conflict WITHOUT invoking provider
            request(b + '/prompt', {'message': 'DIFFERENT-payload', 'requestId': 'req-p03-alpha'}, status=409)
            assert len(provider.last_messages) == calls_after_1, 'conflicting requestId invoked provider!'
            # PATCH increments sessionRevision monotonically
            rev1 = request(b)['sessionRevision']
            patched = request(b, {'title': 'rev-check'}, method='PATCH')
            assert patched['sessionRevision'] > rev1

            # P2: Execution phase SSE events, abort cancelState, and authenticated /v1/metrics.
            metrics_body = request('metrics')
            assert 'eventLoopLagMaxMs' in metrics_body and 'storageJobsTotal' in metrics_body and 'syncMaxMs' in metrics_body, metrics_body
            assert 'idempotent-msg' not in json.dumps(metrics_body)
            phase_stream = request(b + '/prompt', {'message': 'phase-check', 'stream': True}, stream=True)
            assert 'event: phase\n' in phase_stream and '"phase":"waiting_for_provider"' in phase_stream and '"phase":"streaming"' in phase_stream and '"phase":"completed"' in phase_stream, phase_stream[:1000]
            # Abort on an idle session returns cancelState="settled" (completion won / already idle)
            idle_abort = request(b + '/abort', {})
            assert idle_abort['ok'] and idle_abort['cancelState'] == 'settled' and not idle_abort['busy'], idle_abort

            assert request(b, {'reset': True}, method='PATCH')['messages'] == []
            request(b, method='DELETE')
            request(b, status=404)
        finally:
            provider.release.set()
            provider.replay_release.set()
            proc.terminate()
            proc.wait(timeout=5)


def p2_storage_isolation(cmd, root, provider):
    """P2: Slow sync on session A must not stall unrelated session B / health / metrics; failed commit must not publish."""
    token = 'p2-tok'
    base_env = dict(HOME=str(root), PATH=os.environ['PATH'])
    args = ['serve', '--token', token, '--port', '0', '--provider', 'openai',
            '--base-url', f'http://127.0.0.1:{provider.server_port}/v1', '--api-key', 'k']

    # 1) Slow sync (250 ms) on session A's admission/catalog does not block /v1/health or /v1/metrics
    slow_env = dict(base_env, ABRA_TEST_SYNC_DELAY_MS='250')
    proc = subprocess.Popen([*cmd, *args], cwd=root, env=slow_env, stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().split()[-1]
        s_a = api(url, token, 'sessions', {'title': 'slow-a', 'cwd': str(root)}, status=201)['id']
        s_b = api(url, token, 'sessions', {'title': 'fast-b', 'cwd': str(root)}, status=201)['id']
        done = {}

        def run_slow_prompt():
            done['resp'] = api(url, token, f'sessions/{s_a}/prompt', {'message': 'hello-slow', 'requestId': 'req-slow-1'})

        th = threading.Thread(target=run_slow_prompt)
        th.start()
        time.sleep(0.05)  # Give admission sync job time to enter the 250ms fsync delay
        t0 = time.monotonic()
        h = api(url, token, 'health')
        m = api(url, token, 'metrics')
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert h['ok'] and m['activeSessions'] >= 2, (h, m)
        assert elapsed_ms < 120.0, f'Unrelated health+metrics blocked by slow sync: {elapsed_ms:.1f} ms'
        th.join(timeout=10)
        assert done.get('resp', {}).get('ok'), done
        assert api(url, token, f'sessions/{s_b}')['id'] == s_b
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # 2) Failed commit on admission returns 500 and leaves requestId unknown (never publishes false acceptance)
    fail_env = dict(base_env, ABRA_TEST_FAIL_COMMIT='1')
    proc2 = subprocess.Popen([*cmd, *args], cwd=root, env=fail_env, stderr=subprocess.PIPE, text=True)
    try:
        url2 = proc2.stderr.readline().split()[-1]
        # Reuse existing session from catalog (or create ephemeral if needed)
        sessions = api(url2, token, 'sessions')
        durable_id = next(s['id'] for s in sessions if s['title'] == 'slow-a')
        api(url2, token, f'sessions/{durable_id}/prompt', {'message': 'should-fail', 'requestId': 'req-fail-commit'}, status=500)
        unk = api(url2, token, f'sessions/{durable_id}/requests/req-fail-commit', status=404)
        assert unk['status'] == 'unknown', unk
    finally:
        proc2.terminate()
        proc2.wait(timeout=5)


if __name__ == '__main__':
    road_only = sys.argv[1] == '--road-only'
    cmd = [*sys.argv[2 if road_only else 1:-1], str(Path(sys.argv[-1]).resolve())]
    if not road_only:
        if shutil.which('ip') and shutil.which('unshare') and subprocess.run(['unshare', '-Urn', 'true'], stderr=subprocess.DEVNULL).returncode == 0:
            subprocess.run(['unshare', '-Urnm', 'sh', '-ec',
                            'mount -t sysfs sysfs /sys; ip link set lo up; ip addr add 10.10.0.3/32 dev lo; exec "$@"',
                            'road', sys.executable, __file__, '--road-only', *cmd], check=True)
        else:
            print('SKIP Road integration: needs ip and unprivileged network namespaces')
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
        server.started = threading.Event()
        server.release = threading.Event()
        server.cancelling = threading.Event()
        server.cancelled = threading.Event()
        server.replay_ready = threading.Event()
        server.replay_release = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            if road_only:
                road_browser(cmd, Path(tmp), server)
                with tempfile.TemporaryDirectory() as home:
                    road_pairing(cmd, Path(home))
                sys.exit(0)
            stream_identity(cmd, Path(tmp))
            cached_tabs(cmd, Path(tmp))
            exercise(cmd, Path(tmp), server)
            with tempfile.TemporaryDirectory() as p2tmp:
                p2_storage_isolation(cmd, Path(p2tmp), server)
            shared_clients(cmd, Path(tmp), server)
            with tempfile.TemporaryDirectory() as mctmp:
                multi_client_swarm(cmd, Path(mctmp), server)
            with tempfile.TemporaryDirectory() as remote:
                reconnect_remote(cmd, Path(remote), server)
        finally:
            server.shutdown()
    with tempfile.TemporaryDirectory() as tmp:
        empty_browser(cmd, Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        restart_catalog(cmd, Path(tmp))
    print('PASS concurrent HTTP/SSE sessions and port fallback:', *cmd)
