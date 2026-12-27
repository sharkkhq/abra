"""Exercise project discovery, session locking and TUI replay against a local provider."""
import base64
import http.server
import re
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading

from test_server import api
from test_steering import Terminal


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        msgs = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages']
        self.server.turns.append([m for m in msgs if m['role'] != 'system'])
        last = msgs[-1]
        if last['role'] == 'user' and last['content'].endswith(('inspect notes', 'inspect with preface')):
            delta = dict(tool_calls=[dict(index=0, id='read-note', type='function',
                         function=dict(name='read', arguments='{"path":"notes.txt"}'))])
            if last['content'].endswith('inspect with preface'):
                delta['content'] = '**PREFACE**'
            reason = 'tool_calls'
        else:
            title = 'Abra-Title: Active branch\n' if last['content'].endswith('keep this') else ''
            prefix = '`東京`\n\n' if last['content'].endswith('continued in picker') else ''
            delta = dict(content=title + prefix + f'**ANSWER_{len(self.server.turns)}**')
            reason = 'stop'
        chunk = json.dumps(dict(choices=[dict(delta=delta, finish_reason=reason)]))
        body = f'data: {chunk}\n\ndata: [DONE]\n\n'.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def copy_response(tty, answer, width, prefix=''):
    rows = tty.redraw(width)
    body = next(i for i, row in enumerate(rows) if answer in row)
    footer = next(i for i in range(body + 1, len(rows)) if rows[i].strip())
    assert re.search(r'^     copy · example · \d+(?:\.\d+)?(?:ms|s)', rows[footer]), rows
    col = rows[footer].index('copy') + 1
    tty.send(f'\x1b[<35;{col};{footer + 1}M'.encode())
    tty.expect(b'\x1b[0;7mcopy')
    tty.send(b'\x1b[<35;1;2M')
    tty.expect(b'\x1b[22;92mcopy')
    click = f'\x1b[<0;{col};{footer + 1}'.encode()
    tty.send(click + b'M' + click + b'm')
    tty.expect(b'\x1b]52;c;')
    assert base64.b64decode(tty.expect(b'\x07')) == f'{prefix}**{answer}**'.encode()


def backdate_turn(path):
    # Move the fixture's first exchange back one hour, retaining valid ABRA1 records.
    data = bytearray(path.read_bytes())
    pos = 64
    while pos < len(data):
        end = pos + 40 + struct.unpack_from('<I', data, pos + 28)[0]
        stamp, = struct.unpack_from('<Q', data, pos + 16)
        struct.pack_into('<Q', data, pos + 16, stamp - 3_600_000)
        crc = 0xffffffff
        for byte in data[pos:pos + 32] + data[pos + 40:end]:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
        struct.pack_into('<I', data, pos + 32, crc ^ 0xffffffff)
        pos = end
    path.write_bytes(data)


