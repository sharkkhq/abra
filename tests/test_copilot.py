#!/usr/bin/env python3
"""Exercise OAuth handoff with a local CLI double. No external login or model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

from test_steering import Terminal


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
            ids = ['auto', 'auto', 'seat-only-high', 'mai-code-2', 'disabled', 'bad\nmodel']
            models = [dict(modelId=m, _meta={'copilotEnablement': 'disabled' if m == 'disabled' else 'enabled'}) for m in ids]
            models[3]['_meta']['maxContextWindowTokens'] = 262144
            result = dict(sessionId='copilot-session', models=dict(availableModels=models),
                          configOptions=[dict(id='model', currentValue='auto')])
            if params['mcpServers']:
                assert params['mcpServers'][0]['name'] == 'abra'
        elif method == 'session/set_config_option':
            key, value = params['configId'], params['value']
            if key == 'model':
                assert value in ('auto', 'mai-code-2', 'seat-only-high')
                if value == 'seat-only-high':
                    print(json.dumps(dict(jsonrpc='2.0', id=req['id'], error=dict(code=-32602, message='Unavailable'))), flush=True)
                    continue
                options = [dict(id='model', currentValue=value)]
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
        elif method == 'session/prompt':
            assert params['prompt'][-1]['text'].endswith('hello')
            update = dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text='OK'))
            print(json.dumps(dict(jsonrpc='2.0', method='session/update', params=dict(sessionId='copilot-session', update=update))), flush=True)
            result = dict(stopReason='end_turn')
        else:
            raise AssertionError(method)
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)
    return 0


def test(cmd, work):
    (work / 'copilot').symlink_to(Path(__file__).resolve())
    path = f'{work}:{os.environ["PATH"]}'
    env = dict(HOME=str(work), PATH=path, GH_TOKEN='unused-test-value')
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
    run('copilot', 'login')
    assert (work / 'login').read_text() == 'login'
    cache = config.with_name('copilot-models')
    cached = ['auto\t0', 'seat-only-high\t0', 'mai-code-2\t84\t262144']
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
        assert (work / 'picked').read_text() == 'mai-code-2' and (work / 'effort').read_text() == 'max'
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
    server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'local'],
                              env=env, cwd=work, stderr=subprocess.PIPE, text=True)
    try:
        url = server.stderr.readline().strip().split()[-1]
        tty = Terminal([*cmd, '--no-plugins', '--connect', url, '--token', 'local'], work, path=path)
        try:
            tty.expect(b'\x1b[?25h')
            tty.send(b'/model\rgithub-copilot/mai-code-2\r')
            tty.expect('Select effort · MAI Code 2'.encode())
            tty.send(b'low\r')
            tty.expect('Switched model -> GitHub Copilot/MAI Code 2 · low'.encode())
            tty.send(b'hello\r')
            tty.expect(b'OK')
            assert (work / 'effort').read_text() == 'low'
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
