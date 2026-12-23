"""Summarize Copilot CLI session-state JSONL events, tagged or untagged."""

import argparse
import datetime
import json
import math
import re
import statistics
from collections import Counter
from pathlib import Path

TAG_RE = re.compile(r'\[M:([a-z0-9_-]+):(\d+):(\d{3})\]')
VERIFY_RE = re.compile(
    r'(?i)(\bunittest\b|\bpytest\b|\btest\b|\blint\b|\bmypy\b|\bpyright\b|\btypecheck\b|\bbuild\b|\bcompile\b|\bgit\s+(?:diff|status)\b)'
)
SIZED = (
    'duration_ms',
    'ttft_ms',
    'input_tokens',
    'cached_tokens',
    'cache_write_tokens',
    'uncached_tokens',
    'output_tokens',
    'reasoning_tokens',
    'credits',
)
COUNTS = (
    'requests',
    'tools',
    'tool_failures',
    'unfinished_tools',
    'unmatched_completions',
    'duplicate_ids',
    'repeated_commands',
    'patch_probes',
    'edit_retries',
    'verification_signals',
    'multi_call_turns',
    'tool_rounds',
    'batched_rounds',
)
USAGE_KEYS = {
    'duration_ms': 'duration',
    'ttft_ms': 'timeToFirstTokenMs',
    'input_tokens': 'inputTokens',
    'cached_tokens': 'cacheReadTokens',
    'cache_write_tokens': 'cacheWriteTokens',
    'output_tokens': 'outputTokens',
    'reasoning_tokens': 'reasoningTokens',
}


def _ts(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.timestamp() if dt.tzinfo else dt.replace(tzinfo=datetime.UTC).timestamp()


def _num(value):
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def _sum(values):
    vals = [v for v in values if v is not None]
    return sum(vals) if vals else None


def _median(values):
    vals = [v for v in values if v is not None]
    return statistics.median(vals) if vals else None


def _p95(values):
    vals = sorted(v for v in values if v is not None)
    return vals[min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1)] if vals else None


def _failure_kind(data, name):
    text = str(data.get('error') or data.get('result') or '').lower()
    if re.search(r'timed out|deadline exceeded', text):
        return 'timed_out'
    if 'worker exited without a reply' in text:
        return 'internal_error'
    if 'cancelled' in text or '[aborted]' in text:
        return 'cancelled'
    if name.endswith(('bash', 'shell')):
        return 'command_failed'
    if re.search(r'old_text|no match|invalid|required|must be|malformed|schema', text):
        return 'validation_failed'
    if re.search(r'permission|denied|forbidden', text):
        return 'permission'
    return 'tool_failed'


