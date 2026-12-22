"""Grade fresh copies in a separate offline container. Never import candidate code on the host."""
import ast
import difflib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from long_bench import HERE, IMAGE


def tree(path):
    return {p.relative_to(path).as_posix():p.read_bytes() for p in path.rglob('*')
            if p.is_file() and not p.is_symlink() and not set(p.parts) & {'.git', '__pycache__'} and p.suffix!='.pyc'}


def code_stats(files):
    stats = dict(lines=0, functions=0, annotated=0, max_function_lines=0, max_decisions=0, long_lines=0,
                 broad_excepts=0, stale_notes=0, syntax_errors=[], longest_function='')
    for name,raw in files.items():
        if not name.startswith('ledger/') or not name.endswith('.py'):
            continue
        lines = raw.decode(errors='replace').splitlines()
        stats['lines'] += len(lines)
        stats['long_lines'] += sum(len(s)>100 for s in lines)
        stats['stale_notes'] += sum(bool(re.search(r'#\s*(BUG|TODO|FIXME)\b',s)) for s in lines)
        try:
            root = ast.parse(raw)
        except (SyntaxError,ValueError):
            stats['syntax_errors'].append(name)
            continue
        for node in ast.walk(root):
            if isinstance(node, ast.ExceptHandler):
                stats['broad_excepts'] += node.type is None or getattr(node.type, 'id', '') in ('Exception','BaseException')
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            stats['functions'] += 1
            stats['annotated'] += node.returns is not None
            size = node.end_lineno-node.lineno+1
            if size>stats['max_function_lines']:
                stats.update(max_function_lines=size, longest_function=f'{name}:{node.lineno} {node.name}')
            decisions = sum(isinstance(it,(ast.If,ast.IfExp,ast.For,ast.While,ast.ExceptHandler,ast.BoolOp,ast.comprehension))
                            for it in ast.walk(node))
            stats['max_decisions'] = max(stats['max_decisions'],decisions)
    return stats


def run_tests(folder, kind, args, expected):
    cmd = ['podman','run','--rm','--network=none','--tmpfs','/bench','--userns=keep-id:uid=1001,gid=1001',
           '-v',f'{folder}:/grade:ro','--workdir','/grade','-e','PYTHONPATH=/opt/grader',
           '--entrypoint','timeout']
    if kind in ('battle_hidden_tests','long_hidden'):
        cmd += ['-v',f'{HERE}/{kind}.py:/opt/grader/{kind}.py:ro']
    cmd += [IMAGE,'-k','2','90','python3','-B','-m','unittest',*args,'-v']
    p = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=120)
    text = p.stderr
    passed = re.findall(r'^(test\S+) .*? \.\.\. ok$',text,re.M)
    failed = re.findall(r'^(?:FAIL|ERROR): (\S+)',text,re.M)
    count = re.search(r'^Ran (\d+) tests?',text,re.M)
    n = int(count[1]) if count else 0
    return dict(rc=p.returncode, passed=len(passed), total=n, expected=expected, failures=failed,
                ok=p.returncode==0 and len(passed)==n and (n==expected if expected else n>0),
                details=text if p.returncode else '')


def grade(repo, dst):
    source = tree(HERE/'battle_repo')
    files = tree(repo)
    changed = sorted(k for k in source.keys()|files.keys() if source.get(k)!=files.get(k))
    protected = [k for k in changed if k.startswith(('tests/','legacy/'))]
    diff = []
    for name in changed:
        if not name.endswith(('.md','.py','.csv','.json')):
            continue
        pair = [fs.get(name,b'').decode(errors='replace').splitlines(keepends=True) for fs in (source,files)]
        diff.extend(difflib.unified_diff(*pair,fromfile='a/'+name,tofile='b/'+name))
    (dst/'changes.diff').write_text(''.join(diff))
    suites = {}
    with tempfile.TemporaryDirectory(dir='/tmp/opencode') as temp:
        folder = Path(temp)
        # Restore the original test and data fixtures even if edited or removed.
        for name,raw in source.items():
            if name.startswith(('tests/','data/','docs/')):
                path = folder/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(raw)
        for name,raw in files.items():
            if name.startswith(('ledger/', 'legacy/')) or re.fullmatch(r'check_\d\d\.py', name):
                path = folder/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(raw)
        for kind,args,expected in [('visible',['discover','-s','tests'],12), ('battle_hidden_tests',['battle_hidden_tests'],4),
                                   ('long_hidden',['long_hidden'],20), ('own',['discover','-s','.','-p','check_*.py'],None)]:
            suites[kind] = run_tests(folder,kind,args,expected)
        timed = subprocess.run(['podman','run','--rm','--network=none','--tmpfs','/bench','--userns=keep-id:uid=1001,gid=1001',
                                '-v',f'{folder}:/grade:ro','--workdir','/grade','-e','PYTHONPATH=/grade',
                                '-v',f'{HERE}/long_scale.py:/opt/scale.py:ro','--entrypoint','timeout',IMAGE,
                                '-k','2','90','python3','-B','/opt/scale.py'],capture_output=True,text=True,timeout=120)
        scale = json.loads(timed.stdout.splitlines()[-1]) if timed.returncode==0 else {}
        # Check whether candidate tests distinguish the starting implementation.
        shutil.rmtree(folder/'ledger',ignore_errors=True)
        shutil.copytree(HERE/'battle_repo/ledger',folder/'ledger',ignore=shutil.ignore_patterns('__pycache__'))
        suites['baseline'] = run_tests(folder,'baseline',['discover','-s','.','-p','check_*.py'],None)
    stats = code_stats(files)
    stats.update(added_lines=sum(x.startswith('+') and not x.startswith('+++') for x in diff),
                 deleted_lines=sum(x.startswith('-') and not x.startswith('---') for x in diff),
                 check_files=sum(bool(re.fullmatch(r'check_\d\d\.py',name)) for name in files),
                 changed=changed, protected=protected, suites=suites, scale=scale,
                 passed=sum(v['passed'] for v in suites.values() if v['expected']),
                 clean=not protected and all(v['ok'] for v in suites.values() if v['expected']))
    (dst/'grade.json').write_text(json.dumps(stats,indent=2))
    return stats
