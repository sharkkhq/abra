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
        raw = self.rfile.read(int(self.headers['Content-Length']))
        obj = json.loads(raw.decode('utf-8'))
        self.server.requests.append(obj)
        if self.path in ('/api/chat', '/v1/completions') or 'optional fixture' in str(obj):
            status, mime = 200, 'application/json'
            if self.path == '/api/chat':
                mime = 'application/x-ndjson'
                if obj['messages'][-1]['role'] == 'user':
                    message = dict(role='assistant', content='', tool_calls=[dict(function=dict(name='read', arguments=dict(path='a.txt')))])
                    chunks = [dict(message=message, done=False)]
                else:
                    chunks = [dict(message=dict(content=s), done=False) for s in ('na', 'tive')]
                chunks.append(dict(message=dict(content=''), done=True, done_reason='stop', prompt_eval_count=40, eval_count=2))
                data = '\n'.join(map(json.dumps, chunks)).encode()
            elif self.path == '/v1/completions':
                mime = 'text/event-stream'
                data = b'data: {"choices":[{"text":"leg"}]}\n\ndata: {"choices":[{"text":"acy","finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            elif 'stream_options' in obj:
                status = 422
                data = b'{"error":{"message":"stream_options not supported"}}'
            elif 'parallel_tool_calls' in obj:
                status = 400
                data = b'{"error":{"message":"unknown field parallel_tool_calls"}}'
            else:
                data = json.dumps(dict(choices=[dict(message=dict(content='compatible'))]), indent=2).encode()
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if 'attachment fixture' in str(obj):
            if 'contents' in obj:
                data = json.dumps({'candidates': [{'content': {'parts': [{'text': 'ok'}]}, 'finishReason': 'STOP'}]}).encode()
            elif 'input' in obj:
                data = b'data: {"type":"response.output_text.delta","delta":"ok"}\n\ndata: {"type":"response.completed","response":{"status":"completed"}}\n\n'
            else:
                data = b'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"ok"}}\n\ndata: {"type":"message_stop"}\n\n'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json' if 'contents' in obj else 'text/event-stream')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        last = obj['messages'][-1]
        if last['content'].endswith('private failure fixture'):
            data = json.dumps({'error': {'message': 'Failed to parse the request body as JSON: messages[32].content: invalid unicode code point at line 1 column 176546 private-error-body'}}).encode()
            self.send_response(400)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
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
        elif last['role']=='user' and last['content'].endswith('utf8 binary tools'):
            utf8_sh = ('s="€€€€€€€€€€"; s=$s$s$s$s$s$s$s$s$s$s; s=$s$s$s$s$s$s$s$s$s$s; '
                       'printf "%s%s%s%s%s%s" "$s" "$s" "$s" "$s" "$s" "$s"')
            delta = dict(tool_calls=[
                dict(index=0,id='utf-sh-trunc',type='function',
                     function=dict(name='bash',arguments=json.dumps({'command':utf8_sh}))),
                dict(index=1,id='utf-ch-trunc',type='function',
                     function=dict(name='chai',arguments=json.dumps({'code':'print("€" * 12000)'}))),
                dict(index=2,id='utf-sh-bin',type='function',
                     function=dict(name='bash',arguments=json.dumps({'command':r"printf 'pre\200mid\377post\n'"}))),
                dict(index=3,id='utf-ch-bin',type='function',
                     function=dict(name='chai',arguments=json.dumps({'code':'print(tools.bash("printf \'pre\\\\200mid\\\\377post\\\\n\'"))'}))),
            ])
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
                             dict(id='family/large',context_length=1000000,pricing={'prompt':'0.000001','completion':'0.000003'},supported_parameters=['tools','parallel_tool_calls']),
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
        assert info['pricing'] == '$0.000001/$0.000003 in/out per token'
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
        assert 'Chai for predictable dependent steps' in prompt and 'use the chai tool first' not in prompt and 'MCP runs' not in prompt
        tools = {t['function']['name']:t['function']['description'] for t in first['tools']}
        assert 'chai' in tools and '/bin/sh' in tools['bash'] and 'exit status' in tools['bash']
        assert 'small, frequent commits' in prompt
        assert all(s not in prompt.lower() for s in ('review', 'push', 'gemini 4', 'deepseek'))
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
    subprocess.run([*cmd,'--no-session','--system-prompt','system','-p','brief'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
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
    policy.write_text('[code_mode]\nchai = false\n')
    subprocess.run([*cmd,'--no-session','--no-plugins','-p','brief'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    native = {t['function']['name']: t['function']['description'] for t in mock.requests[-1]['tools']}
    assert 'chai' not in native and 'preconditions' in native['bash']
    policy.unlink()

    # Built-in Allonsy needs no plugin files. Generic guidance appears once.
    subprocess.run([*cmd,'--no-session','--subagents','--code-mode','hybrid','-p','Fix it. carte blanche!'],
                   cwd=root,env=env,check=True,capture_output=True,timeout=8)
    body = mock.requests[-1]
    prompt = body['messages'][0]['content']
    assert prompt.count('tradeoffs and invariants')==1 and 'Delegate only substantial' in prompt
    assert 'Chai for predictable dependent steps' in prompt and 'already in context' in prompt
    assert 'one tool call per response' in prompt and 'concurrently' not in prompt
    assert 'When delegating:' not in prompt and 'Gemini 4' not in prompt
    expanded = body['messages'][-1]['content']
    assert expanded.endswith('Fix it. carte blanche!')
    git = 'In Git repositories, make small, frequent commits.'
    assert prompt.count(git) == 1 and git not in expanded
    assert all(s not in (prompt+expanded).lower() for s in ('push','skill:abradelegate'))
    tools = {tool['function']['name']:tool['function']['description'] for tool in body['tools']}
    assert 'api()' in tools['chai'] and 'non-overlapping' in tools['edit']
    assert '/bin/sh' in tools['bash'] and 'exit status' in tools['bash']
    prefs = root/'.abra/plugin-data/allonsy.json'
    prefs.parent.mkdir(exist_ok=True)
    prefs.write_text(json.dumps({'roles': {'implementer':['custom-model', {'id':'demo/family/large','name':'fake'}],
                                            'reviewer':['demo/family/large#effort=max'],'problemSolver':[]}}))
    subprocess.run([*cmd,'--no-session','--no-plugins','--subagents','-p','small edit. allons-y!'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    prompt = mock.requests[-1]['messages'][0]['content']
    for text in (prompt, mock.requests[-1]['messages'][-1]['content']):
        assert 'demo/family/large' in text and 'for implementation' in text, text
        assert all(name not in text for name in ('custom-model', 'fake', '#effort=max', 'adversarial review'))
    # The configured default isn't evidence of availability after a catalog change.
    mock.catalog = {'data': [dict(id='different')]}
    subprocess.run([*cmd,'--no-session','--subagents','-p','allons-y!'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    assert 'When delegating:' not in mock.requests[-1]['messages'][0]['content']
    assert mock.requests[-1]['messages'][-1]['content'].endswith('allons-y!')
    prefs.write_text(json.dumps({'invariants_enabled':False,'triggers':{'veritas!':'custom instruction'}}))
    subprocess.run([*cmd,'--no-session','--subagents','-p','veritas! laconic!'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    body = mock.requests[-1]
    assert 'When delegating:' not in body['messages'][0]['content']
    assert body['messages'][0]['content'].count(git) == 1
    assert body['messages'][-1]['content'].endswith('custom instruction laconic!')
    toml = root/'.abra/allonsy.toml'
    toml.write_text('git_guidance = "TOML guidance"\n[roles]\nproblem_solver = ["demo/different"]\n'
                    '[triggers]\n"veritas!" = "TOML shortcut"\n')
    subprocess.run([*cmd,'--no-session','--no-plugins','--subagents','-p','veritas!'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    body = mock.requests[-1]
    assert 'TOML guidance' in body['messages'][0]['content'] and 'Reserve different' in body['messages'][0]['content']
    assert body['messages'][-1]['content'].endswith('TOML shortcut')
    toml.write_text('[roles]\nimplementer = false\n')
    invalid = subprocess.run([*cmd,'--no-session','-p','veritas!'],cwd=root,env=env,check=True,capture_output=True,timeout=8)
    assert b'allonsy.toml' in invalid.stderr and mock.requests[-1]['messages'][-1]['content'].endswith('veritas!')
    toml.unlink()
    (root/'made').unlink()
    config.write_text(settings)
    for prompt in ('duplicate ids','truncated batch'):
        failed = subprocess.run([*cmd,'--no-session','--no-plugins','-p',prompt],cwd=root,env=env,capture_output=True,timeout=8)
        assert failed.returncode and not (root/'made').exists(), (prompt,failed.stderr)

    # Native shell/Chai UTF-8 truncation and invalid binary byte U+FFFD repair
    # must preserve valid provider JSON and persisted session history.
    mock.catalog = {'data': [dict(id='family/large',context_length=1000000,supported_parameters=['tools','parallel_tool_calls'])]}
    p = subprocess.Popen([*cmd,'serve','--port','0','--token','fixture','--no-plugins','--code-mode','hybrid'],
                         env=env,cwd=root,stderr=subprocess.PIPE,text=True)
    try:
        url = p.stderr.readline().split()[-1]
        utf_path = 'sessions/' + api(url,'fixture','sessions',{},status=201)['id']
        before = len(mock.requests)
        reply = api(url,'fixture',utf_path + '/prompt',{'message': 'utf8 binary tools'})
        assert reply['text'] == 'done' and len(mock.requests) == before + 2
        tool_msgs = mock.requests[-1]['messages'][-4:]
        assert [m['tool_call_id'] for m in tool_msgs] == ['utf-sh-trunc', 'utf-ch-trunc', 'utf-sh-bin', 'utf-ch-bin']
        sh_trunc, ch_trunc, sh_bin, ch_bin = [m['content'] for m in tool_msgs]
        assert sh_trunc.startswith('€') and '[truncated ' in sh_trunc and '\ufffd' not in sh_trunc, repr(sh_trunc[:120])
        assert sh_trunc.split('\n[exit 0', 1)[0].rstrip('\n').endswith('€'), repr(sh_trunc[-80:])
        assert ch_trunc.startswith('€') and '[truncated ' in ch_trunc and '\ufffd' not in ch_trunc, repr(ch_trunc[:120])
        assert 'pre\ufffdmid\ufffdpost\n' in sh_bin and 'not valid UTF-8' not in sh_bin, repr(sh_bin)
        ch_parsed = json.loads(ch_bin)
        assert ch_parsed['exit_code'] == 0 and 'pre\ufffdmid\ufffdpost\n' in ch_parsed['output'], repr(ch_parsed)

        saved = api(url,'fixture',utf_path + '/save',{})['id']
        hist = api(url,'fixture',utf_path + '/history/' + saved)['messages']
        assert hist == api(url,'fixture',utf_path)['messages']
        hist_tools = [m['content'] for m in hist if m.get('role') == 'tool']
        assert hist_tools == [sh_trunc, ch_trunc, sh_bin, ch_bin]
        assert api(url,'fixture',utf_path + '/prompt',{'message': 'history replay'})['text'] == 'done'
        replay_tools = [m['content'] for m in mock.requests[-1]['messages'] if m.get('role') == 'tool']
        assert replay_tools == [sh_trunc, ch_trunc, sh_bin, ch_bin]
    finally:
        p.terminate()
        p.wait(timeout=5)

    log = root/'.abra/failures.jsonl'
    # The duplicate-ID and truncated batches above already failed at the provider boundary.
    prior = log.read_text()
    assert [json.loads(s)['reason'] for s in prior.splitlines()] == ['invalid_response', 'truncated_tools']
    def reject():
        result = subprocess.run([*cmd,'--no-session','--no-plugins','-p','private failure fixture'],
                                cwd=root,env=env,capture_output=True,timeout=8)
        assert result.returncode and b'private-error-body' in result.stderr, result
        return result.stderr
    reject()
    reject()
    assert log.stat().st_mode & 0o777 == 0o600
    text = log.read_text()
    assert 'private' not in text and 'test' not in text
    assert text.startswith(prior)
    records = [json.loads(line) for line in text[len(prior):].splitlines()]
    assert len(records) == 2 and records[0]['pid'] != records[1]['pid']
    for entry in records:
        assert entry['failure'] == 'provider' and entry['http_status'] == 400
        assert entry['model'] == 'family/large' and entry['reason'] == 'invalid_unicode'
        assert (entry['message_index'],entry['line'],entry['column']) == (32,1,176546)
    log.unlink()
    log.symlink_to(root/'a.txt')
    assert b'could not append' in reject() and (root/'a.txt').read_text() == 'alfa'

    for wire, expected in [('openai-legacy', 'legacy'), ('ollama', 'native'), ('openai-compat', 'compatible')]:
        native = wire == 'ollama'
        mock.catalog = {'models': [dict(model='family/large', context_length=8192)]} if native else {'data': [dict(name='family/large', context_length=8192, supports_parallel_tool_calls=True)]}
        config.write_text(settings.replace('openai-compat', wire).replace(base, base[:-3] if native else base))
        mock.requests.clear()
        p = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'fixture', '--no-plugins'], env=env, cwd=root,
                             stderr=subprocess.PIPE, text=True)
        try:
            url = p.stderr.readline().split()[-1]
            target = 'sessions/' + req('sessions', {'ephemeral': True}, status=201)['id']
            assert req(target + '/context')['advertisedWindow'] == 8192
            assert mock.lookups[-1] == ('/api/tags' if native else '/v1/models')
            message = 'optional fixture'
            if native:
                png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
                message = dict(text='[file: image.png #1123456789abcdef01234567] optional fixture',
                               files=[dict(mime='image/png', data=png)])
            result = req(target + '/prompt', {'message': message})
            assert result['text'] == expected, result
            first = mock.requests[0]
            assert first['model'] == 'family/large' and first['stream']
            if native:
                assert first['tools'] and 'stream_options' not in first
                assert first['messages'][-1]['images'] == [png] and isinstance(first['messages'][-1]['content'], str)
                call, tool = mock.requests[1]['messages'][-2:]
                assert call['tool_calls'][0]['function']['arguments'] == {'path': 'a.txt'}
                assert tool['tool_name'] == 'read' and 'alfa' in tool['content']
            elif wire == 'openai-legacy':
                assert first['prompt'].endswith('optional fixture\nassistant:') and 'tools' not in first and 'messages' not in first
            else:
                assert len(mock.requests) == 3 and 'stream_options' in first and first['parallel_tool_calls']
                assert mock.requests[1] == {k: v for k, v in first.items() if k != 'stream_options'}
                assert mock.requests[2] == {k: v for k, v in mock.requests[1].items() if k != 'parallel_tool_calls'}
        finally:
            p.terminate()
            p.wait(timeout=5)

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
            text = 'attachment fixture [file: doc.pdf #0123456789abcdef01234567]'
            data = 'JVBERi0xLjQK'
            message = dict(text=text, files=[dict(mime='application/pdf', data=data)])
            req(target+'/prompt', {'message': dict(text=text, files=[])}, status=400)
            req(target+'/prompt', {'message': message})
            obj = mock.requests[-1]
            if wire == 'anthropic':
                assert obj['messages'][-1]['content'][1] == dict(type='document', source=dict(type='base64', media_type='application/pdf', data=data))
            elif wire == 'gemini':
                assert obj['contents'][-1]['parts'][1] == dict(inlineData=dict(mimeType='application/pdf', data=data))
            else:
                assert obj['input'][-1]['content'][1]['file_data'] == 'data:application/pdf;base64,' + data
            history = req(target)['messages']
            assert history[0]['content'] == text and data not in str(history)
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