def _turn(events, *, checkpoint_credit=None):
    turn = {
        **{k: 0 for k in COUNTS},
        **{k: None for k in ('wall_ms', 'first_tool_ms', 'first_useful_action_ms', *SIZED)},
        'tag': None,
        'partial_usage': False,
        'verified_after_edit': False,
        'models': [],
        'efforts': [],
        'tool_failure_kinds': {},
    }
    if not events:
        return turn
    user = next((e for e in events if e.get('type') == 'user.message'), events[0])
    data = user.get('data') if isinstance(user.get('data'), dict) else {}
    # Cold ACP sessions replay earlier messages before the current request.
    tags = list(TAG_RE.finditer(str(data.get('content') or '')))
    turn['tag'] = tags[-1].group(0) if tags else None
    start = _ts(user.get('timestamp'))
    starts, done, commands, edit_paths, verifies = {}, set(), {}, {}, set()
    first_tool = first_useful = last_edit_ok = last_verify_ok = None
    pending_failed_edit, order, usage = set(), 0, {}
    vals = {key: [] for key in SIZED}
    ttft_values = []
    rounds = Counter()
    ending = [e for e in events if e.get('type') == 'session.usage_checkpoint']
    end_event = ending[-1] if ending else None
    end_ts = _ts(end_event.get('timestamp')) if end_event else None
    stamps = [
        t
        for e in events
        if e.get('type') != 'session.shutdown'
        and (t := _ts(e.get('timestamp'))) is not None
        and (end_ts is None or t <= end_ts)
    ]
    if start is not None and stamps:
        turn['wall_ms'] = round(max(0.0, (max(stamps) - start) * 1000), 2)
    for event in events:
        typ, data = event.get('type'), event.get('data')
        data = data if isinstance(data, dict) else {}
        if first_useful is None and (
            typ == 'tool.execution_start'
            or (typ == 'assistant.message' and str(data.get('content') or '').strip())
        ):
            first_useful = _ts(event.get('timestamp'))
        if typ == 'session.usage_record':
            raw = data.get('usage')
            if not isinstance(raw, dict):
                turn['partial_usage'] = True
                continue
            accounting = raw.get('accounting') if isinstance(raw.get('accounting'), dict) else {}
            uid = accounting.get('usageId') or raw.get('serviceRequestId') or data.get('apiCallId')
            key = ('usage', str(uid)) if uid else ('event', str(event.get('id') or len(usage)))
            if key in usage:
                continue
            usage[key] = raw
            turn['requests'] += 1
            model, effort = raw.get('model'), raw.get('reasoningEffort')
            if not model or not effort:
                turn['partial_usage'] = True
            if isinstance(model, str) and model and model not in turn['models']:
                turn['models'].append(model)
            if isinstance(effort, str) and effort and effort not in turn['efforts']:
                turn['efforts'].append(effort)
            values = {out: _num(raw.get(src)) for out, src in USAGE_KEYS.items()}
            if any(value is None for value in values.values()):
                turn['partial_usage'] = True
            if values['ttft_ms'] is not None:
                ttft_values.append(values['ttft_ms'])
            for out, value in values.items():
                vals[out].append(value)
            inp, cached, written = (
                values['input_tokens'],
                values['cached_tokens'],
                values['cache_write_tokens'],
            )
            residual = inp - cached - written if None not in (inp, cached, written) else None
            if residual is not None and residual < 0:
                turn['partial_usage'] = True
                residual = None
            vals['uncached_tokens'].append(residual)
            nano = _num((raw.get('copilotUsage') or {}).get('totalNanoAiu'))
            vals['credits'].append(nano)
        elif typ == 'tool.execution_start':
            order += 1
            tid, name = data.get('toolCallId'), str(data.get('toolName') or '')
            args = data.get('arguments') if isinstance(data.get('arguments'), dict) else {}
            command = args.get('command') if isinstance(args.get('command'), str) else ''
            path = args.get('path') or args.get('file_path')
            is_bash = 'bash' in name.lower() or 'shell' in name.lower()
            is_edit = 'edit' in name.lower() or 'write' in name.lower()
            is_verify = bool(is_bash and command and VERIFY_RE.search(command))
            if not isinstance(tid, str) or not tid:
                tid = f'<missing-start-{order}>'
            if tid in starts:
                turn['duplicate_ids'] += 1
                continue
            if data.get('turnId'):
                rounds[data['turnId']] += 1
            starts[tid] = name
            turn['tools'] += 1
            if first_tool is None and (ts := _ts(event.get('timestamp'))) is not None:
                first_tool = ts
            if is_edit:
                edit_paths[tid] = str(path) if path is not None else ''
                if path is not None and str(path) in pending_failed_edit:
                    turn['edit_retries'] += 1
                    pending_failed_edit.remove(str(path))
            if is_bash and command:
                if 'apply_patch' in command or 'repo_support' in command:
                    turn['patch_probes'] += 1
                commands[command] = commands.get(command, 0) + 1
                if commands[command] > 1:
                    turn['repeated_commands'] += 1
                if is_verify:
                    turn['verification_signals'] += 1
                    verifies.add(tid)
        elif typ == 'tool.execution_complete':
            order += 1
            tid = data.get('toolCallId')
            if not isinstance(tid, str) or not tid:
                tid = f'<missing-complete-{order}>'
            if tid in done:
                turn['duplicate_ids'] += 1
                continue
            done.add(tid)
            if tid not in starts:
                turn['unmatched_completions'] += 1
                continue
            failed = data.get('success') is False or bool(data.get('error'))
            if failed:
                turn['tool_failures'] += 1
                kind = _failure_kind(data, starts[tid])
                turn['tool_failure_kinds'][kind] = turn['tool_failure_kinds'].get(kind, 0) + 1
            if tid in edit_paths:
                if failed and edit_paths[tid]:
                    pending_failed_edit.add(edit_paths[tid])
                elif data.get('success') is True:
                    last_edit_ok = order
            if tid in verifies and data.get('success') is True:
                last_verify_ok = order
    turn['unfinished_tools'] = len(set(starts) - done)
    turn['multi_call_turns'] = int(turn['requests'] > 1)
    turn['tool_rounds'] = len(rounds)
    turn['batched_rounds'] = sum(n > 1 for n in rounds.values())
    if not usage:
        turn['partial_usage'] = True
    turn['verified_after_edit'] = bool(
        last_edit_ok is not None and last_verify_ok is not None and last_verify_ok > last_edit_ok
    )
    if start is not None:
        if first_tool is not None:
            turn['first_tool_ms'] = round(max(0.0, (first_tool - start) * 1000), 2)
        if first_useful is not None:
            turn['first_useful_action_ms'] = round(max(0.0, (first_useful - start) * 1000), 2)
    turn.update({key: _sum(vals[key]) for key in SIZED})
    total = _num((end_event.get('data') or {}).get('totalNanoAiu')) if end_event else None
    credited = total - checkpoint_credit if total is not None and checkpoint_credit is not None else None
    if vals['credits'] and None not in vals['credits']:
        actual = sum(vals['credits'])
        if credited is not None and actual != credited:
            turn['partial_usage'] = True
        credited = actual
    turn['credits'] = credited / 1e9 if credited is not None else None
    if credited is None or credited < 0:
        turn['partial_usage'] = True
    turn['ttft_samples'] = ttft_values
    return turn


