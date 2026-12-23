"""Check actual ACP prompts and process reuse over local RPC and shared HTTP."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from test_server import api


def peer():
    pid = os.getpid()
    session = str(pid)
    model, effort, changes = '', 'default', 0
    for line in sys.stdin:
        req = json.loads(line)
        method, params = req['method'], req['params']
        result = {}
        if method == 'initialize':
            result = dict(protocolVersion=1, agentCapabilities={})
        elif method == 'session/new':
            args = params['mcpServers'][0]['args'] if params['mcpServers'] else []
            result = dict(sessionId=session)
        elif method == 'session/set_model':
            model = params['modelId']
            changes += 1
            stale_model = Path.home() / 'stale-model'
            if stale_model.exists():
                stale_model.unlink()
                result = dict(models=dict(currentModelId='wrong')) if sys.argv[1] == '--acp' else dict(configOptions=[dict(id='model', currentValue='wrong')])
        elif method == 'session/set_config_option':
            if params['configId'] in ('reasoning_effort', 'thought_level'):
                assert params['configId'] == ('reasoning_effort' if sys.argv[1] == '--acp' else 'thought_level')
                flag = Path.home() / 'reject'
                if flag.exists() or model == 'auto':
                    flag.unlink(missing_ok=True)
                    print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(code=-32602, message='rejected'))), flush=True)
                    continue
                stale = Path.home() / 'stale'
                if stale.exists():
                    stale.unlink()
                else:
                    effort = params['value']
                result = dict(configOptions=[dict(id='model', currentValue=model),
                                             dict(id=params['configId'], currentValue=effort)])
        elif method == 'session/prompt':
            text = params['prompt'][-1]['text']
            with (Path.home() / 'calls').open('a') as f:
                print(json.dumps(dict(pid=pid, model=model, effort=effort, changes=changes, args=args, text=text)), file=f)
            update = dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text=effort))
            print(json.dumps(dict(jsonrpc='2.0', method='session/update', params=dict(sessionId=session, update=update))), flush=True)
            result = dict(stopReason='end_turn')
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)


def exercise(cmd, root, copilot):
    provider, base, sep = ('copilot-oauth', 'mai-code-2', '#effort=') if copilot else ('acp', 'gemini-4-neon', '-')
    other = 'second-capable' if copilot else 'gemini-4-hydrogen'
    for name in ('copilot', 'agy'):
        script = root / name
        script.write_text(f'#!{sys.executable}\n' + Path(__file__).read_text())
        script.chmod(0o755)
    env = dict(HOME=str(root), PATH=str(root), PYTHONPATH=str(Path(__file__).resolve().parent))
    (root / '.abra').mkdir()
    if copilot:
        (root / '.abra/copilot-models').write_text('mai-code-2\t124\t262144\nsecond-capable\t24\t262144\nauto\t0\t262144\n')
    def spec(level, name=base):
        return provider + '/' + name + (sep + level if level else '')
    def calls():
        return list(map(json.loads, (root / 'calls').read_text().splitlines()))

    rpc = [dict(type='set_model', model=spec('high')), dict(type='prompt', message='first'),
           dict(type='set_model', model=spec('low')), dict(type='prompt', message='second'), dict(type='shutdown')]
    run = subprocess.run([*cmd, '--mode', 'rpc', '--provider', provider, '--no-plugins'], env=env, cwd=root,
                         input=''.join(json.dumps(r) + '\n' for r in rpc), capture_output=True, text=True, timeout=12, check=True)
    assert [r['text'] for r in map(json.loads, run.stdout.splitlines()) if r['type'] == 'assistant_message'] == ['high', 'low'], run
    first, second = calls()
    assert first['pid'] == second['pid'] and second['text'] == 'second' and second['changes'] == 1
    metrics = [e for e in map(json.loads, run.stdout.splitlines()) if e['type'] == 'request_metrics']
    assert [m['warm'] for m in metrics] == [False, True], metrics
    assert all(m['first_tool_ms'] is None and m['first_text_ms'] is not None for m in metrics)

    server = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local', '--provider', provider,
                               '--no-plugins', '--subagents'], env=env, cwd=root, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stderr.readline().strip().split()[-1]
        def request(path, *args, **kwargs):
            return api(url, 'local', path, *args, **kwargs)
        path = 'sessions/' + request('sessions', dict(model=spec('high'), subagents=False), status=201)['id']
        def patch(**opts):
            request(path, opts, method='PATCH')
        def turn(level):
            reply = request(path + '/prompt', dict(message='next'))
            assert reply['text'] == level, reply
            return calls()[-1]
        hot = turn('high')['pid']
        patch(model=spec('low'))
        patch(model=spec('medium'), cwd=str(root), agent='', readOnly=False, codeMode=False, subagents=False)
        warm = turn('medium')
        assert warm['pid'] == hot and warm['changes'] == 1 and warm['text'] == 'next', warm
        patch(model=spec(''))
        (root / 'stale-model').touch()
        before = calls()
        request(path + '/prompt', dict(message='ignored model'), status=500)
        assert calls() == before
        fresh = turn('default')
        assert fresh['pid'] != hot and 'Previous Abra conversation' in fresh['text']
        patch(model=spec('low'))
        assert turn('low')['pid'] == fresh['pid']
        (root / 'reject').touch()
        patch(model=spec('high'))
        before = calls()
        request(path + '/prompt', dict(message='reject'), status=500)
        assert calls() == before
        replay = request(path + '/events', stream=True)
        failed, = [e for e in (json.loads(l[5:]) for l in replay.splitlines() if l.startswith('data:')) if e.get('type') == 'request_metrics']
        assert failed['status'] == 'failed' and failed['sent_ms'] is None and failed['first_text_ms'] is None
        recovered = turn('high')['pid']
        assert recovered != fresh['pid']
        assert 'Previous Abra conversation' in calls()[-1]['text']
        (root / 'stale').touch()
        patch(model=spec('medium'))
        before = calls()
        request(path + '/prompt', dict(message='ignored effort'), status=500)
        assert calls() == before
        assert turn('medium')['pid'] != recovered
        patch(reload=True, model=spec('low'))
        reset = turn('low')['pid']
        assert reset != recovered
        patch(model=spec('high', other))
        changed = turn('high')
        assert changed['pid'] != reset and changed['model'] == other
        for level in ['medium', 'high']:
            patch(model=spec(level, other), subagents=True)
            new = turn(level)
            assert new['pid'] != changed['pid'] and spec(level, other) in new['args']
            changed = new
        if copilot:
            before = calls()
            patch(model=spec('medium', 'auto'), subagents=False)
            request(path + '/prompt', dict(message='unsupported'), status=500)
            assert calls() == before
    finally:
        server.terminate()
        server.wait(timeout=5)


if __name__ == '__main__':
    if Path(sys.argv[0]).name in ('copilot', 'agy'):
        sys.exit(peer())
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    command[0] = shutil.which(command[0])
    for copilot in [True, False]:
        with tempfile.TemporaryDirectory() as tmp:
            exercise(command, Path(tmp), copilot)
    print('PASS warm effort changes:', *command)
