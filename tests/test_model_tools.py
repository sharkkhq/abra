"""Focused integration regressions for model-facing read output."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def call(cmd, work, arguments, name='read', extra=()):
    requests = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
         'params': {'name': name, 'arguments': arguments}},
    ]
    env = dict(os.environ, HOME=str(work / 'home'))
    proc = subprocess.run([*cmd, 'mcp', *extra], cwd=work, env=env,
                          input=''.join(json.dumps(x) + '\n' for x in requests).encode(),
                          capture_output=True, timeout=10)
    assert proc.returncode == 0, proc.stderr.decode(errors='replace')
    replies = [json.loads(line) for line in proc.stdout.splitlines() if line]
    result = next(x for x in replies if x.get('id') == 2)
    return result['result']['content'][0]['text'], bool(result['result'].get('isError'))


def main(cmd):
    with tempfile.TemporaryDirectory(prefix='abra-model-read-') as tmp:
        work = Path(tmp)
        (work / 'home').mkdir()
        source = 'alpha\r\nbéta\r\nlast'
        (work / 'sample.data').write_bytes(source.encode())
        (work / 'sample.hydro').write_text('exists\n')

        text, error = call(cmd, work, {'path': 'sample.data', 'offset': 2, 'limit': 2})
        assert not error
        assert text == 'sample.data\n[lines 2-3 of 3]\nbéta\r\nlast', repr(text)

        numbered, _ = call(cmd, work, {
            'path': 'sample.data', 'offset': 2, 'limit': 2, 'numbered': True,
        })
        assert numbered == '2: béta\r\n3: last\n[showing lines 2-3 of 3]\n', repr(numbered)

        batch, _ = call(cmd, work, {'ranges': [
            {'path': 'sample.data', 'offset': 1, 'limit': 1},
            {'path': 'sample.data', 'offset': 3, 'limit': 1},
        ]})
        assert batch == ('sample.data\n[lines 1-1 of 3]\nalpha\r\n'
                         'sample.data\n[lines 3-3 of 3]\nlast'), repr(batch)

        numbered_batch, _ = call(cmd, work, {'paths': ['sample.data'], 'numbered': True})
        assert numbered_batch.startswith('=== sample.data ===\n1: alpha\r\n')

        missing, error = call(cmd, work, {'path': 'sample.c'})
        assert error and 'Did you mean' not in missing, missing

        unique = work / 'unique.dir'
        unique.write_text('unique\n')
        unique_missing, error = call(cmd, work, {'path': 'unique.txt'})
        assert error and 'Did you mean unique.dir?' in unique_missing, unique_missing
        (work / 'foo.bar.h').write_text('h\n')
        (work / 'foo.baz.h').write_text('other\n')
        dotted, error = call(cmd, work, {'path': 'foo.bar.c'})
        assert error and 'Did you mean foo.bar.h?' in dotted, dotted

        (work / 'other.ext').write_text('other\n')
        case, error = call(cmd, work, {'path': 'SAMPLE.DATA'})
        assert error and 'Did you mean sample.data?' in case, case

        (work / 'sample.other').write_text('ambiguous\n')
        ambiguous, error = call(cmd, work, {'path': 'sample.missing'})
        assert error and 'Did you mean' not in ambiguous, ambiguous

        bad_offset, _ = call(cmd, work, {'path': 'sample.data', 'offset': 0, 'limit': 0})
        assert bad_offset.startswith('sample.data\n[lines 1-3 of 3]\n'), bad_offset
        past_eof, _ = call(cmd, work, {'path': 'sample.data', 'offset': 99, 'limit': 2})
        assert past_eof == 'sample.data\n[lines 0-0 of 3]\n', repr(past_eof)

        (work / 'binary').write_bytes(b'a\0b')
        binary, _ = call(cmd, work, {'path': 'binary'})
        assert binary == '[binary file: 3 bytes]\n', repr(binary)

        # A first line may exceed the normal output budget, but its boundary must remain UTF-8-safe.
        nonascii = 'µ' * 40000
        (work / 'wide.txt').write_text(nonascii)
        wide, _ = call(cmd, work, {'path': 'wide.txt', 'limit': 1})
        assert wide.startswith('wide.txt\n[lines 1-1 of 1]\n')
        payload = wide.split('\n', 2)[2]
        assert '\ufffd' not in payload
        assert payload.endswith('\n[truncated]\n') and len(wide.encode()) <= 65536
        wide, _ = call(cmd, work, {'path': 'wide.txt', 'numbered': True})
        assert wide.startswith('1: µ') and wide.endswith('\n[truncated]\n') and len(wide.encode()) <= 65536
        batch, _ = call(cmd, work, {'paths': ['wide.txt'] * 4})
        assert batch.endswith('\n[truncated]\n') and len(batch.encode()) <= 196608

        # Shell and Chai truncation must stay on UTF-8 boundaries, and invalid
        # binary bytes must be repaired as U+FFFD rather than failing UTF-8 checks.
        utf8_sh = ('s="€€€€€€€€€€"; s=$s$s$s$s$s$s$s$s$s$s; s=$s$s$s$s$s$s$s$s$s$s; '
                   'printf "%s%s%s%s%s%s" "$s" "$s" "$s" "$s" "$s" "$s"')
        sh_trunc, error = call(cmd, work, {'command': utf8_sh}, name='bash')
        assert not error and sh_trunc.startswith('€') and '[truncated ' in sh_trunc, repr(sh_trunc[:120])
        assert '\ufffd' not in sh_trunc and sh_trunc.split('\n[exit 0', 1)[0].rstrip('\n').endswith('€'), repr(sh_trunc[-80:])

        sh_bin, error = call(cmd, work, {'command': r"printf 'pre\200mid\377post\n'"}, name='bash')
        assert not error and 'pre\ufffdmid\ufffdpost\n' in sh_bin, repr(sh_bin)

        chai_trunc, error = call(cmd, work, {'code': 'print("a" + "😀" * 9000)'},
                                 name='chai', extra=('--code-mode', 'hybrid'))
        assert not error and chai_trunc.startswith('a😀') and '[truncated ' in chai_trunc, repr(chai_trunc[:120])
        assert chai_trunc.split('\n... [truncated ', 1)[0] == 'a' + '😀' * 8191, repr(chai_trunc[-80:])

        chai_bin, error = call(
            cmd, work,
            {'code': 'print(tools.bash("printf \'pre\\\\200mid\\\\377post\\\\n\'"))'},
            name='chai', extra=('--code-mode', 'hybrid'),
        )
        assert not error, repr(chai_bin)
        parsed = json.loads(chai_bin)
        assert parsed['exit_code'] == 0 and 'pre\ufffdmid\ufffdpost\n' in parsed['output'], repr(parsed)

        log = work / 'home/.abra/failures.jsonl'
        call(cmd, work, {'command': 'exit 1'}, name='bash')
        assert not log.exists()
        _, error = call(cmd, work, {'command': 'sleep 10', 'timeout': 1}, name='bash')
        entry = json.loads(log.read_text())
        assert error and entry['failure'] == 'timed_out' and entry['tool'] == 'bash'
        assert 'sleep' not in log.read_text()

        print('[PASS] model tool regressions')


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('usage: python3 tests/test_model_tools.py [qemu args] build/abra_x64')
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    main(cmd)
