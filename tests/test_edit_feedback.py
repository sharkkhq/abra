"""Ambiguous edits return useful context and never write a partial batch."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def test(cmd, work):
    text = 'first block\nneedle\n' + 'λ' * 210 + '\nsecond block\nneedle\nend\n'
    path = work / 'sample'
    path.write_text(text)
    edits = [dict(old_text='needle', new_text='x'), dict(edits=[dict(old_text='end', new_text='last'),
                                                          dict(old_text='needle', new_text='x')]),
             dict(old_text='second block\nchanged', new_text='x')]
    calls = [('initialize', {}), ('tools/list', {})] + [
        ('tools/call', dict(name='edit', arguments=dict(path='sample', **args))) for args in edits]
    wire = ''.join(json.dumps(dict(jsonrpc='2.0', id=i, method=m, params=p)) + '\n'
                   for i, (m, p) in enumerate(calls))
    run = subprocess.run([*cmd, 'mcp'], cwd=work, env=dict(HOME=str(work), PATH=os.environ['PATH']),
                         input=wire, text=True, capture_output=True, timeout=10, check=True)
    replies = [json.loads(row)['result'] for row in run.stdout.splitlines()]
    assert 'unique' in next(t['description'] for t in replies[1]['tools'] if t['name'] == 'edit')
    assert all(r['isError'] for r in replies[2:]) and len(replies) == 5
    for result in replies[2:4]:
        assert result['_meta']['abra/outcome'] == 'validation_failed'
        msg = result['content'][0]['text']
        assert 'at lines 2, 5' in msg and '1: first block' in msg and '4: second block' in msg, msg
        assert 'λ' in msg and '...' in msg and 'distinguishing context' in msg
    assert 'Nearest match around line 4' in replies[-1]['content'][0]['text']
    assert path.read_text() == text


if __name__ == '__main__':
    cmd = [*sys.argv[1:-1], str(Path(sys.argv[-1]).resolve())]
    with tempfile.TemporaryDirectory() as tmp:
        test(cmd, Path(tmp))
    print('PASS edit feedback:', *cmd)
