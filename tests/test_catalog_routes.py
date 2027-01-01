#!/usr/bin/env python3
"""Offline regression tests for human-friendly model catalogs, router separation, /route, metadata, and custom provider naming."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import urllib.request

from test_steering import Terminal


FIREWORKS_MODELS = [
    # Base chat models
    {'id': 'accounts/fireworks/models/deepseek-v4p1-flash-1214', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/models/glm-5p3', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': False, 'context_length': 1048576},
    {'id': 'accounts/fireworks/models/qwen3p8-2p4t-a95b', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': False, 'context_length': 262144},
    {'id': 'accounts/fireworks/models/drex', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': False, 'supports_image_input': False, 'context_length': 262144},
    # Non-chat entries that must be filtered out
    {'id': 'accounts/fireworks/models/qwen3-embedding-8b', 'kind': 'EMBEDDING_MODEL', 'supports_chat': True, 'supports_tools': False, 'supports_image_input': False, 'context_length': 40960},
    {'id': 'accounts/fireworks/models/kimi-k3p1-pro', 'kind': 'HF_BASE_MODEL', 'supports_chat': False, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    # Router variants for base model deepseek-v4p1-flash-1214
    {'id': 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-us', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-flex', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-spot', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-flex-spot', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-us-spot', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    # Prefix spot- router (no base model -> belongs in Routers)
    {'id': 'accounts/fireworks/routers/spot-deepseek-v4-flash', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': False, 'context_length': 1048576},
    # Router-only grouped model (base had supports_chat=False -> belongs in Routers with grouped routes)
    {'id': 'accounts/fireworks/routers/kimi-k3p1-pro-ultrafast', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    {'id': 'accounts/fireworks/routers/kimi-k3p1-pro-spot', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': 1048576},
    # Standalone routers
    {'id': 'accounts/fireworks/routers/rune', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': False, 'supports_image_input': False, 'context_length': 262144},
    {'id': 'auto', 'kind': 'ROUTER', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': None},
    {'id': 'firerouter/auto', 'kind': 'ROUTER', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': True, 'context_length': None},
    # Multi-account same-slug models must NOT collide during grouping
    {'id': 'accounts/team-a/models/custom-shared', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': False, 'context_length': 65536},
    {'id': 'accounts/team-b/models/custom-shared', 'kind': 'HF_BASE_MODEL', 'supports_chat': True, 'supports_tools': True, 'supports_image_input': False, 'context_length': 131072},
]

OPENROUTER_MODELS = [
    {'id': 'deepseek/deepseek-v3.2', 'context_length': 131072, 'architecture': {'input_modalities': ['text', 'image']}, 'supported_parameters': ['tools', 'reasoning'], 'pricing': {'prompt': '0.0000003', 'completion': '0.0000009'}},
    {'id': 'deepseek/deepseek-v3.2:free', 'context_length': 131072, 'architecture': {'input_modalities': ['text', 'image']}, 'supported_parameters': ['tools', 'reasoning']},
    {'id': 'deepseek/deepseek-v3.2:nitro', 'context_length': 131072, 'architecture': {'input_modalities': ['text', 'image']}, 'supported_parameters': ['tools', 'reasoning']},
    {'id': 'openrouter/auto', 'context_length': 200000},
]


class CatalogMock:
    def __init__(self, models):
        self.models = models
        self.requests = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.endswith('/models'):
                    body = json.dumps({'data': owner.models}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length))
                owner.requests.append((self.path, body, self.headers.get('Authorization')))
                text = f'routed:{body.get("model", "")}'
                chunk = {'choices': [{'delta': {'content': text}, 'finish_reason': 'stop'}],
                         'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}
                payload = f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'.encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.server.server_port}'


def test_metadata_and_filtering_api(cmd):
    with CatalogMock(FIREWORKS_MODELS) as fw, CatalogMock(OPENROUTER_MODELS) as or_mock, tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / '.abra').mkdir()
        (root / '.abra/providers.toml').write_text(
            'version = 1\nactive = "fireworks"\n'
            '[[provider]]\nname = "fireworks"\nwire = "openai-compat"\n'
            f'base_url = "{fw.base_url}/v1"\napi_key = "fw-key"\n'
            'default_model = "accounts/fireworks/models/deepseek-v4p1-flash-1214"\n'
            '[[provider]]\nname = "openrouter"\nwire = "openai-compat"\n'
            f'base_url = "{or_mock.base_url}/v1"\napi_key = "or-key"\n'
            'default_model = "deepseek/deepseek-v3.2"\n'
        )
        env = dict(os.environ, HOME=str(root))
        srv = subprocess.Popen(
            [*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'cat'],
            cwd=root, env=env, stderr=subprocess.PIPE, text=True,
        )
        try:
            url = srv.stderr.readline().strip().split()[-1]
            req = urllib.request.Request(url + '/v1/models', headers={'Authorization': 'Bearer cat'})
            with urllib.request.urlopen(req, timeout=10) as r:
                models = json.loads(r.read())
            by_id = {m['id']: m for m in models}
            # Non-chat entries filtered out
            assert 'fireworks/accounts/fireworks/models/qwen3-embedding-8b' not in by_id, by_id
            assert 'fireworks/accounts/fireworks/models/kimi-k3p1-pro' not in by_id, by_id
            # Metadata preserved
            ds = by_id['fireworks/accounts/fireworks/models/deepseek-v4p1-flash-1214']
            assert ds['contextWindow'] == 1048576 and ds['vision'] is True and ds['tools'] is True, ds
            drex = by_id['fireworks/accounts/fireworks/models/drex']
            assert drex['tools'] is False and drex['contextWindow'] == 262144, drex
            auto = by_id['fireworks/auto']
            assert auto['kind'] == 'router', auto
            or_ds = by_id['openrouter/deepseek/deepseek-v3.2']
            assert or_ds['vision'] is True and or_ds['reasoning'] is True and 'in/out' in or_ds['pricing'], or_ds
            or_auto = by_id['openrouter/openrouter/auto']
            assert or_auto['kind'] == 'router', or_auto
            assert 'fireworks/accounts/team-a/models/custom-shared' in by_id, by_id
            assert 'fireworks/accounts/team-b/models/custom-shared' in by_id, by_id
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def test_tui_catalog_routes_and_custom_provider_wizard(cmd):
    with CatalogMock(FIREWORKS_MODELS) as fw, CatalogMock(OPENROUTER_MODELS) as or_mock, tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / '.abra').mkdir()
        (root / '.abra/providers.toml').write_text(
            'version = 1\nactive = "fireworks"\n'
            '[[provider]]\nname = "fireworks"\nwire = "openai-compat"\n'
            f'base_url = "{fw.base_url}/v1"\napi_key = "fw-key"\n'
            'default_model = "accounts/fireworks/models/deepseek-v4p1-flash-1214"\n'
            '[[provider]]\nname = "openrouter"\nwire = "openai-compat"\n'
            f'base_url = "{or_mock.base_url}/v1"\napi_key = "or-key"\n'
            'default_model = "deepseek/deepseek-v3.2"\n'
        )
        tty = Terminal([*cmd, '--no-plugins'], root)
        try:
            # Friendly status bar name for Fireworks model
            tty.expect(b'What would you like', 10)
            tty.expect(b'DeepSeek V4.1 Flash (1214)', 10)

            # 1. Open /model picker and verify friendly names, metadata, router separation, and route submenu
            tty.send(b'/model\r')
            tty.expect(b'Select Model', 10)
            tty.expect(b'Fireworks', 10)
            tty.expect(b'Qwen 3.8 2.4T A95B', 10)
            tty.expect(b'ultrafast', 10)
            # Filter for deepseek-v4p1-flash-1214 and press Enter -> route submenu opens!
            tty.send(b'1214\r')
            tty.expect(b'Select route', 10)
            tty.expect(b'Ultrafast', 10)
            tty.expect(b'Spot', 10)
            tty.send(b'ultrafast\r')
            tty.expect(b'Ultrafast', 10)
            tty.send(b'check ultrafast\r')
            tty.expect(b'routed:accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast', 10)
            tty.expect(b'Follow up', 10)

            # 2. Direct /route switching: spot, flex-spot, standard, and unsupported warning
            tty.send(b'/route spot\r')
            tty.expect(b'Spot', 10)
            tty.send(b'check spot\r')
            tty.expect(b'routed:accounts/fireworks/routers/deepseek-v4p1-flash-1214-spot', 10)
            tty.expect(b'Follow up', 10)

            tty.send(b'/route standard\r')
            tty.expect(b'Switched model ->', 10)
            tty.send(b'check standard\r')
            tty.expect(b'routed:accounts/fireworks/models/deepseek-v4p1-flash-1214', 10)
            tty.expect(b'Follow up', 10)

            tty.send(b'/route bogus\r')
            tty.expect(b'Unsupported route', 10)

            # 3. OpenRouter friendly name + :nitro route
            tty.send(b'/model\r')
            tty.expect(b'Select Model', 10)
            tty.send(b'DeepSeek V3.2\r')
            tty.expect(b'Select route', 10)
            tty.expect(b'Nitro', 10)
            tty.send(b'nitro\r')
            tty.expect(b'Nitro', 10)
            tty.send(b'check nitro\r')
            tty.expect(b'routed:deepseek/deepseek-v3.2:nitro', 10)
            tty.expect(b'Follow up', 10)

            # 3b. Multi-account same-slug models both remain selectable without colliding
            tty.send(b'/model\r')
            tty.expect(b'Select Model', 10)
            tty.send(b'team-b\r')
            tty.expect(b'Switched model ->', 10)
            tty.send(b'check team-b\r')
            tty.expect(b'routed:accounts/team-b/models/custom-shared', 10)
            tty.expect(b'Follow up', 10)

            # 4. Custom provider naming wizard: invalid name, reserved name, duplicate name, then valid custom name + grouped model/route picker!
            tty.send(b'/provider\r')
            tty.expect(b'Providers', 10)
            tty.send(b'Add Custom Provider\r')
            tty.expect(b'API type', 10)
            tty.send(b'\r')  # openai-compat
            tty.expect(b'Base URL', 10)
            tty.send(f'{fw.base_url}/v1\r'.encode())
            tty.expect(b'Provider name', 10)
            # Clear pre-filled host name, test invalid name with slash
            tty.send(b'\x15bad/name\r')
            tty.expect(b'Invalid provider name', 10)
            # Test reserved name 'acp'
            tty.send(b'\x15acp\r')
            tty.expect(b'Reserved provider name', 10)
            # Test duplicate name 'fireworks'
            tty.send(b'\x15fireworks\r')
            tty.expect(b'Provider name already in use', 10)
            # Enter valid custom name
            tty.send(b'\x15my-fw-custom\r')
            tty.expect(b'API key', 10)
            tty.send(b'custom-fw-key\r')
            # Grouped Select Model with Models/Routers and route submenu!
            tty.expect(b'Select Model', 10)
            tty.expect(b'Models', 10)
            tty.send(b'1214\r')
            tty.expect(b'Select route', 10)
            tty.send(b'flex-spot\r')
            tty.expect(b'my-fw-custom', 10)

            # Verify saved under custom name in providers.toml AND works immediately without restart!
            saved = (root / '.abra/providers.toml').read_text()
            assert 'name = "my-fw-custom"' in saved, saved
            assert 'accounts/fireworks/routers/deepseek-v4p1-flash-1214-flex-spot' in saved, saved
            tty.send(b'verify custom\r')
            tty.expect(b'routed:accounts/fireworks/routers/deepseek-v4p1-flash-1214-flex-spot', 10)
            assert fw.requests[-1][2] == 'Bearer custom-fw-key'

            tty.send(b'/quit\r')
            assert tty.proc.wait(timeout=5) == 0
        finally:
            tty.close()
            subprocess.run([*cmd, 'server', 'stop'], env=dict(os.environ, HOME=str(root)), timeout=10)


def main(cmd):
    test_metadata_and_filtering_api(cmd)
    print('PASS catalog metadata & non-chat filtering API:', ' '.join(cmd))
    test_tui_catalog_routes_and_custom_provider_wizard(cmd)
    print('PASS TUI catalog organization, /route, and custom provider naming wizard:', ' '.join(cmd))


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(f'usage: {sys.argv[0]} <abra-cmd...>')
    main([os.path.abspath(sys.argv[1]), *sys.argv[2:]])
