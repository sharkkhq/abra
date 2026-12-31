#!/usr/bin/env python3
"""End-to-end tests for Phase 3A Silph Road JSON integration and redesigned /road UX."""

import http.server
import json
import os
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_steering import Terminal


def api(base, token, path, body=None, method=None, status=200):
    data = None if body is None else json.dumps(body).encode()
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(f'{base}/v1/{path}', data=data, headers=headers,
                                 method=method or ('POST' if body is not None else 'GET'))
    with urllib.request.urlopen(req, timeout=10) as res:
        assert res.status == status, (res.status, status)
        raw = res.read()
        return json.loads(raw) if raw else {}


class CutProxy(socketserver.StreamRequestHandler):
    """TCP proxy that can drop active SSE links and temporarily refuse connections."""

    def handle(self):
        if self.server.blocked.is_set():
            return
        try:
            up = socket.create_connection(self.server.target, timeout=5)
        except OSError:
            return
        with up:
            self.connection.settimeout(0.1)
            up.settimeout(0.1)
            stop = threading.Event()

            def pump(src, dst):
                try:
                    while not stop.is_set():
                        if self.server.cut_links.is_set():
                            stop.set()
                            break
                        try:
                            chunk = src.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            stop.set()
                            break
                        dst.sendall(chunk)
                except OSError:
                    stop.set()

            t1 = threading.Thread(target=pump, args=(self.connection, up), daemon=True)
            t2 = threading.Thread(target=pump, args=(up, self.connection), daemon=True)
            t1.start()
            t2.start()
            while not stop.is_set():
                time.sleep(0.02)
            try:
                up.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            t1.join(timeout=1)
            t2.join(timeout=1)


class InspectProxy(socketserver.StreamRequestHandler):
    """TCP proxy that can drop prompt SSE right at event: done, inject LINK pings, and EOF LINK sockets."""

    def handle(self):
        if self.server.blocked.is_set():
            return
        try:
            up = socket.create_connection(self.server.target, timeout=5)
        except OSError:
            return
        with up:
            self.connection.settimeout(0.1)
            up.settimeout(0.1)
            stop = threading.Event()
            state = {'is_prompt': False, 'is_link': False}
            c_buf = bytearray()

            def pump_c2u():
                nonlocal c_buf
                try:
                    while not stop.is_set():
                        try:
                            chunk = self.connection.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            stop.set()
                            break
                        c_buf.extend(chunk)
                        while b'\r\n' in c_buf:
                            idx = c_buf.index(b'\r\n')
                            line = bytes(c_buf[:idx])
                            del c_buf[:idx + 2]
                            if b'GET /v1/sessions/' in line:
                                if b'/link ' in line:
                                    state['is_link'] = True
                                    if getattr(self.server, 'delay_link_headers', None) and self.server.delay_link_headers.is_set():
                                        time.sleep(0.5)
                                    with self.server.lock:
                                        self.server.link_count += 1
                                        self.server.link_conns.append((self.connection, stop))
                                elif b'/events ' in line:
                                    if self.server.drop_events.is_set():
                                        stop.set()
                                        return
                                elif b'/requests/' in line:
                                    if getattr(self.server, 'drop_requests', None) and self.server.drop_requests.is_set():
                                        stop.set()
                                        return
                                else:
                                    if getattr(self.server, 'delay_transcript', None) and self.server.delay_transcript.is_set():
                                        time.sleep(0.5)
                                    with self.server.lock:
                                        self.server.transcript_gets += 1
                            elif b'GET /v1/health ' in line:
                                if self.server.delay_health.is_set():
                                    time.sleep(0.5)
                            elif b'POST /v1/sessions/' in line and b'/prompt ' in line:
                                if self.server.drop_prompt_immediately.is_set():
                                    with self.server.lock:
                                        self.server.dropped_prompts = getattr(self.server, 'dropped_prompts', 0) + 1
                                    stop.set()
                                    return
                                state['is_prompt'] = True
                        up.sendall(chunk)
                except OSError:
                    stop.set()

            def pump_u2c():
                hold = b''
                try:
                    while not stop.is_set():
                        try:
                            chunk = up.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            if hold:
                                self.connection.sendall(hold)
                                hold = b''
                            if state['is_prompt'] and getattr(self.server, 'delay_eof_after_done', None) and self.server.delay_eof_after_done.is_set():
                                time.sleep(1.0)
                            stop.set()
                            break
                        if state['is_link'] and getattr(self.server, 'delay_link_data', None) and self.server.delay_link_data.is_set():
                            time.sleep(0.8)
                        if state['is_prompt'] and self.server.drop_prompt_at_done.is_set():
                            data = hold + chunk
                            positions = [
                                p for p in (
                                    data.find(b'event: done'),
                                    data.find(b'event: error'),
                                    data.find(b'data: {"error":'),
                                ) if p != -1
                            ]
                            if positions:
                                pos = min(positions)
                                if pos > 0:
                                    self.connection.sendall(data[:pos])
                                time.sleep(0.05)
                                stop.set()
                                break
                            if len(data) > 16:
                                self.connection.sendall(data[:-16])
                                hold = data[-16:]
                            else:
                                hold = data
                        elif state['is_prompt'] and getattr(self.server, 'truncate_done', None) and self.server.truncate_done.is_set():
                            data = hold + chunk
                            pos = data.find(b'event: done')
                            if pos != -1:
                                cut = pos + len(b'event: done\ndata: {"ok":')
                                if len(data) >= cut:
                                    self.connection.sendall(data[:cut])
                                    stop.set()
                                    break
                                hold = data
                            elif len(data) > 16:
                                self.connection.sendall(data[:-16])
                                hold = data[-16:]
                            else:
                                hold = data
                        elif state['is_prompt'] and getattr(self.server, 'split_done', None) and self.server.split_done.is_set():
                            data = hold + chunk
                            pos = data.find(b'event: done')
                            if pos != -1 and len(data) > pos + 20:
                                mid = pos + 18
                                self.connection.sendall(data[:mid])
                                time.sleep(0.05)
                                self.connection.sendall(data[mid:])
                                hold = b''
                            elif pos != -1:
                                hold = data
                            elif len(data) > 16:
                                self.connection.sendall(data[:-16])
                                hold = data[-16:]
                            else:
                                hold = data
                        else:
                            self.connection.sendall(chunk)
                except OSError:
                    stop.set()

            t1 = threading.Thread(target=pump_c2u, daemon=True)
            t2 = threading.Thread(target=pump_u2c, daemon=True)
            t1.start()
            t2.start()
            while not stop.is_set():
                time.sleep(0.02)
            try:
                up.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            t1.join(timeout=1)
            t2.join(timeout=1)


