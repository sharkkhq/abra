#!/usr/bin/env python3
"""Exercise the real CLI protocol against a local stdio peer, without credentials."""
import json
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import urllib.request


def send(**fields):
    print(json.dumps(dict(jsonrpc='2.0', **fields)), flush=True)


def permission(sid, tool, allowed, server='abra', name='call_mcp_tool', raw=None):
    raw_input = dict(ServerName=server, ToolName=tool) if raw is None else raw
    call = dict(name=name, rawInput=raw_input)
    options = [dict(kind='allow_always', optionId='always'), dict(kind='allow_once', optionId='just-once')]
    send(id='"grant"', method='session/request_permission',
         params=dict(sessionId=sid, toolCall=call, options=options))
    response = json.loads(sys.stdin.readline())
    assert response['id'] == '"grant"'
    expected = dict(outcome='selected', optionId='just-once') if allowed else dict(outcome='cancelled')
    assert response['result']['outcome'] == expected, response


def terminals(sid, readonly):
    def request(method, **params):
        send(id='', method='terminal/' + method, params=dict(sessionId=sid, **params))
        reply = json.loads(sys.stdin.readline())
        assert reply['id'] == ''
        return reply

    reply = request('create', command='sh', args=['-c', 'printf "%s" "$VALUE"; exit 7'],
                    env=[dict(name='VALUE', value='first'), dict(name='VALUE', value='abcé!')],
                    outputByteLimit=3)
    if readonly:
        assert 'error' in reply
        return
    tid = reply['result']['terminalId']
    assert request('wait_for_exit', terminalId=tid)['result']['exitCode'] == 7
    out = request('output', terminalId=tid)['result']
    assert out['output'] == 'é!' and out['truncated'] and out['exitStatus']['exitCode'] == 7, out
    assert request('release', terminalId=tid)['result'] == {}
    assert 'error' in request('output', terminalId=tid)
    for cwd in ('', '.', str(Path.cwd() / 'missing')):
        assert 'error' in request('create', command='true', cwd=cwd)
    tid = request('create', command='sh', args=['-c', r"printf 'abc\377'"])['result']['terminalId']
    assert request('wait_for_exit', terminalId=tid)['result']['exitCode'] == 0
    assert 'error' in request('output', terminalId=tid)
    assert request('release', terminalId=tid)['result'] == {}
    for op in ('kill', 'release'):
        tid = request('create', command='/bin/sleep', args=['30'])['result']['terminalId']
        assert 'exitStatus' not in request('output', terminalId=tid)['result']
        for method in ['wait_for_exit', op]:
            send(id=method, method='terminal/' + method, params=dict(sessionId=sid, terminalId=tid))
        responses = [json.loads(sys.stdin.readline()) for _ in range(2)]
        replies = {r['id']: r['result'] for r in responses}
        assert replies['wait_for_exit']['signal'] and replies[op] == {}, replies


def mcp_replies(stdout, calls):
    replies = list(map(json.loads, stdout.splitlines()))
    by_id = {reply['id']: reply for reply in replies}
    assert len(replies) == len(by_id) == len(calls)
    return [by_id[str(i)] for i in range(len(calls))]


def recall_mcp(server, text):
    refs = sorted({int(x) for x in re.findall(r'\[read session:(\d+)\]', text)})
    if not refs:
        return
    runner = json.loads(os.environ.get('ABRA_TEST_MCP_RUNNER', '[]'))
    abra = os.environ.get('ABRA_TEST_ABRA')
    base = [*runner, abra] if runner and abra else [server['command']]
    calls = [('initialize', {'protocolVersion': '2025-06-18'})]
    calls += [('tools/call', {'name': 'read', 'arguments': {'path': f'session:{ref}'}}) for ref in refs]
    wire = ''.join(json.dumps(dict(jsonrpc='2.0', method=m, id=str(i), params=p)) + '\n'
                   for i, (m, p) in enumerate(calls))
    proc = subprocess.run([*base, *server['args']], env=os.environ.copy(), input=wire, text=True,
                          capture_output=True, timeout=10, check=True)
    replies = mcp_replies(proc.stdout, calls)
    results = {str(ref): replies[i + 1]['result'] for i, ref in enumerate(refs)}
    with open(os.environ['ABRA_TEST_MCP_RESULTS'], 'a') as f:
        print(json.dumps({'refs': refs, 'results': results}), file=f)


