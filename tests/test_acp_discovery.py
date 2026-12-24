#!/usr/bin/env python3
"""Exercise dynamic agy ACP model/effort discovery, caching, and offline fallback."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if Path(sys.argv[0]).name != 'agy':
    from test_server import api
    from test_steering import Terminal


def agy_peer():
    home = Path.home()
    assert sys.argv[1] == 'acp' and '--include-default-customizations=false' in sys.argv, sys.argv
    if (home / 'fail-exec').exists():
        return 1
    pid = os.getpid()
    session = f'agy-{pid}'
    model = 'gemini-5-nova'
    effort = 'default'
    changes = 0
    for line in sys.stdin:
        req = json.loads(line)
        method, params = req['method'], req['params']
        result = {}
        if method == 'initialize':
            result = dict(protocolVersion=1, agentCapabilities={})
        elif method == 'session/new':
            if os.getenv('DBUS_SESSION_BUS_ADDRESS') == 'unix:path=/mock':
                markers = ('SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY')
                ssh = [k for k in markers if k in os.environ]
                with (home / 'auth').open('a') as f:
                    print(','.join(ssh) or 'keyring', file=f)
                if ssh:
                    print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(
                        code=-32000, message='Authentication required'))), flush=True)
                    continue
            if not params.get('mcpServers'):
                (home / 'discovery').touch()
                if (home / 'fail-new').exists():
                    print(json.dumps(dict(jsonrpc='2.0', id=req['id'],
                                          error=dict(code=-32000, message='Offline'))), flush=True)
                    continue
                if (home / 'avail-only').exists():
                    avail = [dict(modelId='avail-only-1'),
                             dict(modelId='avail-only-2', contextWindow=300000)]
                    result = dict(sessionId=session, models=dict(availableModels=avail))
                else:
                    options = [
                        dict(value='gemini-5-nova', name='Gemini 5 Nova'),
                        dict(value='gemini-5-nova', name='Gemini 5 Nova Duplicate'),
                        dict(value='agy-plain-high', name='Agy Plain High'),
                        dict(value='agy-no-effort', name='Agy No Effort'),
                        dict(value='bad\nmodel', name='Bad Model'),
                        dict(value='gemini-4-carbon', name='Gemini Carbon'),
                    ]
                    avail = [
                        dict(modelId='gemini-5-nova-high', _meta=dict(maxContextWindowTokens=1500000)),
                        dict(modelId='agy-no-effort', contextWindow=512000),
                        dict(modelId='gemini-4-carbon-high'),
                    ]
                    result = dict(
                        sessionId=session,
                        models=dict(availableModels=avail, currentModelId='gemini-5-nova-high'),
                        configOptions=[
                            dict(id='model', currentValue='gemini-5-nova', options=options),
                            dict(id='thought_level', currentValue='high',
                                 options=[dict(value=x) for x in ('low', 'high', 'max')]),
                        ],
                    )
            else:
                result = dict(
                    sessionId=session,
                    models=dict(availableModels=[
                        dict(modelId='gemini-5-nova-high', _meta=dict(maxContextWindowTokens=1500000)),
                        dict(modelId='agy-no-effort', contextWindow=512000),
                    ]),
                )
        elif method == 'session/set_config_option':
            key, value = params['configId'], params['value']
            if key == 'model':
                if value == 'agy-plain-high':
                    print(json.dumps(dict(jsonrpc='2.0', id=req['id'],
                                          error=dict(code=-32602, message='Unavailable'))), flush=True)
                    continue
                opts = [dict(id='model', currentValue=value)]
                if value == 'gemini-5-nova':
                    opts.append(dict(id='thought_level', currentValue='high',
                                     options=[dict(value=x) for x in ('low', 'high', 'max')]))
                elif value == 'gemini-4-carbon':
                    opts.append(dict(id='thought_level', currentValue='high',
                                     options=[dict(value=x) for x in ('low', 'medium', 'high')]))
                result = dict(configOptions=opts)
            elif key == 'thought_level':
                effort = value
                (home / 'effort').write_text(value)
                result = dict(configOptions=[
                    dict(id='model', currentValue=model),
                    dict(id='thought_level', currentValue=value),
                ])
        elif method == 'session/set_model':
            model = params['modelId']
            changes += 1
            (home / 'picked').write_text(model)
            result = {}
        elif method == 'session/prompt':
            text = params['prompt'][-1]['text']
            with (home / 'calls').open('a') as f:
                print(json.dumps(dict(pid=pid, model=model, effort=effort, changes=changes, text=text)), file=f)
            update = dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text=f'{model}:{effort}'))
            print(json.dumps(dict(jsonrpc='2.0', method='session/update',
                                  params=dict(sessionId=session, update=update))), flush=True)
            result = dict(stopReason='end_turn')
        else:
            raise AssertionError(method)
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)
    return 0


def install_mock_agy(work):
    script = work / 'agy'
    script.write_text(f'#!{sys.executable}\n' + Path(__file__).read_text())
    script.chmod(0o755)
    return script


def test_live_discovery(cmd, work):
    install_mock_agy(work)
    env = dict(HOME=str(work), PATH=str(work))
    cache = work / '.abra' / 'agy-models'

    def run(*args, ok=True, env_override=None):
        r = subprocess.run([*cmd, *args], cwd=work, env=env_override or env,
                           capture_output=True, text=True, timeout=12)
        assert (r.returncode == 0) == ok, (r.returncode, r.stdout, r.stderr)
        return r.stdout

    # 1. `abra acp models` discovers models, probes thought_level, deduplicates,
    #    filters invalid IDs, tolerates single-model refusal, and caches 0600 TSV.
    ids = run('acp', 'models').splitlines()
    assert ids == ['gemini-5-nova', 'agy-plain-high', 'agy-no-effort', 'gemini-4-carbon'], ids
    expected_cache = [
        'gemini-5-nova\t84\t1500000',
        'agy-plain-high\t0',
        'agy-no-effort\t0\t512000',
        'gemini-4-carbon\t28',
    ]
    assert cache.read_text().splitlines() == expected_cache, cache.read_text()
    assert cache.stat().st_mode & 0o077 == 0

    # Dynamic effort qualifiers and an opaque -high ID.
    assert run('--model', 'acp/gemini-5-nova#effort=max', '--no-plugins', '-p', 'hi').strip() == 'gemini-5-nova:max'
    assert (work / 'picked').read_text() == 'gemini-5-nova'
    assert (work / 'effort').read_text() == 'max'
    (work / 'effort').unlink()

    assert run('--model', 'acp/agy-plain-high', '--no-plugins', '-p', 'hi').strip() == 'agy-plain-high:default'
    assert (work / 'picked').read_text() == 'agy-plain-high'
    assert not (work / 'effort').exists()

    ssh = dict(env, DBUS_SESSION_BUS_ADDRESS='unix:path=/mock', SSH_CONNECTION='remote',
               SSH_CLIENT='client', SSH_TTY='/dev/pts/1')
    assert run('acp', 'models', env_override=ssh).splitlines() == ids
    assert run('--model', 'acp/agy-plain-high', '--no-plugins', '-p', 'hi',
               env_override=ssh).strip() == 'agy-plain-high:default'
    assert (work / 'auth').read_text().splitlines() == ['SSH_CONNECTION,SSH_CLIENT,SSH_TTY', 'keyring'] * 2

    # 3. Warm session reuse over RPC across #effort= changes for a dynamic model.
    (work / 'calls').unlink()
    rpc = [
        dict(type='set_model', model='acp/gemini-5-nova#effort=max'),
        dict(type='prompt', message='first'),
        dict(type='set_model', model='acp/gemini-5-nova#effort=low'),
        dict(type='prompt', message='second'),
        dict(type='shutdown'),
    ]
    proc = subprocess.run([*cmd, '--mode', 'rpc', '--provider', 'acp', '--no-plugins'],
                          env=env, cwd=work, input=''.join(json.dumps(r) + '\n' for r in rpc),
                          capture_output=True, text=True, timeout=12, check=True)
    replies = [e['text'] for e in map(json.loads, proc.stdout.splitlines()) if e['type'] == 'assistant_message']
    assert replies == ['gemini-5-nova:max', 'gemini-5-nova:low'], replies
    calls = list(map(json.loads, (work / 'calls').read_text().splitlines()))
    assert len(calls) == 2 and calls[0]['pid'] == calls[1]['pid'] and calls[1]['changes'] == 1, calls

    # 4. TUI /model uses valid cache without re-spawning agy, repairs corrupt cache,
    #    and supports /acp refresh and /effort on dynamic and legacy selections.
    (work / 'discovery').unlink()
    for corrupt in (False, True):
        if corrupt:
            cache.write_bytes(b'invalid\x1b[0m\npartial')
        tty = Terminal([*cmd, '--no-plugins', '--provider', 'acp'], work, path=str(work))
        try:
            tty.expect(b'Google Antigravity ACP')
            tty.send(b'/model\r')
            tty.expect(b'\x1b[1m  Google Antigravity ACP')
            models = tty.expect(b'Esc cancel')
            assert (work / 'discovery').exists() == corrupt
            assert cache.read_text().splitlines() == expected_cache
            assert b'Gemini 5 Nova' in models and b'agy-plain-high' in models and b'max' not in models, models
            tty.send(b'gemini-5-nova\r')
            tty.expect('Select effort · Gemini 5 Nova'.encode())
            levels = tty.expect(b'Esc cancel')
            assert b'default' in levels and b'max' in levels and b'medium' not in levels and b'xhigh' not in levels, levels
            tty.send(b'max\r')
            tty.expect('Switched model -> Google Antigravity ACP/Gemini 5 Nova · max'.encode())
            tty.send(b'/effort low\r')
            tty.expect('Switched model -> Google Antigravity ACP/Gemini 5 Nova · low'.encode())
            tty.send(b'/effort medium\r')
            tty.expect(b'Unsupported effort')
            tty.send(b'/effort default\r')
            tty.expect(b'Switched model -> Google Antigravity ACP/Gemini 5 Nova\x1b')
            tty.send(b'/model\ragy-plain-high\r')
            tty.expect(b'Switched model -> Google Antigravity ACP/agy-plain-high')
            tty.send(b'/effort\r')
            tty.expect(b'active model has no effort options')
            tty.send(b'/quit\r')
            assert tty.proc.wait(timeout=5) == 0
        finally:
            tty.close()

    # /acp refresh replaces a stale cache in-session.
    cache.write_text('stale-model\t0\n')
    (work / 'discovery').unlink(missing_ok=True)
    tty = Terminal([*cmd, '--no-plugins', '--provider', 'acp'], work, path=str(work))
    try:
        tty.expect(b'Google Antigravity ACP')
        tty.send(b'/acp refresh\r')
        tty.expect(b'Refreshed Antigravity ACP models.')
        assert (work / 'discovery').exists()
        assert cache.read_text().splitlines() == expected_cache
        tty.send(b'/quit\r')
        assert tty.proc.wait(timeout=5) == 0
    finally:
        tty.close()

    # 5. HTTP server discovers on cold start, serves /v1/models with efforts and
    #    contextWindow, and retains warm session on #effort= PATCH.
    cache.unlink()
    (work / '.abra' / 'settings.toml').write_text('[subagents]\nenabled = false\n')
    (work / 'calls').unlink()
    server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'local',
                               '--provider', 'acp'], env=env, cwd=work,
                              stderr=subprocess.PIPE, text=True)
    try:
        url = server.stderr.readline().strip().split()[-1]
        models = api(url, 'local', 'models')
        by_id = {m['id']: m for m in models}
        assert list(by_id) == [
            'acp/gemini-5-nova',
            'acp/agy-plain-high',
            'acp/agy-no-effort',
            'acp/gemini-4-carbon',
        ], models
        assert by_id['acp/gemini-5-nova']['wire'] == 'acp'
        assert by_id['acp/gemini-5-nova']['efforts'] == ['low', 'high', 'max']
        assert by_id['acp/gemini-5-nova']['contextWindow'] == 1500000
        assert 'efforts' not in by_id['acp/agy-plain-high']
        assert by_id['acp/agy-no-effort']['contextWindow'] == 512000
        assert by_id['acp/gemini-4-carbon']['efforts'] == ['low', 'medium', 'high']

        sess = 'sessions/' + api(url, 'local', 'sessions',
                                 dict(model='acp/gemini-5-nova#effort=high'), status=201)['id']
        assert api(url, 'local', sess + '/context')['advertisedWindow'] == 1500000
        r1 = api(url, 'local', sess + '/prompt', dict(message='turn 1'))
        assert r1['text'] == 'gemini-5-nova:high', r1
        api(url, 'local', sess, dict(model='acp/gemini-5-nova#effort=low'), method='PATCH')
        r2 = api(url, 'local', sess + '/prompt', dict(message='turn 2'))
        assert r2['text'] == 'gemini-5-nova:low', r2
        calls = list(map(json.loads, (work / 'calls').read_text().splitlines()))
        assert len(calls) == 2 and calls[0]['pid'] == calls[1]['pid'] and calls[1]['changes'] == 1, calls
    finally:
        server.terminate()
        server.wait(timeout=5)

    # 6. Peer returning only models.availableModels (no configOptions).
    cache.unlink()
    (work / 'avail-only').touch()
    assert run('acp', 'models').splitlines() == ['avail-only-1', 'avail-only-2']
    assert cache.read_text().splitlines() == ['avail-only-1\t0', 'avail-only-2\t0\t300000']
    (work / 'avail-only').unlink()


def test_offline_fallback(cmd, work):
    # 7a. No agy on PATH, no cache -> offline 23-entry fallback, no cache created.
    offline_env = dict(HOME=str(work), PATH='/nonexistent')
    cache = work / '.abra' / 'agy-models'
    out = subprocess.run([*cmd, 'acp', 'models'], cwd=work, env=offline_env,
                         capture_output=True, text=True, timeout=10, check=True).stdout.splitlines()
    assert len(out) == 23 and out[0] == 'gemini-4-neon-high' and 'claude-sonnet-5-5-high' in out, out
    assert 'gemini-4-carbon-xhigh' not in out
    assert not cache.exists()

    server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'local',
                               '--provider', 'acp'], env=offline_env, cwd=work,
                              stderr=subprocess.PIPE, text=True)
    try:
        url = server.stderr.readline().strip().split()[-1]
        models = api(url, 'local', 'models')
        ids = [m['id'] for m in models]
        assert len(ids) == 23 and ids[0] == 'acp/gemini-4-neon-high' and 'acp/claude-sonnet-5-5-high' in ids, ids
        assert 'acp/gemini-4-carbon-xhigh' not in ids
    finally:
        server.terminate()
        server.wait(timeout=5)

    # 7b. agy present but returns JSON-RPC error on session/new -> offline fallback.
    install_mock_agy(work)
    (work / 'fail-new').touch()
    env = dict(HOME=str(work), PATH=str(work))
    out2 = subprocess.run([*cmd, 'acp', 'models'], cwd=work, env=env,
                          capture_output=True, text=True, timeout=10, check=True).stdout.splitlines()
    assert len(out2) == 23 and out2[0] == 'gemini-4-neon-high', out2
    assert not cache.exists()

    # 7c. agy offline/failing, but valid cache already exists -> preserves cached catalog.
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text('cached-nova\t20\t900000\n')
    out3 = subprocess.run([*cmd, 'acp', 'models'], cwd=work, env=env,
                          capture_output=True, text=True, timeout=10, check=True).stdout.splitlines()
    assert out3 == ['cached-nova'], out3
    server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'local',
                               '--provider', 'acp'], env=env, cwd=work,
                              stderr=subprocess.PIPE, text=True)
    try:
        url = server.stderr.readline().strip().split()[-1]
        models = api(url, 'local', 'models')
        assert len(models) == 1 and models[0]['id'] == 'acp/cached-nova', models
        assert models[0]['efforts'] == ['low', 'high'] and models[0]['contextWindow'] == 900000
    finally:
        server.terminate()
        server.wait(timeout=5)

    # 7d. agy offline/failing AND corrupt cache -> rejects corrupt cache, uses offline fallback.
    cache.write_bytes(b'corrupt\x00line')
    out4 = subprocess.run([*cmd, 'acp', 'models'], cwd=work, env=env,
                          capture_output=True, text=True, timeout=10, check=True).stdout.splitlines()
    assert len(out4) == 23 and out4[0] == 'gemini-4-neon-high', out4

    # 7e. TUI /model offline fallback groups static variants cleanly without crashing.
    tty = Terminal([*cmd, '--no-plugins', '--provider', 'acp'], work, path='/nonexistent')
    try:
        tty.expect(b'Google Antigravity ACP')
        tty.send(b'/model\rcarbon\r')
        tty.expect('Select effort · Gemini 4 Carbon'.encode())
        levels = tty.expect(b'Esc cancel')
        assert b'high' in levels and b'xhigh' not in levels, levels
        tty.send(b'low\r')
        tty.expect('Switched model -> Google Antigravity ACP/Gemini 4 Carbon · low'.encode())
        tty.send(b'/quit\r')
        assert tty.proc.wait(timeout=5) == 0
    finally:
        tty.close()


if __name__ == '__main__':
    if Path(sys.argv[0]).name == 'agy':
        sys.exit(agy_peer())
    command = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    command[0] = shutil.which(command[0])
    with tempfile.TemporaryDirectory() as tmp1:
        test_live_discovery(command, Path(tmp1))
    with tempfile.TemporaryDirectory() as tmp2:
        test_offline_fallback(command, Path(tmp2))
    print('PASS agy dynamic model/effort discovery and offline fallback:', *command)
