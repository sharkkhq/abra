#!/usr/bin/env python3
"""Drive the real TUI through a PTY and a local streaming provider."""
import base64
import errno
import http.server
import json
import os
from pathlib import Path
import queue
import re
import select
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tomllib


class Terminal:
    def __init__(self, cmd, cwd, path=None, term='xterm-256color', colorterm=''):
        self.fd, slave = os.openpty()
        termios.tcsetwinsize(slave, (32, 108))
        self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                                     env=dict(HOME=str(cwd), PATH=path or os.environ['PATH'], TERM=term, COLORTERM=colorterm))
        os.close(slave)
        self.screen = b''

    def send(self, data):
        os.write(self.fd, data)

    def expect(self, marker, timeout=6):
        end = time.monotonic() + timeout
        while marker not in self.screen:
            assert select.select([self.fd], [], [], max(0, end - time.monotonic()))[0], (marker, self.screen[-600:])
            self.screen += os.read(self.fd, 65536)
        output, _, self.screen = self.screen.partition(marker)
        return output

    def close(self):
        self.proc.terminate()
        # A full modal redraw can fill the PTY before the TUI restores terminal modes.
        deadline = time.monotonic() + 5
        try:
            while self.proc.poll() is None and time.monotonic() < deadline:
                if select.select([self.fd], [], [], .05)[0]:
                    try:
                        if not os.read(self.fd, 65536):
                            break
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        break
            self.proc.wait(timeout=max(0, deadline - time.monotonic()))
        finally:
            os.close(self.fd)

    def redraw(self, width, height=32, *, raw=False):
        termios.tcsetwinsize(self.fd, (height, width))
        os.kill(self.proc.pid, signal.SIGWINCH)
        self.send(b'\x0c')  # force a full redraw, including unchanged rows
        self.expect(b'\x1b[2J')
        self.expect(b'\x1b[1;1H')
        frame = b'\x1b[1;1H' + self.expect(b'\x1b[?25h')
        assert b'\x1f' not in frame
        assert not re.search(rb'\x1b\[[\d;]*(?:38|48);2;', frame)
        if not raw:
            frame = re.sub(rb'\x1b\]8;;[^\x07]*\x07|\x1b\[[0-9;]*m', b'', frame)
        return [row.decode() for row in re.findall(rb'\x1b\[\d+;1H(.*?)\x1b\[K', frame)]


def contrast(a, b):
    def luminance(rgb):
        channels = [v / 255 for v in rgb]
        r, g, b = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in channels]
        return .2126 * r + .7152 * g + .0722 * b

    low, high = sorted(map(luminance, (a, b)))
    return (high + .05) / (low + .05)


def palette(cmd, work):
    args = [*cmd, '--no-plugins', '--provider', 'acp']
    tty = Terminal(args, work, colorterm='truecolor')
    try:
        startup = tty.expect(b'\x1b[?25h')
        assert b'\x1b]11;?\x07' in startup and b'\x1b]10;?\x07' in startup
        assert b'48;2;' not in startup and b'100;97m' not in startup
        tty.send(b'draft')
        tty.expect(b'draft')
        tty.expect(b'\x1b[?25h')
        for rgb, base, sign, end in [(b'1010/1818/2020', (16, 24, 32), 1, b'\x1b\\'),
                                     (b'6060/6060/6060', (96, 96, 96), 1, b'\x07'),
                                     (b'8080/8080/8080', (128, 128, 128), -1, b'\x1b\\'),
                                     (b'FA/F8/F6', (250, 248, 246), -1, b'\x07')]:
            ink = b'ee/f0/ff' if sign > 0 else b'10/10/18'
            tty.send(b'\x1b]10;rgb:' + ink + end)
            partial = tty.expect(b'\x1b[?25h')
            if base == (16, 24, 32):
                assert b'48;2;' not in partial
            tty.send(b'\x1b]11;rgb:' + rgb + end)
            output = tty.expect(b'\x1b[?25h')
            assert b'rgb:' not in output and b'48;2;' not in output
            tty.send(b'\x15/')
            output += tty.expect(b'\x1b[?1003h')
            levels = {tuple(map(int, match)) for match in re.findall(rb'48;2;(\d+);(\d+);(\d+)m', output)}
            foreground = bytes.fromhex(ink.decode().replace('/', ''))
            if base == (16, 24, 32):
                assert b'38;2;238;240;255m/ commands   @ files' in output
            floor = min(4.5, contrast(foreground, base))
            assert levels and all(contrast(foreground, c) >= floor for c in levels), levels
            assert all(sign * (sum(c) - sum(base)) >= 0 for c in levels), levels
            assert len(levels) == 2 or b'\x1b[0;7m' in output, levels
            tty.send(b'\x15draft')
            tty.expect(b'draft')
            tty.expect(b'\x1b[?25h')
        tty.send(b'\x1b]11;rgb:1010/1818/2020\x07')
        tty.expect(b'\x1b[?25h')
        tty.send(b'\x1b]10;rgb:FF/00/00\x07')
        tty.expect(b'\x1b[?25h')
        tty.send(b'\x15/')
        reddish = tty.expect(b'\x1b[?1003h')
        levels = {tuple(map(int, match)) for match in re.findall(rb'48;2;(\d+);(\d+);(\d+)m', reddish)}
        assert levels and all(contrast((255, 0, 0), c) >= contrast((255, 0, 0), (16, 24, 32)) for c in levels), levels
        tty.send(b'\x15draft')
        tty.expect(b'draft')
        tty.expect(b'\x1b[?25h')
        tty.send(b'\x1b]4;10;rgb:ffff/8888/ffff\x1b\\')
        assert b'38;2;255;136;255m' in tty.expect(b'\x1b[?25h')
        tty.send(b'\x1b]11;rgb:00/g0/ff\x07!')
        assert b'rgb:' not in tty.expect(b'draft!')
    finally:
        tty.close()
    # Both green slots are deliberately too close to the canvas.
    for base, ink, green, bright in [('101820', 'd0d4da', '004020', '12532b'),
                                    ('faf8f6', '242628', '99dd99', 'aaffaa')]:
        tty = Terminal(args, work, colorterm='truecolor')
        try:
            tty.expect(b'\x1b[?25h')
            for slot, value in [('4;10', bright), ('4;2', green), ('11', base), ('10', ink)]:
                rgb = '/'.join((value[:2], value[2:4], value[4:]))
                tty.send(f'\x1b]{slot};rgb:{rgb}\x07'.encode())
                output = tty.expect(b'\x1b[?25h')
            tty.send(b'/')
            output += tty.expect(b'\x1b[?1003h')
            backgrounds = {tuple(map(int, m)) for m in re.findall(rb'48;2;(\d+);(\d+);(\d+)m', output)}
            edge = re.search(rb'38;2;(\d+);(\d+);(\d+)m' + '│'.encode(), output)
            assert edge and edge[0].removesuffix('│'.encode()) + b'/ commands   @ files' in output
            accent = tuple(map(int, edge.groups()))
            assert accent[1] > max(accent[0], accent[2]), accent
            assert len(backgrounds) == 2, backgrounds
            for bg in backgrounds:
                assert contrast(bytes.fromhex(ink), bg) >= 4.5, bg
                assert contrast(accent, bg) >= 4.5, (accent, bg)
            tty.send(b'\x15\x14')
            tty.expect(b'New chat')
            tty.send(b'\x1b[<35;5;1M')
            hovered = tty.expect('×'.encode())
            tint = re.findall(rb'48;2;(\d+);(\d+);(\d+)m\x1b\[1m   New chat', hovered)
            assert tint, hovered[-600:]
            color = tuple(map(int, tint[-1]))
            assert color not in backgrounds and contrast(bytes.fromhex(ink), color) >= 4.5, color
        finally:
            tty.close()
    tty = Terminal(args, work)
    try:
        initial = tty.expect(b'\x1b[?25h')
        assert b'100;97m' not in initial and b'\x1b[22;92m/ commands   @ files' in initial
        assert not re.search(rb'(?:38|48);5;', initial)
        tty.send(b'\x1b]10;rgb:11/22/33\x07\x1b]11;rgb:fa/f8/f6\x07')
        light = tty.expect(b'\x1b[22;32m' + '│'.encode())
        assert b'47;30m' not in light
        tty.send(b'\x1b]11;rgb:7f/7f/7f\x07/')
        menu = tty.expect(b'\x1b[?1003h')
        assert b'\x1b[0;7m' in menu and b'\x1b[22;32m/' in menu
        tty.send(b'\x1b]4;2;rgb:70/80/70\x07')
        tty.expect(b'\x1b[22;39m' + '│'.encode())
        tty.send(b'\x1b]4;10;rgb:00/10/00\x07')
        tty.expect(b'\x1b[22;92m' + '│'.encode())
    finally:
        tty.close()
    tty = Terminal(args, work, term='vt100')
    try:
        assert b'48;' not in tty.expect(b'\x1b[?25h')
        tty.send(b'/')
        assert b'\x1b[0;7m' in tty.expect(b'\x1b[?1003h')
    finally:
        tty.close()