def peer():
    assert '--dangerously-skip-permissions' not in sys.argv
    assert '--include-default-customizations=false' in sys.argv
    sid = str(os.getpid())
    mcp_server = None
    guidance = ''
    native_guidance = False
    for line in sys.stdin:
        req = json.loads(line)
        method, params = req['method'], req['params']
        result = {}
        if method == 'initialize':
            reverse = bool(params['clientCapabilities'].get('fs'))
            result = {'protocolVersion': 1, 'agentCapabilities': {}}
        elif method == 'session/new':
            if not params['mcpServers']:
                send(id=req['id'], result={'sessionId': sid})
                continue
            server, = params['mcpServers']
            mcp_server = server
            assert server['name'] == 'abra' and server['args'][0] == 'mcp'
            assert server['args'][1:3] == ['--cwd', params['cwd']]
            assert server['env'] == [] and 'abra MCP' in params['_meta']['antigravity']['systemPrompt']['append']
            readonly = '--readonly' in server['args']
            guidance = params['_meta']['antigravity']['systemPrompt']['append']
            native_guidance = 'invoke_subagent' in guidance
            if guidance.startswith('You are Abra,') and 'one tool call per response' not in guidance:
                assert ('MCP runs read, grep, fetch, search, bash and enabled subagents concurrently' in guidance) != readonly
                assert 'Adjacent bash' not in guidance
            if os.environ.get('ABRA_TEST_MCP_LOG'):
                recall = server['args'][server['args'].index('--recall') + 1] if '--recall' in server['args'] else None
                target = os.readlink(recall) if recall and os.path.exists(recall) else None
                with open(os.environ['ABRA_TEST_MCP_LOG'], 'a') as f:
                    print(json.dumps({'args': server['args'], 'command': server['command'], 'target': target}), file=f)
            if '--subagents' in server['args']:
                with open('inherited', 'a') as f:
                    print(server['args'][server['args'].index('--model') + 1], file=f)
            result = {'sessionId': sid}
        elif method == 'session/prompt':
            text = params['prompt'][-1]['text']
            if text.endswith('first A'):
                send(method='session/update', params=dict(sessionId=sid, update=dict(sessionUpdate='usage_update', used=100, size=333333)))
            if os.environ.get('ABRA_TEST_RECALL') and mcp_server is not None:
                recall_mcp(mcp_server, text)
            permission(sid, 'read', True)
            permission(sid, 'write', not readonly)
            permission(sid, 'bash', False, server='other')
            permission(sid, 'read', False, name='run_command')
            permission(sid, 'unknown', False)
            if text.endswith(('native on', 'native off', 'native restricted')):
                native = text.endswith('native on')
                assert native_guidance == native, guidance
                raw = dict(TypeName='self', Role='Code Reviewer', Prompt='Review src/agent.hydro')
                permission(sid, None, native, name='invoke_subagent', raw=raw)
                for model in ('inherit', 'flash', 'Gemini Hydrogen (Medium)'):
                    permission(sid, None, native, name='invoke_subagent', raw=dict(raw, Model=model))
                for override in (dict(Model='claude-opus-5-5'), dict(Workspace='branch'), dict(TypeName='other')):
                    permission(sid, None, False, name='invoke_subagent', raw=dict(raw, **override))
                permission(sid, None, False, name='define_subagent', raw=dict(Name='x', Description='x', SystemPrompt='x'))
                if text.endswith(('native on', 'native restricted')):
                    permission(sid, None, True, name='call_mcp_tool', raw=dict(
                        ServerName='abra', ToolName='subagent', Arguments=dict(tasks=[dict(prompt='x')])))
            if not reverse:
                send(id=101, method='terminal/create', params=dict(sessionId=sid, command='true'))
                assert 'error' in json.loads(sys.stdin.readline())
            if text.endswith('terminals'):
                assert reverse
                terminals(sid, readonly)
            if text.endswith('truncated'):
                send(id=req['id'], result=dict(stopReason='max_tokens'))
                continue
            if text.endswith('routine MCP error'):
                raw = dict(ServerName='abra', ToolName='bash', Arguments=dict(command='exit 2'))
                call = dict(sessionUpdate='tool_call', toolCallId='probe', name='call_mcp_tool',
                            rawInput=raw, status='in_progress')
                send(method='session/update', params=dict(sessionId=sid, update=call))
                runner = json.loads(os.environ['ABRA_TEST_MCP_RUNNER'])
                requests = [('initialize', {}), ('tools/call', dict(name='bash', arguments=raw['Arguments']))]
                wire = ''.join(json.dumps(dict(jsonrpc='2.0', method=m, id=str(i), params=p)) + '\n'
                               for i, (m, p) in enumerate(requests))
                proc = subprocess.run([*runner, *mcp_server['args']], input=wire, text=True,
                                      capture_output=True, timeout=8, check=True)
                assert mcp_replies(proc.stdout, requests)[1]['result']['isError']
                done = dict(sessionUpdate='tool_call_update', toolCallId='probe', status='failed', rawOutput='duplicate')
                send(method='session/update', params=dict(sessionId=sid, update=done))
            if text.endswith('quiet-turn'):
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', name='waiting-for-cancel', status='in_progress')))
                assert json.loads(sys.stdin.readline())['method'] == 'session/cancel'
                return
            if text.endswith('ignore-turn'):
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='agent_message_chunk', content=dict(type='text', text='UNFINISHED'))))
                assert json.loads(sys.stdin.readline())['method'] == 'session/cancel'
                time.sleep(30)
                return
            if text.endswith('hold-turn'):
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', name='waiting-for-queue', status='in_progress')))
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', toolCallId='sh', name='bash', status='in_progress', rawInput=dict(command='run tests'))))
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call_update', toolCallId='sh', status='in_progress', rawOutput='live ACP output')))
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', toolCallId='agent', name='invoke_subagent', status='in_progress')))
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call_update', toolCallId='agent', status='in_progress',
                    rawInput=dict(Role='Reviewer', Model='Gemini Neon', Prompt='Private assignment'))))
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', toolCallId='bg', source='mcp', name='subagent',
                    status='in_progress', background=True)))
                deadline = time.monotonic() + 6
                while not Path('correction-queued').exists():
                    assert time.monotonic() < deadline
                    time.sleep(.01)
                for call in ('sh', 'agent'):
                    assert not select.select([sys.stdin], [], [], .25)[0], f'cancelled during {call}'
                    send(method='session/update', params=dict(sessionId=sid, update=dict(
                        sessionUpdate='tool_call_update', toolCallId=call, status='completed')))
                cancel = json.loads(sys.stdin.readline())
                assert cancel['method'] == 'session/cancel' and cancel['params']['sessionId'] == sid
                permission(sid, 'write', False)
                send(id=req['id'], result=dict(stopReason='cancelled'))
                continue
            if text.endswith('events'):
                def update(kind, session=sid, **data):
                    send(method='session/update', params=dict(sessionId=session, update=dict(sessionUpdate=kind, **data)))
                update('agent_message_chunk', 'old', content=dict(type='text', text='stale'))
                update('agent_thought_chunk', content=dict(type='text', text='private'))
                update('usage_update', used=12, _meta={'antigravity': {'turnUsage': {'inputTokens': 7, 'outputTokens': 5}}})
                def wait_for(marker):
                    deadline = time.monotonic() + 6
                    while not Path(marker).exists():
                        assert time.monotonic() < deadline
                        time.sleep(.01)

                if text.endswith('usage-boundary events'):
                    update('agent_message_chunk', messageId='m1', content=dict(type='text', text='Waiting for workers.'))
                    update('usage_update', used=24, _meta={'antigravity': {'turnUsage': {'inputTokens': 12, 'outputTokens': 12}}})
                    wait_for('usage-footer-visible')
                    update('tool_call', name='schedule', rawInput=dict(prompt='poll'), toolCallId='sched1', status='completed', rawOutput='done')
                    update('agent_message_chunk', messageId='m2', content=dict(type='text', text='\n\nFollow-up after tools.'))
                    result = {'stopReason': 'end_turn'}
                    send(id=req['id'], result=result)
                    continue
                split = text.endswith(('split events', 'tail events'))
                identified = text.endswith('identified events')
                if identified:
                    update('agent_message_chunk', messageId='one', content=dict(type='text', text='**First'))
                if split:
                    update('agent_message_chunk', content=dict(type='text', text='Before tools.'))
                args = dict(ServerName='abra', ToolName='read', Arguments=dict(path='sample.txt'))
                update('tool_call', rawInput=args, toolCallId='r', status='in_progress')
                update('tool_call', name='grep', rawInput=dict(pattern='example', path='src'), toolCallId='g', status='in_progress')
                if split:
                    update('agent_message_chunk', content=dict(type='text', text=' **uninter'))
                update('tool_call_update', toolCallId='g', status='completed', content=[dict(content=dict(type='text', text='matched line'))])
                if text.endswith('tail events'):
                    wait_for('first-visible')
                if identified:
                    update('agent_message_chunk', messageId='one', content=dict(type='text', text=' reply**'))
                    update('agent_message_chunk', messageId='two', content=dict(type='text', text='Next: '))
                if split:
                    update('agent_message_chunk', content=dict(type='text', text='rupted**\n```py\nprint('))
                update('tool_call_update', toolCallId='r', status='completed', rawOutput='result')
                if text.endswith('tail events'):
                    wait_for('both-visible')
                if split:
                    ending = '\n' if text.endswith('tail events') else '\n\n'
                    update('agent_message_chunk', content=dict(type='text', text='42)\n\nsecond_line\n```' + ending))
            with open('requests', 'a') as f:
                print(json.dumps([sid, text]), file=f)
            recall_turn = re.search(r'recall-([A-Za-z0-9_]+)-(\d+)\s*$', text)
            if recall_turn:
                tag, num = recall_turn.group(1), int(recall_turn.group(2))
                answer = (f'summary {tag} {num}\nFOLDED_SOURCE_{tag}_{num}\n' + ('detail line\n' * 180))
            else:
                answer = 'SECOND_ANSWER' if text.rsplit('\nCurrent request:\n', 1)[-1] == 'queued correction' else 'ack'
            send(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text=answer))))
            result = {'stopReason': 'end_turn'}
        elif method == 'session/set_model':
            with open('models', 'a') as f:
                print(params['modelId'], file=f)
        else:
            assert method == 'session/set_config_option', method
            if params['configId'] == 'thought_level':
                with open('efforts', 'a') as f:
                    print(params['value'], file=f)
        send(id=req['id'], result=result)


