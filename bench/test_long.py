"""Fast offline checks: python3 -m unittest discover -s bench -p test_long.py."""
import json
import io
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

from long_bench import DEFAULT_HARNESSES, HARNESSES, reconcile, rows
from long_report import cost, interval_union, percentile, turn_metrics
from long_tasks import SHORT_GROUPS, short_tasks, tasks_for_run
from long_grade import SHORT_CHECKS, run_tests
from long_wire import metrics, event, delta, model_catalog, MODEL
import long_worker


class Endurance(unittest.TestCase):
    def test_grade_docstrings(self):
        with patch('long_grade.subprocess.run') as run:
            run.return_value.returncode = 0
            run.return_value.stderr = ('test_one (example.Tests.test_one)\nSome explanation. ... ok\n'
                                       'test_two (example.Tests.test_two) ... ok\nRan 2 tests in 0.002s\nOK\n')
            self.assertTrue(run_tests(Path('.'),'own',[],2)['ok'])

    def test_short_workloads(self):
        seen = set()
        for group, ids in SHORT_GROUPS.items():
            tasks = short_tasks(group)
            self.assertEqual([t['kind'] for t in tasks], ['implement','test','review','verify']*3)
            self.assertEqual([t['ticket'] for t in tasks[::4]], list(ids))
            self.assertTrue(seen.isdisjoint(ids))
            seen.update(ids)
            self.assertFalse(any('brief and examples' in t['prompt'] for t in tasks))
        self.assertEqual(seen, set(SHORT_CHECKS))

    def test_endurance_roster(self):
        self.assertEqual(DEFAULT_HARNESSES, ('abra-core','abra-hybrid','pi','claude-code'))
        self.assertTrue(set(DEFAULT_HARNESSES).issubset(HARNESSES))

    def test_codex_analytics(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(long_worker, 'HOME', Path(tmp)):
            for first in (True,False):
                cmd = long_worker.command('codex','example',first,[])
                cfg = tomllib.loads((Path(tmp)/'.codex/config.toml').read_text())
                self.assertIs(cfg['analytics']['enabled'],False)
                self.assertEqual('resume' in cmd,not first)

    def test_catalog_filters_metadata(self):
        response = io.BytesIO(json.dumps({'data':[{'id':'other'}, {'id':MODEL,'context_window':1048576,
            'max_output_tokens':393216,'parallel_tool_calls':False,'client_metadata':{'private':1}}]}).encode())
        response.status = 200
        with patch('long_wire.http.client.HTTPSConnection') as conn:
            conn.return_value.getresponse.return_value = response
            self.assertEqual(model_catalog('test-only')['data'],[dict(id=MODEL,context_window=1048576,
                            max_output_tokens=393216,parallel_tool_calls=False)])
            conn.return_value.close.assert_called_once()

    def test_late_wire_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp)
            tasks = [dict(kind='case',answer='0.02')]
            history = [dict(turn=1,kind='case',ok=False,rc=0)]
            call = dict(turn=1,markers=[1],status=200,completion_tokens=3,correct=True,tool_calls=0)
            for change in (dict(markers=[2]),dict(status=500),dict(completion_tokens=0),dict(tool_calls=1)):
                (dst/'wire.jsonl').write_text(json.dumps(call|change))
                reconcile(dst,history,tasks)
                self.assertFalse(history[-1]['ok'])
                self.assertFalse((dst/'turns.jsonl').exists())
            (dst/'wire.jsonl').write_text(json.dumps(call))
            reconcile(dst,history,tasks)
            self.assertEqual(rows(dst/'turns.jsonl'),history)
            self.assertTrue(history[0]['late_wire'] and history[0]['ok'] and history[0]['correct'])

    def test_schedule(self):
        tasks = tasks_for_run()
        self.assertEqual(len(tasks),256)
        self.assertEqual(tasks,tasks_for_run())
        for i in range(16):
            block = tasks[16*i:16*(i+1)]
            self.assertEqual([r['kind'] for r in block],
                             ['brief']+['case']*5+['implement']+['case']*5+['recall','test','review','verify'])
            self.assertIn(block[12]['answer'],tasks[16*(i//2)]['prompt'])
            self.assertNotIn(block[12]['answer'],block[12]['prompt'])
            self.assertTrue(all('answer' in row for row in block if row['kind']=='case'))

    def test_overlap(self):
        self.assertEqual(interval_union([(4,7),(3,5),(6,7),(10,11)]),5)
        self.assertEqual(percentile([1,2,3,4,None],.95),4)
        turn = dict(turn=1,start=0,seconds=2)
        call = dict(ts_mono=1,ts=0,wall_ms=3000,status=200,markers=[1],ttft_ms=12,first_byte_ms=7,
                    cache_miss_tokens=10,cache_hit_tokens=50,prompt_tokens=60,completion_tokens=3,
                    req_bytes=123,resp_bytes=19,upstream_bytes=140,tool_calls=0)
        result = turn_metrics(turn,[call,call])
        self.assertEqual((result['calls'],result['extra_calls']),(2,1))
        self.assertEqual(turn_metrics(turn,[])['extra_calls'],0)
        self.assertEqual(turn_metrics(dict(turn,calls=0),[call])['calls'],1)
        self.assertEqual(result['api_s'],1)
        self.assertEqual(result['first_content_ms'],1012)
        self.assertEqual(result['post_api_ms'],0)
        self.assertEqual(turn_metrics(turn,[call|dict(wall_ms=750)])['post_api_ms'],250)
        self.assertIsNone(turn_metrics(turn,[])['post_api_ms'])
        self.assertEqual(result['prompt_tokens'],120)
        combined = turn_metrics(turn,[call|dict(tool_calls=3),call|dict(tool_calls=1),call])
        self.assertEqual((combined['tool_calls'],combined['tool_responses'],combined['multi_tool_responses'],
                          combined['tool_response_tokens']),(4,2,1,6))

    def test_price(self):
        def rate(hour):
            return cost(dict(ts=datetime(2026,12,22,hour,tzinfo=timezone.utc).timestamp(),cache_hit_tokens=10**6,
                             cache_miss_tokens=10**6,completion_tokens=10**6))
        self.assertAlmostEqual(rate(10),.753)
        self.assertAlmostEqual(rate(6),1.506)

    def test_protocols(self):
        def stream(*items):
            return b''.join(b'data: '+json.dumps(i).encode()+b'\n\n' for i in items)
        anthropic = stream(dict(type='message_start',message=dict(usage=dict(input_tokens=3,cache_read_input_tokens=8))),
                           dict(type='content_block_start',content_block=dict(type='tool_use',name='read')),
                           dict(type='message_delta',usage=dict(output_tokens=5)))
        responses = stream(dict(type='response.completed',response=dict(output=[dict(type='function_call',name='read')],
                           usage=dict(input_tokens=11,input_tokens_details=dict(cached_tokens=8),output_tokens=5))))
        chat = stream(dict(choices=[dict(delta=dict(tool_calls=[dict(index=0,function=dict(name='read'))]))]),
                      dict(usage=dict(prompt_tokens=11,prompt_cache_hit_tokens=8,completion_tokens=5)))
        for name,raw in [('chat',chat),('anthropic',anthropic),('responses',responses)]:
            data = metrics(dict(is_responses=name=='responses',is_anthropic=name=='anthropic'),True,raw)
            self.assertEqual(data,dict(prompt_tokens=11,cache_hit_tokens=8,cache_miss_tokens=3,
                                       completion_tokens=5,tool_calls=1,tool_names=['read']))
        self.assertEqual(delta(event(b'data: {"type":"response.output_text.delta","delta":"OK"}')),'OK')
        self.assertEqual(delta(event(b'data: [DONE]')),'')


if __name__ == '__main__':
    unittest.main()