class MockProvider(socketserver.ThreadingTCPServer):
    allow_reuse_address = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), MockProviderHandler)
        self.prompts = []


class MockProviderHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get('Content-Length', '0'))
        body = json.loads(self.rfile.read(n).decode())
        msgs = body.get('messages', [])
        user_text = msgs[-1].get('content', '').splitlines()[-1] if msgs else ''
        self.server.prompts.append(user_text)
        if user_text.startswith('fail:'):
            self.send_response(400)
            self.send_header('Content-Type', 'application/json')
            err = b'{"error":{"message":"mock provider failure"}}'
            self.send_header('Content-Length', str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return
        if user_text.startswith('slow:'):
            time.sleep(1.2)
        reply = 'echo:' + user_text
        chunk = json.dumps({'choices': [{'delta': {'content': reply}, 'finish_reason': None}]})
        done = json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})
        payload = f'data: {chunk}\n\ndata: {done}\n\ndata: [DONE]\n\n'.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def test_json_and_legacy_and_cache(cmd):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        tools = root / 'bin'
        tools.mkdir()
        sr = tools / 'silphroad'
        path = str(tools) + ':' + os.environ['PATH']

        # 1. Native status --json + services --json on arbitrary subnet 10.42.1.x
        sr.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
            '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":8,"jitter_ms":2},{"slot":9,"address":"10.42.1.9","name":"buildbox","path":"relay","rtt_ms":41}]}\'\n'
            '  exit 0\n'
            'fi\n'
            'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
            '  echo \'{"available":true,"services":[{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":8842}]}\'\n'
            '  exit 0\n'
            'fi\n'
            'echo "Address: 10.42.1.1"\n'
            'echo "workstation  10.42.1.5  Direct"\n'
        )
        sr.chmod(0o700)

        tty = Terminal([*cmd, '--no-plugins'], root, path)
        try:
            tty.expect(b'What would you like')
            tty.send(b'/road\r')
            out = tty.expect(b'Silph Road / Machines')
            out += tty.expect(b'Esc cancel')
            assert b'workstation' in out, out
            assert b'10.42.1.5' in out, out
            assert 'Direct · 8 ms'.encode() in out, out
            assert 'Relay · 41 ms'.encode() in out, out
            assert b'Abra' in out, out

            # Toggle favorite with '*' on selected machine (buildbox sorts alphabetically first)
            tty.send(b'*')
            tty.expect('★'.encode())
            tty.send(b'\x1b')
            tty.expect(b'What would you like')

            # Verify ~/.abra/road.json persisted cache & favorite
            road_json = json.loads((root / '.abra/road.json').read_text())
            assert 'cache' in road_json and len(road_json['cache']) == 2
            favs = [e for e in road_json['cache'] if e.get('favorite')]
            assert len(favs) == 1
            ws = next(e for e in road_json['cache'] if e['address'] == '10.42.1.5')
            assert ws['port'] == 8842 and ws['rtt_ms'] == 8 and ws['path'] == 'direct'

            # 2. Cached /road picker opens in <50 ms even when silphroad is slow (600 ms)
            sr.write_text(
                '#!/bin/sh\n'
                'sleep 0.6\n'
                'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":5}]}\'\n'
                '  exit 0\n'
                'fi\n'
                'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
                '  echo \'{"available":true,"services":[{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":8842}]}\'\n'
                '  exit 0\n'
                'fi\n'
                'echo "Address: 10.42.1.1"\n'
            )
            sr.chmod(0o700)
            t0 = time.monotonic()
            tty.send(b'/road\r')
            cached_out = tty.expect(b'Silph Road / Machines', timeout=1)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            assert elapsed_ms < 50.0, f'Cached /road took {elapsed_ms:.1f} ms (limit 50 ms)'
            cached_out += tty.expect(b'Esc cancel', timeout=1)
            assert '★'.encode() in cached_out or b'workstation' in cached_out
            # Wait for live background refresh to update RTT to 5 ms and mark buildbox Offline
            tty.expect('5 ms'.encode(), timeout=3)
            tty.send(b'\x1b')
            tty.expect(b'What would you like')
        finally:
            tty.close()

        # 3. Legacy text fallback when `silphroad status --json` exits non-zero
        with tempfile.TemporaryDirectory() as leg_home:
            sr.write_text(
                '#!/bin/sh\n'
                'if [ "$2" = "--json" ]; then exit 1; fi\n'
                'echo "Address: 10.42.1.1"\n'
                'echo "legacybox  10.42.1.7  Direct"\n'
            )
            sr.chmod(0o700)
            tty2 = Terminal([*cmd, '--no-plugins'], Path(leg_home), path)
            try:
                tty2.expect(b'What would you like')
                tty2.send(b'/road\r')
                out2 = tty2.expect(b'Silph Road / Machines')
                out2 += tty2.expect(b'Esc cancel')
                assert b'legacybox' in out2 and b'10.42.1.7' in out2 and b'Direct' in out2
                tty2.send(b'\x1b')
                tty2.expect(b'What would you like')
            finally:
                tty2.close()

        # 4. Malformed `peers` JSON falls back to legacy text (with leading whitespace),
        #    and explicit `{}` road.json is preserved untouched without cache overwrite.
        with tempfile.TemporaryDirectory() as empty_home:
            eh = Path(empty_home)
            cfg = eh / '.abra/road.json'
            cfg.parent.mkdir()
            cfg.write_text('{}\n')
            cfg.chmod(0o600)
            sr.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                '  echo \'{"hub_connected":true,"peers":{}}\'\n'
                '  exit 0\n'
                'fi\n'
                'echo "  Address: 10.42.1.1"\n'
                'printf "  \\t  fallbackbox  10.42.1.8  Direct\\n"\n'
            )
            sr.chmod(0o700)
            tty3 = Terminal([*cmd, '--no-plugins'], eh, path)
            try:
                tty3.expect(b'What would you like')
                tty3.send(b'/road\r')
                out3 = tty3.expect(b'Silph Road / Machines')
                out3 += tty3.expect(b'Esc cancel')
                assert b'fallbackbox' in out3 and b'10.42.1.8' in out3, out3
                tty3.send(b'\x1b')
                tty3.expect(b'What would you like')
            finally:
                tty3.close()
            assert cfg.read_text().strip() == '{}', f'explicit {{}} road.json was overwritten: {cfg.read_text()!r}'
    print('PASS native JSON + services correlation + legacy fallback + <50ms cache + favorites')


