"""Matched Copilot/ACP trials. Only the explicit live subcommand uses credits."""

import argparse
import concurrent.futures
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

import long_grade
from long_tasks import SHORT_GROUPS, short_tasks
from model_report import summarize_paths

HERE = Path(__file__).resolve().parent
MODEL = 'copilot-oauth/gpt-6.3-astra'
VARIANTS = tuple('ABCDEF')


def effort(v):
    return 'medium' if v in ('E', 'F') else 'high'


def command_for(binary, session, prompt, v):
    return [
        str(binary),
        '--provider',
        'copilot-oauth',
        '--model',
        MODEL + '#effort=' + effort(v),
        '--no-plugins',
        '--no-subagents',
        '--code-mode',
        'hybrid' if v == 'F' else 'off',
        '--session',
        str(session),
        '-p',
        prompt,
    ]


def schedule(variants, groups, repeats, seed):
    order = list(variants)
    if repeats < 1 or len(set(order)) != len(order) or len(set(groups)) != len(groups):
        raise ValueError('use distinct variants and groups and positive repeats')
    random.Random(seed).shuffle(order)
    for repeat in range(1, repeats + 1):
        for group in groups:
            yield repeat, group, order
            order = order[1:] + order[:1]


def isolated_env(home, profile):
    env = {
        k: os.environ[k]
        for k in ('PATH', 'LANG', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR')
        if k in os.environ
    }
    return dict(
        env,
        HOME=str(home),
        COPILOT_HOME=str(profile),
        TMPDIR=str(home),
        GIT_CONFIG_NOSYSTEM='1',
        PYTHONDONTWRITEBYTECODE='1',
    )


def events(profile, repo, started):
    # The official CLI owns login and state. Match only this trial's fresh cwd;
    # never copy a profile or another conversation into the benchmark.
    for path in (profile / 'session-state').glob('*/events.jsonl'):
        try:
            if path.is_symlink() or path.stat().st_mtime_ns < started:
                continue
            with path.open() as f:
                header = json.loads(f.readline())
            if header.get('data', {}).get('context', {}).get('cwd') == str(repo):
                yield path
        except (OSError, ValueError):
            continue


def run_one(root, profile, binary, v, group, repeat):
    dest = root / f'r{repeat}' / group / v
    repo, home = dest / 'repo', dest / 'home'
    home.mkdir(parents=True)
    shutil.copytree(HERE / 'battle_repo', repo, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    env = isolated_env(home, profile)
    for args in (
        ['init', '-q'],
        ['add', '.'],
        ['-c', 'user.name=Bench', '-c', 'user.email=bench@example.org', 'commit', '-qm', 'fixture'],
    ):
        subprocess.run(['git', *args], cwd=repo, env=env, check=True)
    started = time.time_ns()
    for i, task in enumerate(short_tasks(group), 1):
        tag = f'[M:{group}:{repeat}:{i:03d}]'
        cmd = command_for(binary, home / 'chat.abra', tag + ' ' + task['prompt'], v)
        start = time.monotonic()
        with (dest / f'{i}.out').open('w') as out, (dest / f'{i}.err').open('w') as err:
            rc = subprocess.run(cmd, cwd=repo, env=env, stdout=out, stderr=err, check=False).returncode
        record = {
            'index': i,
            'tag': tag,
            'kind': task['kind'],
            'ticket': task['ticket'],
            'rc': rc,
            'wall_ms': round((time.monotonic() - start) * 1000),
        }
        with (dest / 'turns.jsonl').open('a') as log:
            print(json.dumps(record), file=log)
        print(v, group, i, task['kind'], rc, record['wall_ms'], flush=True)
        if rc:
            raise RuntimeError(f'{v} failed; inspect {dest}/{i}.err before continuing')
    try:
        long_grade.grade(repo, dest, SHORT_GROUPS[group])
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f'{dest}: grading failed: {exc}', flush=True)
    return summarize(dest, profile, started)


def summarize(dest, profile=None, started=0, original=None):
    rows = list(map(json.loads, (dest / 'turns.jsonl').read_text().splitlines()))
    archive = dest / 'trace.json'
    if profile:
        trace = summarize_paths(events(profile, (original or dest) / 'repo', started))
        del trace['files']  # Store measurements only, without CLI paths or messages.
    else:
        trace = json.loads(archive.read_text())
    try:
        grade = json.loads((dest / 'grade.json').read_text())
    except (OSError, ValueError):
        grade = {}
    suites = grade.get('suites', {})
    hidden = suites.get('long_hidden', {})
    v = dest.name
    stats = trace['totals']
    group, repeat = dest.parent.name, dest.parent.parent.name
    expected = [f'[M:{group}:{repeat[1:]}:{i:03d}]' for i in range(1, len(short_tasks(group)) + 1)]
    complete = (
        [r['tag'] for r in rows] == expected
        and all(r['rc'] == 0 for r in rows)
        and sorted(str(t['tag']) for t in trace['turns']) == expected
        and stats['models'] == [MODEL.split('/')[1]]
        and stats['efforts'] == [effort(v)]
        and not any(
            stats[k]
            for k in ('partial_usage_turns', 'unfinished_tools', 'unmatched_completions', 'duplicate_ids')
        )
    )
    if profile and (complete or not archive.exists()):
        archive.write_text(json.dumps(trace, indent=2))
    # Each ticket's generated checks must distinguish the starting implementation.
    baseline = suites.get('baseline', {})
    detected = set(re.findall(r'^(?:FAIL|ERROR): \S+ \(check_(\d+)\.', baseline.get('details', ''), re.MULTILINE))
    passed = bool(
        grade.get('clean')
        and hidden.get('ok')
        and suites.get('own', {}).get('ok')
        and baseline.get('rc') == 1
        and all(f'{i:02}' in detected for i in SHORT_GROUPS[group])
    )
    result = {
        'variant': v,
        'group': group,
        'repeat': repeat,
        'split': 'holdout' if group in ('report', 'bank') else 'dev',
        'prompts': len(rows),
        'wall_ms': sum(r['wall_ms'] for r in rows),
        'passed': passed,
        'hidden': f'{hidden["passed"]}/{hidden["expected"]}' if hidden else 'ungraded',
        'trace_complete': complete,
        'metrics': stats,
    }
    (dest / 'run.json').write_text(json.dumps(result, indent=2))
    return result


def report(root, results):
    if not results:
        raise ValueError('empty schedule')
    lines = [
        '| Group | Run | Variant | Passed | Hidden | Seconds | Requests | Credits | Trace complete |',
        '|---|---|---|---|---|---:|---:|---:|---|',
    ]
    for r in results:
        m = r['metrics']
        lines.append(
            f'| {r["group"]} | {r["repeat"]} | {r["variant"]} | {r["passed"]} | {r["hidden"]} | '
            f'{r["wall_ms"] / 1000:.2f} | {m["requests"]} | {m["credits"]} | {r["trace_complete"]} |'
        )
    lines.extend(
        ['', '| Group | Variant | Passes | Seconds/pass | Credits/pass |', '|---|---|---:|---:|---:|']
    )
    for group, v in sorted({(r['group'], r['variant']) for r in results}):
        runs = [r for r in results if (r['group'], r['variant']) == (group, v)]
        passes = sum(r['passed'] for r in runs)
        costs = '— | —'
        if passes and all(r['trace_complete'] for r in runs):
            seconds = sum(r['wall_ms'] for r in runs) / 1000
            credits = sum(r['metrics']['credits'] for r in runs)
            costs = f'{seconds / passes:.2f} | {credits / passes:.5f}'
        lines.append(f'| {group} | {v} | {passes}/{len(runs)} | {costs} |')
    (root / 'results.json').write_text(json.dumps(results, indent=2))
    (root / 'REPORT.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    return int(any(not r['passed'] or not r['trace_complete'] for r in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('plan', 'live', 'report'))
    parser.add_argument('name')
    parser.add_argument('--groups', nargs='+', choices=SHORT_GROUPS, default=['money'])
    parser.add_argument('--variants', nargs='+', choices=VARIANTS, default=VARIANTS)
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--seed', type=int, default=20261222)
    parser.add_argument('--bin', action='append', default=[], metavar='A=PATH')
    parser.add_argument('--results-root', type=Path, default=HERE / 'results' / 'model-interaction')
    parser.add_argument('--copilot-home', type=Path)
    parser.add_argument('--parallel', action='store_true')
    args = parser.parse_args()
    if not args.name or Path(args.name).name != args.name or args.name in ('.', '..'):
        parser.error('choose a simple run name')
    os.umask(0o077)
    root = args.results_root.resolve() / args.name
    if args.command == 'report':
        plan = json.loads((root / 'plan.json').read_text())
        jobs = plan['schedule']
    else:
        jobs = list(schedule(args.variants, args.groups, args.repeats, args.seed))
    print('Prompts:', sum(len(short_tasks(g)) * len(order) for _, g, order in jobs), jobs, flush=True)
    if args.command == 'plan':
        return 0
    if args.command == 'live' and not args.copilot_home:
        parser.error('supply --copilot-home pointing to the signed-in CLI profile')
    profile = args.copilot_home.resolve() if args.copilot_home else None
    if profile and not profile.is_dir():
        parser.error('missing Copilot home directory')
    if args.command == 'report':
        original = Path(plan.get('root', root))
        runs = [Path(f'r{r}') / g / v for r, g, order in jobs for v in order]
        return report(root, [summarize(root / run, profile, original=original / run) for run in runs])
    paths = {k: Path(p).resolve() for k, p in (arg.split('=', 1) for arg in args.bin)}
    bins = {v: paths.get(v, paths.get('D') if v in 'EF' else None) for v in args.variants}
    for v, binary in bins.items():
        if not binary or not binary.is_file() or not os.access(binary, os.X_OK):
            parser.error(f'missing executable for {v}')
    if subprocess.run(['podman', 'image', 'exists', long_grade.IMAGE], check=False).returncode:
        parser.error('build the offline grader image first (see ENDURANCE.md)')
    root.mkdir(parents=True, exist_ok=False)
    subprocess.run(
        [next(iter(bins.values())), 'copilot', 'status'],
        cwd=root,
        env=isolated_env(root, profile),
        check=True,
    )
    plan = {
        'schedule': jobs,
        'root': str(root),
        'parallel': args.parallel,
        'seed': args.seed,
        'model': MODEL,
        'binaries': {v: hashlib.sha256(p.read_bytes()).hexdigest() for v, p in bins.items()},
    }
    (root / 'plan.json').write_text(json.dumps(plan, indent=2))
    results = []
    with concurrent.futures.ThreadPoolExecutor(len(bins) if args.parallel else 1) as pool:
        for repeat, group, order in jobs:
            batch = [pool.submit(run_one, root, profile, bins[v], v, group, repeat) for v in order]
            results.extend(f.result() for f in batch)
    return report(root, results)


if __name__ == '__main__':
    raise SystemExit(main())
