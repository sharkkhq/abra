#!/usr/bin/env python3
"""Launch concurrent isolated workers, collecting separate turn and API logs."""
import argparse
import concurrent.futures
import fcntl
import json
import os
import select
import shutil
import subprocess
import tempfile
from pathlib import Path

from long_wire import Wire, key_file, model_catalog
from long_tasks import SHORT_GROUPS, short_tasks, tasks_for_run
from run_bench import harness_definitions

HERE = Path(__file__).resolve().parent
HARNESSES = [h['id'] for h in harness_definitions()]
DEFAULT_HARNESSES = ('abra-core', 'abra-hybrid', 'pi', 'claude-code')
IMAGE = 'localhost/abra-bench:latest'


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def receive(p, timeout):
    if not select.select([p.stdout], [], [], timeout)[0]:
        raise TimeoutError('worker failed to respond')
    line = p.stdout.readline()
    if not line:
        raise RuntimeError('worker exited, see worker.log')
    return json.loads(line)


def validate(rec, task, calls):
    i = rec['turn']
    main = [r for r in calls if i in r['markers'] and r['status']==200 and r['completion_tokens']>0]
    rec.update(calls=len(calls), ok=rec['rc']==0 and any(r['tool_calls']==0 for r in main),
               previous=any(i-1 in r['markers'] for r in main),
               correct=any(r.get('correct') for r in main) if 'answer' in task else None)


def reconcile(dst, history, tasks):
    # A streaming CLI can exit on [DONE] before the proxy receives EOF.
    # Only accept a late record with the exact marker and verified completion.
    rec = history[-1]
    calls = [r for r in rows(dst/'wire.jsonl') if r['turn']==rec['turn']]
    if rec['turn'] != len(history) or rec['kind'] != tasks[len(history)-1]['kind']:
        raise RuntimeError('mismatched conversation')
    validate(rec, tasks[len(history)-1], calls)
    if rec['ok']:
        rec['late_wire'] = True
        tmp = dst/'turns.tmp'
        tmp.write_text(''.join(json.dumps(t)+'\n' for t in history))
        tmp.replace(dst/'turns.jsonl')


