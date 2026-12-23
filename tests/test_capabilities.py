"""Exercise model metadata, request policy, and ordered results with real Abra workers."""
import http.server
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
from test_server import api


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.lookups.append(self.path)
        if self.server.catalog is None:
            self.send_error(404)
            return
        data = json.dumps(self.server.catalog).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        obj = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(obj)
        last = obj['messages'][-1]
        reason = 'tool_calls'
        if last['role']=='user' and last['content'].endswith(('batch please','duplicate ids','truncated batch')):
            def call(index, name, **args):
                return dict(index=index,id=f'job-{index}',type='function',
                            function=dict(name=name,arguments=json.dumps(args)))
            # Out-of-order stream indexes, including a packed read and a failed lookup.
            calls = [call(2,'read',path='missing'),call(0,'read',paths=['a.txt','b.txt']),
                     call(1,'write',path='made',content='ok')]
            if last['content'].endswith('duplicate ids'):
                calls[0]['id'] = calls[2]['id']
            if last['content'].endswith('truncated batch'):
                reason = 'length'
            delta = dict(tool_calls=calls)
        elif last['role']=='user' and last['content'].endswith('two shells'):
            delta = dict(tool_calls=[dict(index=i,id=f'sh-{i}',type='function',
                         function=dict(name='bash',arguments=json.dumps({'command':f'touch effect-{i}'}))) for i in (0,1)])
        else:
            delta = dict(content='done')
        chunk = dict(choices=[dict(delta=delta,finish_reason=reason if 'tool_calls' in delta else 'stop')])
        data = ('data: '+json.dumps(chunk)+'\n\ndata: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run(cmd, root, mock):
    env = dict(HOME=str(root),PATH=os.environ['PATH'])
    (root/'a.txt').write_text('alfa')
    (root/'b.txt').write_text('bravo')
    (root/'.abra').mkdir()
    config = root/'.abra/providers.toml'
    base = f'http://127.0.0.1:{mock.server_port}/v1'
    settings = ('version = 1\nactive = "demo"\n[[provider]]\nname = "demo"\nwire = "openai-compat"\n'
                f'base_url = "{base}"\napi_key = "test"\ndefault_model = "family/large"\n')
    config.write_text(settings)
    mock.catalog = {'data': [dict(id='family/large-other',context_length=999),
                             dict(id='family/large',context_length=1000000,supported_parameters=['tools','parallel_tool_calls']),
                             dict(id='small',max_model_len=4096,context_length=32768,supports_parallel_tool_calls=False),
                             dict(id='local',meta=dict(n_ctx=8192,n_ctx_train=40960)),
                             dict(id='opaque',context_window=-3,max_tokens=17,capabilities=dict(tools=True)),
                             dict(id='deepseek-flash',context_window=512000,max_output_tokens=393216)]}
    mock.requests, mock.lookups = [], []
    p = subprocess.Popen([*cmd,'serve','--port','0','--token','fixture','--no-plugins'],env=env,cwd=root,
                         stderr=subprocess.PIPE,text=True)
    try:
        url = p.stderr.readline().split()[-1]
        def req(*args, **kwargs):
            return api(url,'fixture',*args,**kwargs)
        path = 'sessions/'+req('sessions',{},status=201)['id']
        # Lazy lookup: no model traffic at launch or empty session creation.
        assert not mock.lookups
        info = req(path+'/context')
        assert info['contextWindow']==info['advertisedWindow']==1000000 and info['parallelToolCalls'] is True, info
        reply = req(path+'/prompt',{'message':'batch please'})
        assert reply['text']=='done' and reply['contextWindow']==1000000
        assert mock.lookups==['/v1/models'] and len(mock.requests)==2, mock.lookups
        first, follow = mock.requests
        assert first['parallel_tool_calls'] is True and first['messages'][0]==follow['messages'][0]
        prompt = first['messages'][0]['content']
        assert prompt.startswith('You are Abra,') and 'concise and direct' in prompt
        assert 'independent' in prompt and 'one read(paths=' in prompt and 'Wait for prerequisite results' in prompt
        assert 'tradeoffs and invariants' in prompt and 'focused tests' in prompt
        assert 'read(ranges=' in prompt and 'already in context' in prompt
        assert 'Do not search for patch utilities' in prompt and 'Adjacent bash' in prompt
        assert 'Chai' not in prompt and 'MCP runs' not in prompt
        tools = {t['function']['name']:t['function']['description'] for t in first['tools']}
        assert 'chai' not in tools and 'preconditions' in tools['bash'] and 'exit status' in tools['bash']
        assert all(s not in prompt.lower() for s in ('review', 'commit', 'push', 'gemini 4', 'deepseek'))
        assert (root/'made').read_text()=='ok'
        results = follow['messages'][-3:]
        assert [r['tool_call_id'] for r in results]==['job-0','job-1','job-2']
        assert 'alfa' in results[0]['content'] and 'bravo' in results[0]['content']
        assert 'Wrote' in results[1]['content'] and 'Error' in results[2]['content']

        def switch(model, **options):
            req(path,dict(model='demo/'+model,**options),method='PATCH')
            return req(path+'/context')
        # A model switch must not depend on how quickly the idle worker exits.
        old, = Path(f'/proc/{p.pid}/task/{p.pid}/children').read_text().split()
        os.kill(int(old),signal.SIGSTOP)
        try:
            info = switch('small')
        finally:
            os.kill(int(old),signal.SIGCONT)
        assert info['contextWindow']==4096 and info['parallelToolCalls'] is False, info
        req(path+'/prompt',{'message':'two shells'})
        prompt = mock.requests[-1]['messages'][0]['content']
        assert 'one tool call per response' in prompt and 'one read(paths=' in prompt
        assert 'Group independent tool calls' not in prompt and 'concurrently' not in prompt
        assert 'parallel_tool_calls' not in mock.requests[-1]
        assert (root/'effect-0').exists() and not (root/'effect-1').exists()
        assert 'Skipped:' in mock.requests[-1]['messages'][-1]['content']
        assert switch('local')['contextWindow']==8192
        info = switch('opaque',readOnly=True)
        assert info['contextWindow']==1000000 and info['parallelToolCalls'] is None
        req(path+'/prompt',{'message':'brief'})
        assert {t['function']['name'] for t in mock.requests[-1]['tools']}=={'read','grep'}
        prompt = mock.requests[-1]['messages'][0]['content']
        assert prompt.startswith('You are Abra,') and 'concise and direct' in prompt
        assert 'Read-only:' in prompt and all(s not in prompt for s in ('edit(', 'bash', 'commit', 'Delegate'))
        assert 'parallel_tool_calls' not in mock.requests[-1]
        assert switch('deepseek-flash#effort=low')['contextWindow']==512000
        req(path+'/prompt',{'message':'brief'})
        body = mock.requests[-1]
        assert body['model']=='deepseek-flash' and body['reasoning_effort']=='low'
        assert body['thinking']=={'type':'enabled'}
        mock.catalog = None
        assert switch('deepseek-flash#effort=low',reload=True)['contextWindow']==1048576
        assert switch('deepseek-flash-other')['contextWindow']==1000000
        assert switch('claude-unknown')['contextWindow']==1000000
        mock.catalog = {'data':[dict(id='small',context_window=4096,parallel_tool_calls=True)]}
        info = switch('small',contextWindow=64000)
        assert (info['contextWindow'],info['advertisedWindow'])==(64000,4096), info
        assert len(mock.lookups)==9, mock.lookups
        for model in ('deepseek-v4-pro#effort=none', 'deepseek-v4-pro', 'opaque#effort=high'):
            switch(model)
            req(path+'/prompt',{'message':'brief'})
            body = mock.requests[-1]
            assert body['model']==model.removesuffix('#effort=none') and 'reasoning_effort' not in body
            if model.endswith('#effort=none'):
                assert body['thinking']=={'type':'disabled'}
            else:
                assert 'thinking' not in body
    finally:
        p.terminate()
        p.wait(timeout=5)

    # Per-provider overrides control both the wire and default prompt, even
    # when metadata disagrees. A full system override stays byte-exact.
    for setting in (True,False):
        config.write_text(settings+f'parallel_tool_calls = {str(setting).lower()}\n')
        mock.catalog = {'data':[dict(id='family/large',parallel_tool_calls=not setting)]}
        subprocess.run([*cmd,'--no-session','--no-plugins','-p','brief'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
        assert mock.requests[-1]['parallel_tool_calls'] is setting
        assert ('one tool call per response' in mock.requests[-1]['messages'][0]['content']) != setting
    (root/'system').write_text('Custom only')
    subprocess.run([*cmd,'--no-session','--no-plugins','--system-prompt','system','-p','brief'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    assert mock.requests[-1]['messages'][0]['content']=='Custom only'

    policy = root/'.abra/settings.toml'
    policy.write_text('[code_mode]\nchai = true\ninsist = true\n')
    for flags, active in [([],True), (['--readonly'],False), (['--code-mode','off'],False),
                          (['--system-prompt','system'],True)]:
        subprocess.run([*cmd,'--no-session','--no-plugins',*flags,'-p','brief'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
        body = mock.requests[-1]
        prompt = body['messages'][0]['content']
        assert prompt.count('use the chai tool first') == int(active), prompt
        assert ('chai' in [t['function']['name'] for t in body['tools']]) == active
        if '--system-prompt' in flags:
            assert prompt.startswith('Custom only\n')
    policy.unlink()

    # Model assignments come from Allonsy. Generic guidance appears once.
    plugin = root/'.abra/plugins/allonsy/plugin.py'
    plugin.parent.mkdir(parents=True)
    plugin.symlink_to(Path(__file__).resolve().parents[1]/'plugins/allonsy/plugin.py')
    subprocess.run([*cmd,'--no-session','--subagents','--code-mode','hybrid','-p','Fix it. carte blanche!'],
                   cwd=root,env=env,check=True,capture_output=True,timeout=8)
    body = mock.requests[-1]
    prompt = body['messages'][0]['content']
    assert prompt.count('tradeoffs and invariants')==1 and 'Delegate only substantial' in prompt
    assert 'Chai for predictable dependent steps' in prompt and 'already in context' in prompt
    assert 'one tool call per response' in prompt and 'concurrently' not in prompt
    assert 'When delegating:' in prompt and 'cross-review' in prompt and 'Gemini 4 Hydrogen' in prompt
    expanded = body['messages'][-1]['content']
    assert 'cross-review' in expanded and 'adversarial review' in expanded
    git = 'In Git repositories, make small, frequent commits.'
    assert prompt.count(git) == 1 and git not in expanded
    assert all(s not in (prompt+expanded).lower() for s in ('push','skill:abradelegate'))
    tools = {tool['function']['name']:tool['function']['description'] for tool in body['tools']}
    assert 'api()' in tools['chai'] and 'non-overlapping' in tools['edit']
    assert '/bin/sh' in tools['bash'] and 'exit status' in tools['bash']
    prefs = root/'.abra/plugin-data/allonsy.json'
    prefs.parent.mkdir(exist_ok=True)
    prefs.write_text(json.dumps({'roles': {'implementer':['custom-model'],'reviewer':[],'problemSolver':[]}}))
    subprocess.run([*cmd,'--no-session','--subagents','-p','small edit'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    prompt = mock.requests[-1]['messages'][0]['content']
    assert 'custom-model' in prompt and 'review' not in prompt and 'Gemini 4' not in prompt
    prefs.write_text(json.dumps({'invariants_enabled':False,'triggers':{'veritas!':'custom instruction'}}))
    subprocess.run([*cmd,'--no-session','--subagents','-p','veritas! laconic!'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    body = mock.requests[-1]
    assert 'When delegating:' not in body['messages'][0]['content']
    assert body['messages'][0]['content'].count(git) == 1
    assert body['messages'][-1]['content'].endswith('custom instruction laconic!')
    (root/'made').unlink()
    config.write_text(settings)
    for prompt in ('duplicate ids','truncated batch'):
        failed = subprocess.run([*cmd,'--no-session','--no-plugins','-p',prompt],cwd=root,env=env,capture_output=True,timeout=8)
        assert failed.returncode and not (root/'made').exists(), (prompt,failed.stderr)

    # Input and output fields have different meanings. Match only the selected
    # model and keep provider overrides and discovery results separate.
    for wire, route, catalog, wanted in [
        ('anthropic','/v1/models',dict(data=[dict(id='chosen',max_input_tokens=210000,max_tokens=8192)]),210000),
        ('gemini','/v1beta/models',dict(models=[dict(name='models/chosen',inputTokenLimit=750000,outputTokenLimit=1024)]),750000),
        ('openai-responses','/models',dict(data=[dict(id='chosen',capabilities=dict(limits=dict(max_context_window_tokens=333333)))]),333333),
    ]:
        mock.catalog = catalog
        config.write_text(settings.replace('openai-compat',wire).replace('family/large','chosen').replace(base,base[:-3]))
        p = subprocess.Popen([*cmd,'serve','--port','0','--token','fixture','--no-plugins'],env=env,cwd=root,
                             stderr=subprocess.PIPE,text=True)
        try:
            url = p.stderr.readline().split()[-1]
            target = 'sessions/'+req('sessions',{'ephemeral':True},status=201)['id']
            info = req(target+'/context')
            assert mock.lookups[-1]==route and info['advertisedWindow']==info['contextWindow']==wanted, (wire,info,mock.lookups[-1])
        finally:
            p.terminate()
            p.wait(timeout=5)


if __name__=='__main__':
    cmd = [*sys.argv[1:-1],str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(('127.0.0.1',0),Provider) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            run(cmd,Path(tmp),server)
        finally:
            server.shutdown()
    print('PASS model capabilities and ordered batches:',*cmd)
