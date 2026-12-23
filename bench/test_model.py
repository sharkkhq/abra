"""Offline checks for the minimal Copilot trace benchmark and report."""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import model_bench
from model_report import summarize_paths

T0 = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def stamp(seconds):
    return (T0 + datetime.timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z')


def event(kind, at, **data):
    return {'type': kind, 'timestamp': stamp(at), 'data': data}


def usage(at, **overrides):
    data = {
        'duration': 100,
        'timeToFirstTokenMs': 20,
        'inputTokens': 100,
        'cacheReadTokens': 60,
        'cacheWriteTokens': 10,
        'outputTokens': 15,
        'reasoningTokens': 5,
        'model': 'm',
        'reasoningEffort': 'medium',
        'copilotUsage': {'totalNanoAiu': 2_000_000_000},
    }
    data.update(overrides)
    return event('session.usage_record', at, usage=data)


def sample_events():
    events = [
        event('user.message', 0, content='[M:money:1:001] fix money'),
        event(
            'tool.execution_start', 0.1, toolCallId='r', toolName='mcp__abra__read', arguments={'path': 'x'}
        ),
        event('tool.execution_complete', 0.15, toolCallId='r', success=True, result={'content': 'x'}),
        event('tool.execution_start', 0.2, toolCallId='e1', toolName='edit', arguments={'path': 'x'}),
        event('tool.execution_complete', 0.25, toolCallId='e1', success=False, error='no match'),
        event('tool.execution_start', 0.3, toolCallId='e2', toolName='edit', arguments={'path': 'x'}),
        event('tool.execution_complete', 0.35, toolCallId='e2', success=True),
        event(
            'tool.execution_start',
            0.4,
            toolCallId='b1',
            toolName='bash',
            arguments={'command': 'python3 -m unittest'},
        ),
        event('tool.execution_complete', 0.5, toolCallId='b1', success=True),
        event(
            'tool.execution_start',
            0.6,
            toolCallId='b2',
            toolName='bash',
            arguments={'command': 'python3 -m unittest'},
        ),
        event('tool.execution_complete', 0.7, toolCallId='b2', success=True),
        usage(0.8),
        event('user.message', 2, content='untagged next turn'),
        usage(
            2.1,
            inputTokens=10,
            cacheReadTokens=5,
            cacheWriteTokens=0,
            outputTokens=2,
            reasoningTokens=None,
            copilotUsage=None,
        ),
        event('tool.execution_start', 2.2, toolCallId='b3', toolName='bash', arguments={'command': 'pytest'}),
    ]
    return events


class TraceSummary(unittest.TestCase):
    def test_tagged_and_untagged_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            path.write_text(''.join(json.dumps(e) + '\n' for e in sample_events()))
            summary = summarize_paths([path])
            self.assertEqual(len(summary['turns']), 2)
            first, second = summary['turns']
            self.assertEqual(first['tag'], '[M:money:1:001]')
            self.assertEqual(
                (
                    first['requests'],
                    first['wall_ms'],
                    first['duration_ms'],
                    first['ttft_ms'],
                    first['first_tool_ms'],
                    first['first_useful_action_ms'],
                ),
                (1, 800.0, 100, 20, 100.0, 100.0),
            )
            self.assertEqual(
                (
                    first['input_tokens'],
                    first['cached_tokens'],
                    first['cache_write_tokens'],
                    first['uncached_tokens'],
                    first['output_tokens'],
                    first['reasoning_tokens'],
                ),
                (100, 60, 10, 30, 15, 5),
            )
            self.assertEqual(
                (
                    first['tools'],
                    first['tool_failures'],
                    first['unfinished_tools'],
                    first['repeated_commands'],
                    first['edit_retries'],
                    first['verification_signals'],
                ),
                (5, 1, 0, 1, 1, 2),
            )
            self.assertEqual(first['tool_failure_kinds'], {'validation_failed': 1})
            self.assertTrue(first['verified_after_edit'])
            self.assertFalse(first['partial_usage'])
            self.assertIsNone(second['tag'])
            self.assertTrue(second['partial_usage'])
            self.assertIsNone(second['reasoning_tokens'])
            self.assertEqual(
                (
                    second['requests'],
                    second['input_tokens'],
                    second['uncached_tokens'],
                    second['output_tokens'],
                    second['tools'],
                    second['unfinished_tools'],
                ),
                (1, 10, 5, 2, 1, 1),
            )
            totals = summary['totals']
            self.assertEqual(
                (
                    totals['requests'],
                    totals['partial_usage_turns'],
                    totals['verified_after_edit_turns'],
                    totals['input_tokens'],
                    totals['uncached_tokens'],
                    totals['tools'],
                    totals['repeated_commands'],
                ),
                (2, 1, 1, 110, 35, 6, 1),
            )
            self.assertEqual((totals['ttft_median_ms'], totals['ttft_p95_ms']), (20.0, 20.0))
            self.assertEqual(totals['models'], ['m'])
            self.assertEqual(totals['efforts'], ['medium'])
            cli = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parent / 'model_report.py'), str(path)],
                capture_output=True,
                text=True,
                check=True,
                timeout=15,
            )
            parsed = json.loads(cli.stdout)
            self.assertEqual((len(parsed['turns']), parsed['totals']['requests']), (2, 2))

    def test_usage_dedup_checkpoint_boundary_and_integrity(self):
        u1 = usage(0.2, accounting={'usageId': 'same'}, model='m1', reasoningEffort='high')
        u2 = usage(0.3, accounting={'usageId': 'same'}, model='m1', reasoningEffort='high')
        u3 = usage(
            0.4,
            accounting={'usageId': 'other'},
            model='m2',
            reasoningEffort='low',
            duration=300,
            timeToFirstTokenMs=40,
        )
        events = [
            event('user.message', 0, content='go'),
            event('assistant.message', 0.1, content='hello'),
            u1,
            u2,
            u3,
            event('session.usage_checkpoint', 0.5, totalNanoAiu=4_000_000_000),
            event('session.shutdown', 99, totalNanoAiu=9_000_000_000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            path.write_text(''.join(json.dumps(e) + '\n' for e in events))
            summary = summarize_paths([path])
        turn = summary['turns'][0]
        self.assertEqual(
            (
                turn['requests'],
                turn['wall_ms'],
                turn['duration_ms'],
                turn['first_useful_action_ms'],
                turn['multi_call_turns'],
            ),
            (2, 500.0, 400, 100.0, 1),
        )
        self.assertEqual(
            (
                summary['totals']['credits'],
                summary['totals']['ttft_median_ms'],
                summary['totals']['ttft_p95_ms'],
            ),
            (4.0, 30.0, 40.0),
        )
        self.assertEqual(summary['totals']['models'], ['m1', 'm2'])
        self.assertEqual(summary['totals']['efforts'], ['high', 'low'])

    def test_failure_categories_retries_missing_and_partial_usage(self):
        events = [
            event('user.message', 0, content='go'),
            event('tool.execution_start', 0.1, toolCallId=None, toolName='edit', arguments={'path': 'x'}),
            event(
                'tool.execution_complete',
                0.2,
                toolCallId='different',
                success=False,
                error='invalid argument',
            ),
            event('tool.execution_start', 0.3, toolCallId='e2', toolName='edit', arguments={'path': 'x'}),
            event('tool.execution_complete', 0.4, toolCallId='e2', success=False, error='permission denied'),
            event('tool.execution_start', 0.5, toolCallId='e3', toolName='edit', arguments={'path': 'x'}),
            event('tool.execution_complete', 0.6, toolCallId='e3', success=False, error='timed out'),
            event('session.usage_record', 0.7, usage={'model': 'm', 'inputTokens': 'bad'}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            path.write_text(''.join(json.dumps(e) + '\n' for e in events))
            turn = summarize_paths([path])['turns'][0]
        self.assertEqual(turn['unfinished_tools'], 1)
        self.assertEqual(turn['edit_retries'], 1)
        self.assertEqual(turn['tool_failure_kinds'], {'permission': 1, 'timed_out': 1})
        self.assertTrue(turn['partial_usage'])
        self.assertIsNone(turn['input_tokens'])

    def test_cumulative_fallback_and_batches(self):
        events = [
            event('user.message', 0),
            usage(1),
            event('session.usage_checkpoint', 2, totalNanoAiu=2_000_000_000),
            event('user.message', 3),
            usage(4, copilotUsage=None),
            event('tool.execution_start', 5, turnId='r', toolCallId='a'),
            event('tool.execution_start', 6, turnId='r', toolCallId='b'),
            event('tool.execution_complete', 7, toolCallId='b', success=True),
            event('tool.execution_complete', 8, toolCallId='a', success=True),
            event('session.usage_checkpoint', 9, totalNanoAiu=5_000_000_000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            path.write_text(''.join(json.dumps(e) + '\n' for e in events))
            totals = summarize_paths([path, tmp])['totals']
        self.assertEqual((totals['credits'], totals['batched_rounds'], totals['tool_rounds']), (5, 1, 1))


class BenchmarkPlan(unittest.TestCase):
    def test_rotation_and_command(self):
        jobs = list(model_bench.schedule('ABCDEF', ['money'], 6, 7))
        for v in 'ABCDEF':
            self.assertEqual(sorted(order.index(v) for _, _, order in jobs), list(range(6)))
            cmd = model_bench.command_for('abra', 'chat', 'hi', v)
            self.assertEqual(cmd[4], model_bench.MODEL + '#effort=' + ('medium' if v in 'EF' else 'high'))
            self.assertEqual(cmd[cmd.index('--code-mode') + 1], 'hybrid' if v == 'F' else 'off')
        with self.assertRaises(ValueError):
            list(model_bench.schedule('AA', ['money'], 1, 7))
        with patch.dict(os.environ, {'GH_TOKEN': 'private'}):
            self.assertNotIn('GH_TOKEN', model_bench.isolated_env('home', 'profile'))

    def test_cold_replay_grade_and_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / 'r1/money/E'
            dest.mkdir(parents=True)
            rows = []
            for i in range(1, 13):
                tag = f'[M:money:1:{i:03d}]'
                rows.append({'tag': tag, 'rc': 0, 'wall_ms': 1000})
                folder = root / 'session-state' / str(i)
                folder.mkdir(parents=True)
                events = [
                    event('session.start', 0, context={'cwd': str(dest / 'repo')}),
                    event('user.message', 1, content='[M:money:1:001] earlier ' + tag),
                    usage(2, model='gpt-6.3-astra'),
                    event('session.usage_checkpoint', 3, totalNanoAiu=2_000_000_000),
                ]
                (folder / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))
            (dest / 'turns.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
            self.assertFalse(model_bench.summarize(dest, root)['passed'])
            grade = {
                'clean': True,
                'suites': {
                    'long_hidden': {'ok': True, 'passed': 5, 'expected': 5},
                    'own': {'ok': True},
                    'baseline': {
                        'rc': 1,
                        'details': '\n'.join(
                            f'FAIL: test_case (check_0{i}.Test.test_case)' for i in range(1, 4)
                        ),
                    },
                },
            }
            (dest / 'grade.json').write_text(json.dumps(grade))
            good = model_bench.summarize(dest, root)
            self.assertTrue(good['trace_complete'] and good['passed'])
            self.assertEqual(good['metrics']['credits'], 24)
            self.assertEqual(model_bench.summarize(dest), good)
            grade['suites']['baseline']['rc'] = 0
            (dest / 'grade.json').write_text(json.dumps(grade))
            self.assertFalse(model_bench.summarize(dest)['passed'])
            grade['suites']['baseline']['rc'] = 1
            grade['suites']['own']['ok'] = False
            (dest / 'grade.json').write_text(json.dumps(grade))
            bad = model_bench.summarize(dest, root)
            self.assertFalse(bad['passed'])
            with patch('builtins.print'):
                self.assertEqual(model_bench.report(root, [good, bad]), 1)
            self.assertIn('1/2 | 24.00 | 48.00000', (root / 'REPORT.md').read_text())
            (folder / 'events.jsonl').unlink()
            self.assertFalse(model_bench.summarize(dest, root)['trace_complete'])
            self.assertTrue(model_bench.summarize(dest)['trace_complete'])


if __name__ == '__main__':
    unittest.main()