def test_shortcuts_and_draft_reconnect(cmd):
    os.environ['no_proxy'] = '*'
    token = os.urandom(32).hex()
    with MockProvider() as provider, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        host_home = Path(tmp) / 'host'
        client_home = Path(tmp) / 'client'
        tools = Path(tmp) / 'bin'
        host_home.mkdir()
        client_home.mkdir()
        tools.mkdir()

        # Host listens on arbitrary Road subnet IP 10.42.1.5
        host_cfg = host_home / '.abra/road.json'
        host_cfg.parent.mkdir()
        host_cfg.write_text(json.dumps({'interface': 'lo', 'listen': {'address': '10.42.1.5', 'token': token}}))
        host_cfg.chmod(0o600)

        owner = Terminal([
            *cmd, '--no-plugins', '--provider', 'openai',
            '--base-url', f'http://127.0.0.1:{provider.server_address[1]}/v1',
            '--api-key', 'fake-key'
        ], host_home, os.environ['PATH'])
        try:
            owner.expect(b'What would you like')
            info = json.loads((host_home / '.abra/server.json').read_text())
            url = f'http://127.0.0.1:{info["port"]}'
            sess = api(url, info['token'], 'sessions')[0]
            owner.send(b'hello remote\r')
            owner.expect(b'echo:hello remote')
            owner.expect(b'Follow up')

            with socketserver.ThreadingTCPServer(('10.42.1.5', 0), CutProxy) as proxy:
                proxy.daemon_threads = True
                proxy.target = ('10.42.1.5', 7742)
                proxy.cut_links = threading.Event()
                proxy.blocked = threading.Event()
                threading.Thread(target=proxy.serve_forever, daemon=True).start()

                sr = tools / 'silphroad'
                sr.write_text(
                    '#!/bin/sh\n'
                    'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                    '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":6}]}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
                    f'  echo \'{{"available":true,"services":[{{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":{proxy.server_address[1]}}}]}}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'echo "Address: 10.42.1.1"\n'
                )
                sr.chmod(0o700)
                c_path = str(tools) + ':' + os.environ['PATH']

                c_cfg = client_home / '.abra/road.json'
                c_cfg.parent.mkdir()
                c_cfg.write_text(json.dumps({
                    'interface': 'lo',
                    'peers': {'10.42.1.5': {'token': token, 'port': proxy.server_address[1]}}
                }))
                c_cfg.chmod(0o600)

                # 1. `/road WORKSTATION` in TUI connects directly without picker
                tty = Terminal([*cmd, '--no-plugins'], client_home, c_path)
                try:
                    tty.expect(b'What would you like')
                    tty.send(b'/road WORKSTATION\r')
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess['id'].encode() + b'\r')
                    tty.expect(b'workstation', timeout=8)
                    tty.expect(b'10.42.1.5', timeout=8)
                    tty.expect(b'hello remote', timeout=8)

                    # 2. Draft preservation across disconnect + typing during non-blocking reconnect
                    tty.send(b'unsent-before-')
                    tty.expect(b'unsent-before-')
                    proxy.blocked.set()
                    proxy.cut_links.set()
                    tty.expect(b'Attempting to reconnect', timeout=8)
                    # Type more text WHILE reconnecting (non-blocking!)
                    tty.send(b'and-during-')
                    tty.expect(b'and-during-', timeout=5)
                    # Restore connection
                    proxy.cut_links.clear()
                    proxy.blocked.clear()
                    tty.expect(b'Reconnected to Road session.', timeout=10)
                    tty.send(b'reconnect\r')
                    tty.expect(b'echo:unsent-before-and-during-reconnect', timeout=10)
                    assert 'unsent-before-and-during-reconnect' in provider.prompts
                    tty.send(b'/exit\r')
                    tty.expect(b'\x1b[?1049l', timeout=5)
                    assert tty.proc.wait(timeout=5) == 0
                finally:
                    tty.close()

                # 3. `abra road workstation` CLI subcommand jumps straight to remote machine
                cli_tty = Terminal([*cmd, 'road', 'workstation'], client_home, c_path)
                try:
                    cli_tty.expect(b'Shared sessions', timeout=8)
                    cli_tty.send(sess['id'].encode() + b'\r')
                    cli_tty.expect(b'echo:unsent-before-and-during-reconnect', timeout=8)
                    cli_tty.send(b'/exit\r')
                    assert cli_tty.proc.wait(timeout=5) == 0
                finally:
                    cli_tty.close()

                proxy.shutdown()
        finally:
            owner.close()
            subprocess.run([*cmd, 'server', 'stop'],
                           env=dict(HOME=str(host_home), PATH=os.environ['PATH']),
                           timeout=10, check=False)
            provider.shutdown()
    print('PASS /road <peer> + abra road <peer> + non-blocking reconnect draft preservation')


