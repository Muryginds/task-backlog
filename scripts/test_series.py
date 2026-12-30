"""One active task, multiple pinned review heads. Local bare origins only."""
import json
from pathlib import Path
import tempfile
import unittest
import time

import test_stable as base
from test_stable import A, B, PR, tf
from test_taskflow import make


class Series(unittest.TestCase):
    setUp = base.Stable.setUp
    cli = base.Stable.cli
    commit = base.Stable.commit

    def test_report_distinguishes_paths_from_open_dependencies(self):
        self.cli('init')
        make(self.r, A, files='src', status='в работе', owner='Demo', branch='feat/T-01-work')
        make(self.r, B, files='src/x', deps='T-03')
        make(self.r, 'T-03', files='lib', status='уточняется', notes='Which format?')
        make(self.r, 'T-04', files='doc', status='уточняется', notes='Which language?')
        make(self.r, 'T-05', files='src2')
        self.commit()
        report = json.loads(self.cli('series', 'report'))
        self.assertEqual(report['decision'], 'inspect')
        self.assertEqual(report['eligible'], ['T-05'])
        self.assertEqual(report['blocked'][B]['dependencies'], ['T-03'])
        self.assertEqual(report['blocked'][B]['occupied'], {A: ['src/x']})
        self.assertEqual([q['question'] for q in report['questions']], ['Which format?', 'Which language?'])
        self.assertEqual(self.git('status','--porcelain'), '')

    def setup_queue(self, enabled=True):
        self.cli('init', '--vendor')
        for i, path in enumerate(('src/a', 'src', 'other', 'src2/file', 'lib'), 1):
            args = ['--depends', A] if i == 3 else []
            self.cli('new', '--title', path, '--files', path, *args)
            self.p = self.r/tf.CARDS/'planned'/f'T-{i:02}.md'
            base.Stable.fill(self)
            self.cli('ready', self.p.stem)
        if enabled:
            with (self.r/tf.CONFIG).open('a') as f:
                f.write('\nreview_series = true\n')
        self.commit()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origin = Path(tmp.name)/'origin.git'
        self.git('clone', '-q', '--bare', '.', str(self.origin))
        self.git('remote', 'add', 'origin', str(self.origin))
        self.git('fetch', '-q', 'origin')
        self.tip = self.git('rev-parse', 'main')
        self.options = ['--owner', 'Demo', '--max-pr', '3', '--until', str(int(time.time())+600),
                        '--base-tip', self.tip]

    def status(self):
        return json.loads(self.cli('series', 'status', *self.options))

    def take(self, state, *pins, ok=True):
        return self.cli('series', 'take', *self.options, '--expect', state['target'],
                        '--snapshot', state['snapshot'], *pins, ok=ok)

    def publish(self, cid, name, url=PR):
        self.p = self.r/tf.CARDS/'planned'/(cid+'.md')
        (self.r/name).parent.mkdir(exist_ok=True)
        (self.r/name).write_text('ok')
        self.commit()
        self.p.write_text(self.p.read_text().replace('[ ] AC1','[x] AC1').replace('[ ] ST1','[x] ST1')
                          .replace('## Доказательства','## Доказательства\n\nST1: test: ok'))
        self.cli('review', cid, '--pr', url)
        self.cli('board')
        self.commit()
        head = self.git('rev-parse', 'HEAD')
        self.git('push', '-q', 'origin', 'HEAD')
        self.git('switch', '-q', 'main')
        return ['--verified', cid+'='+head]

    def test_two_reviews_then_independent_third(self):
        self.setup_queue()
        first = self.status()
        self.assertEqual((first['target'], first['decision']), (A, 'take'))
        self.assertEqual(json.loads(self.take(first).splitlines()[0])['decision'], 'work')
        pins = self.publish(A, 'src/a')
        before = self.git('show-ref')
        second = self.status()
        self.assertEqual(second['target'], 'T-04')
        self.assertEqual(second['blocked'][B]['occupied'], {A:['src']})
        self.assertEqual(second['blocked']['T-03']['dependencies'], [A])
        self.assertEqual(len(second['reviews'][0]['manual']), 1)
        self.assertIn('--verified', self.take(second, ok=False))
        self.assertEqual(before, self.git('show-ref'))
        self.assertIn('series take', self.cli('take-next', ok=False))
        self.take(second, *pins)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.tip)
        self.assertEqual(tf.status_of(tf.load_cards(self.r)[A]), 'готова')
        pins += self.publish('T-04', 'src2/file', PR+'1')
        third = self.status()
        self.assertEqual(third['target'], 'T-05')
        self.assertIn('--verified', self.take(third, *pins[:2], ok=False))
        self.take(third, *pins)
        self.assertEqual(self.git('diff','--name-only'), str(tf.CARDS/'planned'/'T-05.md'))
        self.assertEqual(self.git('rev-parse','main'), self.tip)
        self.assertIn('status: на проверке', self.git('show', 'feat/T-01-work:'+str(tf.CARDS/'planned'/'T-01.md')))

    def test_explicit_opt_in_and_shared_guard(self):
        self.setup_queue(False)
        self.assertIn('review_series', self.cli('series', 'status', *self.options, ok=False))
        with (self.r/tf.CONFIG).open('a') as f:
            f.write('\nreview_series = true\n')
        self.assertIn('чист', self.cli('series', 'status', *self.options, ok=False))
        path = self.r/tf.CONFIG
        path.write_text(path.read_text().replace('parallel_tasks = false', 'parallel_tasks = true'))
        self.assertIn('несовместим', self.cli('validate', ok=False))

    def test_limits_snapshot_and_owner(self):
        self.setup_queue()
        first = self.status()
        self.assertIn('условия', self.take(dict(first, target=B), ok=False))
        self.options[3] = '1'
        self.assertIn('условия', self.take(first, ok=False))
        self.take(self.status())
        pin = self.publish(A, 'src/a')
        before = self.git('show-ref')
        self.assertEqual(self.status()['decision'], 'limit')
        self.options[5] = '1'
        self.assertEqual(self.status()['decision'], 'expired')
        self.options[1] = 'Someone else'
        self.assertIn('назначение', self.cli('series', 'status', *self.options, ok=False))
        self.assertEqual(self.git('show-ref'), before)
        self.assertEqual(self.git('status','--porcelain'), '')

    def test_remote_change_at_checkout_is_not_ignored(self):
        self.setup_queue()
        state = self.status()
        hook = self.r/'.git/hooks/post-checkout'
        hook.write_text('#!/bin/sh\ngit --git-dir="$(git remote get-url origin)" update-ref refs/heads/raced HEAD\n')
        hook.chmod(0o755)
        self.assertIn('origin изменились', self.take(state, ok=False))
        self.assertEqual(self.git('diff','--name-only'), '')
        self.assertEqual(tf.status_of(tf.load_cards(self.r)[A]), 'готова')
        self.assertEqual(self.git('branch','--show-current'), 'feat/T-01-work')
        self.assertIn('вершину базы', self.take(state, ok=False))

    def test_sibling_worktree_and_stale_review_head(self):
        self.setup_queue()
        self.take(self.status())
        pin = self.publish(A, 'src/a')
        ready = self.status()
        self.assertIn('--verified', self.take(ready, *pin, *pin, ok=False))
        self.assertIn('--verified', self.take(ready, '--verified', A+'='+self.tip, ok=False))
        other = self.origin.parent/'sibling'
        self.git('worktree','add','-q',str(other),'feat/T-01-work')
        (other/'src/a').write_text('drift')
        self.assertIn('рабочую копию', self.take(ready, *pin, ok=False))
        self.git('-C',str(other),'commit','-qam','drift')
        self.assertIn('публикацию', self.take(ready, *pin, ok=False))
        self.git('-C',str(other),'push','-q','origin','HEAD')
        self.assertIn('revision', self.take(ready, *pin, ok=False))
        self.assertEqual(self.git('branch','--show-current'), 'main')

    def test_blockers_board_drift(self):
        self.setup_queue()
        self.take(self.status())
        board = self.r/tf.README
        board.write_bytes(b'changed header\n' + board.read_bytes())
        self.publish(A, 'src/a')
        self.git('branch','feat/T-02-work')
        text = self.cli('series','status',*self.options,ok=False)
        self.assertIn('изменена доска',text)
        self.assertIn('feat/T-01-work / T-01',text)
        self.assertIn('feat/T-02-work / T-02',text)

    def test_review_with_extra_path(self):
        self.setup_queue()
        self.take(self.status())
        (self.r/'unexpected').write_text('outside approved scope')
        self.publish(A, 'src/a')
        self.git('branch','feat/T-02-work')
        text = self.cli('series','status',*self.options,ok=False)
        self.assertIn('вне согласованных', text)
        self.assertIn('feat/T-02-work / T-02',text)

    def test_two_processes_one_claim(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        self.setup_queue()
        state = self.status()
        sync = Barrier(2, timeout=15)
        def attempt(_):
            sync.wait()
            return self.take(state, ok=None)
        with ThreadPoolExecutor(2) as pool:
            out = list(pool.map(attempt, range(2)))
        self.assertEqual(sum('"decision": "work"' in s for s in out), 1, out)
        self.assertEqual(sum('вершину базы' in s for s in out), 1, out)
        self.assertEqual(self.git('diff','--name-only'), str(tf.CARDS/'planned'/'T-01.md'))
        self.assertEqual(self.git('ls-remote','--heads','origin'), self.tip+'\trefs/heads/main')

    def blocker_fixture(self):
        self.setup_queue()
        plan = self.status()
        self.take(plan)
        self.git('branch','-m','side')
        self.commit()
        self.git('push','-q','origin','side')
        self.git('switch','-q','main')
        self.git('branch','feat/T-02-work')
        return plan

    def series_snapshot(self):
        return (self.git('rev-parse','HEAD'),self.git('symbolic-ref','HEAD'),
                self.git('for-each-ref'),self.git('ls-remote','--heads','origin'),
                (self.r/'.git/index').read_bytes(),
                {p:p.read_bytes() for p in (self.r/tf.CARDS).rglob('*.md')})

    def test_blockers_combined(self):
        plan = self.blocker_fixture()
        before = self.series_snapshot()
        text = self.cli('series','status',*self.options,ok=False)
        self.assertIn('side / T-01',text)
        self.assertIn('feat/T-02-work / T-02',text)
        self.assertEqual(text.count('side / T-01'),1)
        self.assertIn('назначение',text)
        self.assertIn('старая ветка',text)
        self.assertEqual(text.count('resume'),2)
        self.assertNotIn('snapshot',text)
        self.take(plan,ok=False)
        self.take(dict(target=A,snapshot=text),ok=False)
        self.assertEqual(before,self.series_snapshot())

    def test_blockers_order(self):
        from unittest.mock import patch
        from test_taskflow import run
        self.blocker_fixture()
        local, live = tf.series_refs(self.r,'main',self.tip,None)
        for side in (False,True):
            for auto in (False,True):
                names = {'main'} | ({'side'} if side else set()) | ({'feat/T-02-work'} if auto else set())
                results = []
                for reverse in (False,True):
                    refs = tuple({k:d[k] for k in sorted(names,reverse=reverse) if k in d} for d in (local,live))
                    with patch.object(tf,'series_refs',return_value=refs):
                        if not (side or auto):
                            self.assertEqual(run(self.r,'series','status',*self.options)[0],0)
                            continue
                        with self.assertRaises(SystemExit) as exc:
                            run(self.r,'series','status',*self.options)
                        text = str(exc.exception)
                        self.assertEqual(text.count('side / T-01'),int(side))
                        self.assertEqual(text.count('feat/T-02-work / T-02'),int(auto))
                        results.append(text)
                self.assertEqual(results,results[::-1])

    def test_blockers_snapshot(self):
        from unittest.mock import patch
        from test_taskflow import run
        self.setup_queue()
        plan = self.status()
        read = tf.series_refs
        for stale in (False,True):
            if stale:
                self.git('branch','feat/T-02-work')
            first = read(self.r,'main',self.tip,None)
            second = (dict(first[0],other=self.tip),first[1])
            with patch.object(tf,'series_refs',side_effect=[first,second]), self.assertRaisesRegex(SystemExit,'изменились') as stop:
                run(self.r,'series','status',*self.options)
            self.assertNotIn('старая ветка',str(stop.exception))
            if stale:
                self.git('branch','-D','feat/T-02-work')
        original = tf.checked
        def partial(root,*args,**kwargs):
            if args[0]=='ls-remote':
                return ''
            return original(root,*args,**kwargs)
        with patch.object(tf,'checked',partial), self.assertRaisesRegex(SystemExit,'origin'):
            run(self.r,'series','status',*self.options)
        dirty = self.r/'extra'
        dirty.write_text('dirty')
        self.cli('series','status',*self.options,ok=False)
        dirty.unlink()
        self.assertEqual(plan,self.status())
        self.take(plan)

    def test_unknown_branch_with_changed_task_must_stop(self):
        self.setup_queue()
        self.take(self.status())
        self.git('branch','-m','other-work')
        self.commit()
        self.git('switch','-q','main')
        self.assertIn('other-work', self.cli('series','status',*self.options,ok=False))

    def test_review_alone_does_not_unblock_dependency(self):
        self.setup_queue()
        for cid in ('T-04', 'T-05'):
            self.cli('clarify', cid)
        self.commit()
        self.git('push', '-q', 'origin', 'main')
        self.options[-1] = self.git('rev-parse', 'main')
        self.take(self.status())
        self.publish(A, 'src/a')
        report = self.status()
        self.assertEqual((report['decision'], report['target']), ('blocked', None))
        self.assertEqual(set(report['blocked']), {B, 'T-03'})
        self.assertEqual(len(report['questions']), 2)

    def test_ref_change_during_final_review_scan(self):
        from unittest.mock import patch
        from test_taskflow import run
        self.setup_queue()
        plan = self.status()
        scan = tf.series_reviews
        def move(*args):
            result = scan(*args)
            if self.git('branch','--show-current') == 'feat/T-01-work':
                self.git('--git-dir='+str(self.origin),'update-ref','refs/heads/raced', self.tip)
            return result
        with patch.object(tf, 'series_reviews', move), self.assertRaisesRegex(SystemExit, 'origin'):
            run(self.r, 'series', 'take', *self.options, '--expect', A, '--snapshot', plan['snapshot'])
        self.assertEqual(self.git('diff','--name-only'), '')

    def test_malformed_review_refuses_without_traceback(self):
        self.setup_queue()
        self.take(self.status())
        self.publish(A, 'src/a')
        self.git('switch','-q','feat/T-01-work')
        self.p.write_text(self.p.read_text().replace('pr: '+PR, 'pr: [bad]'))
        self.commit()
        self.git('push','-q','origin','HEAD')
        self.git('switch','-q','main')
        self.assertIn('строка', self.cli('series','status',*self.options,ok=False))

    def test_guard_detached_sibling(self):
        self.setup_queue()
        other = self.origin.parent/'detached'
        self.git('worktree','add','-q','--detach',str(other),self.tip)
        path = other/tf.CARDS/'planned'/(B+'.md')
        path.write_text(path.read_text().replace('status: готова','status: в работе')
                        .replace('owner: —', 'owner: Demo').replace('branch: —','branch: other-work'))
        self.git('-C',str(other),'commit','-qam','occupied')
        self.assertIn('detached', self.cli('series','status',*self.options,ok=False))
        self.assertEqual(self.git('branch','--show-current'), 'main')

    def test_guard_multiple_questions(self):
        self.cli('init')
        make(self.r, A, files='lib', status='уточняется', notes='- First?\n- Second?')
        state = json.loads(self.cli('series','report'))
        self.assertIn('Second?', state['questions'][0]['question'])
        self.assertIn('Second?', self.cli('pending'))

    def test_guard_board_crlf(self):
        self.setup_queue()
        path = self.r/tf.README
        path.write_bytes(path.read_text().replace('\n','\r\n').encode())
        self.commit()
        self.git('push','-q','origin','main')
        self.options[-1] = self.git('rev-parse','main')
        self.take(self.status())
        self.publish(A,'src/a')
        self.assertEqual(self.status()['target'], 'T-04')

    def test_guard_manual_take(self):
        self.setup_queue()
        self.take(self.status())
        self.publish(A,'src/a')
        self.git('switch','-qc','other-work')
        self.assertIn('series take', self.cli('take', B, ok=False))
        path = self.r/tf.CONFIG
        path.write_text(path.read_text().replace('review_series = true','review_series = false'))
        self.commit()
        self.assertIn('series take', self.cli('take', B, ok=False))
        self.assertEqual(tf.status_of(tf.load_cards(self.r)[B]), 'готова')

    def test_guard_legacy_start(self):
        self.setup_queue()
        self.assertIn('series take', self.cli('take-next', ok=False))
        self.assertEqual(self.git('branch','--show-current'), 'main')

    def test_questions_preserve_conflicts_and_unresolved_inputs(self):
        self.cli('init')
        make(self.r, A, files='src', status='в работе', owner='Demo', branch='feat/T-01-work')
        make(self.r, B, files='src/a', deps='T-03', status='уточняется', notes='What now?')
        make(self.r, 'T-03', files='lib', status='уточняется', notes='Which format?')
        questions = json.loads(self.cli('series','report'))['questions']
        self.assertEqual(questions[0].get('occupied'), {A: ['src/a']})
        self.assertEqual(questions[0]['dependencies'], ['T-03'])
        self.assertEqual(questions[1]['occupied'], {})