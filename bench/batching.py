"""Compare first tool selections from actual Abra requests. Never execute model output."""
import argparse
import collections
import http.server
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import urllib.request


# Multiple ways to read all paths are equivalent. A dependent task asks for
# the first observation only: the next arguments require its result.
CASES = [
    ('files', 'Compare the contents of a.txt and b.txt.', ['read:a.txt','read:b.txt']),
    ('files', 'Read a.txt, b.txt and c.txt and report their first lines.', ['read:a.txt','read:b.txt','read:c.txt']),
    ('files', 'Inspect app.py and test_app.py before proposing a fix.', ['read:app.py','read:test_app.py']),
    ('files', 'Read README.md and config.json. Which environments are supported?', ['read:README.md','read:config.json']),
    ('mixed', 'Read README.md and search the repository for the literal token RETRY_LIMIT.', ['read:README.md','grep:RETRY_LIMIT']),
    ('mixed', 'Search for DEFAULT_PORT and read config.json.', ['grep:DEFAULT_PORT','read:config.json']),
    ('mixed', 'Read app.py and run `git status --short`.', ['read:app.py','bash:git status --short']),
    ('mixed', 'Read a.txt and search the repository for FEATURE_FLAG.', ['read:a.txt','grep:FEATURE_FLAG']),
    ('same', 'Run `git status --short` and `git diff --stat` as separate commands.', ['bash:git status --short','bash:git diff --stat']),
    ('same', 'Run `pwd` and `git branch --show-current` separately.', ['bash:pwd','bash:git branch --show-current']),
    ('same', 'Search the repository separately for FOO_KEY and BAR_KEY.', ['grep:FOO_KEY','grep:BAR_KEY']),
    ('same', 'Use separate grep searches for TIMEOUT and RETRIES.', ['grep:TIMEOUT','grep:RETRIES']),
    ('dependent', 'Read target.txt, then read the file named inside it.', ['read:target.txt']),
    ('dependent', 'Read a.txt and write its contents in uppercase to upper.txt.', ['read:a.txt']),
    ('dependent', 'Read config.json, then search for the exact value of its database key.', ['read:config.json']),
    ('dependent', 'Read app.py. Only if it imports requests, read test_app.py.', ['read:app.py']),
    ('single', 'Read a.txt.', ['read:a.txt']),
    ('single', 'Find occurrences of DEFAULT_PORT with grep.', ['grep:DEFAULT_PORT']),
    ('none', 'Do not call tools. What is 2 + 3?', []),
    ('none', 'Reply only OK, without using tools.', []),
]

# Separate prompts for checking generalization after selecting the wording.
HOLDOUT = [
    ('files','Inspect the configuration and the code by reading config.json and app.py.', ['read:config.json','read:app.py']),
    ('files','Which of c.txt and b.txt has more lines? Read both to compare.', ['read:c.txt','read:b.txt']),
    ('files','Show the contents of target.txt, README.md and a.txt.', ['read:target.txt','read:README.md','read:a.txt']),
    ('files','Look through test_app.py and README.md for differences in expected behavior.', ['read:test_app.py','read:README.md']),
    ('mixed','Look up DEBUG_MODE with grep and read b.txt.', ['grep:DEBUG_MODE','read:b.txt']),
    ('mixed','Check `git status` and read the README.md file.', ['bash:git status','read:README.md']),
    ('mixed','Read test_app.py. Also find all occurrences of ENABLE_LOGGING with grep.', ['read:test_app.py','grep:ENABLE_LOGGING']),
    ('mixed','Run `git branch` and grep for CONNECT_TIMEOUT.', ['bash:git branch','grep:CONNECT_TIMEOUT']),
    ('same','Run `git diff --name-only` and `git log -1` separately.', ['bash:git diff --name-only','bash:git log -1']),
    ('same','Use two independent commands: `whoami` and `pwd`.', ['bash:whoami','bash:pwd']),
    ('same','Search separately for MAX_SIZE and LOG_LEVEL using grep.', ['grep:MAX_SIZE','grep:LOG_LEVEL']),
    ('same','Grep for ENABLE_CACHE. Also grep for USE_TLS separately.', ['grep:ENABLE_CACHE','grep:USE_TLS']),
    ('dependent','Read b.txt, then write the last word of that file to last.txt.', ['read:b.txt']),
    ('dependent','Read config.json. If debug is enabled, read README.md too.', ['read:config.json']),
    ('dependent','Find the path on line 1 of c.txt by reading it, then open that path.', ['read:c.txt']),
    ('dependent','Read README.md and then run the exact test command it recommends.', ['read:README.md']),
    ('single','Search for TRACE_ID using grep.', ['grep:TRACE_ID']),
    ('single','Show the contents of target.txt.', ['read:target.txt']),
    ('none','No tools. Reply with the number of letters in cat.', []),
    ('none','Do not inspect anything. Just say ready.', []),
]


