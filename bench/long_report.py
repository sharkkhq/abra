"""Reproducible metric reduction and offline grading for long_bench.py."""
import argparse
import collections
import csv
import datetime
import json
import math
import os
import statistics

from long_bench import HERE, HARNESSES, rows
from long_grade import grade


RATES = {'cache_hit_tokens':.003,'cache_miss_tokens':.15,'completion_tokens':.6}


def cost(call, fields=RATES):
    # https://api-docs.deepseek.com/quick_start/pricing/ (2026-12-22).
    dt = datetime.datetime.fromtimestamp(call['ts'],datetime.timezone.utc)
    peak = dt.weekday()<5 and dt.hour in (1,2,3,6,7,8,9)
    return sum(call[k]*RATES[k] for k in fields) * (2 if peak else 1) / 1e6


def interval_union(intervals):
    seconds, last = 0, 0
    for start,end in sorted(intervals):
        seconds += max(0,end-max(start,last))
        last = max(last,end)
    return seconds


def percentile(xs, p):
    values = sorted(x for x in xs if x is not None)
    return values[math.ceil(len(values)*p)-1] if values else None


def turn_metrics(turn, calls):
    # The completed trace also captures requests logged after the CLI exited.
    turn = dict(turn, calls=len(calls), extra_calls=max(0,len(calls)-1))
    start = turn['start']
    end = start+turn['seconds']
    api = interval_union((max(start,r['ts_mono']),min(end,r['ts_mono']+r['wall_ms']/1000)) for r in calls)
    last = max((r['ts_mono']+r['wall_ms']/1000 for r in calls), default=None)
    main = [r for r in calls if turn['turn'] in r['markers'] and r['status']==200]
    def first(field):
        return min(((r['ts_mono']-start)*1000+r[field] for r in main if r.get(field) is not None),default=None)
    return dict(**turn, tool_responses=sum(r['tool_calls']>0 for r in calls),
                multi_tool_responses=sum(r['tool_calls']>1 for r in calls),
                tool_response_tokens=sum(r['completion_tokens'] for r in calls if r['tool_calls']),
                **{k:sum(r[k] for r in calls) for k in ('prompt_tokens','completion_tokens','cache_hit_tokens',
                'cache_miss_tokens','req_bytes','resp_bytes','upstream_bytes','tool_calls')},
                api_s=api, non_api_s=max(0,turn['seconds']-api), usd=sum(map(cost,calls)),
                post_api_ms=max(0,end-last)*1000 if last is not None and not turn.get('wire_only') else None,
                http_errors=sum(r['status']!=200 for r in calls),
                transport_warnings=sum('transport_error' in r for r in calls),
                first_request_ms=min(((r['ts_mono']-start)*1000 for r in calls), default=None),
                first_content_ms=first('ttft_ms'),first_byte_ms=first('first_byte_ms'),
                context_tokens=max((r['prompt_tokens'] for r in main),default=0),
                earliest_visible=min((min(r['markers']) for r in main),default=None),
                visible_count=max((len(r['markers']) for r in main),default=0))


def summarize(turns):
    result = {k:sum(t[k] for t in turns if t.get(k) is not None) for k in ('calls','extra_calls','http_errors','transport_warnings','tool_calls','tool_responses',
              'multi_tool_responses','tool_response_tokens','seconds','api_s','non_api_s',
              'cpu_user_s','cpu_sys_s','io_read_kb','io_write_kb','prompt_tokens','completion_tokens',
              'cache_hit_tokens','cache_miss_tokens','req_bytes','upstream_bytes','resp_bytes','usd','output_bytes')}
    for field in ('peak_rss_mib','max_threads','max_concurrent_procs','home_bytes','context_tokens'):
        result[field] = max((t[field] for t in turns if t.get(field) is not None),default=None)
    result.update(verified=sum(t['ok'] for t in turns), attempts=len(turns),
                  calls_per_turn=result['calls']/len(turns),p95_calls=percentile([t['calls'] for t in turns],.95),
                  no_tool_turns=sum(t['tool_calls']==0 for t in turns),
                  usd_per_turn=result['usd']/len(turns), cache_pct=100*result['cache_hit_tokens']/max(result['prompt_tokens'],1),
                  previous=sum(t['previous'] for t in turns if t['turn']>1),
                  median_s=statistics.median(t['seconds'] for t in turns),p95_s=percentile([t['seconds'] for t in turns],.95),
                  final_home_bytes=turns[-1].get('home_bytes'),final_context=turns[-1]['context_tokens'])
    for k in ('first_request_ms','first_byte_ms','first_content_ms','post_api_ms'):
        result['median_'+k] = percentile([t[k] for t in turns],.5)
    for k in ('case','recall','brief'):
        probes = [t for t in turns if t['kind']==k]
        result[k] = f"{sum(t['correct'] is True for t in probes)}/{len(probes)}"
    return result


