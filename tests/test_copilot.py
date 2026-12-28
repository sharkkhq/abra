#!/usr/bin/env python3
"""Exercise OAuth handoff with a local CLI double. No external login or model calls."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request

from test_steering import Terminal
from test_server import api


PROPOSAL = 'Proposed migration:\n' + 'Keep the existing API compatible.\n' * 1100 + 'Finally remove the legacy adapter.'


def copilot():
    home = Path.home()
    assert not any(name in os.environ for name in ('COPILOT_GITHUB_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'))
    if sys.argv[1] == 'login':
        if (home / 'cancel').exists():
            return 1
        (home / 'login').write_text(' '.join(sys.argv[1:]))
        return 0
    assert sys.argv[1] == '--acp' and '--allow-all' not in sys.argv
    (home / 'discovery').touch()
    assert '--disable-builtin-mcps' in sys.argv
    assert '--context=long_context' in sys.argv or '--context=default' in sys.argv
    tier = 'long_context' if '--context=long_context' in sys.argv else 'default'
    context = dict(id='contextTier', currentValue=tier,
                   options=[dict(value='default', name='272K'), dict(value='long_context', name='1.1M')])

    def notify(update_type, **fields):
        update = dict(sessionUpdate=update_type, **fields)
        print(json.dumps(dict(jsonrpc='2.0', method='session/update', params=dict(sessionId='copilot-session', update=update))), flush=True)

    available, = [arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--available-tools=')]
    allowed, = [arg.split('=', 1)[1] for arg in sys.argv if arg.startswith('--allow-tool=')]
    assert available == allowed and available in ('abra', 'abra,task'), sys.argv
    native_task = available == 'abra,task'

    coordinator = None
    for line in sys.stdin:
        req = json.loads(line)
        method, params = req['method'], req['params']
        result = {}
        if method == 'initialize':
            result = dict(protocolVersion=1, agentCapabilities={})
        elif method == 'session/new':
            if not (home / 'login').exists():
                print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(code=-32000, message='Login required'))), flush=True)
                continue
            assert 'antigravity' not in params.get('_meta', {})
            servers = params['mcpServers']
            if servers:
                assert len(servers) == 1 and servers[0]['name'] == 'abra'
                server = servers[0]
                pipe = server['args'][server['args'].index('--activity-pipe') + 1]
                generation = int(server['env'][0]['value'])
                fault = (home / 'blocked').read_text() if (home / 'blocked').exists() else 'healthy'
                activity = open(pipe, 'w', buffering=1)

                def emit(event, gen=generation, pid=os.getpid()):
                    print(json.dumps(dict(bridge=event, generation=gen, pid=pid)), file=activity)

                print('{}', file=activity)
                if fault == 'live':
                    activity.close()
                    runner = json.loads(os.environ['ABRA_TEST_RUNNER'])
                    env = dict(os.environ, **{item['name']: item['value'] for item in server['env']})
                    coordinator = subprocess.Popen([*runner, *server['args']], env=env, stdin=subprocess.PIPE,
                                                   stdout=subprocess.PIPE, text=True)

                    def call(method, **params):
                        msg = dict(jsonrpc='2.0', id=1, method=method, params=params)
                        print(json.dumps(msg), file=coordinator.stdin, flush=True)
                        return json.loads(coordinator.stdout.readline())['result']

                    call('initialize')
                    catalog = {item['name'] for item in call('tools/list')['tools']}
                    assert 'mcp' in catalog and not {'mcp_status', 'mcp_reconnect'} & catalog
                elif fault == 'policy':
                    print('MCP blocked by organization policy: sensitive-detail', file=sys.stderr, flush=True)
                elif fault != 'lazy':
                    for step in ('started', 'initialized', 'catalog'):
                        if fault == '':
                            emit(step, generation - 1)
                        elif fault == 'partial' and step == 'catalog':
                            emit(step, pid=os.getpid() + 1)
                        else:
                            emit(step)
                    if fault == 'eof':
                        activity.close()
                    elif fault == 'closed':
                        emit('closed')
                if native_task:
                    assert '--subagents' in server['args'] and '--readonly' not in server['args']
            else:
                assert not native_task
            ids = ['auto', 'auto', 'seat-only-high', 'mai-code-2', 'disabled', 'bad\nmodel']
            models = [dict(modelId=m, _meta={'copilotEnablement': 'disabled' if m == 'disabled' else 'enabled'}) for m in ids]
            models[3]['_meta']['maxContextWindowTokens'] = 262144
            result = dict(sessionId='copilot-session', models=dict(availableModels=models),
                          configOptions=[dict(id='model', currentValue='auto')])
        elif method == 'session/set_config_option':
            key, value = params['configId'], params['value']
            if key == 'model':
                assert value in ('auto', 'mai-code-2', 'seat-only-high')
                if value == 'seat-only-high':
                    print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(code=-32602, message='Unavailable'))), flush=True)
                    continue
                options = [dict(id='model', currentValue=value)]
                if value == 'auto':
                    # Switching through other models resets the discovery tier.
                    options.append(dict(context, currentValue='default'))
                if value == 'mai-code-2':
                    options.append(dict(id='reasoning_effort', options=[dict(value=x) for x in ['low', 'high', 'max']]))
                result = dict(configOptions=options)
            elif key == 'reasoning_effort':
                assert (home / 'picked').read_text() == 'mai-code-2'
                (home / 'effort').write_text(value)
            else:
                assert key == 'mode' and value.endswith('#plan')
        elif method == 'session/set_model':
            (home / 'picked').write_text(params['modelId'])
            if params['modelId'] == 'auto':
                notify('config_option_update', configOptions=[dict(id='model', currentValue='auto'), context])
        elif method == 'session/prompt':
            prompt = next(p['text'] for p in reversed(params['prompt']) if p['type'] == 'text')
            answer = 'OK'
            if prompt.endswith('live coordinator'):
                assert not call('tools/call', name='mcp', arguments={'server': 'fixture', 'tool': 'echo'})['isError']
                answer = str(coordinator.pid)
            elif prompt.endswith('blocked bridge'):
                answer = 'No tools available'
            elif prompt.endswith('probe bridge'):
                answer = str(os.getpid())
            elif prompt.endswith('retry bridge'):
                assert 'No tools available' in prompt and prompt.count('blocked bridge') == 1
            elif prompt.endswith('draft migration'):
                answer = PROPOSAL
            elif prompt.endswith('implement that migration'):
                (home / 'cold-prompt').write_text(prompt)
            elif prompt.endswith('inspect image'):
                assert 'Abra-Title:' in prompt
                assert params['prompt'][-1] == dict(type='image', mimeType='image/png', data='iVBORw0KGgo=')
                notify('session_info_update', title='Screenshot layout')
            elif prompt.endswith('check Chai policy'):
                hybrid = 'hybrid' in server['args']
                assert ('use the chai tool first' in params['prompt'][0]['text']) == hybrid
                (home / 'policy').write_text(str(hybrid))
            elif prompt.endswith('buffered tools'):
                assert native_task
                # Execute tools for real, withholding all ACP tool events until
                # the client has received the shell preview via the other pipe.
                runner = json.loads(os.environ['ABRA_TEST_RUNNER'])
                with subprocess.Popen([*runner, *server['args']], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, text=True) as child:
                    def rpc(method, **params):
                        print(json.dumps(dict(jsonrpc='2.0', id=1, method=method, params=params)), file=child.stdin, flush=True)
                        return json.loads(child.stdout.readline())['result']

                    rpc('initialize')
                    notify('usage_update', used=34000)
                    assert 'fixture' in params['prompt'][0]['text']
                    assert any(t['name'] == 'mcp' for t in rpc('tools/list')['tools'])
                    assert not rpc('tools/call', name='mcp', arguments={'server': 'fixture', 'tool': 'echo'})['isError']
                    command = 'echo live-preview; while [ ! -e release ]; do sleep .05; done; exit 1'
                    result = rpc('tools/call', name='bash', arguments={'command': command, 'timeout': 4})
                    assert result['isError'] and (home / 'release').exists()
                    for i in range(2):
                        if i == 1:
                            notify('tool_call', title='abra-read', toolCallId='r1', status='in_progress')
                        assert not rpc('tools/call', name='read', arguments={'path': 'large'})['isError']
                    assert not rpc('tools/call', name='bash', arguments={'command': 'test -f absent'})['isError']
                    child.stdin.close()
                for id_, name in [('m', 'mcp'), ('b', 'bash'), ('r0', 'read'), ('r1', 'read')]:
                    if id_ != 'r1':
                        notify('tool_call', title='abra-' + name, toolCallId=id_, status='in_progress')
                    notify('tool_call_update', toolCallId=id_, status='completed', rawOutput='stale')
                notify('tool_call', title='other-tool', toolCallId='other', status='in_progress')
                notify('tool_call_update', toolCallId='other', status='completed', rawOutput='other')
                notify('tool_call', title='abra-write', toolCallId='denied', status='pending')
                notify('tool_call_update', toolCallId='denied', status='failed', rawOutput='denied')
                notify('agent_message_chunk', content=dict(type='text', text='O'))
                notify('tool_call', title='abra-bash', toolCallId='probe', status='in_progress')
                notify('tool_call_update', toolCallId='probe', status='completed', rawOutput='stale')
                answer = 'K'
            elif prompt.endswith('fix stale tabs'):
                notify('session_info_update', title='Initial placeholder')
                for part in ('Abra-Ti', 'tle: Refresh stale tabs\n'):
                    notify('agent_message_chunk', content=dict(type='text', text=part))
            elif prompt.endswith('repair composer'):
                notify('session_info_update', title='You are Abra')
            elif prompt.endswith('parallel workers'):
                assert native_task
                for worker in ('left', 'right'):
                    notify('tool_call', toolCallId=worker, title='Review', status='pending',
                           rawInput=dict(agent_type='general-purpose', description='Review', prompt='Check'))
                for worker in ('left', 'right', 'left'):
                    notify('agent_message_chunk', messageId=worker, content=dict(type='text', text='child ' + worker))
                notify('tool_call_update', toolCallId='left', status='completed', rawOutput='done')
                notify('tool_call_update', toolCallId='left', status='completed', rawOutput='done')
                notify('agent_message_chunk', messageId='right', content=dict(type='text', text='child tail'))
                notify('tool_call_update', toolCallId='right', status='failed', rawOutput='failed')
                notify('tool_call', toolCallId='bg', title='Monitor', status='pending',
                       rawInput=dict(agent_type='general-purpose', mode='background', prompt='Monitor'))
                notify('agent_message_chunk', messageId='parent', content=dict(type='text', text='Parent '))
                notify('tool_call_update', toolCallId='bg', status='completed', rawOutput='done')
            elif prompt.endswith('task flags'):
                assert native_task == (not prompt.endswith('no task flags'))
                assert ('Prefer native task' in params['prompt'][1]['text']) == native_task
                if native_task:
                    notify('tool_call', toolCallId='demo', title='Check code', kind='other', status='pending',
                           rawInput=dict(name='Demo', agent_type='general-purpose', description='Check code', prompt='Review'))
                    notify('tool_call_update', toolCallId='demo', status='completed', rawOutput={'content': 'done'},
                           content=[dict(type='content', content=dict(type='text', text='done'))])
            elif prompt.endswith('hello'):
                notify('session_info_update', title='Greeting tools')
                notify('usage_update', used=130543)
                notify('tool_call', toolCallId='a', title='abra-bash', rawInput={'command': 'printf hello'}, status='in_progress')
                notify('tool_call_update', toolCallId='a', status='completed', rawOutput='hello')
                notify('tool_call', toolCallId='b', title='abra-read', rawInput={'path': 'unknown'}, status='failed')
                notify('agent_message_chunk', content=dict(type='text', text='O'))
                notify('usage_update', used=130543)
                notify('agent_thought_chunk', content=dict(type='text', text='private'))
                answer = 'K'
            else:
                assert prompt.endswith('follow up'), prompt[-50:]
                if prompt == 'follow up':
                    # No usage_update: include the live tool output once. The
                    # progress snapshot and alternate content are duplicates.
                    text = 'x' * 36000
                    notify('tool_call', toolCallId='a', title='abra-read', status='in_progress')
                    notify('tool_call_update', toolCallId='a', status='in_progress', rawOutput=text)
                    notify('tool_call_update', toolCallId='a', status='completed', rawOutput=text,
                           content=[dict(content=dict(type='text', text=text))])
            notify('agent_message_chunk', content=dict(type='text', text=answer))
            result = dict(stopReason='end_turn', usage=dict(inputTokens=2499207, outputTokens=19823, cacheReadTokens=2370503))
        else:
            raise AssertionError(method)
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)
        if method == 'session/prompt' and fault == 'lazy':
            time.sleep(.05)
            for event in ('started', 'initialized', 'catalog'):
                emit(event)
    if coordinator:
        coordinator.stdin.close()
        coordinator.wait(timeout=5)
    return 0


def test(cmd, work):
    (work / 'copilot').symlink_to(Path(__file__).resolve())
    path = f'{work}:{os.environ["PATH"]}'
    env = dict(HOME=str(work), PATH=path, GH_TOKEN='unused-test-value', ABRA_TEST_RUNNER=json.dumps(cmd))
    config = work / '.abra' / 'providers.toml'

    def run(*args, ok=True):
        r = subprocess.run([*cmd, *args], cwd=work, env=env, capture_output=True, text=True, timeout=10)
        assert (r.returncode == 0) == ok, (r.returncode, r.stdout, r.stderr)
        return r.stdout

    run('copilot', 'status', ok=False)
    (work / 'cancel').touch()
    run('copilot', 'login', ok=False)
    assert not config.exists()
    (work / 'cancel').unlink()
    run('copilot', 'login', '--device-code')
    assert (work / 'login').read_text() == 'login --device-code'
    assert 'verified' in run('copilot', 'status')
    assert run('copilot', 'models').splitlines() == ['auto', 'seat-only-high', 'mai-code-2']
    saved = tomllib.loads(config.read_text())
    assert saved['active'] == 'github-copilot'
    entry, = saved['provider']
    assert entry['wire'] == 'copilot-oauth' and not entry.get('api_key') and not entry.get('api_key_env')
    assert 'seat-only-high' not in config.read_text()
    assert run('--readonly', '--model', 'github-copilot/seat-only-high', '-p', 'hello').strip() == 'OK'
    assert (work / 'picked').read_text() == 'seat-only-high'
    assert not (work / 'effort').exists()
    assert run('--model', 'github-copilot/mai-code-2#effort=high', '-p', 'hello').strip() == 'OK'
    assert (work / 'effort').read_text() == 'high'
    policy = config.with_name('settings.toml')
    policy.write_text('[code_mode]\nchai = true\ninsist = true\n')
    for flags in ([], ['--code-mode', 'off'], ['--readonly']):
        assert run(*flags, '--model', 'github-copilot/mai-code-2', '-p', 'check Chai policy').strip() == 'OK'
        assert (work / 'policy').read_text() == str(not flags)
    policy.unlink()
    # Copilot's native task tool may accompany abra only in writable subagent sessions.
    model = ['--model', 'github-copilot/auto']
    reply = run(*model, '--subagents', '-p', 'parallel workers').strip()
    assert reply == 'Parent OK', reply
    events = run(*model, '--subagents', '--mode', 'json', '-p', 'task flags')
    calls = [e for e in map(json.loads, events.splitlines()) if e.get('type') == 'tool_call']
    assert [(e['tool'], e['output']) for e in calls] == [('task', 'Check code')], calls
    for flags in ([], ['--no-subagents'], ['--subagents', '--readonly'], ['--readonly']):
        assert run(*flags, *model, '-p', 'no task flags').strip() == 'OK'
    for setting in ('readonly_default = true', 'max_parallel = 2', 'timeout_sec = 10', 'default_model = "other/model"'):
        policy.write_text(f'[subagents]\n{setting}\n')
        assert run('--subagents', *model, '-p', 'no task flags').strip() == 'OK'
    policy.unlink()
    run('copilot', 'login')
    assert (work / 'login').read_text() == 'login'
    cache = config.with_name('copilot-models')
    cached = ['auto\t0\t1100000', 'seat-only-high\t0', 'mai-code-2\t84\t262144']
    assert cache.read_text().splitlines() == cached
    assert cache.stat().st_mode & 0o077 == 0
    (work / 'discovery').unlink()
    for corrupt in (False, True):
        if corrupt:
            cache.write_bytes(b'invalid\x1b[0m\npartial')
        tty = Terminal([*cmd, '--no-plugins'], work, path=path)
        try:
            tty.expect(b'GitHub Copilot')
            tty.send(b'/model\r')
            tty.expect(b'\x1b[1m  GitHub Copilot')
            tty.expect(b'seat-only-high')
            assert (work / 'discovery').exists() == corrupt
            assert cache.read_text().splitlines() == cached
            models = tty.expect(b'Esc cancel')
            assert b'MAI Code 2' in models and b'max' not in models
            tty.send(b'auto\r')
            tty.expect(b'Switched model -> GitHub Copilot/Auto')
        finally:
            tty.close()
    cache.write_text('old-model\n')
    tty = Terminal([*cmd, '--no-plugins'], work, path=path)
    try:
        tty.expect(b'GitHub Copilot')
        tty.send(b'/copilot\r')
        tty.expect(b'Use existing sign-in')
        tty.send(b'\r')
        tty.expect(b'Select Model')
        tty.expect(b'\x1b[1m  GitHub Copilot')
        tty.expect(b'seat-only-high')
        assert 'old-model' not in cache.read_text()
        tty.send(b'mai-code-2\r')
        tty.expect('Select effort · MAI Code 2'.encode())
        levels = tty.expect(b'Esc cancel')
        assert b'max' in levels and b'medium' not in levels and b'xhigh' not in levels
        tty.send(b'max\r')
        tty.expect('Switched model -> GitHub Copilot/MAI Code 2 · max'.encode())
        tty.send(b'hello\r')
        tty.expect(b'OK')
        tty.expect(b'95% cached')
        rows = tty.redraw(112)
        assert rows[0].strip().startswith('Greeting tools'), rows
        assert rows[28].strip().endswith('╯') and not rows[29].strip(), rows
        assert '130.5k/262.1k tokens' in rows[30], rows
        assert '\x1b[0m\x1b[22;2m130.5k/262.1k tokens · 95% cached' in tty.redraw(112, raw=True)[30]
        assert any('+ 1 bash · 1 read · 1 failed' in row and 'unknown' not in row for row in rows), rows
        assert 'abra-' not in ''.join(rows)
        assert sum('copy · ' in row for row in rows) == 1, rows
        assert (work / 'picked').read_text() == 'mai-code-2' and (work / 'effort').read_text() == 'max'
        tty.send(b'/quit\r')
        assert tty.proc.wait(timeout=5) == 0
        tty.close()
        tty = Terminal([*cmd, '--no-plugins', '--continue'], work, path=path)
        tty.expect('MAI Code 2 · max'.encode())
        replay = '\n'.join(tty.redraw(112))
        summary = '+ 1 bash · 1 read · 1 failed'
        assert replay.count(summary) == 1 and replay.index(summary) < replay.index('OK'), replay
        assert replay.count('copy · ') == 1, replay
        tty.send(b'\x0f')
        tty.expect(b'printf hello')
        tty.expect(b'unknown')
        tty.send(b'/effort\r')
        tty.expect('Select effort · MAI Code 2'.encode())
        tty.send(b'\r')
        tty.expect('Switched model -> GitHub Copilot/MAI Code 2 · max'.encode())
        tty.send(b'/effort default\r')
        tty.expect(b'Switched model -> GitHub Copilot/MAI Code 2\x1b')
        tty.send(b'/acp neon\r')
        tty.expect('Switched model -> Google Antigravity ACP/Gemini 4 Neon · high'.encode())
        tty.send(b'/model\rmai-code-2\r')
        tty.expect('Select effort · MAI Code 2'.encode())
        tty.send(b'\r')
        tty.expect(b'Switched model -> GitHub Copilot/MAI Code 2\x1b')
    finally:
        tty.close()
    # An older seat cache has no capacity fields. Learn the live tier from
    # config_option_update, then keep aggregate billing out of replay.
    cache.write_text('\n'.join(['auto\t0', *cached[1:]]) + '\n')
    log = work / 'metrics.jsonl'
    log.touch()
    env['ABRA_METRICS_LOG'] = str(log)
    server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'local'],
                              env=env, cwd=work, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stderr.readline().strip().split()[-1]
        def request(path, *args, **kwargs):
            return api(url, 'local', path, *args, **kwargs)

        (work / 'large').write_text('z' * 30000)
        (work / 'server dir').mkdir()
        fixture = Path(__file__).with_name('test_mcp.py').resolve()
        mcp_config = config.with_name('mcp.toml')
        mcp_config.write_text(f'[servers.fixture]\ncommand = "python3"\ncwd = "{work}/server dir"\n'
                              f'args = ["{fixture}", "--server", "one argument", "", "a\\"b"]\n')
        session = 'sessions/' + request('sessions', dict(model='github-copilot/auto'), status=201)['id']
        req = urllib.request.Request(url + '/v1/' + session + '/prompt', b'{"message":"buffered tools"}',
                                     headers={'Authorization': 'Bearer local', 'Accept': 'text/event-stream', 'Content-Type': 'application/json'})
        events = []
        with urllib.request.urlopen(req, timeout=8) as res:
            for line in res:
                if line.startswith(b'data:'):
                    event = json.loads(line[5:])
                    events.append(event)
                    if event.get('activity') == 'output' and 'live-preview' in event['data']:
                        assert any(e.get('name') == 'bash' for e in events)
                        (work / 'release').touch()
        starts = [e for e in events if e.get('sessionUpdate') == 'tool_call']
        ends = [e for e in events if e.get('sessionUpdate') == 'tool_call_update']
        assert [e.get('name', e.get('title')) for e in starts] == ['mcp', 'bash', 'read', 'read', 'bash', 'other-tool', 'abra-write'], str(events)[:700]
        assert [e['toolCallId'] for e in starts] == [e['toolCallId'] for e in ends]
        assert len(set(e['toolCallId'] for e in starts)) == 7
        assert starts[0]['target'] == 'fixture.echo' and ends[0]['rawOutput'] == 'reply\n{}'
        assert ends[1]['wall_ms'] > 0 and ends[1]['status'] == 'failed' and 'live-preview' in ends[1]['rawOutput']
        assert all(len(e['rawOutput']) >= 30000 for e in ends[2:4])
        assert ends[4]['negative'] and ends[4]['status'] == 'completed' and '[exit 1 |' in ends[4]['rawOutput']
        assert ends[-1]['rawOutput'] == 'denied'
        assert events[-1]['ok'] and events[-1]['text'] == 'OK'
        saved = request(session)
        assert [card['name'] for card in saved['toolCards']] == ['mcp', 'bash', 'read', 'read', 'bash', 'other-tool', 'write']
        assert saved['toolCards'][4]['negative'] and not saved['toolCards'][4]['failed']
        assert [m['role'] for m in saved['messages']] == ['user', 'assistant']
        assert 'live-preview' not in str(saved['messages'])
        # A live coordinator owns a different registry from the HTTP worker.
        # Both inspection and reset must affect the one making the tool calls.
        (work / 'blocked').write_text('live')
        live = 'sessions/' + request('sessions', dict(model='github-copilot/auto'), status=201)['id']
        pid = request(live + '/prompt', {'message': 'live coordinator'})['text']
        report = request(live + '/mcp')['text']
        assert 'fixture: connected' in report and 'starts 1, reconnects 0' in report, report
        assert 'completed 1' in report and 'catalog size 0' not in report, report
        assert 'Unknown MCP server' in request(live + '/mcp/reconnect', {'server': 'absent'}, status=400)['error']
        # Expired requests cannot reset a busy coordinator after it resumes.
        os.kill(int(pid), signal.SIGSTOP)
        try:
            error = request(live + '/mcp/reconnect', {'server': 'fixture'}, status=400)['error']
            assert 'not retried' in error, error
        finally:
            os.kill(int(pid), signal.SIGCONT)
        report = request(live + '/mcp')['text']
        assert 'fixture: connected' in report and 'starts 1, reconnects 0' in report, report
        assert 'fixture reset' in request(live + '/mcp/reconnect', {'server': 'fixture'})['text']
        assert request(live + '/prompt', {'message': 'live coordinator'})['text'] == pid
        report = request(live + '/mcp')['text']
        assert 'starts 2, reconnects 1' in report and 'completed 2' in report, report
        (work / 'blocked').unlink()
        mcp_config.unlink()

        (work / 'blocked').touch()
        session = 'sessions/' + request('sessions', dict(model='github-copilot/auto'), status=201)['id']
        req = urllib.request.Request(url + '/v1/' + session + '/prompt', b'{"message":"blocked bridge"}',
                                     headers={'Authorization': 'Bearer local', 'Accept': 'text/event-stream', 'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as res:
            events = [json.loads(line[5:]) for line in res if line.startswith(b'data:')]
        assert sum(bool(e.get('copilotBridgeMissing')) for e in events) == 1, events
        assert events[-1]['ok'] and events[-1]['text'] == 'No tools available'
        (work / 'blocked').unlink()
        assert request(session + '/prompt', {'message': 'retry bridge'})['text'] == 'OK'
        assert len(request(session)['messages']) == 4

        for fault, state, retry in [('partial', 'catalog_missing', True), ('eof', 'disconnected', True),
                                    ('closed', 'disconnected', True), ('lazy', 'ready', False),
                                    ('policy', 'policy_denied', False)]:
            (work / 'blocked').write_text(fault)
            session = 'sessions/' + request('sessions', dict(model='github-copilot/auto'), status=201)['id']
            if fault == 'policy':
                req = urllib.request.Request(url + '/v1/' + session + '/prompt', b'{"message":"probe bridge"}',
                                             headers={'Authorization': 'Bearer local', 'Accept': 'text/event-stream', 'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=8) as res:
                    wire = res.read()
                    frames = [json.loads(line[5:]) for line in wire.splitlines() if line.startswith(b'data:')]
                warning, = [frame for frame in frames if frame.get('copilotBridgeMissing')]
                assert 'blocked by policy' in warning['bridgeWarning'] and 'sensitive-detail' not in str(frames)
                assert wire.index(b'event: warning') < wire.index(b'event: delta'), frames
                first = frames[-1]['text']
            else:
                first = request(session + '/prompt', {'message': 'probe bridge'})['text']
            (work / 'blocked').unlink()
            samples = [e for e in map(json.loads, log.read_text().splitlines()) if e.get('type') == 'acp_bridge']
            assert samples[-1]['state'] == state, (fault, samples[-1])
            assert 'sensitive-detail' not in str(samples)
            second = request(session + '/prompt', {'message': 'probe bridge'})['text']
            assert (first != second) == retry, (fault, first, second)
            assert len(request(session)['messages']) == 4

        # Copilot can replay a proposal larger than the generic ACP 32 KiB cap.
        session = 'sessions/' + request('sessions', dict(model='github-copilot/auto'), status=201)['id']
        reply = request(session + '/prompt', {'message': 'draft migration'})
        assert reply['text'] == PROPOSAL
        request(session, {'reload': True}, method='PATCH')
        followup = 'implement that migration'
        assert request(session + '/prompt', {'message': followup})['text'] == 'OK'
        cold = (work / 'cold-prompt').read_text()
        context, current = cold.split('\nCurrent request:\n')
        assert current == followup and len(cold.encode()) > 32768
        prior = json.loads(context.split('\n', 1)[1])
        assert prior[-1]['role'] == 'assistant' and prior[-1]['content'] == PROPOSAL

        for override in (0, 200000):
            opts = dict(model='github-copilot/auto', readOnly=bool(override))
            if override:
                opts['contextWindow'] = override
            session = 'sessions/' + request('sessions', opts, status=201)['id']
            reply = request(session + '/prompt', {'message': 'hello'})
            assert reply['contextWindow'] == (override or 1100000) and reply['contextUsed'] == 130543, reply
            info = request(session + '/context')
            assert info['advertisedWindow'] == (272000 if override else 1100000), info
            assert info['contextUsed'] == 130543 and info['in_tokens'] == 2499207 and info['cached_tokens'] == 2370503, info
            for turn in (2, 3):
                if turn == 3:
                    request(session, {'reload': True}, method='PATCH')
                reply = request(session + '/prompt', {'message': 'follow up'})
                assert reply['text'] == 'OK'
                if turn == 2:
                    assert 12000 < reply['contextUsed'] < 22000, reply
                else:
                    assert 0 < reply['contextUsed'] < 10000, reply
                assert request(session + '/context')['contextUsed'] == reply['contextUsed']
                assert reply['in_tokens'] == turn * 2499207 and reply['cached_tokens'] == turn * 2370503, reply

        tty = Terminal([*cmd, '--no-plugins', '--connect', url, '--token', 'local'], work, path=path)
        try:
            tty.expect(b'\x1b[?25h')
            tty.send(b'/model\r')
            tty.expect(b'Select Model')
            tty.send(b'github-copilot/mai-code-2\r')
            tty.expect('Select effort · MAI Code 2'.encode())
            tty.send(b'low\r')
            tty.expect('Switched model -> GitHub Copilot/MAI Code 2 · low'.encode())
            tty.send(b'hello\r')
            tty.expect(b'OK')
            assert (work / 'effort').read_text() == 'low'
            for prompt, title in [('fix stale tabs', 'Refresh stale tabs'), ('repair composer', 'New chat')]:
                tty.send(b'\x14')
                tty.expect(b'What would you like')
                tty.send(prompt.encode() + b'\r')
                output = tty.expect(b'OK')
                assert b'Abra-Title:' not in output and b'You are Abra' not in output, output[-400:]
                tty.expect(b'95% cached')
                rows = tty.redraw(112)
                assert title in rows[0] and 'Initial placeholder' not in rows[0] and prompt not in rows[0], rows
            (work / 'test.png').write_bytes(b'\x89PNG\r\n\x1a\n')
            tty.send(b'/attach test.png\r')
            tty.expect(b'[file: test.png')
            tty.send(b' inspect image\r')
            tty.expect(b'\x1b]0;Screenshot layout - Abra\x07')
        finally:
            tty.close()
    finally:
        server.terminate()
        server.wait(timeout=5)
    config.write_text('version = 1\nactive = "github-copilot"\n[[provider]]\nname = "github-copilot"\nwire = "github-copilot"\nbase_url = "https://api.githubcopilot.com"\ndefault_model = "existing"\n')
    run('copilot', 'login')
    saved = tomllib.loads(config.read_text())
    assert saved['active'] == 'copilot-oauth' and saved['provider'][0]['default_model'] == 'existing'


if __name__ == '__main__':
    if Path(sys.argv[0]).name == 'copilot':
        sys.exit(copilot())
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(command, Path(tmp))
    print('PASS Copilot OAuth and seat model routing:', *command)