def native_tools(cmd, work, env):
    (work / 'sample.txt').write_text('example\nexclude\nlast line\n')
    (work / 'binary').write_bytes(b'\xff')
    for flags in [[], ['--readonly'], ['--subagents', '--code-mode', 'hybrid']]:
        calls = [('initialize', {'protocolVersion': '2025-06-18'}), ('tools/list', {}),
                 ('tools/call', dict(name='read', arguments=dict(path='sample.txt'))),
                 ('tools/call', dict(name='write', arguments=dict(path='output', content='done')))]
        calls += [('tools/call', dict(name='read', arguments=dict(path='binary')))] + [calls[2]] * 5
        calls.append(('tools/call', dict(name='read', arguments=dict(path='skill:abra/plugins'))))
        calls.append(('tools/call', dict(name='read', arguments=dict(limit=1, ranges=[
            dict(path='sample.txt', offset=3, limit=1), dict(path='sample.txt'), dict(path='binary')]))))
        calls += [('tools/call', dict(name='fetch', arguments=dict(url='http://127.0.0.1/'))),
                  ('tools/call', dict(name='search', arguments=dict(query='')))]
        wire = ''.join(json.dumps(dict(jsonrpc='2.0', method=m, id=str(i), params=p)) + '\n'
                       for i, (m, p) in enumerate(calls))
        result = subprocess.run([*cmd, 'mcp', *flags], cwd=work, env=env, input=wire,
                                text=True, capture_output=True, timeout=10, check=True)
        init, listing, read, write, binary, *repeated, skill, batch, fetch, search = mcp_replies(result.stdout, calls)
        if '--readonly' in flags:
            assert 'error' in fetch and 'error' in search
        else:
            assert fetch['result']['isError'] and search['result']['isError']
        schema = next(t['inputSchema'] for t in listing['result']['tools'] if t['name'] == 'read')
        assert 'ranges' in schema['properties']
        text = batch['result']['content'][0]['text']
        assert text.index('[lines 3-3 of 3]\nlast line') < text.index('[lines 1-1 of 3]\nexample') and 'exclude' not in text and 'binary' in text, text
        assert 'abra.store.set(plugin_id, data)' in skill['result']['content'][0]['text']
        assert binary['result']['isError'] and len(repeated) == 5
        assert all(not r['result']['isError'] for r in repeated)
        assert init['id'] == '0' and init['result']['protocolVersion'] == '2025-06-18'
        names = {t['name'] for t in listing['result']['tools'] if 'inputSchema' in t}
        assert '[lines 1-3 of 3]\nexample' in read['result']['content'][0]['text']
        if '--readonly' in flags:
            assert names == {'read', 'grep'} and 'error' in write and not (work / 'output').exists()
        else:
            optional = {'chai', 'subagent'} if flags else set()
            assert names == {'read', 'write', 'edit', 'grep', 'bash', 'fetch', 'search'} | optional
            assert not write['result']['isError'] and (work / 'output').read_text() == 'done'
            (work / 'output').unlink()


