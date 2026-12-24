"""Exercise /tree branches, /fork, Markdown /export, cross-project /resume,
restored tabs and stashed drafts against a local mock provider."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import re
import select
import tempfile
import threading
import time

from test_steering import Terminal


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        msgs = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages']
        self.server.turns.append([m for m in msgs if m['role'] != 'system'])
        last = msgs[-1]
        if last['role'] == 'user' and last['content'].endswith('inspect notes'):
            delta = dict(tool_calls=[dict(index=0, id='read-note', type='function',
                         function=dict(name='read', arguments='{"path":"notes.txt"}'))])
            reason = 'tool_calls'
        else:
            delta = dict(content=f'**ANSWER_{len(self.server.turns)}**')
            reason = 'stop'
        chunk = json.dumps(dict(choices=[dict(delta=delta, finish_reason=reason)]))
        body = f'data: {chunk}\n\ndata: [DONE]\n\n'.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def recorded(blob):
    """Return the branch records of an exported ABRA1 journal."""
    return [json.loads(line) for line in blob.splitlines() if line.strip()]


def user_texts(records, kinds=('user',)):
    return [r['data'] for r in records if r['type'] in kinds]


def exercise(cmd, work, srv):
    env = dict(HOME=str(work), PATH=os.environ['PATH'])
    (work / '.git').mkdir()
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

    def run(*args, cwd=work, success=True):
        p = subprocess.run([*base, *args], cwd=cwd, env=env, text=True, capture_output=True, timeout=10)
        assert (p.returncode == 0) == success, (args, p.returncode, p.stderr, p.stdout)
        return p

    def wait_file(path):
        end = time.monotonic() + 5
        while time.monotonic() < end and not path.is_file():
            time.sleep(0.02)
        assert path.is_file(), path
        return path.read_text()

    def quit(tty):
        # Drain the pty while quitting so a full output buffer cannot block it.
        tty.send(b'/quit\r')
        end = time.monotonic() + 5
        while tty.proc.poll() is None and time.monotonic() < end:
            if select.select([tty.fd], [], [], 0.05)[0]:
                try:
                    tty.screen += os.read(tty.fd, 65536)
                except OSError:
                    break
        assert tty.proc.wait(timeout=5) == 0

    def fresh_workspace():
        # Drop the persisted tab workspace so the next TUI starts empty.
        for saved in (config / 'tabs').glob('*.json'):
            saved.unlink()

    def export(path):
        p = subprocess.run([*cmd, 'sessions', 'export', str(path)], cwd=work, env=env,
                           text=True, capture_output=True, timeout=10)
        assert p.returncode == 0, (path, p.returncode, p.stderr, p.stdout)
        return recorded(p.stdout)

    def prompt(tty, text):
        answer = len(srv.turns) + 1
        tty.send(text.encode() + b'\r')
        tty.expect(f'ANSWER_{answer}'.encode())
        tty.expect(b'Follow up')
        return answer

    # ---- /tree interactive branches -------------------------------------
    tty = Terminal([*base, '--standalone'], work)
    try:
        tty.expect(b'What would you like')
        prompt(tty, 'first question')
        tty.send(b'/tree\r')
        tty.expect(b'Session tree')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'first question' in rows and 'current' in rows, rows
        # Filter to the user node and branch from there.
        tty.send(b'first question\r')
        tty.expect(b'Switched to node #')
        tty.expect(b'first question')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'first question' in rows and 'ANSWER_1' not in rows, rows
        tty.send(b'\x15')
        prompt(tty, 'second branch')
        assert len(srv.turns[-1]) == 1 and srv.turns[-1][0]['content'].endswith('second branch')
        # The abandoned assistant node is still reachable from the picker.
        tty.send(b'/tree\r')
        tty.expect(b'Session tree')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'ANSWER_1' in rows and 'other branch' in rows, rows
        tty.send(b'ANSWER_1\r')
        tty.expect(b'Switched to node #')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'ANSWER_1' in rows and 'second branch' not in rows, rows
        prompt(tty, 'rejoin')
        # Cancel keeps the current branch.
        tty.send(b'/tree\r')
        tty.expect(b'Session tree')
        tty.expect(b'Esc cancel')
        tty.send(b'\x03')
        tty.expect(b'Branch unchanged')
        quit(tty)
    finally:
        tty.close()
    run('--continue', '-p', 'after branch')
    history = srv.turns[-1]
    assert [m['content'] for m in history if m['role'] == 'user'] == ['first question', 'rejoin', 'after branch'], history
    assert history[1]['content'] == '**ANSWER_1**', history
    assert 'second branch' not in str(history)
    # /tree <node> jumps directly and refuses unknown nodes.
    journal, = (config / 'sessions').glob('*/*.abra')
    records = export(journal)
    assistant = next(r['id'] for r in records if r['type'] == 'assistant')
    tty = Terminal([*base, '--standalone', '--continue'], work)
    try:
        tty.expect(b'Follow up')
        tty.send(f'/tree {assistant}\r'.encode())
        tty.expect(b'Switched to node #')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'ANSWER_1' in rows and 'after branch' not in rows, rows
        tty.send(b'/tree 99999\r')
        tty.expect(b'Unknown session node')
        quit(tty)
    finally:
        tty.close()

    # ---- /fork ----------------------------------------------------------
    tty = Terminal([*base, '--standalone', '--continue'], work)
    try:
        tty.expect(b'Follow up')
        before = len(list((config / 'sessions').glob('*/*.abra')))
        tty.send(b'/fork forked chat\r')
        tty.expect(b'Forked into tab')
        tty.expect(b'Follow up')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'forked chat' in rows, rows
        prompt(tty, 'only in fork')
        # Back on the original tab the fork is not part of this conversation.
        tty.send(b'\x1b1')
        tty.expect(b'Follow up')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'only in fork' not in rows, rows
        prompt(tty, 'only in original')
        quit(tty)
        after = list((config / 'sessions').glob('*/*.abra'))
        assert len(after) == before + 1, (before, after)
    finally:
        tty.close()
    fork, = [p for p in (config / 'sessions').glob('*/*.abra') if 'fork-' in p.name]
    fork_records = export(fork)
    fork_users = user_texts(fork_records)
    assert 'only in fork' in fork_users and 'only in original' not in fork_users, fork_users
    assert any(r['type'] == 'session_info' and r['data'] == 'forked chat' for r in fork_records), fork_records
    original = [p for p in (config / 'sessions').glob('*/*.abra') if p != fork]
    assert any('only in original' in user_texts(export(p)) for p in original)
    assert not any('only in fork' in user_texts(export(p)) for p in original)
    # ---- Markdown /export ----------------------------------------------
    fresh_workspace()
    before = set((config / 'sessions').glob('*/*.abra'))
    tty = Terminal([*base, '--standalone'], work)
    try:
        tty.expect(b'What would you like')
        prompt(tty, 'plain draft')
        tty.send(b'/export notes.md\r')
        plain = wait_file(work / 'notes.md')
        assert 'Exported Markdown to' in '\n'.join(tty.redraw(120, 32))
        assert plain.startswith('# '), plain
        assert '**User**\n\nplain draft' in plain, plain
        assert re.search(r'\*\*Assistant\*\*\n\n\*\*ANSWER_\d+\*\*', plain), plain
        assert 'Tool call' not in plain and 'Tool result' not in plain, plain
        tty.send(b'inspect notes\r')
        tty.expect(b'+ 1 read')
        tty.expect(b'Follow up')
        # The default destination is the session stem inside the working directory.
        created = [p for p in (config / 'sessions').glob('*/*.abra') if p not in before]
        assert len(created) == 1, created
        default = work / (created[0].stem + '.md')
        tty.send(b'/export\r')
        exported = wait_file(default)
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'Exported Markdown to' in rows, rows
        assert 'inspect notes' in exported and 'original note' not in exported, exported
        tty.send(b'/export --tools full.md\r')
        full = wait_file(work / 'full.md')
        assert '> Tool call `read`' in full, full
        assert '> Tool result `read-note`' in full, full
        assert '```json\n{"path":"notes.txt"}' in full, full
        assert 'original note' in full, full
        quit(tty)
    finally:
        tty.close()

    # Export and fork behave when there is no saved project history.
    tty = Terminal([*base, '--no-session', '--standalone'], work)
    try:
        tty.expect(b'What would you like')
        prompt(tty, 'ephemeral note')
        tty.send(b'/fork\r')
        tty.expect(b'Fork needs')
        tty.expect(b'project history')
        tty.send(b'/export ephemeral.md\r')
        text = wait_file(work / 'ephemeral.md')
        assert '**User**\n\nephemeral note' in text, text
        quit(tty)
    finally:
        tty.close()

    # ---- /resume across projects ---------------------------------------
    fresh_workspace()
    run('-p', 'other project question', cwd=other)
    tty = Terminal([*base, '--standalone'], work)
    try:
        tty.expect(b'What would you like')
        tty.send(b'/resume all\r')
        tty.expect(b'Resume conversation (all projects)')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'other project question' in rows and 'other' in rows, rows
        tty.send(b'other project\r')
        tty.expect(b'other project question')
        tty.expect(b'Follow up')
        tty.send(b'!pwd\r')
        tty.expect(str(other).encode())
        prompt(tty, 'crossed project')
        quit(tty)
    finally:
        tty.close()
    run('--continue', '-p', 'stays in other', cwd=other)
    assert [m['content'] for m in srv.turns[-1] if m['role'] == 'user'] == [
        'other project question', 'crossed project', 'stays in other'], srv.turns[-1]

    # ---- restored tabs and stashed drafts ------------------------------
    fresh_workspace()
    tty = Terminal([*base, '--standalone'], work)
    try:
        tty.expect(b'What would you like')
        prompt(tty, 'persist one')
        tty.send(b'\x14')  # Ctrl+T: second tab
        tty.expect(b'What would you like')
        prompt(tty, 'persist two')
        tty.send(b'unsent draft')
        tty.expect(b'unsent draft')
        tty.send(b'\x1b1')  # Alt+1: stash the draft with the tab
        tty.expect(b'Follow up')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'persist one' in rows and 'unsent draft' not in rows, rows
        quit(tty)
    finally:
        tty.close()
    workspace = list((config / 'tabs').glob('*.json'))
    assert len(workspace) == 1, workspace
    tty = Terminal([*base, '--standalone'], work)
    try:
        tty.expect(b'Follow up')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'persist one' in rows and 'persist two' in rows, rows
        assert 'unsent draft' not in rows, rows
        tty.send(b'\x1b2')
        tty.expect(b'unsent draft')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'persist two' in rows, rows
        answer = len(srv.turns) + 1
        tty.send(b'\r')
        tty.expect(f'ANSWER_{answer}'.encode())
        assert srv.turns[-1][0]['content'] == 'persist two', srv.turns[-1]
        assert srv.turns[-1][-1]['content'] == 'unsent draft', srv.turns[-1]
        quit(tty)
    finally:
        tty.close()
    # Another process still owns the active journal while the TUI runs.
    tty = Terminal([*base, '--continue'], work)
    try:
        tty.expect(b'Follow up')
        assert 'in use' in run('--continue', '-p', 'locked', success=False).stderr
        quit(tty)
    finally:
        tty.close()
    # Shared forks and edited branches never move the original client's head.
    tty = Terminal(base, work)
    try:
        tty.expect(b'What would you like')
        prompt(tty, 'shared baseline')
        tty.send(b'/fork independent\r')
        tty.expect(b'independent')
        prompt(tty, 'fork followup')
        assert srv.turns[-1][0]['content'].endswith('shared baseline'), srv.turns[-1]
        tty.send(b'/tree 2\r')
        tty.expect(b'Branch')
        tty.expect(b'fork followup')
        prompt(tty, ' edited')
        assert srv.turns[-1][-1]['content'] == 'fork followup edited', srv.turns[-1]
        tty.send(b'/tab close\r')
        tty.expect(b'independent')
        tty.send(b'\x1b[116;6u')
        tty.expect(b'fork followup edited')
        tty.send(b'\x1b1')
        tty.expect(b'shared baseline')
        prompt(tty, 'original followup')
        assert 'fork followup' not in str(srv.turns[-1])
        quit(tty)
    finally:
        tty.close()
    # Another project keeps its own workspace.
    tty = Terminal([*base, '--standalone'], other)
    try:
        tty.expect(b'What would you like')
        rows = '\n'.join(tty.redraw(120, 32))
        assert 'persist two' not in rows, rows
        quit(tty)
    finally:
        tty.close()


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(('127.0.0.1', 0), Provider) as server:
        server.turns = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(cmd, Path(tmp), server)
        finally:
            server.shutdown()
    print('PASS branches, forks, export, cross-project resume, tab restore:', *cmd)