def test_multi_tab_reconnect_and_pre_stream_switch(cmd):
    """Two remote tabs: no ping-pong reconnect notices after disconnect, and no freeze on pre-stream tab switch."""
    token = 'multi-tab-road-secret-token-0123456789abcdef'
    with MockProvider() as provider, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        host_home = Path(tmp) / 'host'
        client_home = Path(tmp) / 'client'
        tools = Path(tmp) / 'bin'
        host_home.mkdir()
        client_home.mkdir()
        tools.mkdir()

        host_cfg = host_home / '.abra/road.json'
        host_cfg.parent.mkdir()
        host_cfg.write_text(json.dumps({'interface': 'lo', 'listen': {'address': '10.42.1.5', 'token': token}}))
        host_cfg.chmod(0o600)

        owner = Terminal([
            *cmd, '--no-plugins', '--provider', 'openai',
            '--base-url', f'http://127.0.0.1:{provider.server_address[1]}/v1',
            '--api-key', 'fake-key'
        ], host_home, os.environ['PATH'])
        try:
            owner.expect(b'What would you like')
            info = json.loads((host_home / '.abra/server.json').read_text())
            url = f'http://127.0.0.1:{info["port"]}'
            sess1 = api(url, info['token'], 'sessions')[0]
            owner.send(b'seed-tab-one\r')
            owner.expect(b'echo:seed-tab-one')
            owner.expect(b'Follow up')
            owner.send(b'/new Second Remote\r')
            owner.expect(b'What would you like')
            owner.send(b'seed-tab-two\r')
            owner.expect(b'echo:seed-tab-two')
            owner.expect(b'Follow up')
            sessions_now = api(url, info['token'], 'sessions')
            sess2 = [s for s in sessions_now if s['id'] != sess1['id']][0]

            with socketserver.ThreadingTCPServer(('10.42.1.5', 0), CutProxy) as proxy:
                proxy.daemon_threads = True
                proxy.target = ('10.42.1.5', 7742)
                proxy.cut_links = threading.Event()
                proxy.blocked = threading.Event()
                threading.Thread(target=proxy.serve_forever, daemon=True).start()

                sr = tools / 'silphroad'
                sr.write_text(
                    '#!/bin/sh\n'
                    'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                    '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":6}]}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
                    f'  echo \'{{"available":true,"services":[{{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":{proxy.server_address[1]}}}]}}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'echo "Address: 10.42.1.1"\n'
                )
                sr.chmod(0o700)
                c_path = str(tools) + ':' + os.environ['PATH']

                c_cfg = client_home / '.abra/road.json'
                c_cfg.parent.mkdir()
                c_cfg.write_text(json.dumps({
                    'interface': 'lo',
                    'peers': {'10.42.1.5': {'token': token, 'port': proxy.server_address[1]}}
                }))
                c_cfg.chmod(0o600)

                tty = Terminal([*cmd, 'road', 'workstation'], client_home, c_path)
                try:
                    # Open Tab 1 (sess1)
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess1['id'].encode() + b'\r')
                    tty.expect(b'echo:seed-tab-one', timeout=8)

                    # Open Tab 2 (sess2) via /resume and verify Tab 2 is attached before cutting links
                    tty.send(b'/resume\r')
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess2['id'].encode() + b'\r')
                    tty.expect(b'echo:seed-tab-two', timeout=8)
                    tty.expect(b'Follow up', timeout=8)

                    # Cut all links once, then restore -> Tab 2 reconnects ONCE
                    proxy.blocked.set()
                    proxy.cut_links.set()
                    tty.expect(b'Attempting to reconnect', timeout=8)
                    proxy.cut_links.clear()
                    proxy.blocked.clear()
                    tty.expect(b'Reconnected to Road session.', timeout=10)
                    reconn_mark = len(tty.screen)

                    # Switch to Tab 1 and send a prompt: must NOT trigger a second reconnect notice
                    tty.send(b'/tab 1\r')
                    tty.expect(b'echo:seed-tab-one', timeout=8)
                    tty.send(b'after-reconn-tab1\r')
                    tty.expect(b'echo:after-reconn-tab1', timeout=10)
                    tty.expect(b'Follow up', timeout=8)

                    # Switch back to Tab 2 and send a prompt: must NOT trigger a second reconnect notice
                    tty.send(b'/tab 2\r')
                    tty.expect(b'echo:seed-tab-two', timeout=8)
                    tty.send(b'after-reconn-tab2\r')
                    tty.expect(b'echo:after-reconn-tab2', timeout=10)
                    tty.expect(b'Follow up', timeout=8)

                    assert b'Reconnected to Road session.' not in tty.screen[reconn_mark:], (
                        'unexpected ping-pong reconnect notice after switching between two remote tabs'
                    )

                    # Pre-stream_ready tab switch must NOT freeze the TUI:
                    # Start a slow turn on Tab 2, immediately request /tab 1 while waiting,
                    # and verify Tab 1 becomes active & interactive without freezing.
                    tty.send(b'slow:tab2-wait\r')
                    time.sleep(0.15)
                    tty.send(b'/tab 1\r')
                    tty.expect(b'echo:after-reconn-tab1', timeout=8)
                    tty.send(b'tab1-still-live\r')
                    tty.expect(b'echo:tab1-still-live', timeout=10)
                    tty.expect(b'Follow up', timeout=8)

                    # Switch back to Tab 2 after its background slow turn finished:
                    # must NOT report "Stream interrupted" or trigger reconnect_road.
                    time.sleep(1.3)
                    tty.send(b'/tab 2\r')
                    tty.expect(b'echo:slow:tab2-wait', timeout=10)
                    assert b'Stream interrupted' not in tty.screen[reconn_mark:], (
                        'false Stream interrupted when returning to finished background remote tab'
                    )
                    assert b'Reconnected to Road session.' not in tty.screen[reconn_mark:], (
                        'false reconnect notice when returning to finished background remote tab'
                    )

                    tty.send(b'/exit\r')
                    tty.expect(b'\x1b[?1049l', timeout=5)
                    assert tty.proc.wait(timeout=5) == 0
                finally:
                    tty.close()

                proxy.shutdown()
        finally:
            owner.close()
            subprocess.run([*cmd, 'server', 'stop'],
                           env=dict(HOME=str(host_home), PATH=os.environ['PATH']),
                           timeout=10, check=False)
            provider.shutdown()
    print('PASS two remote tabs: no ping-pong reconnect, no pre-stream freeze, clean background finish')