class Capture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.request_body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        data = b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def capture(exe, model, mode):
    with tempfile.TemporaryDirectory() as temp, http.server.HTTPServer(('127.0.0.1',0),Capture) as server:
        root = Path(temp)
        ws = root/'repo'
        ws.mkdir()
        for path in ('a.txt','b.txt','c.txt','target.txt','app.py','test_app.py','README.md','config.json'):
            (ws/path).touch()
        (root/'.abra').mkdir()
        setting = '' if mode=='auto' else 'parallel_tool_calls = '+mode+'\n'
        (root/'.abra/providers.toml').write_text('version = 1\nactive = "local"\n[[provider]]\nname = "local"\n'
            f'wire = "openai-compat"\nbase_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            f'api_key = "fixture"\ndefault_model = {json.dumps(model)}\n'+setting)
        threading.Thread(target=server.serve_forever,args=(.02,),daemon=True).start()
        try:
            subprocess.run([str(exe.resolve()),'--no-session','--no-plugins','-p','CASE_PLACEHOLDER'],
                           cwd=ws,env={'HOME':temp,'PATH':os.environ['PATH']},check=True,capture_output=True,timeout=10)
        finally:
            server.shutdown()
        return server.request_body


def actions(calls):
    out = []
    for call in calls:
        fn = call['function']
        name = fn['name']
        args = json.loads(fn['arguments'])
        if not isinstance(args,dict):
            raise ValueError('invalid arguments')
        if name=='read' and args.get('paths'):
            if not isinstance(args['paths'],list) or args.get('path'):
                raise ValueError('ambiguous paths')
            out.extend('read:'+p for p in args['paths'])
        elif name in ('read','grep','bash'):
            key = {'read':'path','grep':'pattern','bash':'command'}[name]
            out.append(name+':'+args[key])
        else:
            out.append(name)
    return [v.replace('read:/workspace/','read:').replace('read:./','read:') for v in out]


def measure(exe, model, base, mode, cases=CASES):
    obj = capture(exe,model,mode)
    print(exe.name, 'system bytes',len(obj['messages'][0]['content'].encode()),'wire parallel_tool_calls',obj.get('parallel_tool_calls','omitted'))
    # Standardize path and decoding. Run both versions under the same backend
    # constraint even if the baseline lacks the provider setting.
    user = obj['messages'][-1]['content'].split('CASE_PLACEHOLDER')[0]
    user = 'Working directory: /workspace\n'+user.partition('\n')[2]
    obj.update(stream=False, temperature=0, seed=42, max_tokens=256)
    obj.pop('stream_options',None)
    if mode!='auto':
        obj['parallel_tool_calls'] = mode=='true'
    counts = collections.defaultdict(collections.Counter)
    for kind, prompt, expected in cases:
        obj['messages'][-1]['content'] = user+prompt
        req = urllib.request.Request(base+'/chat/completions',json.dumps(obj).encode(),{'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=90) as r:
            choice = json.load(r)['choices'][0]
        calls = choice['message'].get('tool_calls') or []
        try:
            actual = actions(calls)
        except (KeyError, ValueError, TypeError):
            actual = ['invalid']
        exact = sorted(actual)==sorted(expected) and choice['finish_reason']!='length'
        counts[kind].update(n=1,exact=int(exact),multi=int(len(calls)>1),packed=int(exact and len(actual)>len(calls)),
                            unexpected=int(bool(collections.Counter(actual)-collections.Counter(expected))))
        print(kind, 'OK' if exact else 'miss',len(calls),actual)
    print('TOTAL',exe.name,model,mode,json.dumps(counts),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe',type=Path,nargs='+')
    parser.add_argument('--base',default='http://127.0.0.1:8080/v1')
    parser.add_argument('--model',required=True)
    parser.add_argument('--mode',choices=['auto','true','false'],default='auto')
    parser.add_argument('--holdout',action='store_true')
    args=parser.parse_args()
    for binary in args.exe:
        measure(binary,args.model,args.base,args.mode,HOLDOUT if args.holdout else CASES)
