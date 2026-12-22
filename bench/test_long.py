"""Fast offline checks: python3 -m unittest discover -s bench -p test_long.py."""
import json
import unittest
from datetime import datetime, timezone

from long_report import cost, interval_union, percentile, turn_metrics
from long_tasks import tasks_for_run
from long_wire import metrics, event, delta


class Endurance(unittest.TestCase):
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
        self.assertEqual(result['api_s'],1)
        self.assertEqual(result['first_content_ms'],1012)
        self.assertEqual(result['prompt_tokens'],120)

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