def _aggregate(turns):
    out = {
        'turns': len(turns),
        'partial_usage_turns': sum(t['partial_usage'] for t in turns),
        'verified_after_edit_turns': sum(t['verified_after_edit'] for t in turns),
    }
    out.update({k: sum(t[k] for t in turns) for k in COUNTS})
    out.update(
        {k: _sum(t[k] for t in turns) for k in ('wall_ms', 'first_tool_ms', 'first_useful_action_ms', *SIZED)}
    )
    ttfts = [value for turn in turns for value in turn.get('ttft_samples', [])]
    out['ttft_median_ms'] = _median(ttfts)
    out['ttft_p95_ms'] = _p95(ttfts)
    out['models'] = list(dict.fromkeys(m for t in turns for m in t.get('models', [])))
    out['efforts'] = list(dict.fromkeys(e for t in turns for e in t.get('efforts', [])))
    out['tool_failure_kinds'] = dict(sum((Counter(t['tool_failure_kinds']) for t in turns), Counter()))
    out['first_useful_median_ms'] = _median(t['first_useful_action_ms'] for t in turns)
    out['first_tool_median_ms'] = _median(t['first_tool_ms'] for t in turns)
    if any(t['credits'] is None for t in turns):
        out['credits'] = None
    elif turns:
        out['credits'] = round(out['credits'], 9)
    return out


def summarize_events(events):
    turns, current = [], []
    # A checkpoint is the end marker for its active generation; shutdown may be much later.
    groups = []
    for event in events:
        if event.get('type') == 'user.message':
            if current:
                groups.append(current)
            current = [event]
        elif current:
            current.append(event)
    if current:
        groups.append(current)
    if not groups and events:
        groups.append(events)
    baseline = 0
    for group in groups:
        turn = _turn(group, checkpoint_credit=baseline)
        turns.append(turn)
        baseline = next(
            (
                _num((e.get('data') or {}).get('totalNanoAiu'))
                for e in reversed(group)
                if e.get('type') == 'session.usage_checkpoint'
            ),
            None,
        )
    return {'turns': turns, 'totals': _aggregate(turns)}


def _files(path):
    path = Path(path)
    if path.is_file():
        return [path]
    if not path.is_dir():
        raise ValueError(f'not a file or directory: {path}')
    files = sorted(p for p in path.rglob('*.jsonl') if p.is_file() and not p.is_symlink())
    return [p for p in files if p.name == 'events.jsonl'] or files


def _read(path):
    events = []
    with Path(path).open() as f:
        for line in f:
            if line.strip():
                events.append(json.loads(line))
    return events


def summarize_paths(paths):
    turns, files, seen = [], [], set()
    for path in paths:
        for file in _files(path):
            if file.resolve() in seen:
                continue
            seen.add(file.resolve())
            events = _read(file)
            summary = summarize_events(events)
            turns.extend(summary['turns'])
            files.append({'path': str(file), 'turns': len(summary['turns'])})
    return {'turns': turns, 'totals': _aggregate(turns), 'files': files}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', help='events.jsonl file(s) or directories')
    args = parser.parse_args(argv)
    try:
        summary = summarize_paths(args.paths)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
