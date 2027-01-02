#!/usr/bin/env python3
"""Exercise the real CLI protocol against a local stdio peer, without credentials."""
import http.server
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
import threading
import time
import urllib.request


HANDOFF_PROPOSAL = 'Migration plan:\n' + 'Keep API compatibility.\n' * 500 + 'Remove the old adapter last.'


def send(**fields):
    print(json.dumps(dict(jsonrpc='2.0', **fields)), flush=True)


def permission(sid, tool, allowed, server='abra', name='call_mcp_tool', raw=None, always_only=False):
    raw_input = dict(ServerName=server, ToolName=tool) if raw is None else raw
    call = dict(name=name, rawInput=raw_input)
    options = [dict(kind='allow_always', optionId='always'), dict(kind='allow_once', optionId='just-once')]
    if always_only:
        options.pop()
    send(id='"grant"', method='session/request_permission',
         params=dict(sessionId=sid, toolCall=call, options=options))
    response = json.loads(sys.stdin.readline())
    assert response['id'] == '"grant"'
    choice = 'always' if always_only else 'just-once'
    expected = dict(outcome='selected', optionId=choice) if allowed else dict(outcome='cancelled')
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
    if text.endswith(('implement that migration', 'warm-after-handoff')):
        # Probe the omitted first message even when the marker uses a range.
        refs = [1]
    else:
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