def exercise(cmd, work, srv):
    env = dict(HOME=str(work), PATH=os.environ['PATH'])
    (work / '.git').mkdir()
    sub = work / 'sub'
    sub.mkdir()
    other = work / 'other'
    other.mkdir()
    (other / '.git').write_text('gitdir: elsewhere')
    (work / 'notes.txt').write_text('original note')
    config = work / '.abra'
    config.mkdir()
    (config / 'providers.toml').write_text('version = 1\nactive = "fixture"\n[[provider]]\n'
        'name = "fixture"\nwire = "openai-compat"\ndefault_model = "example"\napi_key = "local"\n'
        f'base_url = "http://127.0.0.1:{srv.server_port}/v1"\n')
    base = [*cmd, '--no-plugins']
    files = lambda: list((config / 'sessions').glob('*/*.abra'))

    def run(*args, cwd=work, success=True):
        p = subprocess.run([*base, *args], cwd=cwd, env=env, text=True, capture_output=True, timeout=10)
        assert (p.returncode == 0) == success, (args, p.returncode, p.stderr, p.stdout)
        return p

    assert 'No saved conversations' in run('--continue', '-p', 'absent', success=False).stderr
    run('--no-session', '--continue', '-p', 'invalid', success=False)
    assert not srv.turns
    run('--no-session', '-p', 'private')
    assert not files()
    run('-p', 'inspect notes')
    first, = files()
    assert first.stat().st_mode & 0o077 == 0 and first.parent.stat().st_mode & 0o077 == 0
    (work / 'notes.txt').write_text('changed since last run')
    run('--continue', '-p', 'from subdirectory', cwd=sub)
    history = srv.turns[-1]
    assert [m['role'] for m in history] == ['user', 'assistant', 'tool', 'assistant', 'user'], history
    assert history[0]['content'] == 'inspect notes' and history[-1]['content'] == 'from subdirectory'
    assert 'original note' in history[2]['content'] and history[2]['tool_call_id'] == 'read-note'
    assert 'changed since' not in str(history)
    run('--continue', '-p', 'wrong root', cwd=other, success=False)
    run('-p', 'independent', cwd=other)
    assert len(srv.turns[-1]) == 1
    run('-p', 'different topic')
    run('--continue', '-p', 'latest')
    assert srv.turns[-1][0]['content'] == 'different topic'
    assert len(files()) == 3

    tty = Terminal([*base, '--continue'], work)
    try:
        tty.expect(b'different topic')
        assert 'in use' in run('--continue', '-p', 'locked', success=False).stderr
        tty.send(b'/resume\r')
        tty.expect(b'Resume conversation')
        options = tty.expect(b'Esc cancel')
        assert b'inspect notes' in options and b'independent' not in options and b'private' not in options
        tty.send(b'inspect\r')
        tty.expect(b'+ 1 read')
        tty.expect(b'from subdirectory')
        rows = '\n'.join(tty.redraw(108))
        assert 'inspect notes' in rows and 'different topic' not in rows and 'ANSWER_3' in rows and '**ANSWER' not in rows, rows
        copy_response(tty, 'ANSWER_3', 92)
        tty.send(b'\x0f')
        tty.expect(b'original note')
        copy_response(tty, 'ANSWER_4', 100)
        next_turn = len(srv.turns) + 1
        tty.send(b'continued in picker\r')
        tty.expect(f'ANSWER_{next_turn}'.encode())
        tty.expect(' example · '.encode())
        copy_response(tty, f'ANSWER_{next_turn}', 108, '`東京`\n\n')
        assert srv.turns[-1][0]['content'] == 'inspect notes', srv.turns[-1]
        assert srv.turns[-1][-1]['content'] == 'continued in picker'
        tty.send(b'\x14')
        tty.expect(b'What would you like')
        tty.send(b'new tab only\r')
        tty.expect(f'ANSWER_{next_turn + 1}'.encode())
        tty.expect(' example · '.encode())
        assert len(srv.turns[-1]) == 1
        tty.send(b'\x1b1')
        tty.expect(b'continued in picker')
        tty.send(b'back on main\r')
        tty.expect(f'ANSWER_{next_turn + 2}'.encode())
        tty.expect(' example · '.encode())
        assert 'new tab only' not in str(srv.turns[-1])
        tty.send(b'/quit\r')
        tty.expect(b'\x1b[?1006l')
        assert tty.proc.wait(timeout=5) == 0
    finally:
        tty.close()
    run('--continue', '-p', 'again')
    assert 'back on main' in str(srv.turns[-1]) and 'new tab only' not in str(srv.turns[-1])
    assert len(files()) == 4
    # A damaged final record must be repaired without losing the earlier branch.
    with first.open('ab') as stream:
        stream.write(b'partial')
    run('--continue', '-p', 'after recovery')
    assert 'back on main' in str(srv.turns[-1])
    # A fresh TUI should not create a session, and switching project roots
    # must detach the old file and reset the model context together.
    tty = Terminal(base, work)
    try:
        tty.expect(b'What would you like')
        assert len(files()) == 4
        tty.send(b'/resume\rinspect\r')
        tty.expect(b'after recovery')
        tty.send(b'/cd other\r')
        tty.expect(b'Switched project directory')
        tty.send(b'/resume\r')
        tty.expect(b'Resume conversation')
        labels = tty.expect(b'Esc cancel')
        assert b'independent' in labels and b'inspect notes' not in labels, labels
        tty.send(b'\x03')
        tty.expect(b'Follow up')
        next_turn = len(srv.turns) + 1
        tty.send(b'new project\r')
        tty.expect(f'ANSWER_{next_turn}'.encode())
        assert len(srv.turns[-1]) == 1 and 'inspect notes' not in str(srv.turns[-1])
    finally:
        tty.close()
    run('--continue', '-p', 'stay in original project')
    assert 'after recovery' in str(srv.turns[-1]) and 'new project' not in str(srv.turns[-1])
    # Closing a background tab must leave the active journal writable.
    tty = Terminal(base, work)
    try:
        tty.expect(b'What would you like')
        for i, text in enumerate(('park this', 'keep this', 'still here')):
            if i == 1:
                tty.send(b'\x14')
                tty.expect(b'What would you like')
            if i == 2:
                tty.send(b'/tab close 1\r')
            answer = len(srv.turns) + 1
            tty.send(text.encode() + b'\r')
            tty.expect(f'ANSWER_{answer}'.encode())
            tty.expect(' example · '.encode())
    finally:
        tty.close()
    tty = Terminal([*base, '--continue'], work)
    try:
        tty.expect(b'Follow up')
        rows = tty.redraw(108)
        assert rows[0].strip().startswith('Active branch') and 'Abra-Title:' not in ''.join(rows), rows
    finally:
        tty.close()
    run('--continue', '-p', 'verify active')
    assert 'Active branch' not in str(srv.turns[-1])
    assert [m['content'] for m in srv.turns[-1] if m['role'] == 'user'] == ['keep this', 'still here', 'verify active']
    (work / 'override').write_text('LAUNCH_ONLY_SYSTEM_DATA')
    run('--session', 'explicit.abra', '--system-prompt', 'override', '-p', 'explicit history inspect notes')
    assert b'LAUNCH_ONLY_SYSTEM_DATA' not in (work / 'explicit.abra').read_bytes()
    backdate_turn(work / 'explicit.abra')
    run('--session', 'explicit.abra', '-p', 'resume explicit')
    old = srv.turns[-1][:-1]
    assert old[0]['content'] == 'explicit history inspect notes' and old[2]['role'] == 'tool'
    tty = Terminal([*base, '--session', 'explicit.abra'], work)
    try:
        tty.expect(b'resume explicit')
        recent = '\n'.join(tty.redraw(108, 36))
        assert 'Scroll up for earlier messages' in recent and 'explicit history' not in recent, recent
        info = json.loads((config / 'server.json').read_text())
        def get(path):
            return api(f'http://127.0.0.1:{info["port"]}', info['token'], path)
        linked, = [s for s in get('sessions') if s['attached']]
        assert linked['cold'] and linked['msg_count'] == len(old) + 2
        path = 'sessions/' + linked['id']
        page = get(path + '?recentMs=1800000')
        assert page['messageOffset'] == len(old) and page['messages'][0]['content'] == 'resume explicit'
        assert 'toolCards' not in page and page['responses'][0]['message'] == len(old) + 1
        assert get(path + '?tail=1')['messages'] == page['messages'][-1:]
        earlier = get(path + f'?recentMs=1800000&before={len(old)}')
        assert earlier['cold'] and earlier['messages'] == old + page['messages'] and 'messageOffset' not in earlier
        # A cold link still owns the writer lease. Sending without scrolling
        # must hydrate the hidden prefix before the worker takes its snapshot.
        run('--session', 'explicit.abra', '-p', 'locked', success=False)
        answer = len(srv.turns) + 1
        tty.send(b'write from recent\r')
        tty.expect(f'ANSWER_{answer}'.encode())
        tty.expect(' example · '.encode())  # Page Up belongs to the idle composer.
        assert [m['content'] for m in srv.turns[-1] if m['role'] == 'user'] == [
            'explicit history inspect notes', 'resume explicit', 'write from recent']
        tty.send(b'\x1b[5~')
        tty.expect(b'explicit history')
        full = '\n'.join(tty.redraw(108, 36))
        assert 'resume explicit' in full and 'Scroll up for earlier messages' not in full, full
    finally:
        tty.close()
    # Responsive roomier modal geometry and navigation tooling in /resume.
    modal_ws = work / 'modal_ws'
    modal_ws.mkdir()
    (modal_ws / '.git').mkdir()
    (modal_ws / '.abra').symlink_to(config, target_is_directory=True)
    long_title = 'Refactor responsive modal geometry and keyboard navigation across resume picker alpha-unique-tail'
    run('-p', long_title, cwd=modal_ws)
    for i in range(1, 14):
        run('-p', f'Session topic {i:02d} beta-check', cwd=modal_ws)
    tty = Terminal(base, modal_ws)
    try:
        tty.expect(b'What would you like')
        tty.send(b'/resume\r')
        tty.expect(b'Resume conversation')
        tty.expect(b'Esc cancel')
        wide = tty.redraw(132, 34)
        wide_text = '\n'.join(wide)
        assert 'alpha-unique' in wide_text, wide_text
        long_row = next(r for r in wide if 'Refactor responsive modal geometry' in r)
        assert 'alpha-unique' in long_row and ('now' in long_row or 'ago' in long_row), long_row
        assert 'Session topic 01' in wide_text and 'Session topic 13' in wide_text, wide_text
        compact = tty.redraw(56, 14)
        assert all(len(r) < 56 for r in compact), compact
        assert any('1/14' in r for r in compact), compact
        assert any('┃' in r or '│' in r for r in compact), compact
        tty.send(b'\x1b[6~')  # PgDn
        paged = tty.redraw(56, 14)
        assert any('5/14' in r for r in paged), paged
        tty.send(b'\x1b[5~')  # PgUp
        assert any('1/14' in r for r in tty.redraw(56, 14))
        tty.send(b'\x1b[F')  # End
        assert any('14/14' in r for r in tty.redraw(56, 14))
        tty.send(b'\x1b[H')  # Home
        assert any('1/14' in r for r in tty.redraw(56, 14))
        tty.redraw(120, 32)
        tty.send(b'refactor alpha')
        filtered = tty.redraw(120, 32)
        filtered_text = '\n'.join(filtered)
        assert '1/1 of 14' in filtered_text and 'Refactor responsive modal geometry' in filtered_text, filtered_text
        assert 'Session topic 01' not in filtered_text, filtered_text
        tty.send(b'\x17')  # Ctrl+W deletes 'alpha'
        after_cw = '\n'.join(tty.redraw(120, 32))
        assert '1/1 of 14' in after_cw and 'Refactor responsive modal geometry' in after_cw, after_cw
        tty.send(b'\x15')  # Ctrl+U clears query
        cleared = '\n'.join(tty.redraw(120, 32))
        assert 'of 14' not in cleared and 'Session topic 01' in cleared, cleared
        # Clicking outside the modal cancels cleanly.
        tty.send(b'\x1b[<0;1;1M\x1b[<0;1;1m')
        tty.expect(b'What would you like')
        # Clicking a conversation row selects and replays it.
        tty.send(b'/resume\r')
        tty.expect(b'Resume conversation')
        tty.expect(b'Esc cancel')
        screen = tty.redraw(120, 32)
        pick_row = next(idx + 1 for idx, r in enumerate(screen) if 'Session topic 05' in r)
        tty.send(f'\x1b[<0;60;{pick_row}M\x1b[<0;60;{pick_row}m'.encode())
        tty.expect(b'Session topic 05')
        tty.expect(b'Follow up')
    finally:
        tty.close()

    # Multi-message turn with tool calls: each assistant message gets its own
    # footer and copy payload, with tool calls cleanly between messages, both
    # live and on replay.
    preface_answer = f'ANSWER_{len(srv.turns) + 2}'
    tty = Terminal(base, work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'inspect with preface\r')
        tty.expect(b'PREFACE')
        tty.expect(b'+ 1 read')
        tty.expect(preface_answer.encode())
        tty.expect(' example · '.encode())
        rows = tty.redraw(108)
        preface_row = next(i for i, r in enumerate(rows) if 'PREFACE' in r)
        tools_row = next(i for i, r in enumerate(rows) if '+ 1 read' in r)
        answer_row = next(i for i, r in enumerate(rows) if preface_answer in r)
        footers = [i for i, r in enumerate(rows) if 'copy · ' in r]
        assert len(footers) == 2 and preface_row < footers[0] < tools_row < answer_row < footers[1], rows
        copy_response(tty, 'PREFACE', 108)
        copy_response(tty, preface_answer, 108)
    finally:
        tty.close()

    tty = Terminal([*base, '--continue'], work)
    try:
        tty.expect(preface_answer.encode())
        rows = tty.redraw(108)
        preface_row = next(i for i, r in enumerate(rows) if 'PREFACE' in r)
        tools_row = next(i for i, r in enumerate(rows) if '+ 1 read' in r)
        answer_row = next(i for i, r in enumerate(rows) if preface_answer in r)
        footers = [i for i, r in enumerate(rows) if 'copy · ' in r]
        assert len(footers) == 2 and preface_row < footers[0] < tools_row < answer_row < footers[1], rows
        copy_response(tty, 'PREFACE', 108)
        copy_response(tty, preface_answer, 108)
    finally:
        tty.close()

    # No Git root in this separate workspace. Long first messages exercise
    # compressed payload discovery and UTF-8 replay.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        (path / 'child').mkdir()
        prompt = 'Résumé 日本語 ' * 100
        run('-p', prompt, cwd=path)
        run('--continue', '-p', 'different cwd', cwd=path / 'child', success=False)
        run('--continue', '-p', 'same cwd', cwd=path)
        assert srv.turns[-1][0]['content'] == prompt


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(('127.0.0.1', 0), Provider) as server:
        server.turns = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(cmd, Path(tmp), server)
        finally:
            server.shutdown()
    print('PASS project session history:', *cmd)
