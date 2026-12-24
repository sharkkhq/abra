"""Live process monitor with real pipes, a PTY and an isolated local provider."""
import http.server
import json
import os
from pathlib import Path
import re
import signal
import sys
import tempfile
import termios
import threading
import time

from test_steering import Terminal


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        messages = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages']
        task = messages[1]['content'].splitlines()[-1]
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()

        def emit(delta, finish=None):
            data = json.dumps(dict(choices=[dict(delta=delta, finish_reason=finish)]))
            self.wfile.write(f'data: {data}\n\n'.encode())

        def call(i, name, **args):
            return dict(index=i, id=f'job-{i}', type='function', function=dict(name=name, arguments=json.dumps(args)))

        if messages[-1]['content'] == 'change direction':
            self.server.steered = messages
            emit({'content': 'Correction received'}, 'stop')
        elif messages[-1]['role'] == 'tool':
            if task == 'Review changes':
                self.server.result = messages[-1]['content']
            emit({'content': 'Checks finished'}, 'stop')
        elif task == 'Review changes':
            tasks = [dict(description='Review parser', prompt='Check parser'),
                     dict(description='Run tests', prompt='Check build')]
            emit(dict(tool_calls=[call(0, 'subagent', tasks=tasks)]), 'tool_calls')
        elif task == 'Quick review':
            emit({'content': 'Quick review complete.'}, 'stop')
        elif task == 'Check parser':
            emit({'content': 'Reviewing parser constraints. '})
            self.server.release.wait(30)
            emit({'content': 'Parser ready.'}, 'stop')
        else:
            emit(dict(tool_calls=[call(0, 'bash', command='  sh  \t build.sh\n  '),
                                  call(1, 'bash', command='sh lint.sh')]), 'tool_calls')
        self.wfile.write(b'data: [DONE]\n\n')


def setup(work, server):
    server.release = threading.Event()
    (work / '.abra').mkdir()
    (work / '.abra/providers.toml').write_text(
        'version = 1\nactive = "fixture"\n[[provider]]\nname = "fixture"\nwire = "openai-compat"\n'
        f'base_url = "http://127.0.0.1:{server.server_port}/v1"\napi_key = "local"\ndefault_model = "example"\n')
    (work / 'build.sh').write_text('echo Compiling modules\nread gate < build.gate\necho Build passed\n')
    (work / 'lint.sh').write_text('echo Checking formatting\nread gate < lint.gate\necho Lint passed\n')
    for gate in ('build.gate', 'lint.gate'):
        os.mkfifo(work / gate)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def direct_shell(cmd, work):
    os.mkfifo(work / 'output.gate')
    gate = os.open(work / 'output.gate', os.O_RDWR | os.O_NONBLOCK)
    (work / 'output.sh').write_text('seq 1 100 | sed "s/^/line-/"\nread gate < output.gate\nexit 1\n')
    tty = Terminal([*cmd, '--no-plugins', '--no-session'], work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'!sh output.sh\r')
        tty.expect(b'1 shell')
        # A moving highlight must survive terminals mapping bold/bright to normal.
        tty.expect(b'^G view')
        start = time.monotonic()
        frames = [tty.expect(b'^G view') for _ in range(12)]
        assert time.monotonic() - start >= 11 / 60
        cells = [m[1] for f in frames if (m := re.search(rb'\x1b\[7m(.)\x1b\[27m', f))]
        assert b'she' in b''.join(cells), cells
        row = int(re.findall(rb'\x1b\[(\d+);1H', frames[-1])[-1])
        tty.send(f'\x1b[<0;6;{row}M\x1b[<0;6;{row}m'.encode())
        tty.expect(b'Live activity')
        menu = tty.expect(b'Esc back')
        assert b'sh output.sh' in menu and b'line-100' not in menu, menu
        tty.send(b'\r')
        tty.expect(b'line-100')
        tty.send(b'\x1b[H')
        tty.expect(b'line-1\x1b[K')
        termios.tcsetwinsize(tty.fd, (12, 32))
        os.kill(tty.proc.pid, signal.SIGWINCH)
        tty.expect(b'\x1b[12;1H')
        tty.send(b'\x1b[F')
        tty.expect(b'line-100')
        os.write(gate, b'go\n')
        tty.expect(b'Finished')
        tty.expect(b'failed')
        tty.send(b'\x1b[27u')
        tty.expect('Message…'.encode())
        tty.expect(b'\x1b[?25h')
        tty.send(b'!read gate < output.gate; echo finished > detached\r')
        tty.expect(b'1 shell')
        tty.send(b'/exit\r')
        tty.expect(b'\x1b[?1049l')
        assert tty.proc.wait(timeout=5) == 0
        os.write(gate, b'go\n')
        result = work / 'detached'
        deadline = time.monotonic() + 5
        while not result.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert result.read_text() == 'finished\n'
    finally:
        os.write(gate, b'go\n')
        os.close(gate)
        tty.close()