def run(hid, root, tasks, key, catalog, smoke, rebellion_dir):
    dst = root / hid
    dst.mkdir(exist_ok=True)
    with (dst/'runner.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run_locked(hid, dst, tasks, key, catalog, smoke, rebellion_dir)


def run_locked(hid, dst, tasks, key, catalog, smoke, rebellion_dir):
    work = dst / 'work'
    work.mkdir(parents=True, exist_ok=True)
    repo = work/'repo'
    if not repo.exists():
        shutil.copytree(HERE/'battle_repo', repo, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    history = rows(dst/'turns.jsonl')
    if history and not history[-1]['ok']:
        reconcile(dst, history, tasks)
    if len(history) >= len(tasks) and history[-1]['ok']:
        return
    if history and not history[-1]['ok']:
        raise RuntimeError('inspect incomplete conversation before continuing')
    if any(r['turn']>len(history) for r in rows(dst/'wire.jsonl')):
        raise RuntimeError('unsettled generation: inspect before continuing')
    name = 'long-'+hid+'-'+str(os.getpid())
    with tempfile.TemporaryDirectory(dir='/tmp/opencode', prefix='abra-wire-') as td, \
         Wire(Path(td)/'api.sock', dst/'wire.jsonl', key, catalog) as wire, (dst/'worker.log').open('a') as log:
        cmd = ['podman','run','--rm','-i','--name',name,'--network=none','--userns=keep-id:uid=1001,gid=1001',
               '--tmpfs','/bench', '-v',f'{work}:/work:rw', '-v',f'{td}:/wire:ro',
               '-v',f'{HERE.parent}/build/abra_x64:/usr/local/bin/abra:ro',
               '-e', 'BENCH_RESUME='+('1' if history else '0'),
               '-e','BENCH_TIMEOUT_SEC='+('45' if smoke else '600')]
        if hid == 'rebellion' and rebellion_dir:
            cmd += ['-v',f'{rebellion_dir}:/opt/rebellion:ro']
        for script in ('long_worker.py','run_bench.py'):
            cmd += ['-v',f'{HERE/script}:/opt/{script}:ro']
        cmd += ['--entrypoint','python3',IMAGE,'-u','/opt/long_worker.py',hid]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True)
        try:
            startup = receive(p, 120)
            if not history:
                (dst/'startup.json').write_text(json.dumps(startup, indent=2))
            for i, task in enumerate(tasks[len(history):], len(history)+1):
                wire.turn = i
                wire.expected = task.get('answer')
                payload = dict(first=i==1, prompt=f'[L{i:03d}] '+task['prompt'], files=task.get('files', []))
                print(json.dumps(payload), file=p.stdin, flush=True)
                rec = receive(p, 75 if smoke else 630)
                with wire.idle:
                    wire.idle.wait_for(lambda: wire.active == 0)
                    calls = [r for r in wire.records if r['turn']==i]
                rec.update(turn=i, kind=task['kind'])
                validate(rec,task,calls)
                ok = rec['ok']
                tail = rec.pop('tail')
                if not ok or smoke:
                    print(i, repr(tail), file=log, flush=True)
                with (dst/'turns.jsonl').open('a') as out:
                    print(json.dumps(rec), file=out)
                if smoke or not ok or i % 16 == 0:
                    print(hid, i, 'ok',ok,'rc',rec['rc'],'previous',rec['previous'],'correct',rec['correct'],
                          'statuses',[c['status'] for c in calls],flush=True)
                if not ok:
                    raise RuntimeError(f'no verified completion on turn {i}')
        finally:
            p.stdin.close()
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                subprocess.run(['podman','rm','-f',name],stdout=log,stderr=log,timeout=20)
                p.wait(timeout=10)
            wire.shutdown()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('name')
    parser.add_argument('--only',nargs='+',choices=HARNESSES,default=DEFAULT_HARNESSES,
                        help='Configurations to run (default: '+ ' '.join(DEFAULT_HARNESSES)+')')
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument('--smoke',action='store_true')
    suite.add_argument('--short',choices=SHORT_GROUPS,help='Run 12 coding prompts in one fresh ledger session')
    parser.add_argument('--rebellion-dir',type=Path,help='Read-only Linux CLI distribution to use instead of the image copy')
    args = parser.parse_args()
    if args.rebellion_dir:
        args.rebellion_dir = args.rebellion_dir.resolve()
        if not os.access(args.rebellion_dir/'rebellion', os.X_OK):
            parser.error('Expected an executable rebellion in --rebellion-dir')
    os.umask(0o077)
    root = HERE/'results'/args.name
    root.mkdir(parents=True, exist_ok=True)
    if args.smoke:
        tasks = [dict(kind='seed',prompt='Remember case code JADE-714 in this conversation only. Do not use tools. Reply only OK.',answer='OK'),
                 dict(kind='recall',prompt='Reply only with the case code from my last message. No tools.',answer='JADE-714')]
    elif args.short:
        tasks = short_tasks(args.short)
    else:
        tasks = tasks_for_run()
    manifest = root/'tasks.json'
    if manifest.exists() and json.loads(manifest.read_text()) != tasks:
        raise SystemExit('Use a new run name for changed tasks')
    manifest.write_text(json.dumps(tasks, indent=2))
    key = key_file()
    catalog = model_catalog(key)
    metadata = root/'models.json'
    if metadata.exists() and json.loads(metadata.read_text()) != catalog:
        raise SystemExit('Model capabilities changed. Use a fresh run name.')
    metadata.write_text(json.dumps(catalog, indent=2))
    failed = False
    with concurrent.futures.ThreadPoolExecutor(len(args.only)) as pool:
        futures = {pool.submit(run, h, root, tasks, key, catalog, args.smoke, args.rebellion_dir):h for h in args.only}
        for f in concurrent.futures.as_completed(futures):
            if f.exception():
                print(futures[f], type(f.exception()).__name__, str(f.exception())[:150], flush=True)
                failed = True
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
