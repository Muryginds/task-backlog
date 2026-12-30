"""Check the public guides without executing commands from Markdown."""
import contextlib
import io
from pathlib import Path
import re
import shlex
import tempfile
import unittest
from unittest.mock import patch

import taskflow

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ('SKILL', 'USAGE', 'templates/README-header')
PERMISSIONS = ['push', 'accept', 'close', 'unreserve', 'merge']
ROUTES = [
    ['review_series = true', 'series status', 'decision=take', 'series take'],
    ['parallel_tasks = true', '--owner NAME --publish'],
    ['false', 'take-next --expect ID', 'take ID', 'cycle start'],
]


def tokens(line):
    return re.findall(r'`([^`\n]+)`', line)


def policy(text, ru):
    labels = ('Стоп:', 'Серия:', 'Общая бронь:', 'Локально:', 'Отдельное согласие на каждое действие:') if ru else (
        'Stop:', 'Series:', 'Shared claim:', 'Local:', 'Separate approval for each action:')
    rows = []
    for label in labels:
        line, = [line for line in text.splitlines() if line.startswith('- **' + label + '** ')]
        rows.append(line)
    terms = (('устаре', 'обоих'), ('одной', 'только при', 'иначе остановись'),
             ('разрешени',), ('лимит',)) if ru else (
             ('stale', 'both'), ('one task', 'only on', 'otherwise stop'),
             ('permission',), ('limit',))
    for line, required in zip(rows, terms):
        if not all(word in line.lower() for word in required):
            raise ValueError(line)
    # Pin the reviewed consent clauses, not just the presence of 'permission'.
    claim = ('получи разрешение на запись брони и добавь' if ru else
             'get permission to write the claim and append')
    independence = 'Одно не разрешает другое.' if ru else 'None implies another.'
    condition = 'При `parallel_tasks = true`' if ru else 'With `parallel_tasks = true`,'
    if not rows[2].startswith(f'- **{labels[2]}** {condition} {claim} `--owner NAME --publish`'):
        raise ValueError(rows[2])
    actions = ', '.join(f'`{action}`' for action in PERMISSIONS)
    if rows[4] != f'- **{labels[4]}** {actions}. {independence}':
        raise ValueError(rows[4])
    result = list(map(tokens, rows[1:]))
    if result != ROUTES + [PERMISSIONS]:
        raise ValueError(result)
    return result


def examples(text):
    for line in text.splitlines():
        for item in [line.strip(), *tokens(line)]:
            match = re.fullmatch(r'(?:tf|taskflow|python3 (?:-I )?"?[^ ]*taskflow\.py"?) (.+)', item)
            if match:
                if match[1] != '"$@"':
                    yield shlex.split(match[1])
            elif item != line.strip() and re.match(r'^[a-z][-a-z]+ ', item) and not item.startswith(('git ', 'cmp ', 'python3 ')):
                # Only bare inline labels may omit operands. Never repair a tf invocation.
                args = shlex.split(item)
                if item == 'validate --base':
                    args.append('SHA')
                elif len(args) == 2 and args[0] in ('cycle', 'series'):
                    args.append('--help')
                yield args
            elif item in ('pending', 'resume', 'next', 'doctor', 'board', 'blocked'):
                yield [item]
            elif item == 'patch':
                raise ValueError('patch is not a CLI command')


class Guides(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Capture the real parser before any command can be dispatched.
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                taskflow.TaskParser, 'parse_args', autospec=True, side_effect=SystemExit) as parse:
            with contextlib.suppress(SystemExit):
                taskflow.main([], root=tmp)
            cls.parser = parse.call_args.args[0]

    def check_example(self, args):
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            try:
                parsed = self.parser.parse_args(args)
            except SystemExit as exc:
                if exc.code or not set(args).intersection({'--version', '--help'}):
                    raise ValueError(args) from exc
                return
        if '--files' in args:
            paths = [s.strip() for s in parsed.files.split(',')]
            if paths not in (['src/export.py', 'tests/test_export.py'], ['docs/export.md'],
                             ['a.py', 'b.py'], ['out/daily.csv']):
                raise ValueError(paths)

    def pair(self, name):
        return [(ROOT / (name + suffix)).read_text(encoding='utf-8') for suffix in ('.md', '.ru.md')]

    def test_examples(self):
        for name in GUIDES:
            for text in self.pair(name):
                commands = list(examples(text))
                self.assertTrue(commands)
                for args in commands:
                    with self.subTest(name=name, args=args):
                        self.check_example(args)

    def test_refuse_bad_examples(self):
        for bad in ('tf patch T-01', 'pending ID', 'tf resume ID', "tf new --title X --files 'a.py b.py'",
                    'new --title X --files a.py b.py', "new --title X --files '[a.py,b.py]'"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.check_example(next(examples('`' + bad + '`')))

    def test_reversed_consent(self):
        for lang, text in enumerate(self.pair('SKILL')):
            changes = [('get permission', 'do not get permission'),
                       ('None implies another', 'Push authorizes merge')] if not lang else [
                       ('получи разрешение', 'не получай разрешение'),
                       ('Одно не разрешает другое', 'Публикация разрешает слияние')]
            for old, new in changes:
                self.assertIn(old, text)
                with self.subTest(old=old), self.assertRaises(ValueError):
                    policy(text.replace(old, new), lang)

    def test_incomplete_invocations(self):
        for line in ('tf series take', 'taskflow series status', 'tf cycle start', 'tf validate --base'):
            with self.subTest(line=line), self.assertRaises(ValueError):
                self.check_example(next(examples(line)))

    def test_routes_and_permissions(self):
        for name in GUIDES:
            en, ru = self.pair(name)
            with self.subTest(name=name):
                self.assertEqual(policy(en, False), policy(ru, True))
                for lang, text in enumerate((en, ru)):
                    for action in PERMISSIONS + ['decision=take', 'series status']:
                        with self.assertRaises(ValueError):
                            policy(text.replace('`' + action + '`', ''), lang)