def composer(cmd, work):
    tty = Terminal([*cmd, '--no-plugins', '--provider', 'acp'], work)
    try:
        initial = tty.expect(b'\x1b[?25h')
        assert b'\x1b[?1006h' in initial and b'\x1b[20;19H' in initial
        assert b'100;97m' not in initial and b'ctx 0' not in initial and b'turn 0' not in initial
        home = tty.redraw(108)
        assert all('██' in row for row in home[9:14]) and work.name in home[15] and not home[0], home
        assert home[19].startswith(' ' * 16 + '│ What would you like') and len(home[19]) == 92, home
        assert home[18].strip() == '╭' + '─' * 74 + '╮' and home[20].strip() == '╰' + '─' * 74 + '╯'
        assert initial.count('│'.encode()) == 2 and b'22;92m' + '│'.encode() in initial
        assert not home[21].strip(), home
        assert 'Gemini 4 Neon · high · Google Antigravity ACP' in home[22] and home[22].endswith('/ commands   @ files')
        tty.send(b'prefix \x1b[200~one\r\ntwo\r\n\x1b[201~ + \x1b[200~three\x1b[201~!')
        tty.expect(b'[ +1 line pasted ]!')
        folded = tty.redraw(108)
        assert 'prefix [ +2 lines pasted ] + [ +1 line pasted ]!' in folded[19], folded
        tty.send(b'\x1b[D\x1b[D')
        tty.expect(b'three!')
        tty.send(b'\x03first\x0asecond')
        tty.expect(b'second')
        enlarged = tty.redraw(108)
        assert '│ first' in enlarged[18] and enlarged[19].strip(' │') == 'second' and enlarged[19].endswith('│'), enlarged
        small = tty.redraw(24, 8)
        assert all(len(row) < 24 for row in small) and any('second' in row for row in small), small
        assert tty.redraw(108) == enlarged
        tty.send(b'\x15\x7f\x15')  # erase both lines before opening the menu
        tty.send(b'/\x1b[B\r')
        title = tty.expect(b'Select Model')
        assert b'\x1b[8;1H' in title and b' ' * 6 + b'\x1b[0m' in title, title[-160:]
        picker = tty.expect(b'\x1b[10;11H\x1b[?25h')
        assert 'Search…'.encode() in picker and all(code in picker for code in (b'\x1b[0;7m', b'\x1b[0m\x1b[22;2m'))
        assert b'Google Antigravity ACP' in picker and b'Claude Sonnet 5.5' in picker and b'xhigh' not in picker
        assert b'\x1b[23;1H' in picker and b'\x1b[1m+ Add Provider' in picker
        tty.send(b'neon')
        tty.expect(b'\x1b[10;15H\x1b[?25h')  # filtering does not move the search row
        tty.send(b'\x7f' * 4)
        tty.expect(b'\x1b[10;11H\x1b[?25h')
        termios.tcsetwinsize(tty.fd, (10, 40))
        os.kill(tty.proc.pid, signal.SIGWINCH)
        tty.expect(b'Select Model')
        tty.expect(b'\x1b[3;7H\x1b[?25h')
        tty.send(b'\x1b')
        tty.expect(b'What would you like')
        assert tty.redraw(108) == home
        tty.send(b'/')
        tty.expect(b'\x1b[?1003h')
        menu = tty.redraw(108)
        commands = [row.strip().removeprefix('› ').split('  ')[0] for row in menu if re.match(r'\s*(?:› )?/\w', row)]
        assert len(commands) == 8 and commands[0] == '/help', menu
        assert any('… 33 more below' in row for row in menu) and not any('more above' in row for row in menu), menu
        tty.send(b'\x1b[6~')
        middle = tty.redraw(108)
        assert any('… 8 more above' in row for row in middle) and any('… 25 more below' in row for row in middle), middle
        tty.send(b'\x1b[6~' * 4)
        last = tty.redraw(108)
        assert any('… 33 more above' in row for row in last) and not any('more below' in row for row in last), last
        assert all(any(cmd in row for row in last) for cmd in ('/fork', '/export', '/tab reopen', '/resume all', '/rename', '/road', '/allonsy', '/attach')), last
        tty.send(b'\x1b[B')  # wrap to the first command
        compact = tty.redraw(36, 8)
        assert any('more below' in row for row in compact) and any('› /help' in row for row in compact), compact
        assert tty.redraw(108) == menu
        y = next(i + 1 for i, row in enumerate(menu) if '/code-mode' in row)
        tty.send(f'\x1b[<35;22;{y}M\x1b[<35;6;1M\r'.encode())
        tty.expect(b'/code-mode ')
        tty.send(b'off\r')
        tty.expect(b'Chai Code Mode OFF')
        for _ in range(6):
            tty.send(b'/he\r')
            tty.expect(b'Commands:')
        tty.send(b'draft\x1b[<64;13;4M')
        tty.expect(b'3 lines')
        scrolled = tty.redraw(108)
        y, label = next((i, row) for i, row in enumerate(scrolled, 1) if 'Return to bottom' in row)
        x = label.index('Return') + 1
        tty.send(f'\x1b[<0;1;{y}M\x1b[<0;1;{y}m'.encode())
        assert tty.redraw(108) == scrolled
        tty.send(f'\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m'.encode())
        bottom = tty.redraw(108)
        assert any('draft' in row for row in bottom) and not any('Return to bottom' in row for row in bottom)
        tty.send(b'\x1b[<64;13;4M\x1b[<65;13;4M!')
        tty.expect(b'draft!')
        tty.send(b'\x15/clear\r')
        tty.expect(b'What would you like')
        assert tty.redraw(108) == home
        tty.send(b'/quit\r')
        tty.expect(b'\x1b[?1006l')
    finally:
        tty.close()


def plugin_commands(cmd, work):
    plugin = work / '.abra' / 'plugins' / 'commandtest.py'
    plugin.parent.mkdir(parents=True, exist_ok=True)
    plugin.write_text('COMMANDS = ["/probe%d" % i for i in range(40)] + ["/allonsy", "/allons-y"]\n'
                      'def on_command(cmd, args, ctx=None):\n    abra.ui.notify("info", "ran " + cmd)\n')
    tty = Terminal([shutil.which(cmd[0]), *cmd[1:], '--provider', 'acp'], work, path='/nonexistent')
    try:
        tty.expect(b'What would you like')
        tty.send(b'/')
        tty.expect(b'73 more below')
        tty.send(b'\x1b[6~' * 5)
        tty.expect(b'/probe')
        tty.send(b'\x15/probe39')
        filtered = tty.redraw(108)
        assert any('› /probe39' in row for row in filtered) and not any('more below' in row or 'more above' in row for row in filtered)
        tty.send(b'\r')
        tty.expect(b'ran /probe39')
        plugin.unlink()
        tty.send(b'/reload\r')
        tty.expect(b'Reloaded system prompt')
        rows = tty.redraw(108)
        reload_row = next(i for i, row in enumerate(rows) if 'Reloaded system prompt' in row)
        assert not rows[reload_row - 1].strip() and 'ran /probe39' in rows[reload_row - 2], rows
        tty.send(b'/probe39\r')
        tty.expect(b'Unknown or malformed command')
    finally:
        tty.close()
        plugin.unlink(missing_ok=True)