def resume_peer():
    init = json.loads(sys.stdin.readline())
    assert init['method'] == 'initialize'
    send(id=init['id'], result=dict(protocolVersion=1, agentCapabilities=dict(loadSession=True)))
    load = json.loads(sys.stdin.readline())
    assert load['method'] == 'session/load'
    params = load['params']
    assert params['cwd'] == '.' and params['mcpServers'][0]['name'] == 'abra'
    sid = params['sessionId']
    send(method='session/update', params=dict(sessionId=sid, update=dict(
        sessionUpdate='agent_message_chunk', content=dict(type='text', text='replay'))))
    send(id=91, method='ping', params={})
    assert json.loads(sys.stdin.readline())['result'] == {}
    permission(sid, 'read', True)
    if sid == 'saved':
        send(id=load['id'], result={})
    else:
        assert sid == 'missing'
        send(id=load['id'], error=dict(code=-32001, message='session not found'))
        new = json.loads(sys.stdin.readline())
        assert new['method'] == 'session/new' and new['id'] != load['id']
        assert 'sessionId' not in new['params'] and new['params']['mcpServers'] == params['mcpServers']
        sid = 'fresh'
        send(id=new['id'], result=dict(sessionId=sid))
    prompt = json.loads(sys.stdin.readline())
    assert prompt['method'] == 'session/prompt' and prompt['params']['sessionId'] == sid
    blocks = prompt['params']['prompt']
    overhead = sum(len(block['text'].encode()) for block in blocks[:-1])
    assert (overhead > 6) == (sid == 'saved')
    send(method='session/update', params=dict(sessionId=sid, update=dict(
        sessionUpdate='agent_message_chunk', content=dict(type='text', text=str(overhead)))))
    send(id=prompt['id'], result=dict(stopReason='max_tokens'))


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
            generation, = server['env']
            assert generation['name'] == 'ABRA_BRIDGE_GENERATION' and int(generation['value']) > 0
            assert 'abra MCP' in params['_meta']['antigravity']['systemPrompt']['append']
            readonly = '--readonly' in server['args']
            guidance = params['_meta']['antigravity']['systemPrompt']['append']
            assert 'background=true' in guidance and 'action="collect"' in guidance and 'synchronously' not in guidance, guidance
            if os.environ.get('ABRA_ACP_MCP_WAIT_CAP_MS') != '0':
                assert '--wait-cap-ms' in server['args'], server['args']
                cap_arg = server['args'][server['args'].index('--wait-cap-ms') + 1]
                assert int(cap_arg) > 0, cap_arg
            if '--recall' in server['args']:
                assert "read(path='session:N')" in guidance and "grep(path='session:'" in guidance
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
            text = ''.join(block['text'] for block in params['prompt'] if block['type'] == 'text')
            if text.endswith('native-pending-delegation'):
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', toolCallId='native-sub-1', name='invoke_subagent',
                    status='in_progress', rawInput=dict(TypeName='self', Role='Worker', Prompt='Work'))))
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='agent_message_chunk', content=dict(type='text', text='Waiting for native worker.'))))
                send(id=req['id'], result=dict(stopReason='end_turn'))
                continue
            if os.environ.get('ABRA_TEST_DETACHED_MODE') and mcp_server is not None:
                mode = os.environ['ABRA_TEST_DETACHED_MODE']
                if 'mcp_proc' not in locals():
                    mcp_env = dict(os.environ)
                    for item in mcp_server['env']:
                        mcp_env[item['name']] = item['value']
                    runner = json.loads(os.environ['ABRA_TEST_MCP_RUNNER'])
                    mcp_proc = subprocess.Popen([*runner, *mcp_server['args']], cwd=os.getcwd(), env=mcp_env,
                                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                    mcp_pending = bytearray()
                    mcp_id = 0
                    detached_job = None
                    wake_prompts = []

                def mcp_call(method_name, params_obj=None):
                    nonlocal mcp_id
                    mcp_id += 1
                    rid = mcp_id
                    msg = dict(jsonrpc='2.0', id=rid, method=method_name)
                    if params_obj is not None:
                        msg['params'] = params_obj
                    mcp_proc.stdin.write((json.dumps(msg) + '\n').encode())
                    mcp_proc.stdin.flush()
                    deadline = time.monotonic() + 15
                    while b'\n' not in mcp_pending:
                        ready, _, _ = select.select([mcp_proc.stdout], [], [], max(0, deadline - time.monotonic()))
                        assert ready, 'mcp reply timeout'
                        chunk = os.read(mcp_proc.stdout.fileno(), 65536)
                        assert chunk, 'mcp stdout closed'
                        mcp_pending.extend(chunk)
                    raw, _, rest = mcp_pending.partition(b'\n')
                    mcp_pending[:] = rest
                    rep = json.loads(raw)
                    assert rep['id'] == rid, rep
                    return rep

                if detached_job is None:
                    mcp_call('initialize', {})
                    mcp_call('tools/list', {})
                    task = dict(prompt='Check parser', model='fixture/example', readonly=True)
                    rep = mcp_call('tools/call', dict(name='subagent', arguments=dict(tasks=[task], background=True)))
                    body = rep['result']['content'][0]['text']
                    detached_job = int(body.split()[0].split('=')[1])
                    if mode in ('cancel-wait', 'collect'):
                        Path('detached-started').write_text(str(detached_job))
                    send(method='session/update', params=dict(sessionId=sid, update=dict(
                        sessionUpdate='agent_message_chunk', content=dict(type='text', text='Waiting for detached job.'))))
                    if mode == 'collect':
                        # Emit end_turn + a buffered reverse ping in one flush so we also
                        # verify buffered reverse requests are serviced during detached wait.
                        out_lines = (
                            json.dumps(dict(jsonrpc='2.0', id=req['id'], result=dict(
                                stopReason='end_turn', usage=dict(inputTokens=100, outputTokens=20)))) + '\n' +
                            json.dumps(dict(jsonrpc='2.0', id=909, method='ping', params={})) + '\n'
                        )
                        sys.stdout.write(out_lines)
                        sys.stdout.flush()
                        pong = json.loads(sys.stdin.readline())
                        assert pong['id'] == 909, pong
                        continue
                    send(id=req['id'], result=dict(stopReason='end_turn'))
                    continue
                else:
                    wake_prompts.append(text)
                    Path('wake-prompts.json').write_text(json.dumps(wake_prompts))
                    if mode == 'collect':
                        assert f'job={detached_job}' in text and 'Do not repeat already completed work' in text, text
                        rep = mcp_call('tools/call', dict(name='wait', arguments=dict(job=detached_job)))
                        out = rep['result']['content'][0]['text']
                        assert 'Parser ready.' in out, out
                        send(method='session/update', params=dict(sessionId=sid, update=dict(
                            sessionUpdate='agent_message_chunk', content=dict(type='text', text='COLLECTED_OK'))))
                        send(id=req['id'], result=dict(stopReason='end_turn', usage=dict(inputTokens=50, outputTokens=10)))
                        continue
                    elif mode == 'ignore':
                        send(method='session/update', params=dict(sessionId=sid, update=dict(
                            sessionUpdate='agent_message_chunk', content=dict(type='text', text='Ignoring wakeup.'))))
                        send(id=req['id'], result=dict(stopReason='end_turn'))
                        continue
            if text.endswith('first A'):
                send(method='session/update', params=dict(sessionId=sid, update=dict(sessionUpdate='usage_update', used=100, size=333333)))
            if os.environ.get('ABRA_TEST_RECALL') and mcp_server is not None:
                recall_mcp(mcp_server, text)
            permission(sid, 'read', True)
            permission(sid, 'write', not readonly)
            permission(sid, 'wait', not readonly)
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
            if text.endswith('crash peer'):
                sys.stderr.write('dropped prefix' + 'x' * 262144 + ' final diagnostic\n')
                sys.stderr.flush()
                sys.exit(7)
            if text.endswith('mixed blocks'):
                permission(sid, 'read', True, always_only=True)
                permission(sid, 'unknown', False, always_only=True)
                for content in [dict(type='text', text='before '), dict(type='image', data='AA=='),
                                dict(type='resource_link', uri='file:///sample.txt'), dict(type='text'),
                                dict(type='resource'), dict(type='audio')]:
                    send(method='session/update', params=dict(sessionId=sid, update=dict(
                        sessionUpdate='agent_message_chunk', content=content)))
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
            if text.endswith('quiet gaps'):
                time.sleep(.5)
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='agent_thought_chunk', content=dict(type='text', text='private'))))
                time.sleep(.5)
            if text.endswith('reasoning progress'):
                for count in range(1, 11):
                    send(method='session/update', params=dict(sessionId=sid, update=dict(
                        sessionUpdate='usage_update', used=42,
                        _meta=dict(antigravity=dict(turnUsage=dict(reasoningTokens=count))))))
                    time.sleep(.1)
            if text.endswith(('idle provider', 'foreground wait')):
                background = text.endswith('idle provider')
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call', toolCallId='job', name='bash' if background else 'wait',
                    status='in_progress', rawInput=dict(background=background))))
                if background:
                    with open('stalled', 'a') as f:
                        print(sid, file=f)
                    # The coordinator disappears with an outstanding direct call.
                    args = mcp_server['args']
                    with open(args[args.index('--activity-pipe') + 1], 'w') as pipe:
                        print(json.dumps(dict(bridge='started', generation=int(generation['value']), pid=os.getpid())), file=pipe)
                        print(json.dumps(dict(sessionUpdate='tool_call', source='mcp', toolCallId='lost',
                                              name='wait', status='in_progress')), file=pipe)
                    # Neither transport noise nor unchanged usage is inference progress.
                    for _ in range(40):
                        time.sleep(.05)
                        print('still alive', file=sys.stderr, flush=True)
                        send(id=902, method='ping', params={})
                        assert json.loads(sys.stdin.readline())['id'] == 902
                        send(method='session/update', params=dict(sessionId=sid, update=dict(
                            sessionUpdate='usage_update', used=42,
                            _meta=dict(antigravity=dict(turnUsage=dict(reasoningTokens=1))))))
                        send(method='session/update', params=dict(sessionId='stale', update=dict(
                            sessionUpdate='agent_message_chunk', content=dict(type='text', text='ignored'))))
                else:
                    time.sleep(1.1)
                send(method='session/update', params=dict(sessionId=sid, update=dict(
                    sessionUpdate='tool_call_update', toolCallId='job', status='completed')))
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
                if text.endswith('accounting events'):
                    turn, usage = json.loads(os.environ['ABRA_TEST_USAGE'])
                    update('usage_update', _meta={'antigravity': {'turnUsage': turn}})
                    update('agent_message_chunk', content=dict(type='text', text='ack'))
                    send(id=req['id'], result=dict(stopReason='end_turn', usage=usage))
                    continue
                snapshots = {
                    'peer-compact-1 events': [120000],
                    'peer-compact-2 events': [35000],
                    'peer-oscillate events': [120000, 15000, 125000, 18000, 130000],
                    'peer-steps events': [130000, 90000, 55000, 35000],
                    'peer-explicit events': [110000, 25000],
                    'peer-explicit-repeat events': [120000],
                    'peer-explicit-next events': [32000],
                }
                scenario = next((name for name in snapshots if text.endswith(name)), None)
                if scenario:
                    for used in snapshots[scenario]:
                        update('usage_update', used=used, size=1000000)
                        if scenario == 'peer-explicit events' and used == 110000:
                            update('compaction', beforeTokens=110000, afterTokens=26000, savedTokens=84000)
                        if scenario == 'peer-explicit-repeat events' and used == 120000:
                            update('compaction', beforeTokens=120000, afterTokens=30000, savedTokens=90000)
                            update('context_compacted', beforeTokens=120000, afterTokens=30000, savedTokens=90000)
                    update('agent_message_chunk', content=dict(type='text', text='ack'))
                    send(id=req['id'], result=dict(stopReason='end_turn'))
                    continue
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
            stop = 'end_turn'
            if text in ('max_tokens', 'refusal', 'max_turn_requests'):
                answer, stop = 'partial ' + text, text
            elif text.endswith('draft migration'):
                answer = HANDOFF_PROPOSAL
            elif recall_turn:
                tag, num = recall_turn.group(1), int(recall_turn.group(2))
                answer = (f'summary {tag} {num}\nFOLDED_SOURCE_{tag}_{num}\n' + ('detail line\n' * 180))
            else:
                answer = 'SECOND_ANSWER' if text.rsplit('\nCurrent request:\n', 1)[-1] == 'queued correction' else 'ack'
            send(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text=answer))))
            result = {'stopReason': stop}
        elif method == 'session/set_model':
            with open('models', 'a') as f:
                print(params['modelId'], file=f)
        else:
            assert method == 'session/set_config_option', method
            if params['configId'] == 'thought_level':
                with open('efforts', 'a') as f:
                    print(params['value'], file=f)
        send(id=req['id'], result=result)


