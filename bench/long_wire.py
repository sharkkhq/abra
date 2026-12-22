"""Host-only, fixed-destination DeepSeek telemetry for the long-session run."""
import http.client
import json
import os
import re
import socketserver
import stat
import threading
import time
from pathlib import Path

from proxy import ProxyHandler, extract_request_metrics, parse_usage_and_tools

MODEL = 'deepseek-flash'


def key_file():
    p = Path.home() / '.abra/bench-deepseek.key'
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW), 'r') as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PermissionError('Use an owner-only regular file (0600)')
        key = f.read().strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError('Invalid key file')
    return key


def model_catalog(key):
    """Expose only the selected model's public capabilities to the workers."""
    conn = http.client.HTTPSConnection('api.deepseek.com', timeout=15)
    try:
        conn.request('GET', '/models', headers={'Authorization': 'Bearer '+key})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f'DeepSeek model catalog HTTP {response.status}')
        models = json.load(response)['data']
    finally:
        conn.close()
    selected = next((m for m in models if m.get('id')==MODEL), None)
    if not selected:
        raise RuntimeError(f'{MODEL} is not available')
    fields = ('id','object','owned_by','context_window','max_output_tokens','parallel_tool_calls')
    return {'object':'list', 'data':[{k:selected[k] for k in fields if k in selected}]}


def event(line):
    if line.startswith(b'data:'):
        line = line[5:].strip()
    try:
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, UnicodeError):
        return {}


def delta(ev):
    kind = ev.get('type')
    if kind == 'response.output_text.delta':
        return ev['delta']
    if kind == 'content_block_delta':
        return ev['delta'].get('text', '')
    if ev.get('choices'):
        choice = ev['choices'][0]
        return (choice.get('delta') or choice.get('message') or {}).get('content') or ''
    return ''


def metrics(meta, sse, raw):
    if not meta['is_responses']:
        return parse_usage_and_tools(meta['is_anthropic'], sse, raw)
    final = event(raw) if not sse else next((event(line).get('response', {}) for line in reversed(raw.splitlines())
                                            if line.startswith(b'data:') and b'"response.completed"' in line), {})
    usage = final.get('usage') or {}
    total = usage.get('input_tokens', 0)
    hits = (usage.get('input_tokens_details') or {}).get('cached_tokens', 0)
    names = [it.get('name', it['type']) for it in final.get('output', []) if it['type'].endswith('_call')]
    return dict(prompt_tokens=total, cache_hit_tokens=hits, cache_miss_tokens=total-hits,
                completion_tokens=usage.get('output_tokens', 0), tool_calls=len(names), tool_names=names)


class Handler(ProxyHandler):
    def address_string(self):
        return 'local'

    def _handle(self, method):
        with self.server.idle:
            self.server.active += 1
        try:
            self.forward(method)
        finally:
            with self.server.idle:
                self.server.active -= 1
                self.server.idle.notify_all()

    def forward(self, method):
        path = self.path.split('?')[0]
        if method == 'GET' and path in ('/v1/models', '/models'):
            data = self.server.catalog
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        route = {'/v1/chat/completions': '/chat/completions', '/chat/completions': '/chat/completions',
                 '/anthropic/v1/messages': '/anthropic/v1/messages', '/v1/messages': '/anthropic/v1/messages',
                 '/v1/responses': '/responses', '/responses': '/responses'}.get(path)
        if not route or method != 'POST':
            self.send_error(404)
            return
        start = time.monotonic()
        turn = self.server.turn
        body = self._read_body()
        if self.headers.get('Content-Encoding') == 'zstd':
            from compression import zstd
            body = zstd.decompress(body)
        obj = json.loads(body)
        meta = extract_request_metrics(route, body)
        obj['model'] = MODEL
        # Match the old chat benchmark's non-thinking mode across all protocols.
        if meta['is_responses']:
            obj['reasoning'] = {'effort': 'none'}
        else:
            obj.pop('reasoning_effort', None)
            obj['thinking'] = {'type': 'disabled'}
            if obj.get('stream') and not meta['is_anthropic']:
                obj['stream_options'] = {'include_usage': True}
        data = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()
        headers = {'Content-Type': 'application/json', 'Accept-Encoding': 'identity'}
        if meta['is_anthropic']:
            headers.update({'x-api-key': self.server.key, 'anthropic-version': '2023-06-01'})
        else:
            headers['Authorization'] = 'Bearer ' + self.server.key
        rec = dict(**meta, turn=turn, upstream_model=MODEL, method=method, path=route,
                   req_bytes=len(body), upstream_bytes=len(data), ts_mono=start, ts=time.time(),
                   status=502, ttft_ms=None, first_byte_ms=None,
                   markers=sorted(set(map(int, re.findall(rb'\[L(\d{3})\]', body)))))
        conn = http.client.HTTPSConnection('api.deepseek.com', timeout=180)
        raw = bytearray()
        texts = []
        sse = False
        sent = False
        try:
            conn.request('POST', route, data, headers)
            response = conn.getresponse()
            rec['status'] = response.status
            content_type = response.getheader('Content-Type', 'application/json')
            sse = 'event-stream' in content_type
            self.send_response(response.status)
            self.send_header('Content-Type', content_type)
            self.send_header('Connection', 'close')
            self.end_headers()
            sent = True
            while True:
                line = response.readline() if sse else response.read()
                if not line:
                    break
                elapsed = round((time.monotonic()-start)*1000, 2)
                if rec['first_byte_ms'] is None:
                    rec['first_byte_ms'] = elapsed
                raw.extend(line)
                ev = event(line)
                text = delta(ev)
                if text:
                    texts.append(text)
                if rec['ttft_ms'] is None and (text or b'"tool_calls":[{' in line or ev.get('type') in
                                               ('response.function_call_arguments.delta', 'response.custom_tool_call_input.delta') or
                                               (ev.get('content_block') or {}).get('type') == 'tool_use'):
                    rec['ttft_ms'] = elapsed
                if response.status == 200:
                    self.wfile.write(line)
            if response.status != 200:
                self.wfile.write(json.dumps({'error': {'message': f'DeepSeek HTTP {response.status}'}}).encode())
        except (OSError, http.client.HTTPException) as e:
            rec['transport_error'] = type(e).__name__
            if not sent:
                self.send_error(502)
        finally:
            conn.close()
            rec.update(metrics(meta, sse, bytes(raw)))
            rec.update(resp_bytes=len(raw), wall_ms=round((time.monotonic()-start)*1000, 2))
            # Only retain the answer for exact-match probes. Never persist raw requests or streams.
            answer = ''.join(texts).strip()
            if turn == self.server.turn and self.server.expected is not None:
                rec['correct'] = answer.strip('`').strip() == self.server.expected
            with self.server.lock:
                self.server.records.append(rec)
                with self.server.trace.open('a') as fp:
                    print(json.dumps(rec), file=fp)


class Wire(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, sock, trace, key, catalog):
        self.trace, self.key = trace, key
        self.catalog = json.dumps(catalog).encode()
        self.turn, self.expected = 0, None
        self.records = []
        self.lock = threading.Lock()
        self.idle = threading.Condition(self.lock)
        self.active = 0
        super().__init__(str(sock), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        # Do not print request contents, headers, or exception representations.
        print('Wire handler failed:', self.trace.parent.name, self.turn, flush=True)
