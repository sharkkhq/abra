#!/usr/bin/env python3
"""Exercise distinct steer/follow-up queueing, editing, reordering and durability."""
import http.server
import json
import os
from pathlib import Path
import queue
import signal
import sys
import tempfile
import threading
import time

from test_steering import Terminal


def sse_chunk(delta, finish=None):
    choice = dict(delta=delta)
    if finish:
        choice['finish_reason'] = finish
    return ('data: ' + json.dumps(dict(choices=[choice])) + '\n\n').encode()


class Provider(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.prompts = []
        self.lock = threading.Lock()
        self.release_original = threading.Event()
        self.release_second = threading.Event()
        self.seen_second = threading.Event()
        self.hold_forever = threading.Event()
        self.prompts_after = None
        self.block_second = False

    def record(self, prompt):
        with self.lock:
            self.prompts.append(prompt)
            if self.prompts_after is not None:
                self.prompts_after.append(prompt)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_sse(self, fragments=None, partial=None, final=None, wait=None):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        if partial is not None:
            self.wfile.write(sse_chunk(dict(content=partial)))
            self.wfile.flush()
        if wait is not None:
            wait.wait(15)
        if final is not None:
            self.wfile.write(sse_chunk(dict(content=final), 'stop'))
            self.wfile.flush()
        for fragment in fragments or []:
            self.wfile.write(sse_chunk(dict(content=fragment)))
            self.wfile.flush()
        self.wfile.write(b'data: [DONE]\n\n')
        self.wfile.flush()

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            msgs = body['messages']
            last = msgs[-1]['content']
            self.server.record(last)
            if last.endswith('original'):
                self.send_sse(partial='PARTIAL', final=' FINISHED', wait=self.server.release_original)
            elif last == 'persist me':
                if self.server.block_second:
                    self.server.seen_second.set()
                    self.send_sse(partial='SECOND_PARTIAL', wait=self.server.release_second)
                else:
                    self.send_sse(final='ANSWER_persist me')
            else:
                self.send_sse(final='ANSWER_' + last)
        except (BrokenPipeError, ConnectionResetError):
            pass


def provider(cmd, work, extra=()):
    server = Provider(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/v1'
    flags = ['--provider', 'openai', '--base-url', url, '--api-key', 'local', '--insecure', '--no-plugins', *extra]
    return server, [*cmd, *flags]


def wait_prompts(server, count, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with server.lock:
            if len(server.prompts) >= count:
                return list(server.prompts)
        time.sleep(0.05)
    with server.lock:
        raise AssertionError(('prompts', server.prompts))


def follow_up(text):
    return text.encode() + b'\x1b[13;5u'


def follow_up_shortcut(cmd, work):
    server, args = provider(cmd, work)
    tty = Terminal(args, work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'original\r')
        tty.expect(b'PARTIAL')
        tty.send(follow_up('queued followup'))
        assert 'follow-up · queued followup'.encode() in tty.expect(b'queued 1')
        time.sleep(0.5)
        with server.lock:
            assert len(server.prompts) == 1, server.prompts
        server.release_original.set()
        prompts = wait_prompts(server, 2)
        assert prompts[0].endswith('original') and prompts[1] == 'queued followup', prompts
        tty.expect(b'ANSWER_queued followup')
    finally:
        server.release_original.set()
        server.release_second.set()
        tty.close()
        server.shutdown()
        server.server_close()


def queue_edit_reorder(cmd, work):
    server, args = provider(cmd, work)
    tty = Terminal(args, work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'original\r')
        tty.expect(b'PARTIAL')
        for item in ('one', 'two', 'three'):
            tty.send(follow_up(item))
        tty.expect(b'queued 3')
        tty.send(b'\x1b[1;3A\x1b[1;3A')  # Alt+Up twice: three moves to the front.
        tty.expect(b'follow-up')
        tty.send(b'\x1be')  # Alt+E edits the selected queued message.
        tty.expect(b'three')
        tty.send(b'\x15THREE\r')
        tty.expect(b'THREE')
        server.release_original.set()
        prompts = wait_prompts(server, 4)
        assert prompts[0].endswith('original') and prompts[1:] == ['THREE', 'one', 'two'], prompts
        tty.expect(b'ANSWER_THREE')
        tty.expect(b'ANSWER_one')
        tty.expect(b'ANSWER_two')
    finally:
        server.release_original.set()
        server.release_second.set()
        tty.close()
        server.shutdown()
        server.server_close()


def parked_queue(cmd, work):
    server, args = provider(cmd, work)
    tty = Terminal(args, work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'original\r')
        tty.expect(b'PARTIAL')
        tty.send(follow_up('on first tab'))
        tty.expect(b'queued 1')
        tty.send(b'\x14')
        tty.expect(b'What would you like')
        server.release_original.set()
        tty.send(b'\x1b1')
        tty.expect(b'ANSWER_on first tab')
        assert wait_prompts(server, 2)[1:] == ['on first tab']
    finally:
        server.release_original.set()
        server.release_second.set()
        tty.close()
        server.shutdown()
        server.server_close()


def pending_restart(cmd, work, extra=()):
    server, args = provider(cmd, work, extra)
    tty = Terminal(args, work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'original\r')
        tty.expect(b'PARTIAL')
        tty.send(follow_up('persist me'))
        tty.expect(b'queued 1')
        # The snapshot is durable before the process dies.
        end = time.monotonic() + 5
        saved = False
        while time.monotonic() < end:
            for path in work.rglob('*'):
                if path.is_file() and b'persist me' in path.read_bytes():
                    saved = True
                    break
            if saved:
                break
            time.sleep(0.05)
        assert saved, 'pending snapshot was not persisted'
        os.kill(tty.proc.pid, signal.SIGKILL)
        tty.proc.wait(timeout=5)
    finally:
        server.release_original.set()
        server.release_second.set()
        try:
            tty.close()
        except Exception:
            pass
    with server.lock:
        server.prompts.clear()
    tty2 = Terminal([*args, '--continue'], work)
    try:
        tty2.expect(b'\x1b[?25h')
        tty2.expect(b'ANSWER_persist me', 8)
        prompts = wait_prompts(server, 1)
        assert prompts == ['persist me'], prompts
    finally:
        tty2.close()
        server.shutdown()
        server.server_close()


def no_uncertain_replay(cmd, work, extra=()):
    server, args = provider(cmd, work, extra)
    server.block_second = True
    tty = Terminal(args, work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'original\r')
        tty.expect(b'PARTIAL')
        tty.send(follow_up('persist me'))
        tty.expect(b'queued 1')
        server.release_original.set()
        assert server.seen_second.wait(8)
        tty.expect(b'SECOND_PARTIAL')
        os.kill(tty.proc.pid, signal.SIGKILL)
        tty.proc.wait(timeout=5)
    finally:
        server.release_original.set()
        server.release_second.set()
        try:
            tty.close()
        except Exception:
            pass
    with server.lock:
        before = len(server.prompts)
        server.prompts_after = []
    tty2 = Terminal([*args, '--continue'], work)
    try:
        tty2.expect(b'Follow up')
        time.sleep(1.0)
        with server.lock:
            assert server.prompts_after == [], server.prompts_after
            assert len(server.prompts) == before
        # The composer is not silently replaying the accepted message.
        assert b'persist me' not in tty2.screen or b'What would you like' in tty2.screen
    finally:
        tty2.close()
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        follow_up_shortcut(cmd, work)
        print('PASS distinct steering and follow-up shortcut', flush=True)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        queue_edit_reorder(cmd, work)
        print('PASS queue editing and reordering', flush=True)
    with tempfile.TemporaryDirectory() as temp:
        parked_queue(cmd, Path(temp))
        print('PASS follow-up stays with its original tab', flush=True)
    for extra, label in (((), ''), (['--standalone'], ' (standalone)')):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            pending_restart(cmd, work, extra)
            print('PASS durable pending messages across restart' + label, flush=True)
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            no_uncertain_replay(cmd, work, extra)
            print('PASS no uncertain replay after dispatch' + label, flush=True)