def allonsy(cmd, work):
    # Only the installed CLI has a usable catalog. No provider is executed.
    config = work / '.abra'
    config.mkdir(exist_ok=True)
    settings = config / 'allonsy.toml'
    legacy = config / 'plugin-data' / 'allonsy.json'
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({'roles': {'implementer': ['ghost', 'github-copilot/mai-code-2#effort=medium',
                                                            'acp/gemini-4-neon-medium']}}))
    prior = config / 'allonsy.json'
    guidance = 'Keep "quotes", paths C:\\src and Unicode 🛠\nSecond line'
    old = json.loads(legacy.read_text())
    old['git_guidance'] = guidance
    old['triggers'] = {'say "hi"!': guidance}
    prior.write_text(json.dumps(old))
    (config / 'agy-models').write_text('gemini-4-neon-medium\t0\n')
    (work / 'copilot').symlink_to('/bin/false')
    providers = config / 'providers.toml'
    providers.write_text('version = 1\nactive = "github-copilot"\n[[provider]]\nname = "github-copilot"\n'
                         'wire = "copilot-oauth"\nbase_url = "acp://copilot"\ndefault_model = "auto"\n'
                         '[[provider]]\nname = "local"\nwire = "openai-compat"\n'
                         'base_url = "http://127.0.0.1:1/v1"\ndefault_model = "local-only"\n')
    (config / 'copilot-models').write_text('auto\t0\nmai-code-2\t84\t262144\nother-model\t0\n')
    args = [shutil.which(cmd[0]), *cmd[1:], '--no-session', '--readonly', '--no-plugins']
    tty = Terminal(args, work, path=str(work))
    try:
        tty.expect(b'What would you like')
        tty.send(b'/allons-y\r')
        tty.expect(b'Unknown or malformed command')
        tty.send(b'/allonsy\r')
        tty.expect(b'Allonsy')
        main = tty.expect(b'Esc cancel')
        assert b'Implementer (0)' in main and b'ghost' not in main, main
        assert all(b'\x1b[1m  ' + title in main for title in (b'Roles', b'Prompts', b'Settings')), main
        tty.send(b'\r\r')
        tty.expect(b'Implementer models')
        tty.expect(b'Implementer model')
        menu = tty.expect(b'Esc cancel')
        assert b'Gemini' not in menu and b'Custom model' not in menu and b'local-only' not in menu, menu
        for name in [b'GitHub Copilot', b'MAI Code 2', b'other-model']:
            assert name in menu, (name, menu)
        assert b'262144 context' in menu and b'3 efforts' in menu
        assert b'xhigh' not in menu and b'inherit active' not in menu
        tty.send(b'github-copilot/mai-code-2\r')
        tty.expect('Select effort · MAI Code 2'.encode())
        levels = tty.expect(b'Esc cancel')
        assert b'max' in levels and b'medium' not in levels, levels
        tty.send(b'max\r')
        tty.expect('MAI Code 2 · max'.encode())
        assigned = tomllib.loads(settings.read_text())['roles']['implementer']
        assert assigned == ['github-copilot/mai-code-2#effort=max'], assigned
        assert json.loads(prior.read_text()) == old
        assert tomllib.loads(settings.read_text())['git_guidance'] == guidance
        tty.send(b'mai code\r\r\r')
        tty.expect('Select effort · MAI Code 2'.encode())
        tty.send(b'low\r')
        tty.expect('MAI Code 2 · low'.encode())
        tty.send(b'\rother-model\r')
        tty.expect(b'Implementer models')
        tty.expect(b'other-model')
        assigned = tomllib.loads(settings.read_text())['roles']['implementer']
        assert assigned == ['github-copilot/mai-code-2#effort=low', 'github-copilot/other-model'], assigned
        tty.send(b'\x03\x03')
        tty.expect(b'\x1b[28;5H\x1b[?25h')
        assert any('Auto · GitHub Copilot' in r for r in tty.redraw(108))
    finally:
        tty.close()
    tty = Terminal(args, work, path=str(work))
    try:
        tty.expect(b'What would you like')
        tty.send(b'/allonsy\redit prompts\rallons-y!\r')
        tty.expect(b'Prompt: allons-y!')
        tty.send(b'\x15Use my team\r')
        tty.expect(b'Edit prompts')
        assert tomllib.loads(settings.read_text())['triggers'] == {'allons-y!': 'Use my team', 'say "hi"!': guidance}
        tty.send(b'\x03\r')
        tty.expect('MAI Code 2 · low'.encode())
        tty.send(b'mai code\rremove\r')
        tty.expect(b'Remove from role')
        tty.expect(b'Implementer models')
        assert len(tomllib.loads(settings.read_text())['roles']['implementer']) == 1
    finally:
        tty.close()


def model_picker(cmd, work, remote=False):
    cmd = [shutil.which(cmd[0]), *cmd[1:]]
    # Put Hydrogen before Neon so its remaining variants are not contiguous.
    config = work / '.abra' / 'providers.toml'
    config.parent.mkdir(exist_ok=True)
    config.write_text('version = 1\nactive = "custom"\n[[provider]]\nname = "custom"\n'
                      'wire = "acp"\nbase_url = "acp://agy"\ndefault_model = "gemini-4-hydrogen-medium"\n')
    server = None
    args = [*cmd, '--no-plugins']
    if remote:
        server = subprocess.Popen([*cmd, 'serve', '--no-plugins', '--port', '0', '--token', 'local-test'],
                                  env=dict(HOME=str(work), PATH='/nonexistent'), cwd=work,
                                  stderr=subprocess.PIPE, text=True)
        url = server.stderr.readline().strip().split()[-1]
        args += ['--connect', url, '--token', 'local-test']
    tty = Terminal(args, work, path='/nonexistent')
    try:
        tty.expect('Gemini 4 Hydrogen · medium'.encode())
        tty.send(b'/model\r')
        header = tty.expect(b'Select Model')
        models = tty.expect(b'Esc cancel')
        footer = tty.expect(b'\x1b[?25h')
        assert ('╭' + '─' * 96 + '╮').encode() in header
        assert ('╰' + '─' * 96 + '╯').encode() in footer
        assert models.count('│'.encode()) >= 2
        assert b'\x1b[1m  custom' in models and b'custom/gemini' not in models, models
        assert models.count(b'Gemini 4 Neon') == 1 and b'xhigh' not in models, models
        tty.send(b'\r')
        tty.expect('Select effort · Gemini 4 Hydrogen'.encode())
        tty.send(b'\r')
        tty.expect('Switched model -> custom/Gemini 4 Hydrogen · medium'.encode())
        tty.send(b'/effort\rlow\r')
        tty.expect('Switched model -> custom/Gemini 4 Hydrogen · low'.encode())
        tty.send(b'/effort max\r')
        tty.expect(b'Unsupported effort')
        tty.send(b'/effort high\r')
        tty.expect('Switched model -> custom/Gemini 4 Hydrogen · high'.encode())
        tty.send(b'/model\rcarbon\r')
        tty.expect('Select effort · Gemini 4 Carbon'.encode())
        assert b'xhigh' not in tty.expect(b'Esc cancel')
        tty.send(b'\x1b')
        tty.expect(b'\x1b[28;5H\x1b[?25h')
        tty.send(b'/model\rneon\rxhigh\r')
        tty.expect('Switched model -> custom/Gemini 4 Neon · xhigh'.encode())
        if not remote:
            tty.send(b'/effort low\r')
            tty.expect('Switched model -> custom/Gemini 4 Neon · low'.encode())
            tty.close()
            tty = Terminal([*args, '--model', 'custom/gemini-4-hydrogen-medium'], work)
            tty.expect('Gemini 4 Hydrogen · medium'.encode())
            tty.close()
            tty = Terminal(args, work, path='/nonexistent')
            tty.expect('Gemini 4 Neon · low'.encode())
        tty.send(b'/model\rorchestrator-neon\r')
        tty.expect(b'Switched model -> custom/Gemini Pro Orchestrator Neon')
        tty.send(b'/effort\r')
        tty.expect(b'active model has no effort options')
        if not remote:
            tty.send(b'/settings\r')
            tty.expect(b'Subagent default model')
            tty.send(b'\x1b[B\r')
            tty.expect(b'Subagent Default Model')
            tty.send(b'hydrogen\r')
            tty.expect('Select effort · Gemini 4 Hydrogen'.encode())
            tty.send(b'low\r')
            tty.expect(b'Subagent default model')
            tty.expect('custom/Gemini 4 Hydrogen · low'.encode())
            settings = config.with_name('settings.toml')
            assert 'default_model = "custom/gemini-4-hydrogen-low"' in settings.read_text()
            settings.unlink()
            tty.send(b'\x1b')  # leave settings
            tty.expect(b'\x1b[28;5H\x1b[?25h')
            tty.send(b'/provider\rremove saved\r\r')
            tty.expect(b'Remove selected provider from ~/.abra/providers.toml?')
            tty.expect(b'[No]')
            tty.send(b'\r')
            tty.expect(b'\x1b[28;5H\x1b[?25h')
            assert 'name = "custom"' in config.read_text()
            tty.send(b'/provider\radd custom\r\rhttp://localhost\r')
            tty.expect(b'API key (masked')
            tty.send(b'not-a-key')
            masked = tty.expect(('•' * 9).encode())
            assert b'not-a-key' not in masked
            tty.send(b'\x1b')
            tty.expect(b'\x1b[28;5H\x1b[?25h')
            assert 'name = "localhost"' not in config.read_text()
    finally:
        tty.close()
        if server:
            server.terminate()
            server.wait(timeout=5)
        config.unlink()