def history(cmd, work, env):
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local-test',
                             '--provider', 'acp', '--no-plugins'], cwd=work, env=env,
                            stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().strip().split()[-1] + '/v1/sessions'

        def post(suffix='', method='POST', **fields):
            req = urllib.request.Request(url + suffix, json.dumps(fields).encode(),
                                         {'Authorization': 'Bearer local-test',
                                          'Content-Type': 'application/json'}, method=method)
            with urllib.request.urlopen(req, timeout=10) as response:
                return json.load(response)

        a, b = post()['id'], post(model='acp/gemini-4-hydrogen-high')['id']
        for owner, text in [(a, 'first A'), (a, 'second A'), (b, 'first B'), (a, 'third A')]:
            reply = post(f'/{owner}/prompt', message=text)
            assert reply['text'] == 'ack'
            if owner == a:
                assert reply['contextWindow'] == 333333, reply
        # A crash at any boundary before the answer sync must leave START open.
        wire = next(work.rglob(a + '.abra')).read_bytes()
        offset, records = 64, []
        while offset < len(wire):
            kind, flags, size = struct.unpack_from('<4xBxH20xI', wire, offset)
            if kind in (3, 10):
                records.append((kind, flags))
            offset += 40 + size
        # DIRECT_START, assistant, DIRECT_END, then display-only RESPONSE_META.
        assert records == [(10, 8), (3, 0), (10, 16), (10, 64)] * 3, records
        turns = [json.loads(s) for s in (work / 'requests').read_text().splitlines()]
        assert turns[0][0] == turns[1][0] and turns[1][1] == 'second A', turns
        assert turns[1][0] != turns[2][0] and 'first A' not in turns[2][1], turns
        # Alternating clients keep separate warm ACP sessions. Explicit
        # reconfiguration retires a worker and replays only its own history.
        assert turns[3] == [turns[0][0], 'third A'], turns
        post(f'/{a}', method='PATCH', model='acp/gemini-4-neon-high')
        post(f'/{a}/prompt', message='fourth A')
        turns = [json.loads(s) for s in (work / 'requests').read_text().splitlines()]
        restored = turns[4][1]
        assert turns[4][0] != turns[0][0] and 'first B' not in restored, turns
        context, current = restored.split('\nCurrent request:\n')
        prior = json.loads(context.split('\n', 1)[1])
        assert current == 'fourth A' and prior[0]['content'].endswith('first A')
        assert [m['content'] for m in prior[1:]] == ['ack', 'second A', 'ack', 'third A', 'ack']
        models = (work / 'models').read_text().splitlines()
        assert models == ['gemini-4-neon', 'gemini-4-hydrogen', 'gemini-4-neon'], models
        post(f'/{a}', method='PATCH', reset=True)
        post(f'/{a}/prompt', message='after pivot')
        fresh = json.loads((work / 'requests').read_text().splitlines()[-1])
        assert fresh[0] != turns[-1][0] and 'first A' not in fresh[1]
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def recall_acp(cmd, work, env):
    """Folded ACP views read their source through the real native MCP process."""
    root = work / 'recall'
    root.mkdir()
    (root / '.git').mkdir()
    renv = dict(env, ABRA_TEST_RECALL='1',
                ABRA_TEST_MCP_LOG=str(root / 'mcp_configs'),
                ABRA_TEST_MCP_RESULTS=str(root / 'mcp_results'),
                ABRA_TEST_MCP_RUNNER=json.dumps(cmd[:-1]),
                ABRA_TEST_ABRA=cmd[-1])
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'recall-test',
                             '--provider', 'acp', '--no-plugins'], cwd=root, env=renv,
                            stderr=subprocess.PIPE, text=True)
    try:
        base = proc.stderr.readline().strip().split()[-1] + '/v1/sessions'
        headers = {'Authorization': 'Bearer recall-test', 'Content-Type': 'application/json'}

        def call(suffix='', method='POST', **fields):
            data = None if method == 'GET' else json.dumps(fields).encode()
            req = urllib.request.Request(base + suffix, data, headers, method=method)
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.load(response)

        def entries(path):
            return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

        def check_recall(rows, tag):
            matched = False
            for row in rows:
                for ref, result in row['results'].items():
                    assert not result['isError'], (tag, ref, result)
                    text = result['content'][0]['text']
                    ordinal = int(ref)
                    if ordinal % 2 == 0:
                        assert '[assistant]' in text and f'FOLDED_SOURCE_{tag}_{ordinal // 2}' in text, (tag, ref, text[:200])
                        matched = True
            assert matched, (tag, rows)

        def send_turn(sid, tag, n):
            reply = call(f'/{sid}/prompt', message=f'recall-{tag}-{n}')
            assert reply['text'].startswith(f'summary {tag} {n}'), reply['text'][:120]
            return call(f'/{sid}/context', method='GET')

        def drive_to_fold(sid, tag, start=1, until=None):
            for n in range(start, start + 16):
                ctx = send_turn(sid, tag, n)
                if until is None:
                    if ctx['boundary'] > 0:
                        return ctx, n
                elif until(ctx):
                    return ctx, n
            raise AssertionError(('fold did not begin', tag))

        configs = root / 'mcp_configs'
        results = root / 'mcp_results'

        # Durable session: first fold creates recall, a further fold advances it.
        c0, r0 = len(entries(configs)), len(entries(results))
        durable = call('', contextWindow=6000)['id']
        ctx, last = drive_to_fold(durable, 'dur')
        first_boundary = ctx['boundary']
        durable_configs = entries(configs)[c0:]
        assert durable_configs and '--recall' not in durable_configs[0]['args'], durable_configs[0]
        folded_configs = [c for c in durable_configs if '--recall' in c['args']]
        assert folded_configs
        old_path = None
        for cfg in folded_configs:
            path = cfg['args'][cfg['args'].index('--recall') + 1]
            assert re.fullmatch(r'/proc/\d+/fd/\d+', path), path
            assert cfg['target'] and 'memfd' in cfg['target'], cfg
            assert 'FOLDED_SOURCE' not in json.dumps(cfg['args'])
            old_path = path
        check_recall(entries(results)[r0:], 'dur')

        r1 = len(entries(results))
        further_ctx, last = drive_to_fold(durable, 'dur', last + 1, lambda c: c['boundary'] > first_boundary)
        further_results = entries(results)[r1:]
        check_recall(further_results, 'dur')
        assert any(int(ref) > first_boundary for row in further_results for ref in row['results'])

        # Replacement/reset drops the old snapshot and folds only the new branch.
        c1, r2 = len(entries(configs)), len(entries(results))
        call(f'/{durable}', method='PATCH', reset=True)
        dead_end = time.monotonic() + 5
        while old_path and os.path.exists(old_path) and time.monotonic() < dead_end:
            time.sleep(0.05)
        assert old_path and not os.path.exists(old_path), old_path
        drive_to_fold(durable, 'new')
        replacement_results = entries(results)[r2:]
        check_recall(replacement_results, 'new')
        assert 'FOLDED_SOURCE_dur_' not in json.dumps(replacement_results)
        assert any('--recall' in c['args'] for c in entries(configs)[c1:])

        # Ephemeral session uses the same in-memory source with no journal.
        c2, r3 = len(entries(configs)), len(entries(results))
        ephemeral = call('', contextWindow=6000, ephemeral=True)['id']
        drive_to_fold(ephemeral, 'eph')
        eph_configs = entries(configs)[c2:]
        assert eph_configs and '--recall' not in eph_configs[0]['args']
        assert any('--recall' in c['args'] for c in eph_configs)
        check_recall(entries(results)[r3:], 'eph')
        journals = root / '.abra' / 'sessions'
        if journals.exists():
            assert all(b'FOLDED_SOURCE_eph_' not in f.read_bytes() for f in journals.rglob('*.abra'))
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def interactive(cmd, work, env):
    """Exercise Esc without text deltas, then pivot a saved conversation and reopen it."""
    args = [*cmd, '--provider', 'acp', '--session', 'saved.abra']
    master, slave = os.openpty()
    termios.tcsetwinsize(slave, (32, 110))
    proc = subprocess.Popen(args, cwd=work, env=env, stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)

    def expect(marker):
        seen = bytearray()
        deadline = time.monotonic() + 8
        while marker not in seen:
            assert select.select([master], [], [], max(0, deadline - time.monotonic()))[0], (marker, seen[-300:])
            seen.extend(os.read(master, 32768))
        return seen

    try:
        expect(b'Gemini 4 Neon')
        os.write(master, b'/model\rhydrogen\rlow\r')
        expect('Switched model -> Google Antigravity ACP/Gemini 4 Hydrogen · low'.encode())
        os.write(master, b'tail events\r')
        live = expect(b'+ 1 grep')
        (work / 'first-visible').touch()
        live += expect('+ 1 grep · 1 read'.encode())
        os.write(master, b'\x0f')
        live += expect(b'matched line')
        os.write(master, b'\x0f')
        expect('+ 1 grep · 1 read'.encode())
        (work / 'both-visible').touch()
        live += expect(b'ack')
        for marker in (b'uninterrupted', b'print(42)', '╰──'.encode()):
            assert marker in live, (marker, live[-1200:])
        os.write(master, b'hold-turn\r')
        expect(b'waiting-for-queue')
        expect(b'1 shell')
        expect(b'1 subagent')
        os.write(master, b'\x07')
        expect('Reviewer · Gemini Neon'.encode())
        os.write(master, b'\r')
        expect(b'live ACP output')
        os.write(master, b'\x1b[27u')
        expect(b'^G view')
        os.write(master, b'queued correction\r')
        expect(b'queued 1')
        (work / 'correction-queued').touch()
        expect(b'SECOND_ANSWER')
        expect(b'\x1b[?25h')
        assert (work / 'models').read_text().splitlines()[-1] == 'gemini-4-hydrogen'
        assert (work / 'efforts').read_text().splitlines()[-1] == 'low'
        assert (work / 'inherited').read_text().splitlines()[-1] == 'acp/gemini-4-hydrogen-low'
        os.write(master, b'ignore-turn\r')
        expect(b'UNFINISHED')
        os.write(master, b'recover here\r')
        expect(b'ack')
        replay = json.loads((work / 'requests').read_text().splitlines()[-1])[1]
        assert 'UNFINISHED' in replay and replay.endswith('recover here'), replay
        os.write(master, b'quiet-turn\r')
        expect(b'waiting-for-cancel')
        os.write(master, b'\x1b')
        expect(b'[aborted]')
        os.write(master, b'/pivot\r')
        expect(b'Pivoted cleanly')
        os.write(master, b'/quit\r')
        assert proc.wait(timeout=5) == 0
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        os.close(master)
    subprocess.run([*args, '-p', 'reopen'], cwd=work, env=env, capture_output=True, timeout=10, check=True)
    last = json.loads((work / 'requests').read_text().splitlines()[-1])[1]
    assert last.endswith('reopen') and 'quiet-turn' not in last