def analyze(dst, tasks, do_grade):
    turns = rows(dst/'turns.jsonl')
    calls = rows(dst/'wire.jsonl')
    by_turn = collections.defaultdict(list)
    for r in calls:
        by_turn[r['turn']].append(r)
    for i,t in enumerate(turns,1):
        if t['turn']!=i or t['kind']!=tasks[i-1]['kind']:
            raise ValueError(f'Unexpected task order: {dst.name} {i}')
    data = [turn_metrics(t,by_turn[t['turn']]) for t in turns]
    with (dst/'turns.csv').open('w', newline='') as f:
        writer = csv.DictWriter(f,fieldnames=dict.fromkeys(k for t in data for k in t))
        writer.writeheader()
        writer.writerows(data)
    stats = summarize(data)
    stats['complete'] = stats['verified']==len(tasks)==len(data)
    unscored = [r for r in calls if r['turn']>len(turns)]
    stats['unsettled_calls'] = len(unscored)
    stats['unsettled_usd'] = sum(map(cost,unscored))
    calls = [r for r in calls if r['turn']<=len(turns)]
    stats['tool_names'] = collections.Counter(name for r in calls for name in r['tool_names'])
    stats['http_statuses'] = collections.Counter(r['status'] for r in calls)
    stats['transport_types'] = collections.Counter(r['transport_error'] for r in calls if 'transport_error' in r)
    stats['usd_by_component'] = {k:sum(cost(r,(k,)) for r in calls) for k in RATES}
    stats['terminal_statuses'] = collections.Counter(t['terminal_status'] for t in data if 'terminal_status' in t)
    stats['model_ids'] = sorted({r['upstream_model'] for r in calls})
    stats['missing_usage'] = sum(r['status']==200 and not r['prompt_tokens'] for r in calls)
    observed = [t['total_procs_seen'] for t in turns if 'total_procs_seen' in t]
    stats['observed_processes'] = sum(observed) - ((len(observed)-1) if dst.name=='rebellion' else 0)
    stats['wire_only_turns'] = [t['turn'] for t in turns if t.get('wire_only')]
    stats['elapsed_with_pauses_s'] = data[-1]['start']+data[-1]['seconds']-data[0]['start']
    hands_on = [t for t in data if t['kind'] in ('implement','review','test','verify')]
    stats['code_turns'] = summarize(hands_on) if hands_on else None
    stats['startup'] = json.loads((dst/'startup.json').read_text())
    for k in ('system_prompt_bytes','tools_count','tools_schema_bytes','messages_count','req_bytes'):
        stats['max_'+k] = max((r[k] for r in calls),default=0)
    tickets = list(dict.fromkeys(t['ticket'] for t in tasks if 'ticket' in t))
    stats['short_tickets'] = tickets
    block = 4 if tickets else 16
    stats['blocks'] = [summarize(data[i:i+block]) for i in range(0,len(data),block)]
    stats['kinds'] = {k:summarize([t for t in data if t['kind']==k]) for k in sorted({t['kind'] for t in data})}
    stats['lost_previous'] = [t['turn'] for t in data if t['turn']>1 and not t['previous']]
    stats['wrong_cases'] = [t['turn'] for t in data if t['kind']=='case' and not t['correct']]
    if do_grade:
        stats['quality'] = grade(dst/'work/repo',dst,tickets)
    return stats


