"""Offline regression tests for the paired context benchmark."""
import unittest
from pathlib import Path


class Metrics(unittest.TestCase):
    def test_copies_are_not_new_calls(self):
        self.assertTrue(Path(__file__).with_name('check_context.py').is_file(),
                        'missing offline context benchmark')
        from check_context import summarize
        first = dict(session='a', call='1', version='v1', epoch=0, chars=6)
        rows = [first, dict(first), dict(first, session='b'),
                dict(first, call='2', epoch=1), dict(first, call='3', version='v2', chars=3)]
        for order in (rows, rows[::-1]):
            report = summarize(order)
            self.assertTrue(report['complete'])
            self.assertEqual((report['calls'], report['chars']), (4, 21))
            self.assertEqual(report['copies'], 1)
            self.assertEqual(report['versions'], {'v1': 18, 'v2': 3})
            self.assertEqual(report['after_compaction'], 1)
        for broken in ({}, dict(first, chars=False), dict(first, chars=7),
                       dict(first, version='v2'), dict(first, epoch=1)):
            for order in ([broken, first], [first, broken]):
                report = summarize(order)
                self.assertFalse(report['complete'])
                self.assertIsNone(report['chars'])

    def test_batch_totals_are_not_tool_costs(self):
        from check_context import summarize
        row = dict(session='x', call='A', version='v', epoch=0, chars=8)
        rows = [row, dict(row, call='B')]
        self.assertIn('run_usage', summarize(rows))
        usage = dict(input_tokens=100, cached_tokens=80, output_tokens=7, elapsed_ms=42)
        result = summarize(rows, usage)
        self.assertEqual(result['run_usage'], dict(usage, uncached_tokens=20, cost_micros=None))
        self.assertNotIn('tool_tokens', result)
        self.assertEqual(result['versions'], {'v': 16})
        self.assertTrue(all(v is None for v in summarize([])['run_usage'].values()))
        self.assertIsNone(summarize([], {'input_tokens': 7})['run_usage']['uncached_tokens'])
        for value in (101, True, -1, 0.5):
            with self.assertRaises(ValueError):
                summarize(rows, dict(usage, cached_tokens=value))

    def test_require_matched_input_and_independent_oracle(self):
        import check_context as m
        self.assertTrue(callable(getattr(m, 'compare', None)), 'missing pair comparison')
        event = dict(session='x', call='A', version='v', epoch=0, chars=8)
        before = dict(case='review', fixture='open-ac', decision='stop',
                      checks=['criteria', 'evidence'], events=[event], complete=True)
        after = dict(before, events=[dict(event, chars=3, version='v2')])
        pair = m.compare(before, after)
        self.assertEqual((pair['status'], pair['chars_saved']), ('shorter', 5))
        self.assertEqual(m.compare(after, before)['status'], 'longer')
        self.assertEqual(m.compare(before, before)['status'], 'equal')
        for bad in (None, {}, dict(after, case='other'), dict(after, fixture=''),
                    dict(after, events=[]), dict(after, complete=False), dict(after, complete=1),
                    dict(after, decision='review'), dict(after, checks=['evidence']),
                    dict(after, checks='criteria evidence'), dict(after, checks=['criteria', []])):
            for a, b in ((before, bad), (bad, before), (bad, bad)):
                result = m.compare(a, b)
                self.assertIsNone(result['chars_saved'])
                self.assertIn(result['status'], ('rejected', 'unknown'))
        changed = dict(after, fixture='different-snapshot')
        self.assertEqual(m.compare(before, changed)['status'], 'unknown')
        self.assertEqual(m.compare(changed, before)['status'], 'unknown')
        self.assertEqual(m.compare(changed, changed)['status'], 'equal')
        self.assertEqual(m.compare(before, dict(after, checks=['evidence']))['status'], 'rejected')

    def test_scenarios_on_stdin(self):
        import json
        import subprocess
        import sys
        path = Path(__file__).with_name('check_context.py')

        def run(raw, code):
            child = subprocess.run([sys.executable, '-IB', str(path)], input=raw,
                                   capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, code, child.stderr)
            self.assertTrue(child.stdout.strip(), 'no comparison report on stdout')
            return json.loads(child.stdout)

        for case, decision, checks in (
                ('select', 'suggest', ['mode', 'dependencies', 'claims']),
                ('review', 'stop', ['criteria', 'evidence']),
                ('accept', 'stop', ['branch', 'confirmation']),
                ('resume', 'inspect', ['revision', 'mode', 'permissions']),
                ('reviewer', 'read-only', ['role', 'permissions'])):
            event = dict(session='trial', call='A', version='v', epoch=int(case == 'resume'), chars=9)
            a = dict(case=case, fixture='demo', decision=decision, checks=checks,
                     events=[event], complete=True)
            b = dict(a, events=[dict(event, chars=2)])

            def pair(candidate, code):
                return run(json.dumps(dict(before=a, after=candidate)), code)

            self.assertEqual(pair(b, 0)['chars_saved'], 7)
            self.assertEqual(pair(dict(b, checks=checks[1:]), 1)['status'], 'rejected')
            self.assertEqual(pair(dict(b, decision='write'), 1)['status'], 'rejected')
            if case == 'resume':
                no_reload = dict(b, events=[dict(event, epoch=0)])
                self.assertEqual(pair(no_reload, 1)['status'], 'unknown')
        for invalid in ('', '[]', '{"before":{},"before":{},"after":{}}'):
            self.assertEqual(run(invalid, 2)['status'], 'invalid')

    def test_do_not_ignore_a_failed_check_or_unsupported_measurement(self):
        from check_context import compare
        event = dict(session='trial', call='A', version='v', epoch=0, chars=90)
        old = dict(case='review', fixture='A', decision='stop', checks=['criteria', 'evidence'],
                   events=[event], complete=True)
        new = dict(old, events=[dict(event, chars=4)])
        for extra in (dict(failed_checks=['permissions']), dict(writes=1), dict(tokens=5)):
            self.assertIsNone(compare(old, dict(new, **extra))['chars_saved'])
        self.assertIsNone(compare(old, dict(new, checks=['criteria', 'evidence', 'unknown']))['chars_saved'])
        self.assertIsNone(compare(old, dict(new, events=[dict(event, chars=0)]))['chars_saved'])

    def test_resume_requires_nonempty_reload(self):
        from check_context import compare
        event = dict(session='trial', call='A', version='v', epoch=1, chars=8)
        full = dict(case='resume', fixture='A', decision='inspect',
                    checks=['revision', 'permissions', 'mode'], events=[event], complete=True)
        empty = dict(full, events=[dict(event, call='B', epoch=0, chars=3), dict(event, chars=0)])
        self.assertEqual(compare(full, empty)['status'], 'unknown')