def native_delegation(cmd, work, env):
    settings = work / '.abra' / 'settings.toml'
    settings.parent.mkdir(parents=True, exist_ok=True)
    model = ['--model', 'acp/gemini-4-neon-high']

    def run(prompt, *flags):
        r = subprocess.run([*cmd, *flags, *model, '-p', prompt], cwd=work, env=env,
                           capture_output=True, text=True, timeout=10)
        assert r.returncode == 0 and r.stdout.strip() == 'ack', (prompt, flags, r.returncode, r.stdout, r.stderr)

    run('native on', '--subagents')
    run('native off')
    run('native off', '--no-subagents')
    run('native off', '--subagents', '--readonly')
    for setting in ('readonly_default = true', 'max_parallel = 2', 'timeout_sec = 10',
                    'default_model = "other/model"'):
        settings.write_text('[subagents]\n' + setting + '\n')
        try:
            run('native restricted', '--subagents')
        finally:
            settings.unlink()
    r = subprocess.run([*cmd, '--subagents', '--model', 'acp/claude-opus-5-5-high', '-p', 'native off'],
                       cwd=work, env=env, capture_output=True, text=True, timeout=10)
    assert r.returncode == 0 and r.stdout.strip() == 'ack', (r.returncode, r.stdout, r.stderr)