def provider_setup(cmd, work):
    config = work / '.abra/providers.toml'
    args = [*cmd, '--no-plugins']
    tty = Terminal(args, work)
    try:
        tty.expect(b'\x1b[?25h')
        tty.send(b'/provider deepseek\r')
        tty.expect(b'DeepSeek API key (masked)')
        tty.send(b'\r')
        tty.expect(b'Enter an API key')
        assert not config.exists()
        tty.send(b'/model\r')
        tty.expect(b'Select Model')
        tty.send(b'add provider\r\r')
        tty.expect(b'DeepSeek API key (masked)')
        tty.send(b'\x1b[200~test-deepseek-key\x1b[201~\r')
        assert b'test-deepseek-key' not in tty.expect(b'Provider switched to DeepSeek')
        saved = config.read_text()
        settings = tomllib.loads(saved)
        preset, = [p for p in settings['provider'] if p['name'] == 'deepseek']
        assert settings['active'] == preset['name'] == 'deepseek'
        assert preset['base_url'] == 'https://api.deepseek.com/v1' and preset['wire'] == 'openai-compat'
        assert preset['api_key'] == 'test-deepseek-key' and preset['default_model'] == 'deepseek-flash'
        tty.send(b'/effort\r')
        tty.expect('Select effort · DeepSeek Flash'.encode())
        choices = tty.expect(b'Esc cancel')
        assert all(level in choices for level in (b'default', b'none', b'low', b'high', b'max')), choices
        tty.send(b'low\r')
        tty.expect('Switched model -> DeepSeek/DeepSeek Flash · low'.encode())
        tty.send(b'/effort medium\r')
        tty.expect(b'Unsupported effort')
        tty.send(b'/model\rv4-pro\rmax\r')
        tty.expect('Switched model -> DeepSeek/DeepSeek V4 Pro · max'.encode())
        tty.send(b'/effort default\r')
        tty.expect(b'/effort default')
        tty.expect(b'Switched model -> DeepSeek/DeepSeek V4 Pro')
        assert config.with_name('last-model').read_text() == 'deepseek/deepseek-v4-pro'
    finally:
        tty.close()

    calls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get('Authorization'), self.headers.get('x-goog-api-key')))
            if self.path == '/v1beta/models':
                catalog = {'models': [dict(name='models/embedding', supportedGenerationMethods=['embedContent']),
                                      dict(name='models/only', supportedGenerationMethods=['generateContent'])]}
            elif self.path == '/v1/models':
                catalog = {'data': [dict(id='bad\nmodel'), 'first', dict(id='org/second')]}
            elif self.path == '/api/tags':
                catalog = {'models': [dict(name='tiny:latest'), dict(model='large:7b')]}
            else:
                self.send_error(401 if self.path == '/denied/models' else 404)
                return
            body = json.dumps(catalog).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with http.server.HTTPServer(('127.0.0.1', 0), Handler) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        tty = Terminal(['env', 'CUSTOM_API_KEY=gem-key', *args], work)
        try:
            tty.expect(b'DeepSeek V4 Pro')
            base = f'http://127.0.0.1:{srv.server_port}'.encode()
            custom = b'/provider\radd custom\r'
            tty.send(custom + b'\r' + base + b'/denied\rwrong\r')
            tty.expect(b'Model lookup denied')
            assert config.read_text() == saved
            tty.send(custom + b'\r' + base + b'/missing\r\r\r')
            tty.expect(b'Model list unavailable')
            assert calls[-1] == ('/missing/models', None, None)
            tty.send(b'\x1b')
            tty.expect(b'\x1b[28;5H\x1b[?25h')
            assert config.read_text() == saved
            tty.send(custom + b'\r' + base + b'/v1/\rlocal-key\r')
            tty.expect(b'Select Model')
            menu = tty.expect(b'Esc cancel')
            assert b'first' in menu and b'org/second' in menu and b'bad' not in menu
            assert calls[-1] == ('/v1/models', 'Bearer local-key', None)
            tty.send(b'second\r')
            tty.expect(b'Provider switched to 127.0.0.1')
            settings = tomllib.loads(config.read_text())
            assert settings['active'] == '127.0.0.1' and settings['provider'][-1]['default_model'] == 'org/second'
            tty.send(custom + b'\x1b[B' * 3 + b'\r' + base + b'\r')
            tty.expect(b'Provider name already in use')
            tty.send(b'-gemini\r\rCUSTOM_API_KEY\r')
            tty.expect(b'Provider switched to 127.0.0.1-gemini')
            assert calls[-1] == ('/v1beta/models', None, 'gem-key')
            settings = tomllib.loads(config.read_text())
            assert 'gem-key' not in config.read_text() and settings['provider'][-1]['api_key_env'] == 'CUSTOM_API_KEY'
            models = {p['name']: p['default_model'] for p in settings['provider']}
            assert models['127.0.0.1-gemini'] == 'only' and models['127.0.0.1'] == 'org/second'
            tty.send(custom + b'\x1b[B' * 5 + b'\r' + base + b'\r')
            tty.expect(b'Provider name already in use')
            tty.send(b'-ollama\r\r\r')
            tty.expect(b'Select Model')
            assert calls[-1] == ('/api/tags', None, None)
            tty.send(b'large\r')
            tty.expect(b'Provider switched to 127.0.0.1-ollama')
            entry = tomllib.loads(config.read_text())['provider'][-1]
            assert entry['wire'] == 'ollama' and entry['default_model'] == 'large:7b'
            tty.send(b'/model\r')
            tty.expect(b'Select Model')
            menu = tty.expect(b'Esc cancel')
            assert b'tiny:latest' in menu and b'first' in menu, menu
        finally:
            tty.close()
            srv.shutdown()


def remote_catalog(cmd, work):
    calls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == '/v1/models':
                calls.append(self.path)
                rows = [dict(spec=f'remote/catalog-{len(calls)}'), dict(spec='Alpha/org/model'),
                        dict(spec='remote/shared'), dict(spec='Alpha/shared')]
            elif self.path.endswith('/allonsy'):
                rows = dict(toml='', models=[dict(spec=f'remote/catalog-{len(calls)}'), dict(spec='Alpha/org/model'),
                                             dict(spec='remote/shared'), dict(spec='Alpha/shared')])
            else:
                rows = [dict(id='session', title='main')]
            body = json.dumps(rows).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with http.server.HTTPServer(('127.0.0.1', 0), Handler) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        tty = Terminal([*cmd, '--connect', f'http://127.0.0.1:{srv.server_port}', '--token', 'local'], work)
        try:
            tty.expect(b'\x1b[?25h')
            for attempt in (1, 1, 2):
                if attempt == 2:
                    tty.send(b'/reload\r')
                    tty.expect(b'Reloaded system prompt')
                tty.send(b'/model\r')
                tty.expect(b'Select Model')
                menu = tty.expect(b'Esc cancel')
                assert menu.index(b'\x1b[1m  Alpha') < menu.index(b'org/model') < menu.index(b'\x1b[1m  remote')
                assert menu.count(b'\x1b[1m  remote') == 1 and menu.count(b'shared') == 2
                assert f'catalog-{attempt}'.encode() in menu and b'remote/catalog-' not in menu
                assert len(calls) == attempt, calls
                tty.send(b'Alpha/org')
                tty.expect(b'Alpha/org')
                tty.send(b'\x03')
            tty.send(b'/allonsy\r\r\r')
            tty.expect(b'Implementer models')
            tty.expect(b'Implementer model')
            models = tty.expect(b'Esc cancel')
            assert b'catalog-2' in models and b'org/model' in models and b'Google Antigravity ACP' not in models, models
            assert len(calls) == 2, calls
        finally:
            tty.close()
            srv.shutdown()


def stalled_handshake(cmd, work):
    with socket.create_server(('127.0.0.1', 0)) as listener:
        listener.settimeout(6)
        url = f'https://127.0.0.1:{listener.getsockname()[1]}/v1'
        tty = Terminal([*cmd, '--provider', 'openai', '--base-url', url, '--api-key', 'local',
                        '--no-plugins', 'original'], work)
        try:
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(4)
                assert peer.recv(8192)
                tty.send(b'\x1b[200~partial paste')
                tty.expect(b'partial paste')
                tty.send(b'\x03')
                tty.expect(b'[aborted]', 3)
        finally:
            tty.close()


