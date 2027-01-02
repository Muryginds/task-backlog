"""Release regressions, local Git fixtures only."""
import os
import subprocess as sp
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_stable as base
from test_stable import A, B, PR, tf
from test_taskflow import git_repo, make, rewrite, run


class Fixes(unittest.TestCase):
    setUp = base.Stable.setUp
    cli = base.Stable.cli
    fill = base.Stable.fill
    commit = base.Stable.commit
    review = base.Stable.review

    def test_r7_root(self):
        neighbor = self.r/'app'
        neighbor.mkdir()
        other = git_repo(neighbor)
        for name in ('app 2', 'app ', 'app\t'):
            with self.subTest(name=name):
                target = self.r/name
                target.mkdir()
                intended = git_repo(target)
                nested = target/'sub'
                nested.mkdir()
                self.cli('init','--vendor','--hooks',cwd=nested if name.endswith('\t') else target)
                self.assertEqual(other('status','--porcelain'), '')
                self.assertNotIn('core.hookspath',other('config','--local','--list').lower())
                self.assertEqual(intended('config','--local','core.hooksPath'), '.githooks')
                self.assertTrue(os.access(target/tf.HOOK,os.X_OK))
                self.assertTrue((target/tf.VENDOR).is_file())
    def test_r8_quoted_directory(self):
        directory = 'docs/Тариф "Про"'
        self.cli('init')
        self.cli('new','--title','directory','--files',directory)
        self.assertEqual(tf.files_of(tf.read_card(self.p)), [directory])
        self.fill()
        self.cli('ready',A)
        self.commit()
        self.git('switch','-qc','feat/T-01-report')
        self.cli('take',A)
        file = self.r/directory/'index.md'
        file.parent.mkdir(parents=True)
        file.write_text('v1')
        self.commit()
        rewrite(self.r,A,{'[ ] AC1':'[x] AC1','[ ] ST1':'[x] ST1',
                          '## Доказательства':'## Доказательства\nST1: OK'})
        self.cli('review',A,'--pr',PR)
        self.commit()
        file.write_text('v2')
        self.commit()
        self.assertIn('версия',self.cli('accept',A,'MT1','--by','QA',ok=False))
    def test_r9_missing_queue(self):
        self.cli('init','--vendor','--hooks')
        self.cli('new','--title','task')
        self.commit()
        self.git('rm','--cached','-r','--',str(tf.CARDS))
        self.assertTrue(self.p.exists())
        self.assertIn('cards',self.cli('validate','--index',ok=False))
        failed = sp.run(['git','commit','-qm','bad'],cwd=self.r,capture_output=True,text=True)
        self.assertNotEqual(failed.returncode,0)
        self.assertIn('cards',failed.stderr+failed.stdout)
        self.git('add','--',str(tf.TEMPLATE))
        self.cli('validate','--index')
        self.git('commit','-qm','empty queue')

    def test_r9_intent_to_add(self):
        self.cli('init','--vendor','--hooks')
        self.cli('new','--title','task')
        self.commit()
        before = self.git('rev-parse','HEAD')
        self.git('rm','--cached','-r','--',str(tf.CARDS))
        self.git('add','-N','--',str(tf.TEMPLATE))
        tree = self.git('write-tree')
        self.assertFalse(self.git('ls-tree',tree,'--',str(tf.CARDS)))
        with self.subTest(check='index'):
            self.assertIn('cards',self.cli('validate','--index',ok=False))
        failed = sp.run(['git','commit','-qm','intent only'],cwd=self.r,capture_output=True,text=True)
        self.assertNotEqual(failed.returncode,0)
        self.assertIn('cards',failed.stderr+failed.stdout)
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        self.git('add','--',str(tf.TEMPLATE))
        self.cli('validate','--index')
        self.git('commit','-qm','tracked template')
        self.assertTrue(self.git('ls-tree','HEAD','--',str(tf.CARDS)))

    def test_r2_reset(self):
        self.cli('init')
        self.cli('new','--title','task','--files','data')
        self.fill()
        suffix = ' — Москва, 01.01.2026'
        rewrite(self.r,A,{s:s+suffix for s in ('вывод виден','test → ok','экран → виден')})
        self.cli('ready',A)
        self.commit()
        self.git('switch','-qc','feat/T-01-demo')
        self.cli('take',A)
        self.cli('release',A,'--reason','test')
        self.assertEqual(self.p.read_text().split('## История')[0].count(suffix),3)
        self.cli('take',A)
        (self.r/'data').write_text('v1')
        self.commit()
        rewrite(self.r,A,{'[ ] AC1':'[x] AC1','[ ] ST1':'[x] ST1',
                          '## Доказательства':'## Доказательства\nST1: OK'})
        self.cli('review',A,'--pr',PR)
        self.cli('accept',A,'MT1','--by','QA')
        self.cli('reopen',A,'--reason','test')
        active, history = self.p.read_text().split('## История')
        self.assertEqual(active.count(suffix),3)
        self.assertNotIn(' — QA,',active)
        self.assertIn(' — QA,',history)
    def test_r6_chain(self):
        n = 1400
        def key(i):
            return 'T-%04d' % i
        chain = {key(i): {'meta': {'status':'готова', 'depends_on':[key(i+1)]}}
                 for i in range(n)}
        last = chain[key(n-1)]['meta']['depends_on']
        last.clear()
        try:
            self.assertEqual(tf.validate_global(chain), [])
        except RecursionError:
            self.fail('длинная ацикличная очередь переполнила стек')
        last.append(key(n-2))
        self.assertIn('T-1398 → T-1399 → T-1398',tf.validate_global(chain)[0])
    def test_r5_bom(self):
        self.cli('init')
        make(self.r,A)
        config = self.r/tf.CONFIG
        config.write_bytes(b'\xef\xbb\xbf'+config.read_bytes())
        self.cli('doctor')
        self.commit()
        self.git('switch','-qc','feat/T-01-demo')
        self.cli('take',A)
        self.cli('release',A,'--reason','test')
        config.write_text('\ufeff[execution]\nparallel_tasks=true\n')
        self.commit()
        config.write_text('[execution]\nparallel_tasks=false\n')
        self.assertIn('нельзя отключить',self.cli('take',A,ok=False))
    def shared(self):
        self.cli('init')
        make(self.r,A,files='app')
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n')
        self.commit()
        remote = Path(self.enterContext(tempfile.TemporaryDirectory()))/'origin.git'
        self.git('clone','-q','--bare','.',str(remote))
        self.git('remote','add','origin',str(remote))
        self.git('switch','-qc','feat/T-01-demo')

    def advance(self, changes=None):
        self.git('switch','-q','main')
        if changes:
            rewrite(self.r,A,changes)
        else:
            (self.r/'unrelated').write_text('v2')
        self.commit()
        self.git('push','origin','main')
        self.git('switch','-q','feat/T-01-demo')
    def test_r4_stale(self):
        self.shared()
        self.advance()
        self.assertNotIn(A,self.cli('next').split('ВЗЯТО:')[0])
        self.assertIn('обновите',self.cli('blocked'))
        self.cli('board')
        self.assertIn('обновите',(self.r/tf.README).read_text())
        self.assertIn('обновите',self.cli('take',A,'--publish',ok=False))
        self.assertFalse(self.git('ls-remote','origin',tf.LEDGER))
        self.git('merge','--ff-only','main')
        self.assertIn(A,self.cli('next').split('ВЗЯТО:')[0])
        self.cli('take',A,'--publish')
    def interrupted(self):
        self.shared()
        atomic = tf.atomic
        def fail(path,*args,**kwargs):
            if path == self.p:
                raise OSError('injected')
            return atomic(path,*args,**kwargs)
        with patch.object(tf,'atomic',side_effect=fail),self.assertRaisesRegex(SystemExit,'injected'):
            run(self.r,'take',A,'--publish')
        return tf.Ledger(self.r,tf.load_cards(self.r)).claims[A]['cycle']
    def test_r3_priority(self):
        cycle = self.interrupted()
        before = self.git('ls-remote','origin',tf.LEDGER)
        self.advance({'priority: P2':'priority: P1'})
        self.git('merge','--ff-only','main')
        self.cli('unreserve',A,'--publish',ok=False)
        self.cli('take',A,'--publish')
        self.assertEqual(self.git('ls-remote','origin',tf.LEDGER),before)
        meta = tf.meta_of(tf.read_card(self.p))
        self.assertEqual((meta['cycle'],meta['priority'],meta['status']),(cycle,'P1','в работе'))
        self.commit()
        self.git('switch','-q','main')
        self.cli('unreserve',A,'--publish',ok=False)
        self.assertEqual(self.git('ls-remote','origin',tf.LEDGER),before)

    def test_r3_recovered_release(self):
        cycle = self.interrupted()
        self.advance({'priority: P2':'priority: P1'})
        self.git('merge','--ff-only','main')
        self.cli('take',A,'--publish')
        self.assertEqual(tf.meta_of(tf.read_card(self.p))['cycle'],cycle)
        self.cli('unreserve',A,'--publish',ok=False)
        self.cli('release',A,'--reason','передача')
        self.commit()
        self.git('switch','-qc','other')
        self.cli('unreserve',A,'--publish',ok=False)
        self.assertEqual(tf.Ledger(self.r,tf.load_cards(self.r)).claims[A]['cycle'],cycle)
        self.git('switch','-q','feat/T-01-demo')
        self.cli('unreserve',A,'--publish')
        self.assertNotIn(A,tf.Ledger(self.r,tf.load_cards(self.r)).claims)
        self.cli('unreserve',A,'--publish',ok=False)

    def test_r3_abort(self):
        cycle = self.interrupted()
        self.advance({'files: [app]':'files: [other]'})
        self.git('merge','--ff-only','main')
        self.cli('take',A,'--publish',ok=False)
        self.assertIn(cycle,self.cli('blocked'))
        foreign = Path(self.enterContext(tempfile.TemporaryDirectory()))/'foreign'
        self.git('clone','-q',self.git('remote','get-url','origin'),str(foreign))
        sp.run(['git','switch','-qc','feat/T-01-demo'],cwd=foreign,check=True)
        self.assertIn('прерывания', self.cli('unreserve',A,'--publish','--abort-cycle',cycle,
                                             cwd=foreign,ok=False))
        self.cli('unreserve',A,'--publish','--abort-cycle','0'*32,ok=False)
        self.assertEqual(tf.Ledger(self.r,tf.load_cards(self.r)).claims[A]['cycle'],cycle)
        self.cli('unreserve',A,'--publish','--abort-cycle',cycle)
        self.assertNotIn(A,tf.Ledger(self.r,tf.load_cards(self.r)).claims)
        self.cli('take',A,'--publish')
        next_cycle = tf.meta_of(tf.read_card(self.p))['cycle']
        self.assertNotEqual(cycle,next_cycle)
        self.cli('unreserve',A,'--publish','--abort-cycle',cycle,ok=False)
        self.assertEqual(tf.Ledger(self.r,tf.load_cards(self.r)).claims[A]['cycle'],next_cycle)
    def late_close(self, changed=True):
        self.review()
        self.cli('accept',A,'MT1','--by','QA')
        make(self.r,B,files='summary',deps=A)
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        self.git('switch','-qc','close/T-01')
        self.cli('close',A)
        self.commit()
        self.git('switch','-q','main')
        (self.r/('report.txt' if changed else 'other')).write_text('v2')
        self.commit()
        return self.git('rev-parse','HEAD')
    def test_base_rejects_change_after_review(self):
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                if accepted:
                    self.git('reset','-q','--hard','HEAD^')
                    self.cli('accept',A,'MT1','--by','QA')
                else:
                    self.review()
                self.commit()
                before = self.git('rev-parse','main')
                self.cli('validate','--base',before)
                (self.r/'report.txt').write_text('changed after review')
                self.commit()
                self.assertIn('reopen',self.cli('validate','--base',before,ok=False))
                self.assertIn('reopen',self.cli('validate',A,'--base',before,ok=False))

    def test_base_does_not_blame_unrelated_pr_for_old_drift(self):
        self.review()
        self.cli('accept',A,'MT1','--by','QA')
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        clean = self.git('rev-parse','HEAD')
        (self.r/'report.txt').write_text('hotfix')
        self.commit()
        drifted = self.git('rev-parse','HEAD')
        self.assertIn('reopen',self.cli('validate','--base',clean,ok=False))
        (self.r/'unrelated').write_text('v1')
        self.commit()
        self.cli('validate','--base',drifted)
        (self.r/'report.txt').write_text('another change')
        self.commit()
        self.assertIn('reopen',self.cli('validate','--base',drifted,ok=False))

    def test_title_keeps_its_quotes(self):
        self.cli('init')
        for i, title in enumerate(('Кнопка "Сохранить"', '"Про" и "Лайт"', "Режим 'тест'", '"Целиком"')):
            with self.subTest(title=title):
                args = ('new','--title',title,'--files',f'f{i}','--key',f'title:{i}')
                self.cli(*args)
                self.assertIn('уже существует',self.cli(*args))
        self.assertEqual([tf.meta_of(c)['title'] for c in tf.load_cards(self.r).values()],
                         ['Кнопка "Сохранить"', '"Про" и "Лайт"', "Режим 'тест'", 'Целиком'])
        self.cli('board')
        self.assertIn('Кнопка "Сохранить"\n',(self.r/tf.README).read_text())

    def test_title_quotes_do_not_invalidate_older_seals(self):
        make(self.r,A,title='Кнопка "Сохранить"')
        card = tf.read_card(self.p)
        older = dict(card,meta=dict(card['meta'],title='Кнопка "Сохранить'))
        self.assertEqual(tf.seal(card),tf.seal(older))
        self.assertNotEqual(tf.seal(card),tf.seal(dict(card,meta=dict(card['meta'],title='Другая'))))

    def test_shared_dependency_is_checked_once(self):
        self.late_close(False)
        self.git('merge','--no-edit','close/T-01')
        for cid in ('T-03','T-04'):
            make(self.r,cid,files=cid,deps=A)
        self.commit()
        with patch.object(tf,'closure_error',wraps=tf.closure_error) as check:
            code, out = run(self.r,'next')
        self.assertEqual((code,check.call_count),(0,1))
        for cid in (B,'T-03','T-04'):
            self.assertIn(cid,out.split('ВЗЯТО:')[0])

    def test_r1_hook(self):
        before = self.late_close()
        result = sp.run(['git','merge','--no-edit','close/T-01'],cwd=self.r,
                        capture_output=True,text=True,timeout=20)
        self.assertNotEqual(result.returncode,0,result.stdout)
        self.assertIn('revision',result.stdout+result.stderr)
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        self.git('merge','--abort')
    def test_r1_ci(self):
        before = self.late_close()
        self.git('-c','core.hooksPath=/dev/null','merge','--no-edit','close/T-01')
        self.assertIn('revision',self.cli('validate',ok=False))
        self.assertIn('revision',self.cli('validate','--index',ok=False))
        self.assertIn('revision',self.cli('validate','--base',before,ok=False))
        self.assertNotIn(B,self.cli('next').split('ВЗЯТО:')[0])
        self.git('switch','-qc','feat/T-02-next')
        self.assertIn('revision',self.cli('take',B,ok=False))
    def test_r1_valid_history(self):
        before = self.late_close(False)
        self.git('merge','--no-edit','close/T-01')
        self.cli('validate','--base',before)
        merged = self.git('rev-parse','HEAD')
        (self.r/'report.txt').write_text('v3')
        self.commit()
        self.cli('validate')
        self.cli('validate','--index')
        self.cli('validate','--base',merged)
        self.assertIn('revision',self.cli('validate','--base',before,ok=False))
        self.assertIn(B,self.cli('next').split('ВЗЯТО:')[0])
        self.assertIn('SHA',self.cli('validate','--base','000',ok=False))

    def test_r1_archive_comment(self):
        self.late_close(False)
        self.git('merge','--no-edit','close/T-01')
        base = self.git('rev-parse','HEAD')
        (self.r/'report.txt').write_text('v3')
        self.commit()
        for marker in ('first','second'):
            rewrite(self.r,A,{'## Заметки':'## Заметки<!-- '+marker+' -->'})
            self.git('add','--',str(tf.load_cards(self.r)[A]['path']))
            self.assertTrue(self.git('diff','--cached','--name-only'))
            self.cli('validate','--index')
            self.git('commit','-qm','archival comment')
            self.cli('validate')
            self.cli('validate','--base',base)
            self.assertIn(B,self.cli('next').split('ВЗЯТО:')[0])

    def test_r1_comment_after_bad_merge(self):
        self.late_close()
        self.git('-c','core.hooksPath=/dev/null','merge','--no-edit','close/T-01')
        (self.r/'report.txt').write_text(self.git('show','close/T-01:report.txt'))
        rewrite(self.r,A,{'## Заметки':'## Заметки<!-- archive -->'})
        self.git('add','.')
        card = tf.load_cards(self.r)[A]
        self.assertEqual(tf.revision(self.r,card,self.git('write-tree')),tf.meta_of(card)['revision'])
        self.assertIn('revision',self.cli('validate','--index',ok=False))
        self.git('-c','core.hooksPath=/dev/null','commit','-qm','archival comment')
        self.assertIn('revision',self.cli('validate',ok=False))
        self.assertNotIn(B,self.cli('next').split('ВЗЯТО:')[0])

    def test_r8_ambiguous_paths(self):
        self.cli('init')
        for path in ('app ', ' app', '[app]', 'src,,other', 'src\t', 'src,other '):
            with self.subTest(path=path):
                self.assertIn('--files',self.cli('new','--title','task','--files',path,ok=False))
                self.assertFalse(self.p.exists())
        paths = ["docs/John's", 'docs/"Про"', "docs/Имя'", 'app 2']
        self.cli('new','--title','task','--files',','.join(paths))
        self.assertEqual(tf.files_of(tf.read_card(self.p)),paths)
    def test_r4_local_override(self):
        self.shared()
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=false\n')
        self.assertNotIn(A,self.cli('next').split('ВЗЯТО:')[0])
        self.assertIn('нельзя отключить',self.cli('blocked'))
        self.assertIn('нельзя отключить',self.cli('take',A,ok=False))
    def test_r1_origin(self):
        self.late_close()
        self.git('-c','core.hooksPath=/dev/null','merge','--no-edit','close/T-01')
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n')
        self.git('add','--',str(tf.CONFIG))
        self.git('-c','core.hooksPath=/dev/null','commit','-qm','enable')
        remote = Path(self.enterContext(tempfile.TemporaryDirectory()))/'remote.git'
        self.git('clone','-q','--bare','.',str(remote))
        self.git('remote','add','origin',str(remote))
        self.git('switch','-qc','feat/T-02-next')
        # Same closed blob; integration on the local base was valid, origin was not.
        self.git('branch','-f','main','close/T-01')
        self.assertIn('revision',self.cli('blocked'))
        self.assertIn('revision',self.cli('take',B,'--publish',ok=False))
        self.assertFalse(self.git('ls-remote','origin',tf.LEDGER))