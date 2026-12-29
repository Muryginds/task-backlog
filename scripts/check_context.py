"""Compare synthetic, paired task traces offline. See references/context-metrics.md."""
from collections import Counter


def label(value):
    return isinstance(value, str) and bool(value.strip())


def count(value):
    return type(value) is int and value >= 0


def usage_totals(usage):
    fields = ('input_tokens', 'cached_tokens', 'output_tokens', 'elapsed_ms', 'cost_micros')
    if usage is None:
        usage = {}
    if not isinstance(usage, dict) or set(usage).difference(fields):
        raise ValueError('invalid whole-run fields')
    totals = {key: usage.get(key) for key in fields}
    if any(v is not None and not count(v) for v in totals.values()):
        raise ValueError('expected nonnegative integer measurements')
    total, cached = totals['input_tokens'], totals['cached_tokens']
    totals['uncached_tokens'] = None
    if total is not None and cached is not None:
        if cached > total:
            raise ValueError('cached tokens exceed total input')
        totals['uncached_tokens'] = total - cached
    return totals


def summarize(rows, usage=None):
    """Deduplicate by event identity, not output, version or compression epoch."""
    totals = usage_totals(usage)
    calls = {}
    complete = isinstance(rows, list) and bool(rows)
    copies = 0
    for row in rows if isinstance(rows, list) else ():
        if (not isinstance(row, dict) or set(row) != {'session', 'call', 'version', 'epoch', 'chars'}
                or not all(label(row[k]) for k in ('session', 'call', 'version'))
                or not count(row['epoch']) or not count(row['chars']) or not row['chars']):
            complete = False
            continue
        key = row['session'], row['call']
        if key in calls:
            if calls[key] != row:
                complete = False
            else:
                copies += 1
        else:
            calls[key] = row
    if not complete:
        return dict(run_usage=totals, complete=False, calls=None, chars=None, copies=None,
                    versions=None, after_compaction=None)
    versions = Counter()
    for row in calls.values():
        versions[row['version']] += row['chars']
    return dict(run_usage=totals, complete=True, calls=len(calls), chars=sum(versions.values()),
                copies=copies, versions=dict(versions),
                after_compaction=sum(row['epoch'] > 0 for row in calls.values()))


# Fixed expectations, never supplied by either trace.
CASES = {
    'select': ('suggest', {'mode', 'dependencies', 'claims'}),
    'review': ('stop', {'criteria', 'evidence'}),
    'accept': ('stop', {'branch', 'confirmation'}),
    'resume': ('inspect', {'mode', 'revision', 'permissions'}),
    'reviewer': ('read-only', {'role', 'permissions'}),
}


def assess(trace):
    if not isinstance(trace, dict):
        trace = {}
    result = summarize(trace.get('events'), trace.get('usage'))
    case = trace.get('case')
    result['verdict'] = 'unknown'
    fields = {'case', 'fixture', 'events', 'complete', 'checks', 'decision', 'usage'}
    if set(trace) - fields or not label(case) or case not in CASES or not label(trace.get('fixture')):
        return result
    decision, required = CASES[case]
    checks = trace.get('checks')
    if not label(trace.get('decision')) or not isinstance(checks, list) or not all(map(label, checks)):
        return result
    if trace['decision'] != decision or set(checks) != required or len(checks) != len(required):
        result['verdict'] = 'rejected'
    elif (trace.get('complete') is True and result['complete'] and result['chars']
          and (case != 'resume' or result['after_compaction'])):
        result['verdict'] = 'matched'
    return result


def compare(before, after):
    left, right = assess(before), assess(after)
    verdicts = {left['verdict'], right['verdict']}
    saved = None
    if 'rejected' in verdicts:
        status = 'rejected'
    elif (verdicts != {'matched'} or before['case'] != after['case']
          or before['fixture'] != after['fixture']):
        status = 'unknown'
    else:
        saved = left['chars'] - right['chars']
        status = 'shorter' if saved > 0 else 'longer' if saved < 0 else 'equal'
    return dict(status=status, chars_saved=saved, before=left, after=right)


def unique_fields(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError('duplicate key')
    return obj


def main():
    import json
    import sys
    try:
        pair = json.load(sys.stdin, object_pairs_hook=unique_fields)
        if not isinstance(pair, dict) or set(pair) != {'before', 'after'}:
            raise ValueError('expected one pair')
        report = compare(pair['before'], pair['after'])
        print(json.dumps(report, sort_keys=True))
    except (ValueError, RecursionError):
        print(json.dumps({'status': 'invalid', 'chars_saved': None}))
        return 2
    return int(report['chars_saved'] is None)


if __name__ == '__main__':
    raise SystemExit(main())
