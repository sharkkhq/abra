#!/usr/bin/env python3
"""Exercise the real CLI protocol against a local stdio peer, without credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request


def send(**fields):
    print(json.dumps(dict(jsonrpc='2.0', **fields)), flush=True)


def permission(sid, tool, allowed, server='abra', name='call_mcp_tool'):
    call = dict(name=name, rawInput=dict(ServerName=server, ToolName=tool))
    options = [dict(kind='allow_always', optionId='always'), dict(kind='allow_once', optionId='just-once')]
    send(id='"grant"', method='session/request_permission',
         params=dict(sessionId=sid, toolCall=call, options=options))
    response = json.loads(sys.stdin.readline())
    assert response['id'] == '"grant"'
    expected = dict(outcome='selected', optionId='just-once') if allowed else dict(outcome='cancelled')
    assert response['result']['outcome'] == expected, response


def peer():
    assert '--dangerously-skip-permissions' not in sys.argv
    assert '--include-default-customizations=false' in sys.argv
    sid = str(os.getpid())
    for line in sys.stdin:
        req = json.loads(line)
        method, params = req['method'], req['params']
        result = {}
        if method == 'initialize':
            result = {'protocolVersion': 1, 'agentCapabilities': {}}
        elif method == 'session/new':
            server, = params['mcpServers']
            assert server['name'] == 'abra' and server['args'][0] == 'mcp'
            assert server['env'] == [] and 'abra MCP' in params['_meta']['antigravity']['systemPrompt']['append']
            readonly = '--readonly' in server['args']
            result = {'sessionId': sid}
        elif method == 'session/prompt':
            text = params['prompt'][-1]['text']
            permission(sid, 'read', True)
            permission(sid, 'write', not readonly)
            permission(sid, 'bash', False, server='other')
            permission(sid, 'read', False, name='run_command')
            permission(sid, 'unknown', False)
            with open('requests', 'a') as f:
                print(json.dumps([sid, text]), file=f)
            send(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text='ack'))))
            result = {'stopReason': 'end_turn'}
        else:
            assert method in ('session/set_model', 'session/set_config_option'), method
        send(id=req['id'], result=result)


def native_tools(cmd, work, env):
    (work / 'sample.txt').write_text('example\n')
    for flags in [[], ['--readonly'], ['--subagents', '--code-mode', 'hybrid']]:
        calls = [('initialize', {'protocolVersion': '2025-06-18'}), ('tools/list', {}),
                 ('tools/call', dict(name='read', arguments=dict(path='sample.txt'))),
                 ('tools/call', dict(name='write', arguments=dict(path='output', content='done')))]
        wire = ''.join(json.dumps(dict(jsonrpc='2.0', method=m, id=str(i), params=p)) + '\n'
                       for i, (m, p) in enumerate(calls))
        result = subprocess.run([*cmd, 'mcp', *flags], cwd=work, env=env, input=wire,
                                text=True, capture_output=True, timeout=10, check=True)
        init, listing, read, write = map(json.loads, result.stdout.splitlines())
        assert init['id'] == '0' and init['result']['protocolVersion'] == '2025-06-18'
        names = {t['name'] for t in listing['result']['tools'] if 'inputSchema' in t}
        assert '1: example' in read['result']['content'][0]['text']
        if '--readonly' in flags:
            assert names == {'read', 'grep'} and 'error' in write and not (work / 'output').exists()
        else:
            optional = {'chai', 'subagent'} if flags else set()
            assert names == {'read', 'write', 'edit', 'grep', 'bash'} | optional
            assert not write['result']['isError'] and (work / 'output').read_text() == 'done'
            (work / 'output').unlink()


def history(cmd, work, env):
    proc = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local-test',
                             '--provider', 'acp', '--no-plugins'], cwd=work, env=env,
                            stderr=subprocess.PIPE, text=True)
    try:
        url = proc.stderr.readline().strip().split()[-1] + '/v1/sessions'

        def post(suffix='', **fields):
            req = urllib.request.Request(url + suffix, json.dumps(fields).encode(),
                                         {'Authorization': 'Bearer local-test',
                                          'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=10) as response:
                return json.load(response)

        a, b = [post(model='acp/gemini-4-neon-high')['id'] for _ in range(2)]
        for owner, text in [(a, 'first A'), (a, 'second A'), (b, 'first B'), (a, 'third A')]:
            assert post(f'/{owner}/prompt', message=text)['text'] == 'ack'
        turns = [json.loads(s) for s in (work / 'requests').read_text().splitlines()]
        assert turns[0][0] == turns[1][0] and turns[1][1] == 'second A', turns
        assert turns[1][0] != turns[2][0] and 'first A' not in turns[2][1], turns
        restored = turns[3][1]
        assert turns[2][0] != turns[3][0] and 'first B' not in restored, turns
        context, current = restored.split('\nCurrent request:\n')
        prior = json.loads(context.split('\n', 1)[1])
        assert current == 'third A' and prior[0]['content'].endswith('first A')
        assert [m['content'] for m in prior[1:]] == ['ack', 'second A', 'ack']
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
        ro = subprocess.run([*cmd, '--readonly', '--provider', 'acp', '-p', 'test'], cwd=work,
                            env=env, timeout=10, check=True, capture_output=True, text=True)
        assert ro.stdout.strip() == 'ack'
    print('ACP protocol passed:', *cmd)


if __name__ == '__main__':
    if sys.argv[1] == 'acp':
        peer()
    else:
        main()
