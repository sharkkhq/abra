#!/usr/bin/env python3
"""Drive the real TUI through a PTY and a local streaming provider."""
import http.server
import json
import os
from pathlib import Path
import queue
import select
import ssl
import subprocess
import sys
import tempfile
import termios
import threading
import time


class Terminal:
    def __init__(self, cmd, cwd):
        self.fd, slave = os.openpty()
        termios.tcsetwinsize(slave, (32, 108))
        self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                                     env=dict(HOME=str(cwd), PATH=os.environ['PATH'], TERM='xterm-256color'))
        os.close(slave)
        self.screen = b''

    def send(self, data):
        os.write(self.fd, data)

    def expect(self, marker, timeout=6):
        end = time.monotonic() + timeout
        while marker not in self.screen:
            assert select.select([self.fd], [], [], max(0, end - time.monotonic()))[0], (marker, self.screen[-600:])
            self.screen += os.read(self.fd, 65536)
        output, _, self.screen = self.screen.partition(marker)
        return output

    def close(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)
        os.close(self.fd)


def provider(cmd, work, version=None, scenario='abort'):
    requests = queue.Queue()
    replies = queue.Queue()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.put(body['messages'])
            response = replies.get(timeout=10)
            if response is None:
                return
            reason = 'tool_calls' if 'tool_calls' in response else 'stop'
            event = json.dumps({'choices': [{'delta': response, 'finish_reason': reason}]})
            data = f'data: {event}\n\ndata: [DONE]\n\n'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    if version:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = context.maximum_version = version
        context.load_cert_chain(work / 'cert.pem', work / 'key.pem')
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http{"s" if version else ""}://127.0.0.1:{server.server_port}/v1'
    tty = Terminal([*cmd, '--provider', 'openai', '--base-url', url, '--api-key', 'local',
                    '--insecure', '--no-plugins', 'original'], work)
    try:
        first = requests.get(timeout=8)
        assert first[-1]['content'].endswith('original')
        if scenario == 'abort':
            tty.send(b'\x1b')
            tty.expect(b'[aborted]', 3)
        elif scenario == 'stream':
            replies.put(dict(content='padding ' * 2300 + '\nSTREAM_DONE'))
            tty.expect(b'STREAM_DONE')
    finally:
        replies.put(None)
        tty.close()
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', 'key.pem', '-out', 'cert.pem'],
                       cwd=work, capture_output=True, check=True)
        for version in [None, ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.TLSv1_2]:
            for scenario in ['abort', 'stream']:
                provider(cmd, work, version, scenario)
                print('PASS', version.name if version else 'HTTP', scenario, flush=True)
