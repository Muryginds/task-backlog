import unittest
from unittest.mock import patch
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import test_autonomy as auto
from test_stable import tf, A, B, PR
from test_taskflow import make, run


class Safety(unittest.TestCase):
    setUp = auto.Start.setUp
    basic = auto.Start.basic
    shared = auto.Start.shared
    cli = auto.Start.cli
    commit = auto.Start.commit
    fill = auto.Start.fill

    def test_dependency_template(self):
        self.basic()
        p=self.r/tf.TEMPLATE
        original=p.read_text()
        for substitute in ('',B):
            p.write_text(original.replace('{{depends}}', substitute))
            self.assertIn('depends',self.cli('new','--title','dependent','--depends',A,ok=False))
            self.assertFalse((self.p.parent/'T-03.md').exists())
        p.write_text(original)
        self.cli('new','--title','dependent','--depends',A)
        self.assertEqual(tf.deps_of(tf.load_cards(self.r)['T-03']),[A])

    def test_old_branch(self):
        self.basic();self.git('branch','feat/T-01-demo')
        make(self.r,A,files='src',deps=B);self.commit()
        self.git('switch','-q','feat/T-01-demo')
        self.assertIn('баз',self.cli('take',A,ok=False))
        self.assertEqual(self.git('status','--porcelain'),'')

    def test_other_active_branch(self):
        self.basic();self.git('switch','-qc','feat/T-01-demo')
        self.cli('take',A);self.commit();self.git('switch','-q','main')
        self.assertIn('T-01',self.cli('take-next','--expect',B,ok=False))
        self.assertEqual(self.git('branch','--show-current'),'main')
        self.git('switch','-q','feat/T-01-demo');self.cli('release',A,'--reason','later');self.commit()
        self.git('switch','-q','main');self.cli('take-next','--expect',B)

    def test_flags(self):
        self.basic()
        for flag in ('assume-unchanged','skip-worktree'):
            self.git('update-index','--'+flag,str(self.p))
            self.assertIn('индекс',self.cli('take-next',ok=False))
            self.assertEqual(self.git('branch','--show-current'),'main')
            self.git('update-index','--no-'+flag,str(self.p))
        self.cli('take-next');self.assertIn(A,self.git('status','--porcelain'))

    def interleave(self,cmd,reason):
        self.basic();self.git('update-ref','refs/remotes/origin/main','HEAD')
        hook=self.r/'.git/hooks/post-checkout';hook.write_text('#!/bin/sh\nset -e\n'+cmd+'\n');hook.chmod(0o755)
        before=self.p.read_bytes();self.assertIn(reason,self.cli('take-next',ok=False));self.assertEqual(self.p.read_bytes(),before)

    def test_tracking_after_switch(self):
        self.interleave('git update-ref refs/remotes/origin/main HEAD^','origin/main')

    def test_branch_after_switch(self):
        self.interleave('git branch feat/T-02-work','feat/T-02-work')

    def test_cleanup_error(self):
        self.shared();real=Path.unlink
        def fail(p,*aa,**kw):
            if p.name=='taskflow-pending-'+A:raise OSError('injected')
            return real(p,*aa,**kw)
        with patch.object(Path,'unlink',fail),self.assertRaises(SystemExit):
            run(self.r,'take-next','--publish')
        marker=self.r/'.git'/('taskflow-pending-'+A)
        self.assertTrue(marker.exists());self.assertEqual(tf.status_of(tf.read_card(self.p)),'в работе')
        self.cli('release',A,'--reason','handoff');self.cli('unreserve',A,'--publish')
        self.assertFalse(marker.exists())
        self.commit();self.git('branch','-m','archive/finished');self.git('switch','-q','main');self.cli('take-next','--publish')

    def test_key_retry(self):
        self.cli('init')
        args=('new','--title','entry','--files','doc','--key','scope:check:one')
        self.cli(*args);before=self.p.read_bytes()
        self.assertIn('result_key: scope:check:one',self.p.read_text())
        self.assertIn(A,self.cli(*args));self.assertEqual(self.p.read_bytes(),before)
        self.assertIn('конфликт',self.cli(*args,'--priority','P1',ok=False))
        self.assertEqual(list(tf.load_cards(self.r)),[A])
        with ThreadPoolExecutor(2) as pool:
            ids=list(pool.map(lambda _:self.cli(*args[:-1],'scope:check:two'),range(2)))
        self.assertTrue(all(B in msg for msg in ids));self.assertEqual(len(tf.load_cards(self.r)),2)
        other=self.p.parent/(B+'.md');other.write_bytes(other.read_bytes().replace(b'check:two',b'check:one'))
        self.assertIn('result_key',self.cli('validate',ok=False))

    def test_unknown_scope(self):
        self.cli('init');self.cli('new','--title','scope','--files','');self.fill();self.cli('validate')
        self.assertIn('files',self.cli('ready',A,ok=False))
        self.p.write_text(self.p.read_text().replace('status: черновик','status: готова'))
        self.commit();self.assertIn('files',self.cli('blocked'))
        self.assertNotIn(A,self.cli('next').split('СВОБОДНА СЕЙЧАС')[1].split('ВЗЯТО:')[0])
        self.assertIn('files',self.cli('take-next',ok=False));self.git('switch','-qc','feat/T-01-demo')
        self.assertIn('files',self.cli('take',A,ok=False))

    def at_review(self,create=True,remove=False):
        self.cli('init');self.cli('new','--title','demo','--files','report.txt');self.fill();self.cli('ready',A)
        output=self.r/'report.txt'
        if remove:
            output.write_text('old');self.p.write_text(self.p.read_text().replace('files: [report.txt]', 'files: [report.txt]\ndeleted: [report.txt]'))
        self.commit();self.cli('take-next')
        if create:output.write_text('ok')
        if remove:output.unlink()
        self.commit()
        self.p.write_text(self.p.read_text().replace('[ ] AC1','[x] AC1').replace('[ ] ST1','[x] ST1').replace('## Доказательства','## Доказательства\nST1: test ok'))

    def test_missing_result(self):
        self.at_review(False)
        self.assertIn('report.txt', self.cli('review',A,'--pr',PR,ok=False))
        (self.r/'report.txt').write_text('ok');self.commit();self.cli('review',A,'--pr',PR)

    def test_expected_delete(self):
        self.at_review(False,True);self.cli('review',A,'--pr',PR)

    def test_missing_evidence(self):
        self.at_review()
        self.p.write_text(self.p.read_text().replace('test → ok','test → ok\n- [x] ST2 — [AC1] check → done'))
        self.assertIn('ST2',self.cli('review',A,'--pr',PR,ok=False))
        self.p.write_text(self.p.read_text().replace('ST1: test ok','ST1: test ok\nST2: check done'))
        self.cli('review',A,'--pr',PR)

    def test_hidden_changes(self):
        self.at_review();self.cli('review',A,'--pr',PR);self.commit()
        for flag in ('assume-unchanged','skip-worktree'):
            self.git('update-index','--'+flag,'report.txt');(self.r/'report.txt').write_text('different')
            self.assertIn('индекс',self.cli('accept',A,'MT1','--by','QA',ok=False))
            self.git('update-index','--no-'+flag,'report.txt');(self.r/'report.txt').write_text('ok')
        self.cli('accept',A,'MT1','--by','QA')