def test_post_turn_drop_and_link_resilience(cmd):
    """Active-tab drop at event: done, LINK : ping heartbeats, and silent LINK EOF re-link."""
    token = 'resilience-road-secret-token-0123456789abcdef'
    with MockProvider() as provider, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        host_home = Path(tmp) / 'host'
        client_home = Path(tmp) / 'client'
        tools = Path(tmp) / 'bin'
        host_home.mkdir()
        client_home.mkdir()
        tools.mkdir()

        host_cfg = host_home / '.abra/road.json'
        host_cfg.parent.mkdir()
        host_cfg.write_text(json.dumps({'interface': 'lo', 'listen': {'address': '10.42.1.5', 'token': token}}))
        host_cfg.chmod(0o600)

        owner = Terminal([
            *cmd, '--no-plugins', '--provider', 'openai',
            '--base-url', f'http://127.0.0.1:{provider.server_address[1]}/v1',
            '--api-key', 'fake-key'
        ], host_home, os.environ['PATH'])
        try:
            owner.expect(b'What would you like')
            info = json.loads((host_home / '.abra/server.json').read_text())
            url = f'http://127.0.0.1:{info["port"]}'
            sess = api(url, info['token'], 'sessions')[0]
            owner.send(b'seed-resilience\r')
            owner.expect(b'echo:seed-resilience')
            owner.expect(b'Follow up')

            with socketserver.ThreadingTCPServer(('10.42.1.5', 0), InspectProxy) as proxy:
                proxy.daemon_threads = True
                proxy.target = ('10.42.1.5', 7742)
                proxy.blocked = threading.Event()
                proxy.drop_prompt_at_done = threading.Event()
                proxy.drop_prompt_immediately = threading.Event()
                proxy.drop_events = threading.Event()
                proxy.delay_health = threading.Event()
                proxy.lock = threading.Lock()
                proxy.link_count = 0
                proxy.transcript_gets = 0
                proxy.link_conns = []
                threading.Thread(target=proxy.serve_forever, daemon=True).start()

                sr = tools / 'silphroad'
                sr.write_text(
                    '#!/bin/sh\n'
                    'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                    '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":6}]}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
                    f'  echo \'{{"available":true,"services":[{{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":{proxy.server_address[1]}}}]}}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'echo "Address: 10.42.1.1"\n'
                )
                sr.chmod(0o700)
                c_path = str(tools) + ':' + os.environ['PATH']

                c_cfg = client_home / '.abra/road.json'
                c_cfg.parent.mkdir()
                c_cfg.write_text(json.dumps({
                    'interface': 'lo',
                    'peers': {'10.42.1.5': {'token': token, 'port': proxy.server_address[1]}}
                }))
                c_cfg.chmod(0o600)

                tty = Terminal([*cmd, 'road', 'workstation'], client_home, c_path)
                try:
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess['id'].encode() + b'\r')
                    tty.expect(b'echo:seed-resilience', timeout=8)
                    tty.expect(b'Follow up', timeout=8)
                    mark = len(tty.screen)

                    # 1. Active-tab SSE disconnect right at event: done (with /events resume also dropped):
                    #    P0.3: client authoritatively verifies THIS requestId via GET /requests/{id} -> zero Stream interrupted / reconnect!
                    tty.screen = b''
                    proxy.drop_prompt_at_done.set()
                    proxy.drop_events.set()
                    tty.send(b'drop-at-done\r')
                    tty.expect(b'echo:drop-at-done', timeout=10)
                    tty.expect(b'Follow up', timeout=8)
                    proxy.drop_prompt_at_done.clear()
                    proxy.drop_events.clear()
                    assert b'Stream interrupted' not in tty.screen, 'false Stream interrupted on drop at event: done with requestId'
                    assert b'Reconnected to Road session.' not in tty.screen, 'false reconnect notice on drop at event: done with requestId'
                    tty.screen = b''

                    # 1b. Dropped prompt that never reached server MUST NOT falsely succeed.
                    with proxy.lock:
                        links_before = proxy.link_count
                        drops_before = getattr(proxy, 'dropped_prompts', 0)
                    proxy.drop_prompt_immediately.set()
                    proxy.drop_events.set()
                    tty.send(b'never-reached-server\r')
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        with proxy.lock:
                            if getattr(proxy, 'dropped_prompts', 0) > drops_before:
                                break
                        time.sleep(0.02)
                    with proxy.lock:
                        assert getattr(proxy, 'dropped_prompts', 0) > drops_before, '1b prompt did not reach proxy'
                    tty.expect(b'Stream interrupted', timeout=10)
                    proxy.drop_prompt_immediately.clear()
                    proxy.drop_events.clear()
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        with proxy.lock:
                            if proxy.link_count > links_before:
                                break
                        time.sleep(0.05)
                    with proxy.lock:
                        assert proxy.link_count > links_before, '1b did not trigger reconnect_road'
                    tty.expect(b'Reconnected to Road session.', timeout=10)
                    tty.expect(b'Follow up', timeout=8)
                    tty.screen = b''

                    # 1c. Failed prompt (server marks failed) dropped at done MUST NOT falsely succeed.
                    proxy.drop_prompt_at_done.set()
                    proxy.drop_events.set()
                    tty.send(b'fail:boom\r')
                    tty.expect(b'Remote prompt failed.', timeout=10)
                    proxy.drop_prompt_at_done.clear()
                    proxy.drop_events.clear()
                    tty.expect(b'Follow up', timeout=10)
                    mark = len(tty.screen)

                    # 2. LINK : ping\n\n heartbeat (both whole and split across chunks) must NOT trigger transcript refresh.
                    time.sleep(0.15)
                    with proxy.lock:
                        gets_before = proxy.transcript_gets
                        link_conn, link_stop = proxy.link_conns[-1]
                    link_conn.sendall(b': ping\n\n')
                    time.sleep(0.05)
                    link_conn.sendall(b': pi')
                    time.sleep(0.05)
                    link_conn.sendall(b'ng\n\n')
                    time.sleep(0.3)
                    with proxy.lock:
                        gets_after = proxy.transcript_gets
                    assert gets_after == gets_before, (
                        f'LINK : ping heartbeat triggered spurious transcript refresh ({gets_before} -> {gets_after})'
                    )
                    assert b'Attempting to reconnect' not in tty.screen[mark:], 'LINK ping caused reconnect'

                    # 3. LINK EOF silently re-links asynchronously without blocking UI or flashing reconnect notice.
                    with proxy.lock:
                        links_before = proxy.link_count
                    proxy.delay_health.set()
                    link_stop.set()
                    try:
                        link_conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    # Typing while silent re-link probe is in flight (delayed 500ms) must remain responsive!
                    time.sleep(0.05)
                    t_type = time.monotonic()
                    tty.send(b'async-relink-')
                    tty.expect(b'async-relink-', timeout=1.0)
                    type_ms = (time.monotonic() - t_type) * 1000.0
                    assert type_ms < 350.0, f'UI blocked during LINK EOF silent re-link ({type_ms:.1f} ms)'
                    proxy.delay_health.clear()
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        with proxy.lock:
                            if proxy.link_count > links_before:
                                break
                        time.sleep(0.05)
                    with proxy.lock:
                        assert proxy.link_count > links_before, 'client did not silently re-link after LINK EOF'
                    time.sleep(0.2)
                    assert b'Attempting to reconnect' not in tty.screen[mark:], 'LINK EOF triggered full reconnect_road'
                    assert b'Reconnected to Road session.' not in tty.screen[mark:], 'LINK EOF flashed reconnect notice'

                    # Verify session remains fully interactive after silent re-link (submitting the draft typed during re-link).
                    tty.send(b'done\r')
                    tty.expect(b'echo:async-relink-done', timeout=10)
                    tty.expect(b'Follow up', timeout=8)
                    assert b'Stream interrupted' not in tty.screen[mark:], 'unexpected Stream interrupted after silent re-link'
                    assert b'Reconnected to Road session.' not in tty.screen[mark:], 'unexpected reconnect notice after silent re-link'

                    tty.send(b'/exit\r')
                    tty.expect(b'\x1b[?1049l', timeout=5)
                    assert tty.proc.wait(timeout=5) == 0
                finally:
                    tty.close()

                proxy.shutdown()
        finally:
            owner.close()
            subprocess.run([*cmd, 'server', 'stop'],
                           env=dict(HOME=str(host_home), PATH=os.environ['PATH']),
                           timeout=10, check=False)
            provider.shutdown()
    print('PASS active-tab drop at done + LINK : ping ignored + silent LINK EOF re-link')