def steer(cmd, work, server):
    setup(work, server)
    gates = [os.open(work / name, os.O_RDWR | os.O_NONBLOCK) for name in ('build.gate', 'lint.gate')]
    tty = Terminal([*cmd, '--no-plugins', '--subagents', 'Review changes'], work)
    try:
        tty.expect(b'2 shells')
        tty.send(b'change direction\r')
        tty.expect(b'queued 1')
        for fd in gates:
            os.write(fd, b'go\n')
        server.release.set()
        tty.expect(b'Correction received')
        turn = server.steered
        assert [m['role'] for m in turn[-3:]] == ['assistant', 'tool', 'user'], turn
        assert 'Parser ready.' in turn[-2]['content'] and 'Checks finished' in turn[-2]['content'], turn
    finally:
        server.release.set()
        for fd in gates:
            os.close(fd)
        tty.close()
        server.shutdown()


def exercise(cmd, work, server, nested):
    setup(work, server)
    gates = [os.open(work / name, os.O_RDWR | os.O_NONBLOCK) for name in ('build.gate', 'lint.gate')]
    task = 'Review changes' if nested else 'Check build'
    tty = Terminal([*cmd, '--no-plugins', '--no-session', '--subagents', task], work)
    try:
        before = tty.expect(b'2 shells')
        if nested:
            assert re.search(rb'\x1b\[22;(?:1;)?[39]4m2 subagents', before)
        assert re.search(rb'\x1b\[22;(?:1;)?[39]3m$', before)
        tty.expect(b'^G view')
        if nested:
            # Both counters sweep even with no provider or shell output.
            sweep = [tty.expect(b'^G view') for _ in range(16)]
            assert any(re.search(rb'\x1b\[22;94m[^\x1b]\x1b\[7m[a-z]\x1b\[27m', frame) for frame in sweep)
        tty.send(b'pending draft\x07')
        tty.expect(b'Live activity')
        menu = tty.expect(b'Esc back')
        assert b'sh build.sh' in menu and b'sh lint.sh' in menu, menu
        assert b'Compiling modules' not in menu and b'Reviewing parser' not in menu, menu
        if nested:
            assert 'Review parser · fixture/example'.encode() in menu, menu
        tty.send(b'\r')
        if nested:
            tty.expect(b'Reviewing parser constraints.')
            tty.send(b'\x1b[B')
            tty.expect(b'bash (parallel)')
            tty.send(b'\x1b[B')
        tty.expect(b'Compiling modules')
        tty.send(b'\t')
        tty.expect(b'Checking formatting')
        os.write(gates[1], b'go\n')
        if b'Finished' not in tty.expect(b'Lint passed'):
            tty.expect(b'Finished')
        tty.send(b'\x1b')
        tty.expect(b'pending draft')
        frame = tty.expect(b'1 shell')
        tty.expect(b'^G view')
        row = int(re.findall(rb'\x1b\[(\d+);1H', frame)[-1])
        tty.send(f'\x1b[<0;{18 if nested else 6};{row}M\x1b[<0;{18 if nested else 6};{row}m'.encode())
        tty.expect(b'Live activity')
        tty.send(b'\r')
        tty.expect(b'Compiling modules')
        os.write(gates[0], b'go\n')
        server.release.set()
        tty.expect(b'Finished')
        tty.send(b'\x07')
        chat = tty.expect(b'pending draft')
        if b'Checks finished' not in chat:
            tty.expect(b'Checks finished')
        if nested:
            assert 'Parser ready.' in server.result and 'Checks finished' in server.result
            assert 'Compiling modules' not in server.result and 'bash (parallel)' not in server.result
    finally:
        server.release.set()
        for fd in gates:
            os.write(fd, b'go\n')
            os.close(fd)
        tty.close()
        server.shutdown()


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        direct_shell(cmd, Path(tmp))
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
        steer(cmd, Path(tmp), server)
    for nested in (False, True):
        with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
            exercise(cmd, Path(tmp), server, nested)
    print('PASS live shell and subagent activity:', *cmd)