def provider(cmd, work, version=None, scenario='abort'):
    requests = queue.Queue()
    replies = queue.Queue()
    disconnected = threading.Event()
    second_replies = queue.Queue()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if scenario != 'text-only':
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"gpt-5","input_modalities":["text"]}]}')

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.put((body, self.headers.get('Authorization')) if scenario == 'deepseek' else body['messages'])
            last = body['messages'][-1]['content']
            if scenario == 'remote-queue' and last.endswith('original'):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"partial answer"}}]}\n\n')
            if (scenario == 'remote-abort' or
                    scenario in ('remote-queue', 'queue') and last.endswith('original') or
                    scenario == 'queue' and last == 'wronf'):
                self.connection.settimeout(5)
                if self.connection.recv(1) == b'':
                    disconnected.set()
                return
            responses = second_replies if scenario.endswith('busy-tabs') and body['messages'][-1]['content'].endswith('separate prompt') else replies
            response = responses.get(timeout=10)
            if response is None:
                return
            if not isinstance(response, dict):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for fragment in response:
                    event = json.dumps({'choices': [{'delta': {'content': fragment}}]})
                    self.wfile.write(f'data: {event}\n\n'.encode())
                self.wfile.write(b'data: [DONE]\n\n')
                return
            reason = 'tool_calls' if 'tool_calls' in response else 'stop'
            event = json.dumps({'choices': [{'delta': response, 'finish_reason': reason}]})
            data = f'data: {event}\n\ndata: [DONE]\n\n'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server_type = http.server.ThreadingHTTPServer if scenario.endswith('busy-tabs') else http.server.HTTPServer
    server = server_type(('127.0.0.1', 0), Handler)
    if version:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = context.maximum_version = version
        context.load_cert_chain(work / 'cert.pem', work / 'key.pem')
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http{"s" if version else ""}://127.0.0.1:{server.server_port}/v1'
    preset = 'deepseek' if scenario == 'deepseek' else 'openai'
    flags = ['--provider', preset, '--base-url', url, '--api-key', 'local', '--insecure', '--no-plugins']
    remote = None
    if scenario in ('probes', 'remote-probes'):
        flags.extend(['--code-mode', 'hybrid'])
    if scenario.startswith('remote-'):
        host_home = work
        if scenario == 'remote-attachments':
            host_home = work / 'peer'
            host_home.mkdir()
        remote = subprocess.Popen([*cmd, 'serve', '--port', '0', '--token', 'local-test', *flags],
                                  env=dict(HOME=str(host_home), PATH=os.environ['PATH']), cwd=host_home,
                                  stderr=subprocess.PIPE, text=True)
        flags = ['--connect', remote.stderr.readline().strip().split()[-1], '--token', 'local-test']
    if scenario != 'deepseek':
        flags.append('original')
    path = os.environ['PATH']
    if scenario.endswith('attachments'):
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
        (work / 'clipboard').write_bytes(png)
        paste = work / 'wl-paste'
        paste.write_text('#!/bin/sh\nif [ "$1" = --list-types ]; then cat "$HOME/types"; else cat "$HOME/clipboard"; fi\n')
        (work / 'types').write_text('text/plain\nimage/png\n')
        paste.chmod(0o700)
        path = str(work) + ':' + path
    tty = Terminal([*cmd, *flags], work, path=path)
    try:
        if scenario == 'deepseek':
            tty.expect(b'DeepSeek Flash')
            tty.send(b'/effort high\r')
            tty.expect('DeepSeek Flash · high'.encode())
            tty.send(b'original\r')
            body, auth = requests.get(timeout=8)
            assert body['model'] == 'deepseek-flash' and body['reasoning_effort'] == 'high'
            assert auth == 'Bearer local'
            replies.put(dict(content='DEEPSEEK_DONE'))
            tty.expect(b'DEEPSEEK_DONE')
            return
        first = requests.get(timeout=8)
        assert first[-1]['content'].endswith('original')
        if scenario in ('restore', 'unsteer'):
            replies.put(dict(tool_calls=[dict(index=0, id='active', type='function', function=dict(
                name='bash', arguments=json.dumps({'command': 'sleep 1; echo still-running'})))]))
            tty.expect(b'1 shell')
        if scenario == 'config':
            assert 'use the chai tool first' not in first[0]['content']
            for enabled in (True, False):
                marker = f'CONFIG_READY_{enabled}'
                replies.put(dict(content=marker))
                tty.expect(marker.encode())
                tty.expect('GPT-5 · OpenAI Compatible'.encode())
                tty.send(b'/config\r')
                tty.expect(b'Insist on Code Mode')
                tty.send(b'\x1b[A\x1b[A\r')  # wrap past Done to Insist
                tty.send(b'\x1b[B\r')  # Done
                tty.expect(b'\x1b[?1003h')  # back in the composer
                saved = tomllib.loads((work / '.abra/settings.toml').read_text())
                assert saved['code_mode'] == {'chai': True, 'insist': enabled}
                tty.send(b'next\r')
                messages = requests.get(timeout=6)
                assert messages[-1]['content'] == 'next'
                assert messages[0]['content'].count('use the chai tool first') == int(enabled)
                assert ('Chai for predictable dependent steps' in messages[0]['content']) != enabled
            replies.put(dict(content='CONFIG_DONE'))
            tty.expect(b'CONFIG_DONE')
        elif scenario == 'scroll':
            replies.put(iter(lambda: replies.get(timeout=10), None))
            replies.put(''.join(f'row-{i:02}\n' for i in range(45)) + 'partial')
            tty.expect(b'partial')
            tty.send(b'\x1b[<64;13;4M')
            scrolled = tty.expect(b'Return to bottom')
            assert b'\x1b[0;7m\x1b[1m' in scrolled, scrolled
            y = int(re.findall(rb'\x1b\[(\d+);1H', scrolled)[-1])
            tty.expect(b'3 lines')
            replies.put('x' * 240)
            replies.put('\n')
            replies.put('new tail\nlast partial')
            # Differential rendering must never repaint the numbered rows,
            # even for a single frame between the partial and its newline.
            changes = tty.expect(b'7 lines')
            assert b'row-' not in changes, changes
            tty.send(f'\x1b[<0;54;{y}M\x1b[<0;54;{y}m'.encode())
            tty.expect(b'last partial')
            replies.put('\nfollowing again')
            tty.expect(b'following again')
            replies.put(None)
        elif scenario == 'queue':
            # No response headers or text yet. Animation must be clock-driven.
            tty.expect(b';1H  \x1b[0;32mthinking\x1b[0;2m')
            tty.expect(b';1H  \x1b[1;92mt\x1b[0;92mh')
            tty.expect(b'\x1b[1;92mi\x1b[0;92mn\x1b[0;32mking\x1b[0;2m')
            tty.send(b'\x1b[200~wrong\x1b[201~')
            tty.expect(b'[ +1 line pasted ]')
            tty.send(b'\x7ff\r\x1b[200~second\r\nline\x1b[201~\rdiscard one\rdiscard two\r' + 'draft π'.encode() + b'\x03\x03')
            queued = tty.expect(b'queued 2')
            muted = b'\x1b[22;2m' + '│'.encode() + b'\x1b[0m '
            assert muted + b'> second' in queued and muted + b'line    ' in queued, queued
            assert disconnected.wait(3)
            for user in ('wronf', 'second\nline'):
                turn = requests.get(timeout=4)
                assert turn[-1]['content'] == user, turn
            assert turn[-2]['content'] == 'wronf', turn
            replies.put(dict(content='third-answer'))
            tty.expect(b'third-answer')
            tty.expect(b'\x1b[?25h')
            tty.send(b'\r')
            assert requests.get(timeout=4)[-1]['content'] == 'draft π'
        elif scenario == 'restore':
            tty.send(b'!touch unexpected\rcancel this\r')
            tty.expect(b'queued 2')
            tty.send(b'second draft')
            tty.expect(b'second draft')
            tty.send(b'\x1b[200~\x03')
            tty.expect(b'queued 1')
            tty.send(b'\x1b')
            tty.expect(b'[aborted]')
            restored = tty.redraw(108)
            assert [row.strip(' │') for row in restored[26:28]] == ['!touch unexpected', 'second draft'], restored
            tty.send(b'\r')
            turn = requests.get(timeout=4)
            assert turn[-1]['content'] == '!touch unexpected\nsecond draft', turn
            assert not (work / 'unexpected').exists()
        elif scenario in ('redirect', 'batch'):
            calls = [dict(index=i, id=f'abort-{i}', type='function', function=dict(
                name='bash', arguments=json.dumps(dict(command='exec >/dev/null 2>&1; sleep 20'))))
                for i in range(1 if scenario == 'redirect' else 2)]
            replies.put(dict(tool_calls=calls))
            tty.expect(b'1 shell' if scenario == 'redirect' else b'2 shells')
            tty.send(b'\x1b')
            tty.expect(b'[aborted]', 3)
            tty.send(b'next turn\r')
            turn = requests.get(timeout=4)
            assert [m['tool_call_id'] for m in turn if m['role'] == 'tool'] == [c['id'] for c in calls]
            assert turn[-1]['content'] == 'next turn'
        elif scenario in ('probes', 'remote-probes'):
            def probe(i, command, **options):
                args = json.dumps(dict(command=command, **options))
                return dict(index=i, id=f'probe-{i}', type='function', function=dict(name='bash', arguments=args))

            replies.put(dict(tool_calls=[probe(0, 'test -f absent'), probe(1, 'exit 7', expected_exit_codes=[7]),
                                         probe(2, 'exit 2'), probe(3, 'true')]))
            results = requests.get(timeout=6)[-4:]
            assert [m['tool_call_id'] for m in results] == [f'probe-{i}' for i in range(4)]
            for result, status in zip(results, [1, 7, 2, 0]):
                assert f'[exit {status} |' in result['content'] and 'negative' not in result and 'failed' not in result
            replies.put(dict(content='Next group.', tool_calls=[
                dict(index=0, id='script', type='function', function=dict(name='chai', arguments=json.dumps(dict(code='1/0')))),
                dict(index=1, id='invalid', type='function', function=dict(name='bash', arguments='{}')),
                probe(2, 'exit 127')]))
            script, invalid, missing = requests.get(timeout=6)[-3:]
            assert 'ZeroDivisionError' in script['content'] and 'command' in invalid['content'] and '[exit 127 |' in missing['content']
            replies.put(dict(content='PROBES_DONE'))
            for replay in ([False] if remote else [False, True]):
                if replay:
                    tty.send(b'/quit\r')
                    assert tty.proc.wait(timeout=5) == 0
                    tty.close()
                    tty = Terminal([*cmd, *flags[:-1], '--continue'], work)
                tty.expect(b'PROBES_DONE')
                if not replay:
                    tty.expect(b'\x1b[?1003l')  # The idle composer handles Ctrl+L.
                rows = '\n'.join(tty.redraw(108))
                assert rows.count('+ 4 bash') == 1 and '+ 4 bash ·' not in rows, rows
                assert '+ 1 chai · 2 bash · 1 failed' in rows, rows
                y = next(i for i, row in enumerate(rows.splitlines(), 1) if '+ 4 bash' in row)
                tty.send(f'\x1b[<0;6;{y}M\x1b[<0;6;{y}m'.encode())
                tty.expect(b'test -f absent')
                details = tty.redraw(108)
                for label in ('○ bash  test -f absent', '○ bash  exit 7', '○ bash  exit 2', '✓ bash  true'):
                    assert any(label in row for row in details), details
                y = next(i for i, row in enumerate(details, 1) if '○ bash  exit 7' in row)
                tty.send(f'\x1b[<0;8;{y}M\x1b[<0;8;{y}m'.encode())
                tty.expect(b'[exit 7 |')
        elif scenario in ('groups', 'remote-groups'):
            def call(idx, name, **args):
                return dict(index=idx, id=f'group-{idx}-{name}', type='function',
                            function=dict(name=name, arguments=json.dumps(args)))

            (work / 'example.txt').write_text('REPORT_BODY\nsecond line\n')
            replies.put(dict(tool_calls=[call(0, 'bash', command='printf first'),
                                         call(1, 'bash', command='printf second')]))
            requests.get(timeout=6)
            replies.put(dict(tool_calls=[call(0, 'read', path='example.txt')]))
            requests.get(timeout=5)
            tty.expect('+ 2 bash · 1 read'.encode())
            tty.send(b'\x0f')  # Ctrl+O also works while waiting on a provider
            tty.expect(b'REPORT_BODY')
            tty.send(b'\x0f')
            tty.expect('+ 2 bash · 1 read'.encode())
            replies.put(dict(content='Between groups.', tool_calls=[call(0, 'read', path='missing.txt')]))
            requests.get(timeout=5)
            replies.put(dict(content='GROUPS_DONE'))
            tty.expect(b'GROUPS_DONE')
            tty.expect(' GPT-5 · '.encode())
            tty.expect(b'\x1b[?25h')
            closed = tty.redraw(108)
            h1 = next(i for i, row in enumerate(closed) if '+ 2 bash · 1 read' in row)
            h2 = next(i for i, row in enumerate(closed) if '+ 1 read' in row)
            assert 'failed' not in closed[h2], closed
            assert 'example.txt' not in closed[h1] and 'lines' not in closed[h1], closed
            assert 'missing.txt' not in closed[h2], closed
            assert 'Between groups.' in '\n'.join(closed[h1:h2]) and 'REPORT_BODY' not in '\n'.join(closed)
            tty.send(f'\x1b[<0;6;{h1 + 1}M\x1b[<0;6;{h1 + 1}m'.encode())
            tty.expect(b'REPORT_BODY')
            opened = tty.redraw(108)
            assert sum('REPORT_BODY' in row for row in opened) == 1, opened
            detail = next(i for i, row in enumerate(opened) if 'REPORT_BODY' in row)
            assert 'example.txt' in opened[detail] and 'second line' not in '\n'.join(opened), opened
            tty.send(f'\x1b[<0;6;{detail + 1}M\x1b[<0;6;{detail + 1}m'.encode())
            tty.expect(b'second line')
            tty.send(f'\x1b[<0;6;{detail + 1}M\x1b[<0;6;{detail + 1}m'.encode())
            assert tty.redraw(108) == opened
            assert '- 2 bash · 1 read' in opened[h1] and any('+ 1 read' in row for row in opened), opened
            assert any('printf first' in row for row in opened), opened
            tty.send(f'\x1b[<0;6;{h1 + 1}M\x1b[<0;6;{h1 + 1}m'.encode())
            tty.expect('+ 2 bash · 1 read'.encode())
            assert tty.redraw(108) == closed
            # Dragging highlights cells and releases copy them via OSC 52 without toggling.
            between = next(i for i, row in enumerate(closed) if 'Between groups.' in row)
            first = closed[between].index('Between') + 1
            last = first + len('Between groups.')
            tty.send(f'\x1b[<0;{first};{between + 1}M\x1b[<32;{last};{between + 1}M'.encode())
            tty.expect(b'\x1b[7m')
            tty.send(f'\x1b[<0;{last};{between + 1}m'.encode())
            tty.expect(b'\x1b]52;c;')
            assert base64.b64decode(tty.expect(b'\x07')) == b'Between groups.'
            tty.expect(b'Copied to clipboard')
            tty.send(b'keep draft\x0f')
            tty.expect(b'- 1 read')
            assert any('○ read  missing.txt' in row for row in tty.redraw(108))
            assert any('keep draft' in row for row in tty.redraw(40))
            tty.send(b'\x0f')
            tty.expect(b'+ 1 read')
        elif scenario == 'unsteer':
            tty.send(b'withdraw me\r')
            tty.expect(b'queued 1')
            tty.send(b'\x03')
            tty.expect(b'enter to queue')
            turn = requests.get(timeout=5)
            assert turn[-1]['role'] == 'tool' and 'still-running' in turn[-1]['content'], turn
            tty.send(b'\x03')
            tty.expect(b'[aborted]')
        elif scenario == 'tools':
            calls = [dict(index=i, id=f'call-{i}', type='function',
                          function=dict(name=name, arguments=json.dumps(args)))
                     for i, (name, args) in enumerate([
                         ('bash', {'command': 'sleep 0.8; echo running-complete'}),
                         ('write', {'path': 'stale', 'content': 'do not write'})])]
            replies.put(dict(tool_calls=calls))
            assert b'sleep 0.8' not in tty.expect(b'1 shell')
            assert b'sleep 0.8' not in tty.expect(b'esc to interrupt')
            tty.send(b'change direction\r')
            tty.expect(b'queued 1')
            turn = requests.get(timeout=5)
            assert [m['role'] for m in turn[-4:]] == ['assistant', 'tool', 'tool', 'user'], turn
            assert 'running-complete' in turn[-3]['content'] and 'Skipped' in turn[-2]['content']
            assert turn[-1]['content'] == 'change direction' and not (work / 'stale').exists()
        elif scenario == 'remote-queue':
            tty.expect(b'partial answer')
            tty.send(b'follow up\r')
            tty.expect(b'queued 1')
            assert disconnected.wait(3)
            turn = requests.get(timeout=5)
            assert [m['content'] for m in turn[-2:]] == ['partial answer', 'follow up'], turn
            replies.put(dict(content='REMOTE_DONE'))
            tty.expect(b'REMOTE_DONE')
        elif scenario in ('abort', 'remote-abort'):
            tty.send(b'\x1b')
            tty.expect(b'[aborted]', 3)
            if remote:
                assert disconnected.wait(3), 'server kept waiting for the upstream provider'
        elif scenario == 'markdown':
            replies.put(['one ' * 25 + 'alphabet\n' + 'one ' * 25 + '**important**\n',
                         'one ' * 25 + '[documentation](https://example.org/)\n',
                         '## Title\n- **bo', 'ld** and *italic*\n> quote\n',
                         '[source](src/a b.', 'py#L8)\n[web](https://example.org/)\n',
                         '[bad](javascript:alert)\n`src/app.py:12`\n``', '`diff\n+hello\n-old\n\n  │ literal\n```\nEND_MD'])
            output = tty.expect(b'END_MD')
            for word in (b'alphabet', b'important', b'documentation'):
                assert word in output, word
            assert b'\x1b[1mTitle' in output and b'\x1b[1mbold' in output
            assert b'\x1b[3mitalic' in output and '•'.encode() in output and '│'.encode() in output
            assert b'\x1b[4;32msrc/app.py:12' in output
            assert b'\x1b]8;;file://' + os.fsencode(work) + b'/src/a%20b.py#L8\x07' in output
            assert b'\x1b]8;;file://' + os.fsencode(work) + b'/src/app.py#L12\x07' in output
            assert b'\x1b]8;;https://example.org/\x07' in output and b'\x1b]8;;javascript:' not in output
            assert b'\x1b[32m+hello' in output and b'\x1b[31m-old' in output
            tty.expect(b'\x1b[?25h')
            rows = tty.redraw(108)
            top = next(i for i, row in enumerate(rows, 1) if '╭── diff' in row)
            bottom = next(i for i, row in enumerate(rows, 1) if i > top and '╰──' in row)
            for start, end in [((1, top), (20, bottom)), ((20, bottom - 1), (5, top + 1))]:
                x, y = start
                a, b = end
                tty.send(f'\x1b[<0;{x};{y}M\x1b[<32;{a};{b}M\x1b[<0;{a};{b}m'.encode())
                tty.expect(b'\x1b]52;c;')
                assert base64.b64decode(tty.expect(b'\x07')) == '+hello\n-old\n\n  │ literal'.encode()
        elif scenario == 'table':
            replies.put(['| Name | Rank | Notes |\n| :--', '- | :---: | ---: |\n',
                         '| **Rosa** | 1 | a\\|b and `x|y` |\n| 東京 | 22 | [Spec](docs/spec.md) |\n',
                         '| Bee | 333 | a longer description with several whole words |\n\n',
                         'A | B\n--- | ---\nC | D\n\nordinary | prose\n',
                         '```txt\n| x | y |\n| --- | --- |\n```\nTABLE_DONE'])
            output = tty.expect(b'TABLE_DONE')
            assert b'/docs/spec.md\x07' in output and b'\x1f' not in output
            tty.expect(b'\x1b[?25h')
            wide = tty.redraw(108)
            assert sum('╭─' in row and '┬' in row for row in wide) == 2, wide
            assert any('│ Rosa │  1   │' in row and row.endswith('a|b and x|y │') for row in wide), wide
            assert any('│ 東京 │  22  │' in row and row.endswith('Spec │') for row in wide), wide
            assert any('ordinary | prose' in row for row in wide)
            assert any('| --- | --- |' in row for row in wide)
            narrow = tty.redraw(40)
            assert any('description' in row and '│' in row for row in narrow), narrow
            assert all(len(row) < 40 for row in narrow), narrow
            tiny = tty.redraw(24, 36)
            assert any('Name: Rosa' in row for row in tiny), tiny
            assert any('description' in row for row in tiny), tiny
            assert wide == tty.redraw(108)
            top = next(i for i, row in enumerate(wide, 1) if '┬' in row)
            bottom = next(i for i, row in enumerate(wide, 1) if '┴' in row)
            tty.send(f'\x1b[<0;1;{top}M\x1b[<32;90;{bottom}M\x1b[<0;90;{bottom}m'.encode())
            tty.expect(b'\x1b]52;c;')
            copied = base64.b64decode(tty.expect(b'\x07')).decode()
            assert len(copied.splitlines()) == 4 and '│' not in copied and 'a|b and x|y' in copied, copied
        elif scenario == 'text-only':
            replies.put(['READY'])
            tty.expect(b'Follow up')
            (work / 'image.png').write_bytes(b'\x89PNG\r\n\x1a\n')
            tty.send(b'/attach image.png\r')
            tty.expect(b'[file: image.png')
            tty.send(b' describe\r')
            tty.expect(b'Attachment unavailable or unsupported')
            tty.expect(b'\x1b[?1003h')
            tty.send(b'just text\r')
            follow = requests.get(timeout=6)
            assert follow[-1]['content'] == 'just text' and 'image_url' not in str(follow)
            replies.put(['TEXT_DONE'])
            tty.expect(b'TEXT_DONE')
        elif scenario.endswith('attachments'):
            replies.put(['READY'])
            tty.expect(b'Follow up')
            note = work / 'my note.txt'
            note.write_text('file contents π\n')
            tty.send(b'/attach my note.txt\r')
            tty.expect(b'[file: my note.txt')
            note.unlink()
            tty.send(b'\x16')
            tty.expect(b'clipboard.png')
            assert not re.search(r'#[a-f0-9]{24}', ''.join(tty.redraw(108)))
            tty.send(b'\x7f\x16 describe both\r')
            parts = requests.get(timeout=6)[-1]['content']
            assert len(parts) == 3 and parts[0]['text'].endswith('describe both'), parts
            assert parts[1] == {'type': 'text', 'text': 'file contents π\n'}, parts
            assert parts[2] == {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(png).decode()}}, parts
            tty.send(b'\x16 queued image\x1b[13;5u')
            tty.expect(b'queued image')
            replies.put(['FIRST_DONE'])
            follow = requests.get(timeout=6)
            assert follow[-3]['content'] == parts and follow[-1]['content'][1] == parts[2], follow
            replies.put(['ATTACH_DONE'])
            assert b'iVBOR' not in tty.expect(b'ATTACH_DONE')
            (work / 'dropped note.md').write_text('drop me')
            tty.send(b'\x1b[200~' + (work / 'dropped note.md').as_uri().encode() + b'\x1b[201~')
            tty.expect(b'dropped note.md')
            tty.send(b'\r')
            assert requests.get(timeout=6)[-1]['content'][1]['text'] == 'drop me'
            replies.put(['DROP_DONE'])
            tty.expect(b'DROP_DONE')
            (work / 'types').write_text('text/uri-list\n')
            (work / 'clipboard').write_text((work / 'dropped note.md').as_uri() + '\r\n')
            tty.send(b'\x16')
            tty.expect(b'dropped note.md')
            tty.send(b' from clipboard\r')
            assert requests.get(timeout=6)[-1]['content'][1]['text'] == 'drop me'
            replies.put(['PASTE_DONE'])
            tty.expect(b'PASTE_DONE')
        elif scenario == 'titles':
            for i, candidate in enumerate(['Original...', 'You are Abra', 'Unreasonably long session name']):
                if i:
                    tty.send(b'\x14')
                    tty.expect(b'What would you like')
                    tty.send(b'original\r')
                    requests.get(timeout=5)
                replies.put(['Abra-Title: ' + candidate + '\nVISIBLE_REPLY'])
                output = tty.expect(b'VISIBLE_REPLY')
                assert b'Abra-Title:' not in output and candidate.encode() not in output, output[-600:]
                tty.expect(b'Follow up')
                assert candidate not in tty.redraw(108)[0]
            tty.send(b'continue please\r')
            retry = requests.get(timeout=5)
            assert 'Abra-Title:' in retry[0]['content'] and retry[-1]['content'] == 'continue please'
            replies.put(['Abra-Title: Layout improvements\nNAMED_REPLY'])
            tty.expect(b'\x1b]0;Layout improvements - Abra\x07')
            tty.expect(b'Follow up')
            tty.send(b'/rename Project notes\r')
            tty.expect(b'\x1b]0;Project notes - Abra\x07')
        elif scenario == 'stream':
            replies.put(dict(content='padding ' * 2300 + '\nSTREAM_DONE'))
            tty.expect(b'STREAM_DONE')
            # A visible cursor can still belong to a streaming frame.
            tty.expect(b'Follow up')
            tty.expect(b'\x1b[?25h')
            for key in (b'', b'\x1b[5~'):
                if key:
                    tty.send(key)
                rows = tty.redraw(108)
                assert rows[0].strip().startswith('New chat') and 'original' not in rows[0], rows
                assert not rows[1] and 'padding' in rows[2], rows
                assert rows[25].strip() == ('Return to bottom' if key else ''), rows
                if key:
                    assert 'padding' in rows[24], rows
        elif scenario in ('detach', 'remote-detach'):
            tty.send(b'/context\r')
            tty.expect(b'Last reported context:')
            tty.send(b'/quit\r' if remote else b'/exit\r')
            tty.expect(b'\x1b[?1049l\x1b[23;0t')
            assert tty.proc.wait(timeout=5) == 0
            replies.put(dict(tool_calls=[dict(index=0, id='detached', type='function', function=dict(
                name='bash', arguments=json.dumps({'command': 'echo detached-tool-result'})))]))
            turn = requests.get(timeout=5)
            assert turn[-1]['role'] == 'tool' and 'detached-tool-result' in turn[-1]['content'], turn
            replies.put(dict(content='FINISHED_AFTER_EXIT'))
            resume = flags[:-1] if remote else [*flags[:-1], '--continue']
            resumed = Terminal([*cmd, *resume], work)
            try:
                resumed.expect(b'FINISHED_AFTER_EXIT')
                assert requests.empty()
            finally:
                resumed.close()
        elif scenario in ('busy-tabs', 'remote-busy-tabs'):
            tty.send(b'pending follow-up\x1b[13;5u')
            tty.expect(b'queued 1')
            tty.send(b'/tabs\r')
            tty.expect(b'Switch Tab')
            tty.send(b'\r/context\r')
            tty.expect(b'Last reported context:')
            tty.expect(b'queued 1')
            tty.send(b'\x03')
            busy = tty.expect(b'enter to queue')
            assert b'\x1b[30;1H' in busy, busy[-500:]
            tty.send(b'/new Second\r')
            tty.expect(b'Second')
            tty.send(b'separate prompt\r')
            second = requests.get(timeout=5)
            assert second[-1]['content'].endswith('separate prompt') and 'original' not in str(second), second
            tty.send(b'keep this\x1b1')
            tty.expect(b'original')
            replies.put(dict(content='FIRST_FINISHED'))
            tty.expect(b'FIRST_FINISHED')
            second_replies.put(dict(content='SECOND_FINISHED'))
            tty.send(b'/tabs\r')
            tty.expect(b'Switch Tab')
            tty.send(b'\x1b[B\r')
            tty.expect(b'SECOND_FINISHED')
            assert 'keep this' in tty.redraw(108)[27]
            tty.send(b'\r')
            followup = requests.get(timeout=5)
            assert followup[-3]['content'].endswith('separate prompt'), followup
            assert [m['content'] for m in followup[-2:]] == ['SECOND_FINISHED', 'keep this'], followup
        elif scenario in ('commands', 'remote-commands'):
            tty.send(b'/')
            tty.expect(b'show commands & shortcuts')
            tty.send(b'con\x1b[B\t\r')
            tty.expect(b'Insist on Code Mode')
            tty.send(b'\x1b')
            tty.expect(b'\x1b[28;5H\x1b[?25h')
            tty.send(b'/mcp\r')
            tty.expect(b'MCP worker busy.')
            tty.send(b'/mdoel\r')
            tty.expect(b'Command unavailable during this turn')
            replies.put(dict(content='COMMAND_READY'))
            tty.expect(b'COMMAND_READY')
            # Streaming frames also show the draft cursor. Wait for the idle footer.
            tty.expect('GPT-5 · OpenAI Compatible'.encode())
            tty.expect(b'\x1b[28;11H\x1b[?25h')
            tty.send(b'\r')
            tty.expect(b'Unknown or malformed command')
            tty.send(b'/help unexpected\r')
            tty.expect(b'Unknown or malformed command')
            tty.send(b'  /oops\r')
            tty.expect(b'Malformed command')
            tty.send(b'/mcp diagnostics\r')
            tty.expect(b'Abra MCP bridge: inactive')
            tty.send(b'/mcp reconnect missing\r')
            tty.expect(b'No MCP servers configured')
            tty.send(b'/code-mode typo\r')
            tty.expect(b'Usage: /code-mode hybrid|off')
            tty.send(b'ordinary follow up\r')
            turn = requests.get(timeout=5)
            assert turn[-1]['content'] == 'ordinary follow up' and 'mdoel' not in str(turn), turn
        elif scenario in ('layout', 'remote-layout'):
            pending = tty.expect(b'\x1b[0;32mthinking')
            assert 'Abra-Title:' in first[-1]['content'], first
            assert b'New chat' in pending and b'\x1b]0;original' not in pending, pending[-600:]
            tty.send(b'\x1b[<35;5;1M')
            hovered = tty.expect('×'.encode())
            assert b'\x1b[1m   New chat' in hovered and b'\x1b[1;4m' not in hovered, hovered[-600:]
            tty.send(b'\x1b[<35;5;3M')
            name = 'Fix 東京 terminal layout'
            replies.put(['\n  Ab', 'ra-Title:', '  ' + name, '  \r', '\nA short response.'])
            assert b'Abra-Title:' not in tty.expect(f'\x1b]0;{name} - Abra\x07'.encode())
            tty.expect(b'A short response.')
            tty.expect(' GPT-5 · '.encode())
            tty.expect(b'\x1b[?1003h')
            chat = tty.redraw(108)
            short_name = name
            assert chat[0].strip().startswith(short_name) and chat[3].strip(' │') == 'original', chat
            assert not any(name in row or 'Abra-Title:' in row for row in chat[1:]), chat
            assert chat[6] == '     A short response.' and chat[8].startswith('     copy · GPT-5 · '), chat
            assert chat[27].strip(' │') == 'Follow up…' and len(chat[27]) == 106, chat
            assert not chat[29].strip() and 'GPT-5' in chat[30], chat
            assert chat[2] == ' ' * 94 + '╭' + '─' * 10 + '╮', chat
            assert chat[4] == ' ' * 94 + '╰' + '─' * 10 + '╯', chat
            assert chat[3] == ' ' * 94 + '│ original │', chat
            assert not any('What would you like' in row for row in chat)
            assert '\x1b[22;92moriginal' in tty.redraw(108, raw=True)[3]
            tty.send(b'\x1b[<0;1;3M\x1b[<32;107;5M\x1b[<0;107;5m')
            tty.expect(b'\x1b]52;c;')
            assert base64.b64decode(tty.expect(b'\x07')) == b'original'
            tty.send(b'keep draft\x14')  # Ctrl+T
            tty.expect(b'What would you like')
            tabs = tty.redraw(108)
            assert ' '.join(tabs[0].split()) == short_name + ' New chat', tabs
            assert chat[0][:30] == tabs[0][:30] and tabs[0].index('New chat') + 2 == 36, tabs
            assert not any('keep draft' in row for row in tabs), tabs
            tty.send(b'/tab rename Manual\r')
            tty.expect(b'\x1b]0;Manual - Abra\x07')
            tty.expect(b'Renamed active tab.')
            tty.send(b'/rename\r')
            tty.expect(b'Rename session')
            tty.send(b' name\r')
            tty.expect(b'\x1b]0;Manual name - Abra\x07')
            tty.expect(b'Renamed active tab.')
            prompt = '**named prompt**\n*東京*\n' + 'x' * 84
            tty.send(b'\x1b[200~' + prompt.encode() + b'\x1b[201~\r')
            submitted = requests.get(timeout=5)[-1]['content']
            assert 'Abra-Title:' not in submitted and submitted.endswith(prompt), submitted
            replies.put(['Abra', ' is ready.'])
            tty.expect(b'Abra is ready.')
            tty.expect(b'\x1b[?1003h')
            rendered = tty.redraw(108)
            top = rendered.index(' ' * 20 + '╭' + '─' * 84 + '╮')
            for row, text, cells in zip(rendered[top + 1:top + 5], ['named prompt', '東京', 'x' * 82, 'xx'], [12, 4, 82, 2]):
                assert row == ' ' * 20 + '│ ' + text + ' ' * (83 - cells) + '│', rendered
            raw = tty.redraw(108, raw=True)
            assert '\x1b[1mnamed prompt' in raw[top + 1] and '\x1b[3m東京' in raw[top + 2], raw
            bar = rendered[0]
            assert 'Manual name' in bar and '×' not in bar, bar
            tty.send(b'\x1b[<0;5;1M\x1b[<0;5;1m')
            tty.expect(b'keep draft')
            tty.send(b'\x1b2')  # Number shortcuts still address tabs by position.
            tty.expect(b'\x1b]0;Manual name - Abra\x07')
            tty.expect(b'Abra is ready.')
            tty.send(b'\x1b1')
            tty.expect(b'keep draft')
            assert 'A short response.' in tty.redraw(108)[6]
            narrow = tty.redraw(24)[0]
            assert 'Fix 東京' in narrow and '...' in narrow, narrow
            short = tty.redraw(24, 6)
            assert short[2] == '╭' + '─' * 21 + '╮' and 'keep draft' in short[3] and short[4] == '╰' + '─' * 21 + '╯', short
            tty.redraw(108)
            # Two double-width characters precede the inactive tab.
            col = bar.index('Manual name') + 3
            tty.send(f'\x1b[<35;{col};1M'.encode())
            tty.expect('×'.encode())
            hover_style = tty.redraw(108, raw=True)[0]
            assert '\x1b[0;7m\x1b[1m   Manual name' in hover_style and '\x1b[1;24;27m ×' in hover_style, hover_style
            hovered = tty.redraw(108)[0]
            assert hovered.index('×') + 3 == 64 and hovered.replace('×', ' ') == bar, hovered
            tty.send(b'\x1b[<35;5;3M')
            assert tty.redraw(108)[0] == bar
            close = hovered.index('×') + 2  # The padding next to the glyph is clickable too.
            tty.send(f'\x1b[<35;{close};1M'.encode())
            tty.expect('×'.encode())
            tty.send(f'\x1b[<0;{close};1M\x1b[<0;{close};1m'.encode())
            tty.expect(short_name.encode())
            single = tty.redraw(108)
            assert 'Manual name' not in single[0] and 'keep draft' in single[27], single
            tty.send(' \x1b[200~東京\r\nmore\x1b[201~!'.encode())
            tty.expect(b'keep draft [ +2 lines pasted ]!')
            tty.send(b'\r')
            turn = requests.get(timeout=5)
            assert turn[-2]['content'] == 'A short response.' and turn[-1]['content'] == 'keep draft 東京\nmore!', turn
            replies.put(['Ab', 'ra is ready.'])
            tty.expect(b'Abra is ready.')
            tty.expect(b'Follow up')
            tty.send(b'\x1b[<35;5;1M')
            tty.expect('×'.encode())
            tty.send(b'\x1b[<0;31;1M\x1b[<0;31;1m')
            tty.expect(b'What would you like')
            home = tty.redraw(108)
            assert not any(short_name in row or 'Abra is ready.' in row for row in home), home
    finally:
        replies.put(None)
        tty.close()
        if remote:
            remote.terminate()
            remote.wait(timeout=5)
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        palette(cmd, work)
        print('PASS light, dark and basic terminal shades', flush=True)
        composer(cmd, work)
        plugin_commands(cmd, work)
        print('PASS slash selection and mouse scrolling', flush=True)
        with tempfile.TemporaryDirectory() as isolated:
            allonsy(cmd, Path(isolated))
        print('PASS Allonsy role models and effort selection', flush=True)
        with tempfile.TemporaryDirectory() as isolated:
            model_picker(cmd, Path(isolated))
            model_picker(cmd, Path(isolated), remote=True)
        with tempfile.TemporaryDirectory() as isolated:
            provider_setup(cmd, Path(isolated))
        with tempfile.TemporaryDirectory() as isolated:
            remote_catalog(cmd, Path(isolated))
        print('PASS model and effort selection', flush=True)
        stalled_handshake(cmd, work)
        print('PASS stalled TLS handshake and partial paste', flush=True)
        for scenario in ('config', 'detach', 'remote-detach', 'titles', 'attachments', 'remote-attachments', 'text-only'):
            with tempfile.TemporaryDirectory() as isolated:
                provider(cmd, Path(isolated), scenario=scenario)
            print('PASS', scenario, flush=True)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', 'key.pem', '-out', 'cert.pem'],
                       cwd=work, capture_output=True, check=True)
        for version in [None, ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.TLSv1_2]:
            for scenario in ['abort', 'stream', 'queue'] + ([] if version else ['commands', 'remote-commands', 'busy-tabs', 'remote-busy-tabs', 'deepseek', 'scroll', 'layout', 'remote-layout', 'markdown', 'table', 'restore', 'unsteer', 'tools', 'groups', 'remote-groups', 'probes', 'remote-probes', 'redirect', 'batch', 'remote-abort', 'remote-queue']):
                if scenario.startswith('remote-') or scenario == 'probes':
                    # Independent foreground launches now restore the same
                    # project catalog. Each protocol fixture needs a fresh one.
                    with tempfile.TemporaryDirectory() as isolated:
                        provider(cmd, Path(isolated), version, scenario)
                else:
                    provider(cmd, work, version, scenario)
                print('PASS', version.name if version else 'HTTP', scenario, flush=True)