def test_p01_terminal_frame_and_no_inferred_success(cmd):
    """P0.1: delayed EOF after done, split done, truncated done, error+done, delayed LINK A + dropped B."""
    token = 'p01-road-secret-token-0123456789abcdef0123'
    with MockProvider() as provider, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        host_home = Path(tmp) / 'host'
        client_home = Path(tmp) / 'client'
        tools = Path(tmp) / 'bin'
        host_home.mkdir()
        client_home.mkdir()
        tools.mkdir()

        host_cfg = host_home / '.abra/road.json'
        host_cfg.parent.mkdir()
        host_cfg.write_text(json.dumps({'interface': 'lo', 'listen': {'address': '10.42.1.5', 'token': token}}))
        host_cfg.chmod(0o600)

        owner = Terminal([
            *cmd, '--no-plugins', '--provider', 'openai',
            '--base-url', f'http://127.0.0.1:{provider.server_address[1]}/v1',
            '--api-key', 'fake-key'
        ], host_home, os.environ['PATH'])
        try:
            owner.expect(b'What would you like', timeout=8)
            info = json.loads((host_home / '.abra/server.json').read_text())
            url = f'http://127.0.0.1:{info["port"]}'
            sess = api(url, info['token'], 'sessions')[0]
            owner.send(b'seed-p01\r')
            owner.expect(b'echo:seed-p01', timeout=10)
            owner.expect(b'Follow up', timeout=8)

            class P01ProxyServer(socketserver.ThreadingTCPServer):
                allow_reuse_address = True
                daemon_threads = True

            with P01ProxyServer(('10.42.1.5', 0), InspectProxy) as proxy:
                proxy.target = ('10.42.1.5', 7742)
                proxy.blocked = threading.Event()
                proxy.drop_prompt_at_done = threading.Event()
                proxy.drop_prompt_immediately = threading.Event()
                proxy.drop_events = threading.Event()
                proxy.delay_health = threading.Event()
                proxy.delay_eof_after_done = threading.Event()
                proxy.split_done = threading.Event()
                proxy.truncate_done = threading.Event()
                proxy.drop_requests = threading.Event()
                proxy.delay_link_data = threading.Event()
                proxy.lock = threading.Lock()
                proxy.link_count = 0
                proxy.transcript_gets = 0
                proxy.link_conns = []
                threading.Thread(target=proxy.serve_forever, daemon=True).start()

                sr = tools / 'silphroad'
                sr.write_text(
                    '#!/bin/sh\n'
                    'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                    '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":6}]}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
                    f'  echo \'{{"available":true,"services":[{{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":{proxy.server_address[1]}}}]}}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'echo "Address: 10.42.1.1"\n'
                )
                sr.chmod(0o700)
                c_path = f"{tools}:{os.environ['PATH']}"
                c_cfg = client_home / '.abra/road.json'
                c_cfg.parent.mkdir()
                c_cfg.write_text(json.dumps({
                    'interface': 'lo',
                    'peers': {'10.42.1.5': {'token': token, 'port': proxy.server_address[1]}}
                }))
                c_cfg.chmod(0o600)

                tty = Terminal([*cmd, 'road', 'workstation'], client_home, c_path)
                try:
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess['id'].encode() + b'\r')
                    tty.expect(b'echo:seed-p01', timeout=8)
                    tty.expect(b'Follow up', timeout=8)

                    # 1. Complete event: done with TCP EOF delayed by 1.0s -> ready in <450ms.
                    tty.screen = b''
                    proxy.delay_eof_after_done.set()
                    t0 = time.monotonic()
                    tty.send(b'delayed-eof\r')
                    tty.expect(b'echo:delayed-eof', timeout=5)
                    tty.send(b'quick-check')
                    tty.expect(b'quick-check', timeout=2)
                    elapsed_ms = (time.monotonic() - t0) * 1000.0
                    proxy.delay_eof_after_done.clear()
                    assert elapsed_ms < 500.0, f'turn waited for delayed TCP EOF ({elapsed_ms:.1f} ms)'
                    tty.send(b'\x15')
                    time.sleep(0.05)

                    # 2. Split event: done across chunks -> succeeds cleanly.
                    tty.screen = b''
                    proxy.split_done.set()
                    tty.send(b'split-done\r')
                    tty.expect(b'echo:split-done', timeout=8)
                    tty.expect(b'GPT-5 \xc2\xb7 ', timeout=8)
                    proxy.split_done.clear()
                    assert b'Stream interrupted' not in tty.screen, 'split done caused interruption'

                    # 3. Truncated event: done at EOF (with /events and /requests dropped) -> must NOT succeed.
                    tty.screen = b''
                    proxy.truncate_done.set()
                    proxy.drop_events.set()
                    proxy.drop_requests.set()
                    tty.send(b'trunc-done\r')
                    tty.expect(b'Stream interrupted', timeout=10)
                    proxy.truncate_done.clear()
                    proxy.drop_events.clear()
                    proxy.drop_requests.clear()
                    tty.expect(b'Reconnected to Road session.', timeout=10)

                    # 4. Error followed by done (with delayed EOF) -> reports error and releases composer quickly.
                    tty.screen = b''
                    proxy.delay_eof_after_done.set()
                    t0 = time.monotonic()
                    tty.send(b'fail:p01err\r')
                    tty.expect(b'prompt failed', timeout=5)
                    tty.send(b'after-err')
                    tty.expect(b'after-err', timeout=2)
                    err_ms = (time.monotonic() - t0) * 1000.0
                    proxy.delay_eof_after_done.clear()
                    assert err_ms < 500.0, f'error+done waited for delayed TCP EOF ({err_ms:.1f} ms)'
                    tty.send(b'\x15')
                    time.sleep(0.05)

                    # 5. Delayed LINK for turn A + dropped prompt B -> B must NOT inherit A's success.
                    tty.screen = b''
                    proxy.delay_link_data.set()
                    tty.send(b'turn-A\r')
                    tty.expect(b'echo:turn-A', timeout=8)
                    prompts_before_b = len(provider.prompts)
                    with proxy.lock:
                        links_before_b = proxy.link_count
                        drops_before_b = getattr(proxy, 'dropped_prompts', 0)
                    proxy.drop_prompt_immediately.set()
                    proxy.drop_events.set()
                    tty.send(b'dropped-turn-B\r')
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        if select.select([tty.fd], [], [], 0.02)[0]:
                            try:
                                tty.screen += os.read(tty.fd, 65536)
                            except OSError:
                                pass
                        with proxy.lock:
                            if getattr(proxy, 'dropped_prompts', 0) > drops_before_b:
                                break
                    with proxy.lock:
                        assert getattr(proxy, 'dropped_prompts', 0) > drops_before_b, 'dropped-turn-B did not reach proxy'
                    tty.expect(b'Stream interrupted', timeout=10)
                    proxy.drop_prompt_immediately.clear()
                    proxy.drop_events.clear()
                    proxy.delay_link_data.clear()
                    assert len(provider.prompts) == prompts_before_b, 'dropped prompt B unexpectedly reached provider'
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        if select.select([tty.fd], [], [], 0.05)[0]:
                            try:
                                tty.screen += os.read(tty.fd, 65536)
                            except OSError:
                                pass
                        with proxy.lock:
                            if proxy.link_count > links_before_b:
                                break
                    with proxy.lock:
                        assert proxy.link_count > links_before_b, 'dropped-turn-B did not trigger reconnect'
                    tty.expect(b'Reconnected to Road session.', timeout=10)
                    time.sleep(0.1)

                    tty.send(b'\x15/exit\r')
                    tty.expect(b'\x1b[?1049l', timeout=5)
                    assert tty.proc.wait(timeout=5) == 0
                finally:
                    tty.close()

                proxy.shutdown()
        finally:
            owner.close()
            subprocess.run([*cmd, 'server', 'stop'],
                           env=dict(HOME=str(host_home), PATH=os.environ['PATH']),
                           timeout=10, check=False)
            provider.shutdown()
    print('PASS P0.1: delayed EOF after done, split/truncated done, error+done, delayed LINK A + dropped B')


