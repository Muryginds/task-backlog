"""Start one task from a clean base. Only disposable Git repositories."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess as sp
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

import test_stable as base
from test_stable import A, B, CLI, tf
from test_taskflow import make, make_closed, run


class Start(unittest.TestCase):
    setUp = base.Stable.setUp
    cli = base.Stable.cli
    commit = base.Stable.commit
    fill = base.Stable.fill

    def snapshot(self):
        return (self.git('branch','--show-current'), self.git('show-ref'),
                self.git('status','--porcelain'), self.git('write-tree'),
                {p.name:p.read_bytes() for p in self.p.parent.glob('*.md')})

    def refuse(self, message, *args):
        before = self.snapshot()
        self.assertIn(message, self.cli('take-next', *args, ok=False))
        self.assertEqual(self.snapshot(), before)

    def basic(self):
        self.cli('init')
        make(self.r, A, files='src')
        make(self.r, B, files='docs/api')
        self.commit()

    def test_select_and_pin(self):
        self.cli('init','--vendor')
        make(self.r, A, priority='P1', deps='T-04, T-05', files='app')
        make(self.r, B, priority='P2', files='api')
        make(self.r, 'T-03', priority='P2', created='2000-01-02', files='src')
        make_closed(self.r, 'T-04', files='other')
        make(self.r, 'T-05', priority='P3', files='app2')
        self.commit()
        self.refuse('T-03', '--expect', A)
        self.refuse('T-03', '--expect', B)
        out = self.cli('take-next','--owner','Agent A','--expect','T-03',script=self.r/tf.VENDOR)
        self.assertIn('T-03',out)
        self.assertEqual(self.git('branch','--show-current'),'feat/T-03-work')
        self.assertEqual(self.git('rev-parse','main'),self.git('rev-parse','HEAD'))
        self.assertEqual(self.git('diff','--name-only','HEAD'),'docs/backlog/cards/T-03.md')
        card = tf.meta_of(tf.load_cards(self.r)['T-03'])
        self.assertEqual((card['status'],card['owner'],card['branch']),('в работе','Agent A','feat/T-03-work'))
        self.cli('validate')
        self.refuse('баз')
        self.commit()
        self.refuse('баз')
        self.git('switch','-q','main')
        self.refuse('feat/T-03-work')

    def test_modern_card_and_custom_base(self):
        self.cli('init')
        self.cli('new','--title','demo','--files','app')
        self.fill()
        self.cli('ready',A)
        self.git('branch','-m','trunk')
        (self.r/tf.CONFIG).write_text('[project]\nbase_branch="trunk"\n')
        self.commit()
        self.cli('take-next')
        self.assertEqual(self.git('branch','--show-current'),'feat/T-01-work')
        self.cli('validate')

    def test_no_work_and_invalid_queue(self):
        self.cli('init')
        self.cli('new','--title','draft')
        make(self.r,B,files='api',deps=A)
        self.commit()
        self.refuse('нет доступных')
        make(self.r,A,files='src',deps=B)
        self.commit()
        self.refuse('цикл')

    def test_clean_tracked_and_context(self):
        self.basic()
        self.refuse('--publish','--publish')
        self.refuse('owner','--owner','—')
        self.refuse('owner','--owner','bad\nname')
        (self.r/'mine').write_text('private edit')
        self.refuse('чист')
        self.git('add','mine')
        self.refuse('чист')
        self.git('commit','-qm','mine')
        self.git('update-index','--assume-unchanged',str(tf.CARDS/'T-01.md'))
        make(self.r,A,files='changed')
        self.assertEqual(self.git('status','--porcelain'),'')
        self.refuse('HEAD')
        self.git('switch','--detach','-q')
        self.refuse('баз')

    def test_ignored_card_cannot_take_priority(self):
        self.basic()
        (self.r/'.gitignore').write_text('T-03.md\n')
        self.commit()
        make(self.r,'T-03',files='ignored',priority='P1')
        self.assertEqual(self.git('status','--porcelain'),'')
        self.refuse('HEAD')

    def test_incomplete_scope_and_existing_activity(self):
        self.cli('init')
        make(self.r,A)
        make(self.r,B,files='lib')
        self.commit()
        self.refuse('files')
        make(self.r,A,files='src',status='в работе',branch='feat/x',owner='Someone')
        self.commit()
        self.refuse('resume')

    def test_hook_changes_input(self):
        self.basic()
        hook = self.r/'.git/hooks/post-checkout'
        hook.write_text('#!/bin/sh\nprintf changed > unrelated\n')
        hook.chmod(0o755)
        old = self.p.read_bytes()
        self.assertIn('сверьте',self.cli('take-next',ok=False))
        self.assertEqual(self.p.read_bytes(),old)
        self.assertEqual((self.r/'unrelated').read_text(),'changed')
        self.assertEqual(self.git('branch','--show-current'),'feat/T-01-work')
        self.refuse('баз')

    def test_competing_processes(self):
        self.basic()
        barrier = Barrier(2,timeout=10)
        def start(owner):
            barrier.wait()
            return sp.run([sys.executable,'-I','-B',CLI,'take-next','--owner',owner],
                          cwd=self.r,capture_output=True,timeout=15).returncode
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(start,['One','Two'])),[0,1])
        self.assertEqual(self.git('diff','--name-only'),'docs/backlog/cards/T-01.md')
        self.assertEqual(tf.status_of(tf.load_cards(self.r)[A]),'в работе')

    def shared(self):
        self.basic()
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n')
        self.commit()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        remote = Path(tmp.name)/'origin.git'
        self.git('clone','-q','--bare','.',str(remote))
        self.git('remote','add','origin',str(remote))
        return remote

    def peer(self):
        remote = self.shared()
        self.refuse('--publish')
        self.assertFalse(self.git('ls-remote','origin',tf.LEDGER))
        other = remote.parent/'other'
        self.git('clone','-q',str(remote),str(other))
        self.git('-C',str(other),'config','user.name','Peer')
        self.git('-C',str(other),'config','user.email','peer@example.org')
        return other

    def test_shared_skip_claim_and_no_implicit_publish(self):
        other = self.peer()
        remote = other.parent/'origin.git'
        self.cli('take-next','--publish')
        self.assertIn('T-02',self.cli('take-next','--owner','Peer','--publish',cwd=other))
        data = json.loads(self.git('-C',str(remote),'show',tf.LEDGER+':reservations.json'))
        self.assertEqual(set(data['claims']),{A,B})
        self.assertEqual(data['claims'][B]['owner'],'Peer')
        self.assertEqual(data['claims'][A]['branch'],'feat/T-01-work')

    def test_publish_interrupted_no_fallback(self):
        self.shared()
        original = tf.atomic
        def fail(path,*args,**kwargs):
            if path == self.p:
                raise OSError('test crash')
            return original(path,*args,**kwargs)
        with patch.object(tf,'atomic',fail), self.assertRaisesRegex(SystemExit,'бронь записана'):
            run(self.r,'take-next','--publish')
        before = self.git('ls-remote','origin',tf.LEDGER)
        self.assertTrue(before)
        self.refuse('баз','--publish')
        self.git('switch','-q','main')
        self.refuse('прерван','--publish')
        self.git('switch','-q','feat/T-01-work')
        self.cli('take',A,'--publish')
        self.assertEqual(before,self.git('ls-remote','origin',tf.LEDGER))
        self.assertEqual(tf.status_of(tf.load_cards(self.r)[B]),'свободна')
    def test_missing_identity_stops_before_switch(self):
        self.shared()
        self.git('config','user.useConfigOnly','true')
        self.git('config','--unset','user.email')
        self.assertIsNone(tf.git(self.r,'var','GIT_COMMITTER_IDENT'))
        self.refuse('user.email','--publish')
        self.assertFalse(self.git('ls-remote','origin',tf.LEDGER))

    def test_own_claim_no_second_start(self):
        self.shared()
        self.cli('take-next','--publish')
        self.commit()
        self.git('switch','-q','main')
        self.refuse('resume','--publish')

    def test_race_at_checkout(self):
        other = self.peer()
        original = tf.checked
        def interleave(root, *args, **kw):
            if args[0]=='switch':
                self.cli('take-next','--publish',cwd=other)
            return original(root,*args,**kw)
        with patch.object(tf,'checked',interleave), self.assertRaisesRegex(SystemExit,'занята'):
            run(self.r,'take-next','--publish')
        self.assertEqual(self.git('status','--porcelain'),'')
        data = json.loads(self.git('-C',str(other.parent/'origin.git'),'show',tf.LEDGER+':reservations.json'))
        self.assertEqual(list(data['claims']),[A])
        self.assertEqual(data['claims'][A]['owner'],'Peer')

    def test_stale_local_tracking_ref(self):
        self.basic()
        self.git('update-ref','refs/remotes/origin/main',self.git('rev-parse','HEAD^'))
        self.refuse('origin/main')

    def test_refuse_merge_and_changed_selection(self):
        self.basic()
        self.git('branch','feat/T-01-claimed')
        self.refuse('T-02','--expect',A)
        (self.r/'.git/MERGE_HEAD').write_text(self.git('rev-parse','HEAD')+'\n')
        self.refuse('MERGE_HEAD')
    def test_change_during_reservation(self):
        remote = self.shared()
        original = tf.Ledger.publish
        def publish_and_switch(ledger):
            original(ledger)
            self.git('switch','-q','main')
        with patch.object(tf.Ledger,'publish',publish_and_switch), self.assertRaisesRegex(SystemExit,'бронь записана'):
            run(self.r,'take-next','--publish')
        self.assertEqual(self.git('branch','--show-current'),'main')
        self.assertEqual(self.git('status','--porcelain'),'')
        self.refuse('прерван','--publish')
        data = json.loads(self.git('-C',str(remote),'show',tf.LEDGER+':reservations.json'))
        self.assertEqual(list(data['claims']),[A])
        self.git('switch','-q','feat/T-01-work')
        self.cli('take',A,'--publish')
        self.assertEqual(tf.meta_of(tf.load_cards(self.r)[A])['cycle'],data['claims'][A]['cycle'])

    def test_change_during_final_remote_check(self):
        self.shared()
        original = tf.checked
        def interleave(root, *args, **kw):
            value = original(root, *args, **kw)
            if (args == ('ls-remote','--heads','origin','refs/heads/main') and
                    list((self.r/'.git').glob('taskflow-pending-*'))):
                self.git('switch','-q','main')
            return value
        with patch.object(tf,'checked',interleave), self.assertRaisesRegex(SystemExit,'бронь записана'):
            run(self.r,'take-next','--publish')
        self.assertEqual(self.git('branch','--show-current'),'main')
        self.assertEqual(self.git('status','--porcelain'),'')
        self.refuse('прерван','--publish')
