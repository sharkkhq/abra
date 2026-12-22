"""Unprivileged offline Podman worker. One workspace, home and conversation."""
import json
import os
import pty
import re
import resource
import select
import signal
import socket
import socketserver
import subprocess
import sys
import termios
import threading
import time
import uuid
from pathlib import Path

import run_bench as bench

HOME = Path('/work/home')
WS = Path('/work/repo')
MODEL = 'deepseek-flash'
URL = 'http://127.0.0.1:18080'
DUMMY = 'local-benchmark-only'


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.connect('/wire/api.sock')
            sockets = [self.request, upstream]
            try:
                while True:
                    for src in select.select(sockets, [], [])[0]:
                        data = src.recv(65536)
                        if not data:
                            return
                        sockets[1-sockets.index(src)].sendall(data)
            except OSError:
                pass


def config(path, obj):
    dst = HOME / path
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(obj) if isinstance(obj, dict) else obj)


def command(hid, prompt, first, files):
    if hid.startswith('abra-'):
        return ['abra', '--provider', 'deepseek', '--model', MODEL, '--base-url', URL+'/v1',
                '--code-mode', 'hybrid' if hid.endswith('hybrid') else 'off', '--session', str(HOME/'chat.abra'), '-p', prompt]
    if hid == 'pi':
        config('.pi/agent/models.json', {'providers': {'deepseek': {'baseUrl': URL+'/v1', 'api': 'openai-completions',
               'apiKey': DUMMY, 'models': [{'id': MODEL, 'name': MODEL, 'reasoning': False, 'input': ['text'],
                                            'contextWindow': 1000000, 'maxTokens': 8192}]}}})
        return ['pi', '--provider', 'deepseek', '--model', MODEL, '--session', str(HOME/'session.jsonl'), '-p', prompt]
    if hid == 'opencode':
        os.environ.update(OPENCODE_DISABLE_AUTOUPDATE='1', OPENCODE_DISABLE_MODELS_FETCH='1')
        config('.config/opencode/opencode.json', {'provider': {'deepseek': {'options': {'baseURL': URL+'/v1', 'apiKey': DUMMY},
               'models': {MODEL: {'name': MODEL, 'tool_call': True}}}}, 'permission': 'allow'})
        return ['opencode', 'run', '--model', 'deepseek/'+MODEL, *([] if first else ['--continue']), prompt]
    if hid == 'claude-code':
        os.environ.update(ANTHROPIC_BASE_URL=URL+'/anthropic', ANTHROPIC_AUTH_TOKEN=DUMMY,
                          ANTHROPIC_MODEL=MODEL, ANTHROPIC_SMALL_FAST_MODEL=MODEL,
                          CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_AUTOUPDATER='1')
        return ['claude', '-p', prompt, '--model', MODEL, '--dangerously-skip-permissions',
                '--session-id' if first else '--resume', str(uuid.uuid5(uuid.NAMESPACE_URL, 'ledger-benchmark'))]
    if hid == 'codex':
        config('.codex/config.toml', f'''model_provider = "deepseek"
model = "{MODEL}"
web_search = "disabled"
[analytics]
enabled = false
[model_providers.deepseek]
name = "DeepSeek"
base_url = "{URL}"
env_key = "DEEPSEEK_API_KEY"
wire_api = "responses"
''')
        return ['codex', 'exec', *([] if first else ['resume', '--last']),
                '--dangerously-bypass-approvals-and-sandbox', '--skip-git-repo-check', '-m', MODEL, prompt]
    if hid == 'aider':
        os.environ.update(OPENAI_API_KEY=DUMMY, OPENAI_API_BASE=URL+'/v1', LITELLM_LOCAL_MODEL_COST_MAP='True')
        return ['aider', '--model', 'openai/'+MODEL, '--openai-api-base', URL+'/v1', '--yes-always', '--no-auto-commits',
                '--no-stream', '--no-check-update', '--no-show-model-warnings', '--no-analytics', '--no-gitignore',
                '--chat-history-file', str(HOME/'chat.md'), '--input-history-file', str(HOME/'input'),
                '--restore-chat-history', '--message', prompt, *files]
    raise ValueError(hid)


