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


def peer():
    sid = str(os.getpid())
    for line in sys.stdin:
        req = json.loads(line)
        method, params = req['method'], req['params']
        result = {}
        if method == 'initialize':
            result = {'protocolVersion': 1, 'agentCapabilities': {}}
        elif method == 'session/new':
            result = {'sessionId': sid}
        elif method == 'session/prompt':
            text = params['prompt'][-1]['text']
            with open('requests', 'a') as f:
                print(json.dumps([sid, text]), file=f)
            send(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text='ack'))))
            result = {'stopReason': 'end_turn'}
        else:
            assert method in ('session/set_model', 'session/set_config_option'), method
        send(id=req['id'], result=result)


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
        history(cmd, work, env)
    print('ACP protocol passed:', *cmd)


if __name__ == '__main__':
    if sys.argv[1] == 'acp':
        peer()
    else:
        main()