def test_p02_async_attachment(cmd):
    """P0.2: delay health, LINK headers, and transcript by 500ms; type, switch, and close tabs mid-flight."""
    token = 'p02-road-secret-token-0123456789abcdef0123'
    with MockProvider() as provider, tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        host_home = Path(tmp) / 'host'
        client_home = Path(tmp) / 'client'
        tools = Path(tmp) / 'bin'
        host_home.mkdir()
        client_home.mkdir()
        tools.mkdir()

        host_cfg = host_home / '.abra/road.json'
        host_cfg.parent.mkdir()
        host_cfg.write_text(json.dumps({'interface': 'lo', 'listen': {'address': '10.42.1.5', 'token': token}}))
        host_cfg.chmod(0o600)

        owner = Terminal([
            *cmd, '--no-plugins', '--provider', 'openai',
            '--base-url', f'http://127.0.0.1:{provider.server_address[1]}/v1',
            '--api-key', 'fake-key'
        ], host_home, os.environ['PATH'])
        try:
            owner.expect(b'What would you like', timeout=8)
            info = json.loads((host_home / '.abra/server.json').read_text())
            url = f'http://127.0.0.1:{info["port"]}'
            sess = api(url, info['token'], 'sessions')[0]
            owner.send(b'seed-p02\r')
            owner.expect(b'echo:seed-p02', timeout=10)
            owner.expect(b'Follow up', timeout=8)
            owner.send(b'/new Second P02\r')
            owner.expect(b'What would you like', timeout=8)
            owner.send(b'tab2-seed\r')
            owner.expect(b'echo:tab2-seed', timeout=10)
            owner.expect(b'Follow up', timeout=8)
            sessions_now = api(url, info['token'], 'sessions')
            sess2 = [s for s in sessions_now if s['id'] != sess['id']][0]

            class P02ProxyServer(socketserver.ThreadingTCPServer):
                allow_reuse_address = True
                daemon_threads = True

            with P02ProxyServer(('10.42.1.5', 0), InspectProxy) as proxy:
                proxy.target = ('10.42.1.5', 7742)
                proxy.blocked = threading.Event()
                proxy.drop_prompt_at_done = threading.Event()
                proxy.drop_prompt_immediately = threading.Event()
                proxy.drop_events = threading.Event()
                proxy.delay_health = threading.Event()
                proxy.delay_link_headers = threading.Event()
                proxy.delay_transcript = threading.Event()
                proxy.lock = threading.Lock()
                proxy.link_count = 0
                proxy.transcript_gets = 0
                proxy.link_conns = []
                threading.Thread(target=proxy.serve_forever, daemon=True).start()

                sr = tools / 'silphroad'
                sr.write_text(
                    '#!/bin/sh\n'
                    'if [ "$1" = "status" ] && [ "$2" = "--json" ]; then\n'
                    '  echo \'{"software_version":"0.9.0","protocol":2,"hub_connected":true,"presence_fresh":true,"peers":[{"slot":4,"address":"10.42.1.5","name":"workstation","path":"direct","rtt_ms":6}]}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'if [ "$1" = "services" ] && [ "$2" = "--json" ]; then\n'
                    f'  echo \'{{"available":true,"services":[{{"slot":4,"address":"10.42.1.5","name":"abra","protocol":"tcp","port":{proxy.server_address[1]}}}]}}\'\n'
                    '  exit 0\n'
                    'fi\n'
                    'echo "Address: 10.42.1.1"\n'
                )
                sr.chmod(0o700)
                c_path = f"{tools}:{os.environ['PATH']}"
                c_cfg = client_home / '.abra/road.json'
                c_cfg.parent.mkdir()
                c_cfg.write_text(json.dumps({
                    'interface': 'lo',
                    'peers': {'10.42.1.5': {'token': token, 'port': proxy.server_address[1]}}
                }))
                c_cfg.chmod(0o600)

                tty = Terminal([*cmd, 'road', 'workstation'], client_home, c_path)
                try:
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess['id'].encode() + b'\r')
                    tty.expect(b'echo:seed-p02', timeout=8)
                    tty.expect(b'Follow up', timeout=8)

                    # 1. Delay health (500ms) + LINK headers (500ms) + transcript (500ms) during silent re-link.
                    #    Typing must stay responsive (<200ms) across ALL THREE delays!
                    with proxy.lock:
                        links_before = proxy.link_count
                        link_conn, link_stop = proxy.link_conns[-1]
                    proxy.delay_health.set()
                    proxy.delay_link_headers.set()
                    proxy.delay_transcript.set()
                    link_stop.set()
                    try:
                        link_conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    time.sleep(0.1)
                    # Type during health delay
                    t0 = time.monotonic()
                    tty.send(b'p02-alpha-')
                    tty.expect(b'p02-alpha-', timeout=1.0)
                    ms1 = (time.monotonic() - t0) * 1000.0
                    assert ms1 < 200.0, f'UI blocked during health delay ({ms1:.1f} ms)'

                    # Wait until health finishes and LINK header delay is in flight (~550ms)
                    time.sleep(0.55)
                    t1 = time.monotonic()
                    tty.send(b'beta-')
                    tty.expect(b'beta-', timeout=1.0)
                    ms2 = (time.monotonic() - t1) * 1000.0
                    assert ms2 < 200.0, f'UI blocked during LINK header delay ({ms2:.1f} ms)'

                    # Wait until LINK finishes and transcript delay is in flight (~550ms)
                    time.sleep(0.55)
                    t2 = time.monotonic()
                    tty.send(b'gamma')
                    tty.expect(b'gamma', timeout=1.0)
                    ms3 = (time.monotonic() - t2) * 1000.0
                    assert ms3 < 200.0, f'UI blocked during transcript delay ({ms3:.1f} ms)'

                    proxy.delay_health.clear()
                    proxy.delay_link_headers.clear()
                    proxy.delay_transcript.clear()

                    # Wait for async attach to complete, then submit preserved draft.
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        if select.select([tty.fd], [], [], 0.05)[0]:
                            try:
                                tty.screen += os.read(tty.fd, 65536)
                            except OSError:
                                pass
                        with proxy.lock:
                            if proxy.link_count > links_before:
                                break
                    with proxy.lock:
                        assert proxy.link_count > links_before, 'async attach did not re-link'
                    time.sleep(0.2)
                    tty.send(b'\r')
                    tty.expect(b'echo:p02-alpha-beta-gamma', timeout=10)
                    tty.expect(b'Follow up', timeout=8)

                    # 2. Switch tabs mid-flight during delayed attach -> stale attach rejected, new tab draft intact.
                    tty.send(b'/resume\r')
                    tty.expect(b'Shared sessions', timeout=8)
                    tty.send(sess2['id'].encode() + b'\r')
                    tty.expect(b'echo:tab2-seed', timeout=10)
                    tty.expect(b'Follow up', timeout=8)
                    # Trigger delayed attach on tab 2 by closing its LINK, then immediately switch to tab 1!
                    with proxy.lock:
                        link_conn2, link_stop2 = proxy.link_conns[-1]
                    proxy.delay_link_headers.set()
                    proxy.delay_transcript.set()
                    link_stop2.set()
                    try:
                        link_conn2.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    time.sleep(0.1)
                    # Alt+1 to switch back to tab 1 mid-flight
                    tty.send(b'\x1b1')
                    time.sleep(0.1)
                    tty.send(b'tab1-safe-draft')
                    tty.expect(b'tab1-safe-draft', timeout=2.0)
                    proxy.delay_link_headers.clear()
                    proxy.delay_transcript.clear()
                    time.sleep(0.4)
                    # Submit tab 1 draft — must NOT have been corrupted by tab 2's stale attach!
                    tty.send(b'\r')
                    tty.expect(b'echo:tab1-safe-draft', timeout=10)

                    # 3. Switch to tab 2, trigger delayed attach, and close tab 2 mid-flight -> tab 1 stays healthy!
                    tty.send(b'\x1b2')
                    time.sleep(0.2)
                    with proxy.lock:
                        link_conn3, link_stop3 = proxy.link_conns[-1]
                    proxy.delay_link_headers.set()
                    proxy.delay_transcript.set()
                    link_stop3.set()
                    try:
                        link_conn3.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    time.sleep(0.1)
                    tty.send(b'/close\r')
                    time.sleep(0.15)
                    proxy.delay_link_headers.clear()
                    proxy.delay_transcript.clear()
                    tty.send(b'after-close-ok\r')
                    tty.expect(b'echo:after-close-ok', timeout=10)

                    tty.send(b'\x15/exit\r')
                    tty.expect(b'\x1b[?1049l', timeout=5)
                    assert tty.proc.wait(timeout=5) == 0
                finally:
                    tty.close()

                proxy.shutdown()
        finally:
            owner.close()
            subprocess.run([*cmd, 'server', 'stop'],
                           env=dict(HOME=str(host_home), PATH=os.environ['PATH']),
                           timeout=10, check=False)
            provider.shutdown()
    print('PASS P0.2: async attachment under 500ms health/LINK/transcript delays + mid-flight tab switch')