def bridge_lifecycle(cmd, work, env):
    # Real MCP, including an asynchronous worker. Invalid requests must not
    # establish readiness; only the coordinator reports admitted tool calls.
    rd, wr = os.pipe()
    proc = subprocess.Popen([*cmd, 'mcp', '--activity-pipe', f'/proc/{os.getpid()}/fd/{rd}'],
                            cwd=work, env=dict(env, ABRA_BRIDGE_GENERATION='1234567'),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    os.close(wr)
    calls = [('tools/list', {}), ('initialize', {}), ('tools/list', {}),
             ('tools/call', dict(name='unknown')), ('tools/call', dict(name='read', arguments=dict(path='absent')))]
    wire = ''.join(json.dumps(dict(jsonrpc='2.0', method=m, id=str(i), params=p)) + '\n'
                   for i, (m, p) in enumerate(calls))
    with os.fdopen(rd) as activity:
        output, _ = proc.communicate(wire, timeout=8)
        frames = [event for event in map(json.loads, activity) if 'bridge' in event]
    replies = mcp_replies(output, calls)
    assert 'error' in replies[0] and 'error' in replies[3]
    assert [e['bridge'] for e in frames] == ['started', 'initialized', 'catalog', 'tool', 'completed', 'closed'], frames
    assert frames[0]['control'] >= 0
    assert all(e == dict(bridge=e['bridge'], pid=proc.pid, generation=1234567, control=frames[0]['control'],
                         count=len(replies[2]['result']['tools'])) for e in frames)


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
        for tool in listing['result']['tools']:
            name = tool['name']
            readonly = name in {'read', 'grep', 'tool_list', 'search', 'fetch'}
            network = name in {'search', 'fetch', 'bash', 'chai', 'mcp', 'subagent'}
            assert tool['annotations'] == dict(readOnlyHint=readonly, destructiveHint=not readonly,
                                               idempotentHint=readonly, openWorldHint=network), tool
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
            assert names == {'read', 'write', 'edit', 'grep', 'bash', 'fetch', 'search', 'wait'} | optional
            assert not write['result']['isError'] and (work / 'output').read_text() == 'done'
            (work / 'output').unlink()


def resume_acp(cmd, work, env):
    # Exercise the public client API independently of the agent's persistence policy.
    root = Path(__file__).resolve().parents[1]
    sapphire = Path.home() / 'Sharkk' / 'sapphire'
    source = work / 'resume.hydro'
    source.write_text('''module_version 1, 0, 0
import "asm/host.asm" as host
import "src/acp.hydro" as acp
import "src/buf.hydro" as buf
region text
export function abra_main(argc: u64, argv: **const u8, envp: **const u8): i64
    local c: acp.AcpClient
    acp.acp_client_init(&c, envp as *const u64)
    defer acp.acp_client_free(&c)
    local id = argv[1]
    c.copilot = argc > 3
    c.native_tasks = true
    c.subagents = 1
    if not acp.acp_client_set_resume_id(&c, id, buf.cstr_len(id)) then return 1 end
    if not acp.acp_client_connect(&c, ".", 0, "system", 6) then return 2 end
    if not c.can_load_session or c.session_active == 0 or c.err_msg.len > 0 then return 3 end
    if c.session_loaded ~= buf.bytes_eq(id, buf.cstr_len(id), argv[2], buf.cstr_len(argv[2])) then return 4 end
    if not buf.bytes_eq(c.session_id.ptr, c.session_id.len, argv[2], buf.cstr_len(argv[2])) then return 5 end
    local req: acp.AcpPromptReq
    host.mem_zero(&req as *u8, sizeof(acp.AcpPromptReq))
    local files: buf.Buf
    local answer: buf.Buf
    if not buf.buf_init(&files, 0) or not buf.buf_init(&answer, 0) then return 6 end
    defer buf.buf_free(&answer)
    req.files = &files
    req.out_text = &answer
    req.user_ptr = "hello"
    req.user_len = 5
    if not acp.acp_client_prompt(&c, &req) or c.first_prompt or answer.len == 0 then return 8 end
    if not buf.bytes_eq(c.last_stop_reason.ptr, c.last_stop_reason.len, "max_tokens", 10) then return 10 end
    return 0
end
end
''')
    driver = work / 'resume'
    target = 'aapcs64' if len(cmd) > 1 else 'sysv_x64'
    entry = work / 'driver.asm'
    cli = (root / 'cli/abra.asm').read_text()
    entry.write_text(cli.replace('"src/agent.hydro"', f'"{source}"'))
    subprocess.run([os.environ.get('SAPPHIRE', sapphire / 'sapphire'), 'build', entry,
                    '-t', target, '-o', driver], cwd=root, check=True)
    driver.chmod(0o700)
    (work / 'copilot').symlink_to(env['ABRA_ACP_CMD'])
    for args in [('saved', 'saved', 'copilot'), ('missing', 'fresh')]:
        subprocess.run([*cmd[:-1], driver, *args], cwd=work, timeout=10,
                       env=dict(env, ABRA_TEST_RESUME='1', PATH=f"{work}:{env['PATH']}"), check=True)


def history(cmd, work, env):
    env = dict(env, ABRA_ACP_IDLE_WARN_MS='320', ABRA_ACP_IDLE_STOP_MS='800')
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local-test',
                             '--provider', 'acp', '--no-plugins'], cwd=work, env=env,
                            stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().strip().split()[-1] + '/v1/sessions'

        def post(suffix='', method='POST', stream=False, **fields):
            data = None if method == 'GET' else json.dumps(fields).encode()
            req = urllib.request.Request(url + suffix, data,
                                         {'Authorization': 'Bearer local-test',
                                          'Content-Type': 'application/json'}, method=method)
            if stream:
                req.add_header('Accept', 'text/event-stream')
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.read().decode() if stream else json.load(response)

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
        for message, answer in [('mixed blocks', 'before ack'), ('max_tokens', 'partial max_tokens'),
                                ('refusal', 'partial refusal'), ('max_turn_requests', 'partial max_turn_requests'),
                                ('still warm', 'ack')]:
            if answer.startswith('partial '):
                events = post(f'/{a}/prompt', message=message, stream=True)
                assert answer in events and events.count('event: message_end\n') == 1, events
                assert post(f'/{a}', method='GET')['messages'][-1] == dict(role='assistant', content=answer)
            else:
                assert post(f'/{a}/prompt', message=message)['text'] == answer
            assert json.loads((work / 'requests').read_text().splitlines()[-1]) == [fresh[0], message]

        # Progress restarts the timeout, but shouldn't re-arm the notice.
        events = post(f'/{a}/prompt', message='quiet gaps', stream=True)
        assert events.count('"acpIdle":true') == 1 and 'ack' in events, events
        for message in ('reasoning progress', 'foreground wait'):
            events = post(f'/{a}/prompt', message=message, stream=True)
            assert 'acpIdle' not in events and 'ack' in events, events
        events = post(f'/{a}/prompt', message='idle provider', stream=True)
        assert '"toolCallId":"lost"' in events.replace(' ', ''), events
        assert events.count('"acpIdle":true') == 1 and 'reconnect with history' in events, events
        assert post(f'/{a}/prompt', message='continue safely')['text'] == 'ack'
        peer_id, request = json.loads((work / 'requests').read_text().splitlines()[-1])
        assert (work / 'stalled').read_text().splitlines() == [fresh[0]] and peer_id != fresh[0]
        history, current = request.split('\nCurrent request:\n')
        assert 'foreground wait' in history and 'idle provider' in history and current == 'continue safely'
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
    env = dict(env, ABRA_ACP_IDLE_WARN_MS='320')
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
        assert b'no foreground tools' not in expect(b'Waiting on ACP')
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
        url = proc.stderr.readline().strip().split()[-1]
        base = url + '/v1/sessions'
        headers = {'Authorization': 'Bearer handoff-test', 'Content-Type': 'application/json'}

        def call(suffix='', method='POST', **fields):
            data = None if method == 'GET' else json.dumps(fields).encode()
            req = urllib.request.Request(base + suffix, data, headers, method=method)
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.load(response)

        # --connect replays the server's first session.
        sid = call(method='GET')[0]['id']
        # Build >40 KiB of history in the warm ACP session.
        big = 'X' * 3600
        for i in range(12):
            reply = call(f'/{sid}/prompt', message=f'handoff-turn-{i} {big}')
            assert reply['text'] == 'ack', reply
        reply = call(f'/{sid}/prompt', message='draft migration')
        assert reply['text'] == HANDOFF_PROPOSAL
        # Force a cold ACP handoff by switching model (retires warm worker).
        call(f'/{sid}', method='PATCH', model='acp/gemini-4-hydrogen-high')
        final_msg = 'implement that migration'
        reply = call(f'/{sid}/prompt', message=final_msg)
        assert reply['text'] == 'ack', reply

        turns = [json.loads(s) for s in (root / 'requests').read_text().splitlines()]
        handoff_text = turns[-1][1]
        assert len(handoff_text.encode()) <= 32768, f'handoff exceeded 32 KiB: {len(handoff_text.encode())}'
        ctx, cur = handoff_text.split('\nCurrent request:\n')
        assert cur == final_msg, cur
        prior = json.loads(ctx.split('\n', 1)[1])
        assert prior[-1]['role'] == 'assistant' and prior[-1]['content'] == HANDOFF_PROPOSAL
        assert any('session:' in m.get('content', '') for m in prior), prior

        report = call(f'/{sid}/context', method='GET')
        event = report['lastHandoff']
        assert event['beforeBytes'] > 32768 >= event['afterBytes']
        assert event['omitted'] == 26 - (len(prior) - 1) and report['folded'] == 0
        # Verify --recall was attached to the cold-handoff ACP session and stays readable.
        configs = [json.loads(s) for s in (root / 'mcp_configs').read_text().splitlines()]
        assert '--recall' in configs[-1]['args'], configs[-1]
        # Next warm turn must keep the recall fd alive (sync_acp_client must not clear it).
        reply2 = call(f'/{sid}/prompt', message='warm-after-handoff')
        assert reply2['text'] == 'ack', reply2
        reads = [json.loads(s) for s in (root / 'mcp_results').read_text().splitlines()]
        assert len(reads) == 2
        for row in reads:
            result = row['results']['1']
            assert not result['isError'] and 'handoff-turn-0' in result['content'][0]['text'], result
        call(f'/{sid}', method='PATCH', reload=True)
        assert call(f'/{sid}/context', method='GET')['lastHandoff'] == event
        from test_steering import Terminal
        tty = Terminal([*cmd, '--connect', url, '--token', 'handoff-test'], root)
        try:
            tty.expect(b'warm-after-handoff')
            chat = '\n'.join(tty.redraw(108))
            assert final_msg in chat and 'warm-after-handoff' in chat, chat
            assert 'ACP handoff:' not in chat, chat
        finally:
            tty.close()
        # Near-cap requests start cold sessions whose recall guidance is in session/new, not the prompt.
        sessions = len(configs)
        tight = 'x' * 32700
        assert call(f'/{sid}/prompt', message=tight)['text'] == 'ack'
        assert json.loads((root / 'requests').read_text().splitlines()[-1])[1] == tight
        call(f'/{sid}', method='PATCH', reload=True)
        near = 'y' * 32400
        assert call(f'/{sid}/prompt', message=near)['text'] == 'ack'
        delivered = json.loads((root / 'requests').read_text().splitlines()[-1])[1]
        assert "read(path='session:N')" not in delivered
        assert len(delivered.encode()) <= 32768 and delivered.endswith('\nCurrent request:\n' + near), len(delivered)
        configs = [json.loads(s) for s in (root / 'mcp_configs').read_text().splitlines()]
        assert len(configs) == sessions + 2 and all('--recall' in c['args'] for c in configs[-2:]), configs
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def peer_compaction_acp(cmd, work, env):
    """Warm ACP peer usage_update drops emit live SSE compaction events and persist in toolCards."""
    root = work / 'peer-compaction'
    root.mkdir()
    local_env = dict(env, HOME=str(root))
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'compact-test',
                             '--provider', 'acp', '--model', 'acp/gemini-4-neon'],
                            cwd=root, env=local_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().split()[-1]
        headers = {'Authorization': 'Bearer compact-test', 'Content-Type': 'application/json'}
        def call(path, method='POST', stream=False, **body):
            data = None if method == 'GET' else json.dumps(body).encode()
            req = urllib.request.Request(f'{url}/v1/sessions{path}', data=data, headers=headers, method=method)
            if stream:
                req.add_header('Accept', 'text/event-stream')
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read().decode()
                return raw if stream else json.loads(raw)
        sid = call('', title='PeerCompact')['id']
        cases = [
            ('peer-compact-1 events', None),
            ('peer-compact-2 events', (120000, 35000, 85000)),
            ('peer-oscillate events', None),
            ('peer-steps events', (130000, 35000, 95000)),
            ('peer-explicit events', (110000, 26000, 84000)),
            ('peer-explicit-repeat events', (120000, 30000, 90000)),
            ('peer-explicit-next events', None),
        ]
        def tokens(event):
            return event['beforeTokens'], event['afterTokens'], event['savedTokens']

        for message, expected in cases:
            stream = call(f'/{sid}/prompt', stream=True, message=message)
            marker = 'event: compaction\n'
            assert stream.count(marker) == int(expected is not None), (message, stream)
            if expected:
                assert stream.index(marker) < stream.index('event: done\n'), stream
                data = stream.split(marker, 1)[1].splitlines()[0]
                event = json.loads(data.removeprefix('data: '))
                assert event['peer'] and tokens(event) == expected, event
        view = call(f'/{sid}', method='GET')
        cards = [c for c in view.get('toolCards', []) if c.get('compaction') and c.get('peer')]
        assert [tokens(c) for c in cards] == [expected for _, expected in cases if expected], cards
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def token_accounting(cmd, env):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        local_env = dict(env, HOME=tmp)
        for turn, usage, expected, out_tok in [
            (dict(inputTokens=500, cachedReadTokens=5000, outputTokens=200), {}, (5500, 5000, 500), 200),
            (dict(inputTokens=500, cachedReadTokens=5000, outputTokens=200), dict(outputTokens=250), (5500, 5000, 500), 250),
            ({}, dict(inputTokens=5000, cachedReadTokens=1000, outputTokens=200), (6000, 1000, 5000), 200),
            ({}, dict(inputTokens=5000, cachedReadTokens=4000, outputTokens=200, totalTokens=5200), (5000, 4000, 1000), 200),
            ({}, dict(inputTokens=5000, cachedReadTokens=1000, outputTokens=200, reasoningTokens=1500, totalTokens=6700),
             (5000, 1000, 4000), 200),
            ({}, dict(inputTokens=5000, cacheReadTokens=1000, cacheWriteTokens=50, outputTokens=200, totalTokens=6250),
             (6050, 1000, 5050), 200),
        ]:
            stream = subprocess.run([*cmd, '--mode', 'json', '--provider', 'acp', '-p', 'accounting events'],
                                    cwd=work, env=dict(local_env, ABRA_TEST_USAGE=json.dumps([turn, usage])),
                                    timeout=10, check=True, capture_output=True, text=True)
            metrics, = (e for e in map(json.loads, stream.stdout.splitlines()) if e['type'] == 'request_metrics')
            assert (metrics['input_tokens'], metrics['cached_tokens'], metrics['uncached_tokens']) == expected, metrics
            assert metrics['output_tokens'] == out_tok, metrics