class Rebellion:
    def __init__(self):
        cfg = HOME/'.config/rebellion-cli/config.json'
        if not cfg.exists():
            bench.setup_rebellion_config(WS, HOME, DUMMY)
        if not cfg.exists():
            raise RuntimeError('Rebellion profile setup failed')
        cmd = ['rebellion', 'cli', '-config', str(cfg), '-cwd', str(WS), '-model', MODEL, '-plain']
        resume = os.getenv('BENCH_RESUME') == '1'
        action = ['chat']
        if resume:
            listing = subprocess.check_output(cmd+['sessions'], text=True, timeout=15)
            ids = re.findall(r'^cli-[0-9a-f]+', listing, re.M)
            if len(ids) != 1 or '[L001]' not in listing:
                raise RuntimeError('Expected one existing benchmark session')
            action = ['resume', ids[0]]
        self.pid, self.fd = pty.fork()
        if not self.pid:
            termios.tcsetwinsize(0, (36, 140))
            os.execvp('rebellion', cmd+action)
        self.prev = {}
        banner = self.read(not resume)
        if resume and 'Session: '+action[1] not in banner:
            raise RuntimeError('Rebellion resumed the wrong session')
        for line in ('/allow-all on', '/thinking off'):
            os.write(self.fd, (line+'\n').encode())
            self.read()

    def read(self, initial=False, turn=False):
        data = b''
        status = None
        end = time.monotonic() + (30 if initial else bench.TIMEOUT_SEC)
        while time.monotonic() < end:
            if not select.select([self.fd], [], [], 0.2)[0]:
                if data.endswith(b'\n> ') and (not turn or status):
                    self.status = status
                    return data.decode(errors='replace')
                continue
            try:
                part = os.read(self.fd, 65536)
            except OSError:
                break
            if not part:
                break
            data = (data+part)[-4096:]
            # Later compaction notices can repaint the prompt before we read it.
            statuses = re.findall(rb'\n\[(complete|unverified|failed|cancelled|stopped|interrupted)\]\r?\n> ',data)
            if statuses:
                status = statuses[-1].decode()
            if b'\x1b[6n' in part:
                os.write(self.fd, b'\x1b[1;1R')
            if initial and (b'new session' in data.lower() or b'choose a session' in data.lower()):
                os.write(self.fd, b'\r')
                initial = False
        raise RuntimeError('Rebellion prompt timeout: '+repr(data[-300:]))

    def run(self, text):
        monitor = bench.ProcTreeMonitor(self.pid)
        monitor.start()
        try:
            os.write(self.fd, (text+'\n').encode())
            output = self.read(turn=True)
        finally:
            stats = monitor.stop()
        for field in ('cpu_user_s','cpu_sys_s','io_read_kb','io_write_kb'):
            total = stats[field]
            stats[field] = max(0, total-self.prev.get(field,0))
            self.prev[field] = total
        stats['terminal_status'] = self.status
        return (0 if self.status in ('complete','unverified') else 1), output, stats

    def close(self):
        os.write(self.fd, b'/quit\n')
        os.close(self.fd)
        try:
            os.kill(self.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def main(hid):
    os.environ.update(HOME=str(HOME), CI='true', NO_COLOR='1', TERM='xterm-256color', DEEPSEEK_API_KEY=DUMMY,
                      PYTHONDONTWRITEBYTECODE='1', GIT_CONFIG_NOSYSTEM='1')
    HOME.mkdir(exist_ok=True)
    os.chdir(WS)
    if not (WS/'.git').exists():
        for args in (['init','-q'], ['config','user.name','Bench'], ['config','user.email','bench@example.org'],
                     ['add','.'], ['commit','-q','-m','baseline']):
            subprocess.run(['git', *args], check=True)
    server = socketserver.ThreadingTCPServer(('127.0.0.1', 18080), Relay)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    definition = next(h for h in bench.harness_definitions() if h['id'] == hid)
    startup = bench.measure_cold_startup(definition['version_cmd'], runs=3)
    startup['install_bytes'] = sum(bench.dir_size_bytes(Path(p)) for p in definition['footprint_paths'])
    peer = Rebellion() if hid == 'rebellion' else None
    print(json.dumps(startup), flush=True)
    try:
        for line in sys.stdin:
            row = json.loads(line)
            text = row['prompt']
            started = time.monotonic()
            if peer:
                rc, output, stats = peer.run(text)
            else:
                cmd = command(hid, text, row['first'], row.get('files', []))
                before = resource.getrusage(resource.RUSAGE_CHILDREN)
                rc, output, stats = bench.run_standard_harness(cmd, WS, os.environ.copy())
                after = resource.getrusage(resource.RUSAGE_CHILDREN)
                stats.update(cpu_user_s=after.ru_utime-before.ru_utime, cpu_sys_s=after.ru_stime-before.ru_stime)
            stats.update(rc=rc, seconds=round(time.monotonic()-started, 4), start=started,
                         home_bytes=bench.dir_size_bytes(HOME), output_bytes=len(output.encode()),
                         tail=output[-600:])
            print(json.dumps(stats), flush=True)
    finally:
        if peer:
            peer.close()


if __name__ == '__main__':
    main(sys.argv[1])