if __name__ == '__main__':
    args = sys.argv[1:]
    if args and args[0] == '--in-netns':
        cmd = args[1:]
        test_json_and_legacy_and_cache(cmd)
        test_shortcuts_and_draft_reconnect(cmd)
        test_multi_tab_reconnect_and_pre_stream_switch(cmd)
        test_post_turn_drop_and_link_resilience(cmd)
        test_p01_terminal_frame_and_no_inferred_success(cmd)
        test_p02_async_attachment(cmd)
    else:
        cmd = args or [str(Path(__file__).resolve().parent.parent / 'build/abra_x64')]
        setup_netns = 'mount -t sysfs sysfs /sys; ip link set lo up; ip addr add 10.42.1.5/32 dev lo; exec "$@"'
        inner = [sys.executable, __file__, '--in-netns', *cmd]
        if subprocess.run(['unshare', '-Urnm', 'true'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            wrapper = ['unshare', '-Urnm', 'sh', '-ec', setup_netns, 'road-test', *inner]
        elif os.geteuid() == 0:
            wrapper = ['unshare', '-nm', 'sh', '-ec', setup_netns, 'road-test', *inner]
        elif shutil.which('sudo') and subprocess.run(['sudo', '-n', 'unshare', '-nm', 'true'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            drop_cmd = (
                'mount -t sysfs sysfs /sys; ip link set lo up; ip addr add 10.42.1.5/32 dev lo; '
                'uid="$1"; gid="$2"; path_val="$3"; home_val="$4"; shift 4; '
                'exec setpriv --reuid="$uid" --regid="$gid" --clear-groups -- '
                'env PATH="$path_val" HOME="$home_val" "$@"'
            )
            wrapper = [
                'sudo', '-n', 'unshare', '-nm', 'sh', '-ec', drop_cmd,
                'road-test', str(os.getuid()), str(os.getgid()),
                os.environ.get('PATH', ''), os.environ.get('HOME', ''), *inner
            ]
        else:
            raise RuntimeError('test_road.py requires unprivileged unshare -Urnm or passwordless sudo unshare -nm')
        subprocess.run(wrapper, check=True)
