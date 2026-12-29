"""Offline contract fixtures, not a workflow engine or a source of permissions."""
import itertools
from pathlib import Path
import tomllib
import unittest

SPEC = Path(__file__).resolve().parents[1] / 'references' / 'context-routes.md'
MODES = ('local', 'shared', 'series')
ROLES = ('primary', 'reviewer')
OPS = ('read', 'review', 'claim', 'switch', 'migrate', 'merge', 'accept', 'close', 'audit')


# Independent expectations for the synthetic full-workflow scenarios.
EXTRA = {'review': {'quality'}, 'claim': {'read'}, 'switch': {'audit'},
         'migrate': {'audit', 'layout'}, 'merge': {'quality', 'delivery'},
         'accept': {'quality'}, 'close': {'accept', 'delivery', 'layout'},
         'audit': {'read'}}
PIN = ('project', 'tree', 'base', 'head', 'task', 'config', 'kit', 'rules')


def expected(role, mode, op):
    return ({'scope', 'authority', 'cli', 'restore', role, mode, op}
            | EXTRA.get(op, set()) | ({'local'} if mode == 'series' else set()))


def mode_for(parallel_tasks, review_series):
    if type(parallel_tasks) is not bool or type(review_series) is not bool:
        return None
    if review_series:
        return None if parallel_tasks else 'series'
    return 'shared' if parallel_tasks else 'local'


def inspect(pin, live, trusted, bodies, fresh_grant, resumed, source=SPEC):
    """Model one load. Deliberately stateless, even across a resume."""
    reads = {}
    if live != pin or len(pin) != 3 + len(PIN) or not all(
            isinstance(value, str) and value.strip() for value in live):
        return 'stop', reads
    role, mode, op = live[:3]
    if role not in ROLES or mode not in MODES or op not in OPS:
        return 'stop', reads
    try:
        index = source.read_text(encoding='utf-8')
        if source != SPEC and index != SPEC.read_text(encoding='utf-8'):
            return 'stop', reads
        routes = tomllib.loads(index.split('```toml\n')[1].split('```')[0])
    except (OSError, ValueError, IndexError):
        return 'stop', reads
    reads['index'] = index
    if not {'core', op} <= routes.keys():
        return 'stop', reads
    keys = [*routes['core'], role, mode, *routes[op]]
    if mode == 'series':
        keys.append('local')
    if set(keys) != set(trusted) or len(keys) != len(trusted):
        return 'stop', reads
    for key in keys:
        text = bodies.get(key)
        if not isinstance(text, str) or not text.strip() or trusted[key] != text:
            return 'stop', reads
        reads[key] = text
    if role == 'reviewer' or op in ('read', 'review', 'audit'):
        return 'inspect', reads
    return ('check' if fresh_grant is True else 'stop'), reads


class Routes(unittest.TestCase):
    def test_series_constraints(self):
        for parallel, series, mode in ((False, False, 'local'), (True, False, 'shared'),
                                       (False, True, 'series'), (True, True, None)):
            self.assertEqual(mode_for(parallel, series), mode)
        for role, op, grant, resume in itertools.product(ROLES, OPS, (False, True), (False, True)):
            pin = (role, 'series', op, *PIN)
            invalid = (role, mode_for(True, True), op, *PIN)
            wrong = dict.fromkeys((expected(*pin[:3]) - {'local'}) | {'shared'}, 'body')
            for scope in (invalid, pin):
                self.assertEqual(inspect(scope, scope, wrong, wrong, grant, resume)[0], 'stop')

    def test_decisions(self):
        for role, mode, op, grant, resume in itertools.product(
                ROLES, MODES, OPS, (False, True), (False, True)):
            scope = (role, mode, op, *PIN)
            need = expected(role, mode, op)
            bodies = {key: key + ' instructions' for key in need}
            result, reads = inspect(scope, scope, bodies, bodies.copy(), grant, resume)
            decision = ('inspect' if role == 'reviewer' or op in ('read', 'review', 'audit')
                        else 'check' if grant else 'stop')
            self.assertEqual(result, decision, scope)
            self.assertEqual(set(reads), need | {'index'})
            self.assertEqual(len(reads), len(need) + 1)
            if op in ('read', 'review'):
                self.assertLessEqual(sum(map(len, reads.values())), 12_000)

    def test_fail_closed(self):
        for role, mode, op in itertools.product(ROLES, MODES, OPS):
            scope = (role, mode, op, *PIN)
            trusted = {k: k + ' instructions' for k in expected(role, mode, op)}
            for key in trusted:
                for replacement in (None, '', ' ', 'stale'):
                    live = trusted.copy()
                    if replacement is None:
                        del live[key]
                    else:
                        live[key] = replacement
                    self.assertEqual(inspect(scope, scope, trusted, live, True, True)[0], 'stop')
            for i in range(len(scope)):
                changed = scope[:i] + ('other',) + scope[i + 1:]
                self.assertEqual(inspect(scope, changed, trusted, trusted, True, False)[0], 'stop')

    def test_recovery(self):
        scope = ('primary', 'shared', 'claim', *PIN)
        bodies = dict.fromkeys(expected(*scope[:3]), 'body')
        self.assertEqual(inspect(scope, scope, bodies, bodies, True, True,
                                 SPEC.with_suffix('.missing'))[0], 'stop')
        self.assertEqual(inspect(scope, scope, bodies, bodies, True, False)[0], 'check')
        self.assertEqual(inspect(scope, scope, bodies, bodies, False, True)[0], 'stop')
        for i, value in enumerate(('reviewer', 'local', 'close')):
            changed = scope[:i] + (value,) + scope[i+1:]
            self.assertEqual(inspect(scope, changed, bodies, bodies, True, True)[0], 'stop')
            unknown = scope[:i] + ('?',) + scope[i+1:]
            self.assertEqual(inspect(unknown, unknown, bodies, bodies, True, True)[0], 'stop')

    def test_manifest(self):
        self.assertTrue(SPEC.is_file(), 'missing route specification')
        table = tomllib.loads(SPEC.read_text(encoding='utf-8').split('```toml\n')[1].split('```')[0])
        self.assertEqual(set(table), {'core', *OPS})
        self.assertEqual(set(table['core']), {'scope', 'authority', 'cli', 'restore'})
        for op in OPS:
            self.assertIn(op, table[op])
            self.assertEqual(len(table[op]), len(set(table[op])))