def delegation_wakeup_and_incomplete(cmd, env):
    from test_mcp_activity import DelegationProvider
    from test_activity import setup as setup_fixture

    # 1. Native pending invoke_subagent at end_turn must fail closed (never silent completion).
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        local_env = dict(env, HOME=tmp)
        proc = subprocess.run([*cmd, '--subagents', '--mode', 'json', '--provider', 'acp', '-p', 'native-pending-delegation'],
                              cwd=work, env=local_env, timeout=15, capture_output=True, text=True)
        assert proc.returncode != 0, (proc.returncode, proc.stdout, proc.stderr)
        events = [json.loads(row) for row in proc.stdout.splitlines() if row.strip()]
        assert any(e.get('type') == 'error' and 'outstanding delegated work' in e.get('text', '') for e in events), events
        assert not any(e.get('type') == 'agent_settled' for e in events), events

    # 2. Detached MCP background subagent triggers automatic wait + wakeup + collection,
    #    services buffered reverse requests while waiting, and preserves token accounting.
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), DelegationProvider) as srv:
        work = Path(tmp)
        setup_fixture(work, srv)
        srv.release.clear()
        stop_watch = threading.Event()
        def release_after_detached():
            while not stop_watch.is_set() and not (work / 'detached-started').exists():
                time.sleep(0.01)
            if not stop_watch.is_set():
                time.sleep(0.15)
                srv.release.set()
        watcher = threading.Thread(target=release_after_detached, daemon=True)
        watcher.start()
        try:
            local_env = dict(env, HOME=tmp, ABRA_TEST_DETACHED_MODE='collect',
                             ABRA_TEST_MCP_RUNNER=json.dumps(cmd), ABRA_ACP_MCP_WAIT_CAP_MS='400')
            proc = subprocess.run([*cmd, '--subagents', '--mode', 'json', '--provider', 'acp', '-p', 'run detached'],
                                  cwd=work, env=local_env, timeout=20, capture_output=True, text=True)
        finally:
            stop_watch.set()
            srv.release.set()
            watcher.join(timeout=2)
            srv.shutdown()
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        events = [json.loads(row) for row in proc.stdout.splitlines() if row.strip()]
        assert any(e.get('type') == 'assistant_message' and 'COLLECTED_OK' in e.get('text', '') for e in events), events
        metrics, = [e for e in events if e.get('type') == 'request_metrics']
        assert metrics['input_tokens'] == 150 and metrics['output_tokens'] == 30, metrics
        wakes = json.loads((work / 'wake-prompts.json').read_text())
        assert len(wakes) == 1 and 'Do not repeat already completed work' in wakes[0], wakes

    # 3. Peer ignoring wakeup leaves MCP job uncollected -> stops after 1 stalled wakeup and fails closed (uncertain).
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), DelegationProvider) as srv:
        work = Path(tmp)
        setup_fixture(work, srv)
        srv.release.set()
        try:
            local_env = dict(env, HOME=tmp, ABRA_TEST_DETACHED_MODE='ignore',
                             ABRA_TEST_MCP_RUNNER=json.dumps(cmd), ABRA_ACP_MCP_WAIT_CAP_MS='400')
            # Verify both CLI json mode and serve mode mark uncertain / non-ok.
            proc = subprocess.run([*cmd, '--subagents', '--mode', 'json', '--provider', 'acp', '-p', 'ignore detached'],
                                  cwd=work, env=local_env, timeout=20, capture_output=True, text=True)
            assert proc.returncode != 0, (proc.returncode, proc.stdout, proc.stderr)
            events = [json.loads(row) for row in proc.stdout.splitlines() if row.strip()]
            assert any(e.get('type') == 'error' and 'outstanding delegated work' in e.get('text', '') for e in events), events
            assert not any(e.get('type') == 'agent_settled' for e in events), events
            wakes = json.loads((work / 'wake-prompts.json').read_text())
            assert len(wakes) == 1, wakes

            # Also verify serve mode marks session uncertain and done ok=false.
            (work / 'wake-prompts.json').unlink()
            sproc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local-test',
                                      '--provider', 'acp', '--no-plugins'],
                                     cwd=work, env=local_env, stderr=subprocess.PIPE, text=True)
            try:
                line = sproc.stderr.readline()
                url = re.search(r'http://127\.0\.0\.1:\d+', line).group(0)
                def post(path, **body):
                    req = urllib.request.Request(url + '/v1/sessions' + path, json.dumps(body).encode(),
                                                 {'Authorization': 'Bearer local-test', 'Content-Type': 'application/json'})
                    with urllib.request.urlopen(req, timeout=15) as r:
                        return r.read().decode()
                sid = json.loads(post('', cwd=str(work)))['id']
                sse = post(f'/{sid}/prompt', message='ignore detached', stream=True)
                assert 'outstanding delegated work' in sse, sse
                assert '"ok":false' in sse, sse
                req = urllib.request.Request(url + f'/v1/sessions/{sid}', headers={'Authorization': 'Bearer local-test'})
                with urllib.request.urlopen(req, timeout=10) as r:
                    meta = json.loads(r.read().decode())
                assert meta['uncertain'] is True, meta
            finally:
                sproc.terminate()
                sproc.wait(timeout=5)
        finally:
            srv.shutdown()

    # 4. Cancellation while waiting for a detached MCP background subagent cancels cleanly without wakeup.
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1', 0), DelegationProvider) as srv:
        work = Path(tmp)
        setup_fixture(work, srv)
        srv.release.clear()
        local_env = dict(env, HOME=tmp, ABRA_TEST_DETACHED_MODE='cancel-wait',
                         ABRA_TEST_MCP_RUNNER=json.dumps(cmd), ABRA_ACP_MCP_WAIT_CAP_MS='400')
        sproc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local-test',
                                  '--provider', 'acp', '--no-plugins'],
                                 cwd=work, env=local_env, stderr=subprocess.PIPE, text=True)
        try:
            line = sproc.stderr.readline()
            url = re.search(r'http://127\.0\.0\.1:\d+', line).group(0)
            def post(path, **body):
                req = urllib.request.Request(url + '/v1/sessions' + path, json.dumps(body).encode(),
                                             {'Authorization': 'Bearer local-test', 'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.read().decode()
            sid = json.loads(post('', cwd=str(work)))['id']
            result_box = {}
            def run_prompt():
                result_box['sse'] = post(f'/{sid}/prompt', message='cancel detached', stream=True)
            t = threading.Thread(target=run_prompt)
            t.start()
            deadline = time.monotonic() + 10
            while not (work / 'detached-started').exists():
                assert time.monotonic() < deadline, 'detached job never started'
                time.sleep(0.02)
            time.sleep(0.15)
            post(f'/{sid}/abort')
            t.join(timeout=10)
            assert not t.is_alive(), 'cancelled detached wait hung'
            assert not (work / 'wake-prompts.json').exists(), 'wakeup sent after cancel'
            assert '"ok":false' in result_box.get('sse', ''), result_box
        finally:
            srv.release.set()
            sproc.terminate()
            sproc.wait(timeout=5)
            srv.shutdown()


def main():
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        env = dict(PATH=os.environ['PATH'], HOME=tmp, ABRA_ACP_CMD=str(Path(__file__).resolve()))
        token_accounting(cmd, env)
        bridge_lifecycle(cmd, work, env)
        delegation_wakeup_and_incomplete(cmd, env)
        native_tools(cmd, work, env)
        with tempfile.TemporaryDirectory() as driver_dir:
            resume_acp(cmd, Path(driver_dir), env)
        history(cmd, work, env)
        native_delegation(cmd, work, env)
        recall_acp(cmd, work, env)
        handoff_acp(cmd, work, env)
        peer_compaction_acp(cmd, work, env)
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
        crash = subprocess.run([*cmd, '--provider', 'acp', '-p', 'crash peer'], cwd=work,
                               env=env, timeout=10, capture_output=True, text=True)
        assert crash.returncode and 'ACP process closed stdout' in crash.stderr, crash.stderr
        assert 'final diagnostic' in crash.stderr and 'dropped prefix' not in crash.stderr
        assert 'x' * 4096 not in crash.stderr
        for flags in [[], ['--readonly']]:
            proc = subprocess.run([*cmd, *flags, '--acp-reverse', '--provider', 'acp', '-p', 'terminals'], cwd=work,
                                  env=env, timeout=10, capture_output=True, text=True)
            assert proc.returncode == 0 and proc.stdout.strip() == 'ack', proc.stderr
    print('ACP protocol passed:', *cmd)


if __name__ == '__main__':
    if sys.argv[1] in ('acp', '--acp') and os.environ.get('ABRA_TEST_RESUME'):
        resume_peer()
    elif sys.argv[1] == 'acp':
        peer()
    else:
        main()