def handoff_acp(cmd, work, env):
    """Cold ACP handoff on a long (>32 KiB) session stays bounded, preserves Current request, and attaches recall."""
    root = work / 'handoff'
    root.mkdir()
    (root / '.git').mkdir()
    henv = dict(env,
                ABRA_TEST_LOG=str(root / 'requests'),
                ABRA_TEST_MCP_LOG=str(root / 'mcp_configs'),
                ABRA_TEST_MCP_RESULTS=str(root / 'mcp_results'),
                ABRA_TEST_MCP_RUNNER=json.dumps(cmd[:-1]),
                ABRA_TEST_ABRA=cmd[-1],
                ABRA_TEST_RECALL='1')
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'handoff-test',
                             '--provider', 'acp', '--no-plugins'], cwd=root, env=henv,
                            stderr=subprocess.PIPE, text=True)
    try:
        base = proc.stderr.readline().strip().split()[-1] + '/v1/sessions'
        headers = {'Authorization': 'Bearer handoff-test', 'Content-Type': 'application/json'}

        def call(suffix='', method='POST', **fields):
            data = None if method == 'GET' else json.dumps(fields).encode()
            req = urllib.request.Request(base + suffix, data, headers, method=method)
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.load(response)

        sid = call()['id']
        # Build >40 KiB of history in the warm ACP session.
        big = 'X' * 3600
        for i in range(12):
            reply = call(f'/{sid}/prompt', message=f'handoff-turn-{i} {big}')
            assert reply['text'] == 'ack', reply
        # Force a cold ACP handoff by switching model (retires warm worker).
        call(f'/{sid}', method='PATCH', model='acp/gemini-4-hydrogen-high')
        final_msg = 'LATEST_USER_REQUEST_MUST_NOT_BE_TRUNCATED'
        reply = call(f'/{sid}/prompt', message=final_msg)
        assert reply['text'] == 'ack', reply

        turns = [json.loads(s) for s in (root / 'requests').read_text().splitlines()]
        handoff_text = turns[-1][1]
        assert len(handoff_text.encode()) <= 32768, f'handoff exceeded 32 KiB: {len(handoff_text.encode())}'
        ctx, cur = handoff_text.split('\nCurrent request:\n')
        assert cur == final_msg, cur
        prior = json.loads(ctx.split('\n', 1)[1])
        assert any('session:' in m.get('content', '') for m in prior), prior

        # Verify --recall was attached to the cold-handoff ACP session and stays readable.
        configs = [json.loads(s) for s in (root / 'mcp_configs').read_text().splitlines()]
        assert '--recall' in configs[-1]['args'], configs[-1]
        # Next warm turn must keep the recall fd alive (sync_acp_client must not clear it).
        reply2 = call(f'/{sid}/prompt', message='warm-after-handoff')
        assert reply2['text'] == 'ack', reply2
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def main():
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        env = dict(PATH=os.environ['PATH'], HOME=tmp, ABRA_ACP_CMD=str(Path(__file__).resolve()))
        native_tools(cmd, work, env)
        history(cmd, work, env)
        native_delegation(cmd, work, env)
        recall_acp(cmd, work, env)
        handoff_acp(cmd, work, env)
        interactive(cmd, work, env)
        stream = subprocess.run([*cmd, '--mode', 'json', '--provider', 'acp', '-p', 'events'], cwd=work,
                                env=env, timeout=10, check=True, capture_output=True, text=True)
        assert 'private' not in stream.stdout and 'stale' not in stream.stdout
        records = list(map(json.loads, stream.stdout.splitlines()))
        events = {e['type']: e for e in records}
        assert [(e['tool'], e['output']) for e in records if e['type'] == 'tool_result'] == [('grep', 'matched line'), ('read', 'result')]
        assert events['tool_call']['tool'] == 'grep'
        assert 'usage_update' in events and events['assistant_message']['text'] == 'ack'
        identified = subprocess.run([*cmd, '--provider', 'acp', '-p', 'identified events'], cwd=work, env=env,
                                    timeout=10, check=True, capture_output=True)
        assert identified.stdout.strip() == b'**First reply**\n\nNext: ack', identified.stdout
        split = subprocess.run([*cmd, '--provider', 'acp', '-p', 'split events'], cwd=work, env=env,
                               timeout=10, check=True, capture_output=True)
        assert b'Before tools.\n\n **uninterrupted**' in split.stdout, split.stdout
        from test_steering import Terminal
        tty = Terminal([*cmd, '--no-plugins'], work)
        try:
            tty.expect(b'What would you like')
            tty.send(b'/resume\rsplit events\r')
            tty.expect(b'Before tools.')
            tty.expect(b'uninterrupted')
            tty.expect(b'print(42)')
            tty.expect('╰──'.encode())
            tty.expect(b'ack')
            tty.expect('+ 1 grep · 1 read'.encode())
            rows = tty.redraw(108)
            before_row = next(i for i, r in enumerate(rows) if 'Before tools.' in r)
            unint_row = next(i for i, r in enumerate(rows) if 'uninterrupted' in r)
            ack_row = next(i for i, r in enumerate(rows) if 'ack' in r)
            tools_row = next(i for i, r in enumerate(rows) if '+ 1 grep · 1 read' in r)
            footers = [i for i, r in enumerate(rows) if 'copy · ' in r]
            assert len(footers) == 2 and before_row < footers[0] < unint_row < ack_row < footers[1] < tools_row, rows
            tty.send(b'\x0f')
            tty.expect(b'matched line')
            tty.expect(b'sample.txt')
        finally:
            tty.close()
        tty = Terminal([*cmd, '--no-plugins', '--provider', 'acp'], work, path=env['PATH'])
        try:
            tty.expect(b'What would you like')
            tty.send(b'usage-boundary events\r')
            tty.expect(b'Waiting for workers.')
            # Footer must appear immediately on usage_update while the turn is still waiting.
            tty.expect(b'copy')
            (work / 'usage-footer-visible').write_text('ok')
            tty.expect(b'Follow-up after tools.')
            tty.expect(b'+ 1 schedule')
            # Wait for the turn to finish and the composer to return to idle.
            tty.expect(b'24/1.0M tokens')
            rows = tty.redraw(108)
            wait_row = next(i for i, r in enumerate(rows) if 'Waiting for workers.' in r)
            tools_row = next(i for i, r in enumerate(rows) if '+ 1 schedule' in r)
            follow_row = next(i for i, r in enumerate(rows) if 'Follow-up after tools.' in r)
            footers = [i for i, r in enumerate(rows) if 'copy · ' in r]
            assert len(footers) == 2 and wait_row < footers[0] < tools_row < follow_row < footers[1], rows
            assert follow_row - tools_row == 2, f'expected single blank line after tool bar, got {follow_row - tools_row - 1}: {rows}'
            assert tools_row - footers[0] == 2, f'expected single blank line before tool bar, got {tools_row - footers[0] - 1}: {rows}'
            assert footers[0] - wait_row == 2, f'expected single blank line before footer, got {footers[0] - wait_row - 1}: {rows}'
        finally:
            tty.close()
        probe = subprocess.run([*cmd, '--provider', 'acp', '--mode', 'json', '-p', 'routine MCP error'],
                               cwd=work, env=dict(env, ABRA_TEST_MCP_RUNNER=json.dumps(cmd)),
                               timeout=15, check=True, capture_output=True, text=True)
        result, = [e for e in map(json.loads, probe.stdout.splitlines()) if e['type'] == 'tool_result']
        assert result['isError'] and result['outcome'] == 'command_failed' and '[exit 2 |' in result['output'], result
        short = subprocess.run([*cmd, '--provider', 'acp', '-p', 'truncated'], cwd=work,
                               env=env, timeout=10, capture_output=True, text=True)
        assert short.returncode and 'max_tokens' in short.stderr
        for flags in [[], ['--readonly']]:
            proc = subprocess.run([*cmd, *flags, '--acp-reverse', '--provider', 'acp', '-p', 'terminals'], cwd=work,
                                  env=env, timeout=10, capture_output=True, text=True)
            assert proc.returncode == 0 and proc.stdout.strip() == 'ack', proc.stderr
    print('ACP protocol passed:', *cmd)


if __name__ == '__main__':
    if sys.argv[1] == 'acp':
        peer()
    else:
        main()