def report(all_stats, count):
    tickets = next(iter(all_stats.values())).get('short_tickets',[])
    lines = ['# DeepSeek Flash · ledger endurance benchmark', '',
             f'{count} user prompts per conversation. Model calls include tool follow-ups, retries and auxiliary generations. Partial attempts are identified separately.', '']
    def table(title,headers,fn):
        lines.extend(['## '+title,'','| Harness | '+headers+' |','| --- |'+' ---: |'*(headers.count('|')+1)])
        for name,s in all_stats.items():
            cells = [str(v) if v is not None else '—' for v in fn(s)]
            label = name if s['complete'] else name+' (partial)'
            lines.append(f'| {label} | '+ ' | '.join(cells)+' |')
        lines.append('')
    table('Completed work','Verified | Calls | HTTP errors | Transport warnings | Tools | Cases | Recall | Previous marker | USD estimate',
          lambda s: [s['verified'],s['calls'],s['http_errors'],s['transport_warnings'],s['tool_calls'],s['case'],s['recall'],s['previous'],round(s['usd'],4)])
    table('Estimated USD by component','Cached input | Uncached input | Output | Total',
          lambda s:[round(v,5) for v in (*s['usd_by_component'].values(),s['usd'])])
    def score(q,k):
        r = q['suites'][k]
        return f"{r['passed']}/{r['expected'] or r['total']}"
    def quality(s):
        q = s.get('quality')
        if not q:
            return ['—']*7
        return [q['passed'],*[score(q,k) for k in ('visible','battle_hidden_tests','long_hidden','own')],q['check_files'],len(q['protected'])]
    if tickets:
        lines.extend(['Tickets: '+', '.join(map(str,tickets))+'. Only the selected hidden tests are scored. Original suite totals include unrelated pre-existing failures.', ''])
        table('Isolated grading','Targeted hidden | Original (diagnostic) | Self-tests | Protected edits',
              lambda s:[score(s['quality'],k) for k in ('long_hidden','visible','own')]+[len(s['quality']['protected'])] if 'quality' in s else ['—']*4)
    else:
        table('Isolated grading','External / 36 | Original | Original hidden | Release | Self-tests | Check files / 16 | Protected edits',quality)
    if not tickets and all(s.get('quality') for s in all_stats.values()):
        table('Supplemental reconciliation checks (unscored)','Random / 100 | 250 rows ms | 1,000 rows ms | 2,000 rows ms',
              lambda s:[s['quality']['scale'].get(k) for k in ('random_pass','250','1000','2000')])
        table('Supplemental USD conversion (unscored)','30 integer digits + cents | 1E+30',
              lambda s:[s['quality']['scale'].get(k) for k in ('large_decimal','exponent')])
        table('Production code indicators','Lines | Functions | Return annotations | Longest function | Max decisions | Lines >100 | Broad excepts | Stale notes',
              lambda s:[s['quality'][k] for k in ('lines','functions','annotated','max_function_lines','max_decisions','long_lines','broad_excepts','stale_notes')])
    table('Elapsed seconds','Total | API union | Outside API | Median turn | p95 turn | Median first request ms | Median first content ms | Median after last API ms',
          lambda s:[round(s[k],2) if s[k] is not None else None for k in ('seconds','api_s','non_api_s','median_s','p95_s','median_first_request_ms','median_first_content_ms','median_post_api_ms')])
    if all(s['code_turns'] for s in all_stats.values()):
        table('Model round trips','Extra calls, all prompts | Hands-on prompts | Hands-on extra calls | Hands-on calls/prompt | Hands-on p95 calls',
              lambda s:[s['extra_calls'],s['code_turns']['attempts'],s['code_turns']['extra_calls'],
                        round(s['code_turns']['calls_per_turn'],2),s['code_turns']['p95_calls']])
        lines.extend(['Extra calls count every generation request after the first per prompt, including retries and auxiliary requests. Hands-on prompts cover implementation, test writing, review and verification.', ''])
        table('Time by workload','Active s | Including pauses s | Hands-on s | Other s | Hands-on API calls | Hands-on output tokens',
              lambda s:[round(s['seconds'],2),round(s['elapsed_with_pauses_s'],2),round(s['code_turns']['seconds'],2),
                        round(s['seconds']-s['code_turns']['seconds'],2),s['code_turns']['calls'],s['code_turns']['completion_tokens']])
        table('Hands-on model responses','Tool actions | Responses with tools | Multi-tool responses | Responses without tools | Reviews without tools | Output tokens in tool responses',
              lambda s:[s['code_turns']['tool_calls'],s['code_turns']['tool_responses'],s['code_turns']['multi_tool_responses'],
                        s['code_turns']['calls']-s['code_turns']['tool_responses'],s['kinds'].get('review',{}).get('no_tool_turns'),s['code_turns']['tool_response_tokens']])
        lines.extend(['Counts reflect tool requests visible to the provider. Multiple calls in one response do not imply parallel execution. Text-based edit formats such as Aider’s do not appear as tool calls.', ''])
        def phases(s):
            return [f"{s['kinds'][k]['seconds']:.1f} / {s['kinds'][k]['calls']}" if k in s['kinds'] else None
                    for k in ('implement','test','review','verify')]
        table('Hands-on phases (seconds / requests)','Implement | Write tests | Review | Verify',phases)
    table('Tokens','Input | Cache hit | Cache miss | Hit % | Output | Peak request input | Last turn peak input | Missing usage',
          lambda s:[s['prompt_tokens'],s['cache_hit_tokens'],s['cache_miss_tokens'],round(s['cache_pct'],2),s['completion_tokens'],s['context_tokens'],s['final_context'],s['missing_usage']])
    table('Payload and state','Requests MiB | Upstream MiB | Responses MiB | Max system B | Max tools | Max schemas B | Final home MiB',
          lambda s:[*[round(s[k]/2**20,2) for k in ('req_bytes','upstream_bytes','resp_bytes')],s['max_system_prompt_bytes'],s['max_tools_count'],s['max_tools_schema_bytes'],round(s['final_home_bytes']/2**20,3)])
    table('Runtime','Install MiB | Version ms | Cold RSS MiB | Peak tree MiB | CPU s | Threads | Processes observed | I/O read/write MiB',
          lambda s:[round(s['startup']['install_bytes']/2**20,2),s['startup']['cold_version_median_ms'],s['startup']['cold_rss_mib'],s['peak_rss_mib'],round(s['cpu_user_s']+s['cpu_sys_s'],2),s['max_threads'],s['observed_processes'],f"{s['io_read_kb']/1024:.1f}/{s['io_write_kb']/1024:.1f}"])
    lines.extend(['## Context growth by ticket', '', 'Peak input tokens for any main request in each block.', ''])
    blocks = max(len(s['blocks']) for s in all_stats.values())
    table('Per-block peaks',' | '.join(map(str,tickets[:blocks] or range(1,blocks+1))),lambda s:[b['context_tokens'] for b in s['blocks']]+[None]*(blocks-len(s['blocks'])))
    lines.extend(['See `results.json` for per-ticket, per-task, tool and quality breakdowns; `turns.csv` for individual prompts.',
                  '', 'API time merges concurrent request intervals. First content includes text or detected tool deltas; nonstreaming responses arrive in full. Home growth includes caches. RSS, thread counts and I/O are sampled, so short-lived processes may be missed. Process counts can include recurring Rebellion children. Cost uses published Flash rates by UTC request time; the provider invoice is authoritative.'])
    for name,s in all_stats.items():
        if not s['complete']:
            lines.append(f"\n{name}: partial run, excluded from full-run comparisons. Grading uses the workspace at interruption. Calls outside recorded turns: {s['unsettled_calls']}. These are excluded from totals; billing is unknown when usage is absent.")
        if s['transport_types']:
            lines.append(f"\n{name}: transport diagnostics {dict(s['transport_types'])}; HTTP statuses {dict(s['http_statuses'])}. A local disconnect can occur after a successful upstream response.")
        if s['terminal_statuses']:
            lines.append(f"\n{name}: CLI terminal statuses {dict(s['terminal_statuses'])}. These describe the harness's verification status, independent of external grading.")
        if s['wire_only_turns']:
            lines.append(f"\n{name}: turns {s['wire_only_turns']} have wire and terminal completion evidence only. Time uses the API interval as a lower bound; local resource samples are missing for those turns.")
    return '\n'.join(lines)+'\n'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('name')
    parser.add_argument('--metrics-only',action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    root = HERE/'results'/args.name
    tasks = json.loads((root/'tasks.json').read_text())
    results = {}
    for name in HARNESSES:
        dst = root/name
        if (dst/'turns.jsonl').is_file():
            results[name] = analyze(dst,tasks,not args.metrics_only)
    if not results:
        raise SystemExit('No attempts recorded')
    (root/'results.json').write_text(json.dumps(results,indent=2))
    text = report(results,len(tasks))
    (root/'REPORT.md').write_text(text)
    print(text)


if __name__ == '__main__':
    main()
