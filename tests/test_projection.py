"""Compare two rendering policies over identical recorded observations."""
import http.server
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
import time
from test_server import api
from test_steering import Terminal


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        self.server.sizes.append(len(raw))
        msgs = json.loads(raw)['messages']
        self.server.messages = msgs
        if any(m['role'] == 'user' and m['content'] == 'next' for m in msgs):
            self.server.follow_up.set()
        last = msgs[-1]
        if last['role'] == 'user':
            call = dict(index=0, id=f'read-{len(self.server.sizes)}', type='function',
                        function=dict(name='read', arguments=json.dumps(dict(path='fixture.py'))))
            delta, reason = dict(tool_calls=[call]), 'tool_calls'
        else:
            delta, reason = dict(content='Checked.'), 'stop'
        chunk = dict(choices=[dict(delta=delta, finish_reason=reason)])
        if self.server.replay is not None:
            self.server.replay.append(hashlib.sha256(raw).digest())
            chunk['usage'] = dict(prompt_tokens=len(raw) // (2 + len(self.server.sizes) % 3),
                                  completion_tokens=3, prompt_cache_hit_tokens=123)
        body = ('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def calibrated_replay(req, mock):
    # Seed a canonical exchange so there are no transient workspace/plugin
    # overlays. Compare complete requests across repeated sweeps and restarts.
    expected = None
    for cold in (False, True):
        init = dict(contextWindow=12000, messages=[dict(role='user', content='Keep the DB intact'),
                                                   dict(role='assistant', content='Understood.')])
        path = 'sessions/' + req('sessions', init, status=201)['id']
        mock.replay, mock.sizes = [], []
        for turn in range(20):
            req(path + '/prompt', {'message': f'calibrate {turn}'})
            if turn in (6, 13):
                assert req(path + '/compact', {})['boundary'] > 0
            if cold:
                req(path, {'reload': True}, method='PATCH')
                assert req(path + '/context')['cacheRead'] == 123
            if expected:
                assert mock.replay == expected[:len(mock.replay)], (turn, mock.sizes[-2:])
        assert len(mock.replay) == 40
        expected = mock.replay
    mock.replay = None


def exercise(cmd, root, mock):
    rng = random.Random(42)
    (root / 'fixture.py').write_text(''.join(
        f'ITEM_{i:03d} = ("{rng.getrandbits(48):012x}", {i * 37}, "processor_{i % 8}")\n' for i in range(174)))
    args = ['--no-plugins', '--readonly', '--provider', 'openai', '--api-key', 'fixture',
            '--base-url', f'http://127.0.0.1:{mock.server_port}/v1']
    p = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'fixture', *args],
                         cwd=root, env=dict(HOME=str(root), PATH=os.environ['PATH']), stderr=subprocess.PIPE, text=True)
    try:
        url = p.stderr.readline().split()[-1]
        def req(*a, **kw):
            return api(url, 'fixture', *a, **kw)

        rounds = int(os.getenv('ABRA_REPLAY_TURNS', '64'))
        policy = []
        for window in (rounds * 10000 + 32000, 32000):
            path = 'sessions/' + req('sessions', {'contextWindow': window}, status=201)['id']
            mock.sizes = []
            for i in range(rounds):
                prompt = 'Never modify the database' if i == 0 else f'Check step {i+1}'
                reply = req(path + '/prompt', {'message': prompt})
                assert reply['text'] == 'Checked.' and reply['contextWindow'] == window
            assert len(mock.sizes) == rounds * 2
            canonical = req(path)['messages']
            assert len(canonical) == 4 * rounds
            assert len({m['content'] for m in canonical if m['role'] == 'tool'}) == 1
            assert 'Never modify the database' in mock.messages[1]['content']
            info = req(path + '/context')
            assert info['journalBytes'] == next(root.rglob(req(path + '/save', {})['id'])).stat().st_size
            policy.append((sum(mock.sizes), mock.sizes[-1], info['journalBytes']))
            if window == 32000 and rounds >= 16:
                assert info['folded'] and info['boundary'] > 0
                assert any(any(ref in (m.get('content') or '') for ref in ('[read session:3]', '[read session:2-3]')) for m in mock.messages)
                calls = [c['id'] for m in mock.messages for c in m.get('tool_calls', [])]
                assert calls == [m['tool_call_id'] for m in mock.messages if m['role'] == 'tool']
                assert policy[1][0] < policy[0][0] and info['journalBytes'] < sum(len(m.get('content') or '') for m in canonical) // 4
                ccards = [c for c in req(path).get('toolCards', []) if c.get('compaction')]
                assert ccards, 'Expected recorded compaction cards under 32k window'
                # Every compaction card must represent a real state change (no phantom rounding duplicates)
                # and preserve strictly increasing canonical message positions.
                keys = [(c.get('boundary'), c.get('folds'), c.get('mode')) for c in ccards]
                assert len(keys) == len(set(keys)), ccards
                msgs_pos = [c.get('message', 0) for c in ccards]
                assert all(pos >= 4 for pos in msgs_pos) and all(a < b for a, b in zip(msgs_pos, msgs_pos[1:])), ccards
        before_compact_cards = [c for c in req(path).get('toolCards', []) if c.get('compaction')]
        before = len(mock.sizes)
        compact = req(path + '/compact', {})
        assert compact['messages'] == len(canonical) and req(path)['messages'] == canonical
        assert len(mock.sizes) == before
        req(path, {'reload': True}, method='PATCH')
        recalled = req(path + '/tool', {'name': 'read', 'arguments': {'path': 'session:3'}})
        assert 'ITEM_120' in recalled['text']
        assert req(path + '/context')['boundary'] == compact['boundary']
        reloaded_cards = [c for c in req(path).get('toolCards', []) if c.get('compaction')]
        assert len(reloaded_cards) == len(before_compact_cards) + 1, (before_compact_cards, reloaded_cards)
        assert [c.get('message', 0) for c in reloaded_cards[:-1]] == [c.get('message', 0) for c in before_compact_cards], (before_compact_cards, reloaded_cards)
        assert reloaded_cards[-1].get('boundary') == compact['boundary'] and reloaded_cards[-1].get('message') == len(canonical), reloaded_cards[-1]
        req(path, {'reset': True}, method='PATCH')
        assert req(path + '/context')['boundary'] == 0
        assert req(path + '/tool', {'name': 'read', 'arguments': {'path': 'session:3'}})['isError']
        assert len(mock.sizes) == before
        # Reloading a compacted session and sending a follow-up turn within headroom must not emit a duplicate compaction.
        rpath = 'sessions/' + req('sessions', {'contextWindow': 32000}, status=201)['id']
        for i in range(8):
            req(rpath + '/prompt', {'message': f'reload-quiet {i}'})
        req(rpath, {'reload': True}, method='PATCH')
        pre_reload = [c for c in req(rpath).get('toolCards', []) if c.get('compaction')]
        assert len(pre_reload) == 1, pre_reload
        req(rpath + '/prompt', {'message': 'post-reload quiet follow-up'})
        post_reload = [c for c in req(rpath).get('toolCards', []) if c.get('compaction')]
        assert len(post_reload) == len(pre_reload), post_reload
        print(f'{rounds} turns (wire bytes, last request, journal bytes), full / folded: {policy}')
        calibrated_replay(req, mock)
    finally:
        p.terminate()
        p.wait(timeout=5)

    mock.follow_up.clear()
    tty = Terminal([*cmd, *args, '--context-window', '32000', 'fixture'], root)
    try:
        tty.expect(b'Checked.')
        tty.expect(b'Follow up')
        before = len(mock.sizes)
        tty.send(b'/compact\r')
        tty.expect(b'Context ~')
        tty.expect(b'/32000 tokens')
        tty.send(b'/context\r')
        tty.expect(b'Context ~')
        assert len(mock.sizes) == before
        tty.send(b'next\r')
        assert mock.follow_up.wait(5), tty.screen[-300:]
        assert mock.messages[1]['content'].endswith('fixture') and '[read session:3]' in mock.messages[3]['content'], ([(m['role'], (m.get('content') or '')[:40]) for m in mock.messages[:5]])
        tty.expect(b'Checked.')
    finally:
        tty.close()

    # Verify live SSE compaction event is emitted and persisted in session toolCards for replay
    with tempfile.TemporaryDirectory() as ctmp:
        croot = Path(ctmp)
        (croot / 'fixture.py').write_text((root / 'fixture.py').read_text())
        p2 = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'fixture', *args],
                              cwd=croot, env=dict(HOME=str(croot), PATH=os.environ['PATH']), stderr=subprocess.PIPE, text=True)
        try:
            url2 = p2.stderr.readline().split()[-1]
            cid = api(url2, 'fixture', 'sessions', {'title': 'CompactVis', 'contextWindow': 8000}, status=201)['id']
            cpath = 'sessions/' + cid
            saw_compaction = False
            for i in range(6):
                stream = api(url2, 'fixture', cpath + '/prompt', {'message': f'compact-vis {i}', 'stream': True}, stream=True)
                if 'event: compaction\n' in stream and '"savedTokens":' in stream:
                    saw_compaction = True
                    break
            assert saw_compaction, 'Expected live SSE event: compaction on pressure'
            sess_view = api(url2, 'fixture', cpath)
            assert any(c.get('compaction') for c in sess_view.get('toolCards', [])), sess_view.get('toolCards')
            # Verify live TUI displays compaction event from server SSE and preserves it on --continue replay
            tty2 = Terminal([*cmd, *args, '--context-window', '8000'], croot)
            try:
                tty2.expect(b'What would you like')
                saw_live_notice = False
                for i in range(6):
                    before_calls = len(mock.sizes)
                    tty2.screen = b''
                    tty2.send(f'live-compact {i}\r'.encode())
                    deadline = time.monotonic() + 8.0
                    while len(mock.sizes) < before_calls + 2 and time.monotonic() < deadline:
                        time.sleep(0.02)
                    tty2.expect(b'Follow up')
                    if b'Compacted context:' in tty2.screen:
                        saw_live_notice = True
                        break
                assert saw_live_notice, tty2.screen[-800:]
            finally:
                tty2.close()
            tty3 = Terminal([*cmd, *args, '--context-window', '8000', '--continue'], croot)
            try:
                tty3.expect(b'Compacted context:')
            finally:
                tty3.close()
        finally:
            p2.terminate()
            p2.wait(timeout=5)


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) as mock:
        mock.follow_up = threading.Event()
        mock.replay = None
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            exercise(cmd, Path(tmp), mock)
        finally:
            mock.shutdown()
    print('PASS semantic projection:', *cmd)
