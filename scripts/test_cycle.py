"""A4: disposable worktrees, real commands, simulated interruptions at durable boundaries."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
from pathlib import Path
import subprocess as sp
import sys
import unittest
from unittest.mock import patch
import test_quality as qa
from test_stable import A,B,PR,tf,CLI


class Cycle(unittest.TestCase):
    cli=qa.Quality.cli
    fill=qa.Quality.fill
    commit=qa.Quality.commit
    plan=qa.Quality.plan
    policy=qa.Quality.policy
    report=qa.Quality.report
    record=qa.Quality.record

    def setUp(self):
        qa.checks.base.Stable.setUp(self)
        self.cli('init')
        self.config=self.r/tf.CONFIG
        self.config.write_text(self.config.read_text().replace('[workflow]', '[workflow]\nrequire_quality = true'))
        self.cli('new','--title','demo','--files','report.txt');self.fill();self.cli('ready',A)
        self.other=self.p.with_name(B+'.md')
        self.other.write_text(self.p.read_text().replace(A,B).replace('report.txt','other.txt'))
        self.product=self.r/'report.txt';self.product.write_text('broken')
        self.script=self.r/'verify.py'
        self.script.write_text("from pathlib import Path\nif Path('report.txt').read_text()!='ok':\n print('FAIL report.content');raise SystemExit(4)\nprint('PASS report')\n")
        self.commit();self.base=self.git('rev-parse','HEAD')
        self.rules=self.r/'.git/taskflow-checks.toml';self.quality=self.r/'.git/taskflow-quality.toml'
        self.store=self.r/'.git/taskflow-runs'/A;self.journal=self.r/'.git/taskflow-cycle.json'
        self.plan();self.policy();self.startargs=['start','batch','--owner','Demo','--max-tasks','2','--seconds','600']

    def step(self,*args):
        out=self.cli('cycle',*args)
        return json.loads(out.splitlines()[0])

    def denied(self,*args):
        return self.cli('cycle',*args,ok=False)

    def start(self):return self.step(*self.startargs)
    def resume(self):return self.step('resume','batch')
    def check(self,attempt='once'):return self.step('check','batch','--expect',A,'--attempt',attempt)
    def transfer(self):return self.step('review','batch','--expect',A,'--pr',PR)
    def work(self):
        self.product.write_text('ok');self.commit()

    def finish(self):
        self.work();self.check();self.report();self.transfer()
        self.cli('accept',A,'MT1','--by','Fixture');self.commit()
        self.git('switch','main');self.git('merge','--ff-only','feat/T-01-work')
        self.cli('close',A);self.commit()

    def next_plan(self):
        self.base=self.git('rev-parse','HEAD');self.policy()
        self.quality.write_text(self.quality.read_text().replace(A,B).replace('report.txt','other.txt'))
        self.rules.write_text(self.rules.read_text().replace(A,B))

    def test_repeated_start_and_resume(self):
        self.assertEqual(self.start()['action'],'work');before=self.p.read_bytes()
        for state in [self.start(),self.resume(),self.step('status','batch')]:
            self.assertEqual((state['task'],state['used'],state['action']),(A,1,'work'))
        self.assertEqual(before,self.p.read_bytes());self.assertNotIn('status: в работе',self.other.read_text())

    def test_full_path_hits_manual_boundary(self):
        self.start();self.work();self.assertEqual(self.check()['action'],'evidence')
        self.report();self.assertEqual(self.transfer()['action'],'acceptance')
        self.assertEqual(self.resume()['action'],'acceptance');self.assertIn('[ ] MT1',self.p.read_text())
        self.cli('accept',A,'MT1','--by','Fixture');self.assertEqual(self.resume()['action'],'integration')
        self.assertIn('status: готова',self.other.read_text())

    def test_check_key_survives_restart(self):
        self.start();self.work();self.check();before=self.record();self.check();self.resume()
        self.assertEqual(before,self.record());self.assertEqual(len(list(self.store.glob('*/report.json'))),1)

    def test_explicit_bounds_required(self):
        for options in [[],['--max-tasks','0','--seconds','3'],['--max-tasks','2','--seconds','0']]:
            result=sp.run([sys.executable,'-I','-B',CLI,'cycle','start','limit','--owner','Demo',*options],cwd=self.r,capture_output=True)
            self.assertNotEqual(result.returncode,0);self.assertFalse(self.journal.exists())
        self.assertEqual(self.git('branch','--show-current'),'main')

    def test_next_only_after_integrated_close(self):
        self.start();self.finish();self.next_plan();self.assertIn('feat/T-01-work',self.denied('resume','batch'))
        self.git('branch','-d','feat/T-01-work');result=self.resume()
        self.assertEqual((result['task'],result['used'],result['action']),(B,2,'work'))
        self.assertEqual(self.resume()['used'],2)

    def test_continuation_preview_after_close(self):
        self.start();self.finish();self.git('branch','-d','feat/T-01-work')
        before=self.journal.read_bytes();card=self.other.read_bytes()
        blocked=self.step('status','batch')
        self.assertEqual(blocked.get('decision'),'blocked')
        self.assertIn('A3',blocked['next']);self.assertIsNone(blocked['resume_argv'])
        self.next_plan()
        argv=['cycle','resume','batch','--expect',B,'--base-tip',self.base]
        for s in (self.step('status','batch'),self.start()):
            self.assertEqual((s['action'],s['task'],s['decision'],s['resume_argv']),('next',A,'resume',argv))
            self.assertEqual(s['used'],1);self.assertEqual(self.journal.read_bytes(),before)
            self.assertEqual(self.other.read_bytes(),card);self.assertEqual(self.git('branch','--show-current'),'main')
        for _ in range(2):
            s=self.step(*argv[1:]);self.assertEqual((s['action'],s['task'],s['used']),('work',B,2))
            self.assertEqual(s['decision'],'work');self.assertIsNone(s['resume_argv'])
        self.assertIn('status: в работе',self.other.read_text())

    def test_continuation_rejects_stale_preview(self):
        self.start();self.finish();self.git('branch','-d','feat/T-01-work');self.next_plan()
        args=['resume','batch','--expect',B,'--base-tip',self.base]
        old=self.other.read_bytes()
        self.assertIn('вместе',self.denied(*args[:4]))
        self.assertIn('вместе',self.denied(*args[:2],*args[4:]))
        self.assertIn('ожидался',self.denied(*args[:3],A,*args[4:]))
        self.git('commit','--allow-empty','-m','advance');self.next_plan()
        self.assertIn('база',self.denied(*args))
        self.assertEqual(self.git('branch','--show-current'),'main');self.assertEqual(old,self.other.read_bytes())
        self.assertEqual(self.step('status','batch')['used'],1)
        fresh=args[:-1]+[self.base];self.assertEqual(self.step(*fresh)['task'],B)
        self.assertIn('ожидался',self.denied(*args));self.assertEqual(self.resume()['used'],2)

    def test_continuation_does_not_take_at_zero_displayed_seconds(self):
        self.start();self.finish();self.git('branch','-d','feat/T-01-work');self.next_plan()
        argv=self.step('status','batch')['resume_argv']
        with patch.object(tf.LocalCycle,'left',return_value=999_999_999):
            with self.assertRaisesRegex(SystemExit,'целой секунды'):
                tf.main(argv,root=self.r)
        self.assertEqual(self.git('branch','--show-current'),'main')
        self.assertEqual(self.book()['runs']['batch']['taken'],[A])

    def test_continuation_rechecks_authority_and_stop(self):
        self.start();self.finish();self.next_plan()
        s=self.step('status','batch');self.assertEqual(s['decision'],'blocked');self.assertIsNone(s['resume_argv'])
        self.git('branch','-d','feat/T-01-work')
        argv=self.step('status','batch')['resume_argv'][1:]
        self.quality.unlink();self.assertIn('личный',self.denied(*argv))
        self.assertEqual(self.step('status','batch')['decision'],'blocked')
        self.step('stop','batch');s=self.step(*argv)
        self.assertEqual((s['decision'],s['resume_argv'],s['used']),('stop',None,1))
        self.assertEqual(self.git('branch','--show-current'),'main')

    def test_limit_one_after_integration(self):
        self.startargs[5]='1';self.start();self.finish();self.git('branch','-d','feat/T-01-work');self.next_plan()
        for s in (self.step('status','batch'),self.start(),self.resume(),self.start()):
            self.assertEqual((s['action'],s['decision'],s['resume_argv']),('limit','stop',None))
        self.assertEqual(self.git('branch','--show-current'),'main');self.assertIn('status: готова',self.other.read_text())

    def test_interrupted_before_switch(self):
        real=tf.checked
        def interrupted(root,*args,**kwargs):
            if args[0]=='switch':raise KeyboardInterrupt
            return real(root,*args,**kwargs)
        with patch.object(tf,'checked',interrupted),self.assertRaises(KeyboardInterrupt):
            tf.main(['cycle',*self.startargs],root=self.r)
        self.assertEqual(self.git('branch','--show-current'),'main')
        s=self.step('status','batch')
        self.assertEqual((s['action'],s['decision']),('reserved','resume'))
        self.assertEqual(s['resume_argv'],['cycle','resume','batch','--expect',A,'--base-tip',self.base])
        self.assertEqual(self.step(*s['resume_argv'][1:])['task'],A);self.assertEqual(self.resume()['used'],1)

    def interrupt_switch(self):
        with patch.object(tf,'cmd_transition',side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):
            tf.main(['cycle',*self.startargs],root=self.r)
        self.assertEqual(self.git('branch','--show-current'),'feat/T-01-work')
        self.assertIn('status: готова',self.p.read_text())

    def test_interrupted_after_switch(self):
        self.interrupt_switch();self.assertEqual(self.start()['action'],'reserved')
        self.assertEqual(self.resume()['action'],'work');self.assertEqual(self.resume()['used'],1)
        self.assertEqual(self.git('branch','--list','feat/*').count('feat/'),1)

    def test_drift_after_interrupted_switch(self):
        self.interrupt_switch();self.git('commit','--allow-empty','-qm','drift')
        self.denied('resume','batch');self.assertIn('status: готова',self.p.read_text())
        self.assertNotIn(B,self.git('branch','--list','feat/*'))

    def test_crash_after_take_is_adopted_once(self):
        real=tf.atomic
        def interrupted(path,*args,**kwargs):
            real(path,*args,**kwargs)
            if path==self.p:raise KeyboardInterrupt
        with patch.object(tf,'atomic',interrupted),self.assertRaises(KeyboardInterrupt):
            tf.main(['cycle',*self.startargs],root=self.r)
        before=self.p.read_bytes();self.assertIn('status: в работе',before.decode())
        self.assertEqual(self.resume()['used'],1);self.assertEqual(before,self.p.read_bytes())

    def test_interrupted_check_does_not_retry_or_reuse_pass(self):
        self.start();self.work();self.check();first=self.record()
        with patch.object(tf,'cmd_check',side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):
            tf.main(['cycle','check','batch','--expect',A,'--attempt','two'],root=self.r)
        self.assertEqual(self.resume()['action'],'verify');self.assertEqual(self.record(),first)
        self.denied('check','batch','--expect',A,'--attempt','two')
        self.denied('check','batch','--expect',A,'--attempt','once')
        self.report();self.denied('review','batch','--expect',A,'--pr',PR)
        self.assertEqual(self.check('three')['action'],'evidence')
        self.assertNotEqual(first,self.record())

    def test_interrupted_after_check_receipt(self):
        self.start();self.work();real=tf.cmd_check
        def interrupted(*args,**kwargs):
            real(*args,**kwargs);raise KeyboardInterrupt
        with patch.object(tf,'cmd_check',interrupted),self.assertRaises(KeyboardInterrupt):
            tf.main(['cycle','check','batch','--expect',A,'--attempt','once'],root=self.r)
        first=self.record();self.assertEqual(self.check()['action'],'evidence');self.assertEqual(self.record(),first)

    def test_interrupted_review_keeps_manual_boundary(self):
        self.start();self.work();self.check();self.report();real=tf.cmd_transition
        def interrupted(*args,**kwargs):
            real(*args,**kwargs);raise KeyboardInterrupt
        with patch.object(tf,'cmd_transition',interrupted),self.assertRaises(KeyboardInterrupt):
            tf.main(['cycle','review','batch','--expect',A,'--pr',PR],root=self.r)
        before=self.p.read_bytes();self.assertEqual(self.resume()['action'],'acceptance')
        self.denied('review','batch','--expect',A,'--pr',PR);self.assertEqual(before,self.p.read_bytes())

    def test_lost_owner_and_task_id(self):
        self.start();self.work();self.denied('check','batch','--expect',B,'--attempt','x')
        self.p.write_text(self.p.read_text().replace('owner: Demo','owner: Other'))
        self.denied('resume','batch');self.assertFalse(self.store.exists())

    def test_unrelated_head_with_identical_tree_is_not_work(self):
        self.start();self.work();self.assertEqual(self.resume()['action'],'work')
        original=self.git('rev-parse','HEAD')
        other=self.git('commit-tree','HEAD^{tree}','-m','unrelated root')
        self.git('update-ref','HEAD',other)
        before=self.journal.read_bytes()
        for step in ('status','resume'):
            with self.subTest(step=step):
                self.assertIn('история базы',self.denied(step,'batch'))
                if step=='status':self.assertEqual(before,self.journal.read_bytes())
        self.git('update-ref','HEAD',original)
        self.assertEqual(self.resume()['action'],'work')

    def test_same_id_taken_manually_is_not_this_run(self):
        self.start();self.cli('release',A);self.cli('take',A,'--owner','Demo')
        self.denied('resume','batch')

    def test_parallel_start_and_duplicate_check(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([x['used'] for x in pool.map(lambda _:self.start(),range(2))],[1,1])
            self.work()
            self.assertEqual([x['action'] for x in pool.map(lambda _:self.check(),range(2))],['evidence']*2)
        self.assertEqual(len(list(self.store.glob('*/report.json'))),1)

    def test_parallel_distinct_runs(self):
        def start(key):
            args=self.startargs.copy();args[1]=key
            return sp.run([sys.executable,'-I','-B',CLI,'cycle',*args],cwd=self.r,capture_output=True,timeout=20).returncode
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(start,['one','two'])),[0,1])
        self.assertEqual(self.git('branch','--list','feat/*').count('feat/'),1)

    def test_worktree_cannot_take_over_or_stop(self):
        self.start();other=self.r.parent/(self.r.name+'-other')
        self.git('worktree','add','-q',str(other),'main');self.addCleanup(self.git,'worktree','remove',str(other))
        for args in (['stop','batch'],['resume','batch'],['start','other',*self.startargs[2:]]):
            self.cli('cycle',*args,cwd=other,ok=False)
        self.assertEqual(self.resume()['action'],'work')

    def test_shared_has_no_implicit_authority(self):
        self.config.write_text(self.config.read_text().replace('parallel_tasks = false','parallel_tasks = true'));self.commit()
        with patch.object(tf,'Ledger',side_effect=AssertionError('network')):
            with self.assertRaisesRegex(SystemExit,'общий режим'):tf.main(['cycle',*self.startargs],root=self.r)
        self.assertFalse(self.journal.exists());self.assertEqual(self.git('branch','--show-current'),'main')

    def test_pending_intent_and_missing_plan_before_branch(self):
        pending=self.r/'.git/taskflow-pending-T-01';pending.touch()
        self.assertIn('бронь',self.denied(*self.startargs));pending.unlink();self.quality.unlink()
        self.assertIn('quality',self.denied(*self.startargs));self.assertFalse(self.journal.exists())
        self.assertEqual(self.git('branch','--show-current'),'main')

    def test_no_permission_to_downgrade_after_start(self):
        self.start();self.work();self.quality.unlink()
        self.denied('check','batch','--expect',A,'--attempt','gone');self.assertFalse(self.store.exists())

    def test_stop_keeps_work_and_key(self):
        self.start();before=self.p.read_bytes();self.assertEqual(self.step('stop','batch')['action'],'stopped')
        self.assertEqual(self.resume()['action'],'stopped');self.assertEqual(self.start()['action'],'stopped')
        self.assertEqual(self.p.read_bytes(),before);self.denied('start','other',*self.startargs[2:])

    def test_duplicate_key_cannot_expand_budget(self):
        self.start();before=self.journal.read_bytes();self.startargs[-1]='800'
        self.denied(*self.startargs);self.assertEqual(before,self.journal.read_bytes())
        self.step('status','batch');self.assertEqual(before,self.journal.read_bytes())

    def test_corrupt_state_never_restarts(self):
        self.start();self.journal.write_text(self.journal.read_text().replace('"maximum": 2','"maximum": 5'))
        self.assertIn('журнал',self.denied('resume','batch'));self.denied(*self.startargs)

    def test_expired_at_exact_second_and_after_restart(self):
        self.start();before=self.p.read_bytes();state=json.loads(self.journal.read_text())['book']['runs']['batch']
        wall,mono=state['started']
        with patch.object(tf,'cycle_clock',return_value=[wall+600*10**9,mono+1]):
            self.assertEqual(tf.main(['cycle','resume','batch'],root=self.r),1)
        self.assertIn('expired',self.denied('resume','batch'));self.assertEqual(before,self.p.read_bytes())
        self.assertIn('expired',self.denied(*self.startargs))

    def test_expiration_after_switch_never_grants_work(self):
        real=tf.checked;expired=False
        def step(root,*args,**kwargs):
            nonlocal expired
            out=real(root,*args,**kwargs)
            if args[0]=='switch':expired=True
            return out
        with patch.object(tf,'checked',step),patch.object(tf,'cycle_clock',side_effect=lambda:[10**13 if expired else 1,1]):
            with self.assertRaisesRegex(SystemExit,'время'):tf.main(['cycle',*self.startargs],root=self.r)
        self.assertIn('status: готова',self.p.read_text());self.assertNotIn(B,self.git('branch','--list','feat/*'))

    def test_clock_rollback_is_a_stop(self):
        self.start()
        with patch.object(tf,'cycle_clock',return_value=[1,1]):
            self.assertEqual(tf.main(['cycle','resume','batch'],root=self.r),1)
        self.assertIn('expired',self.denied('resume','batch'))

    def book(self):
        return json.loads(self.journal.read_bytes())['book']

    def timed_cycle(self,args,*offsets):
        started=self.book()['runs']['batch']['started'] if self.journal.exists() else [1,1]
        times=[[s+n*10**9 for s,n in zip(started,pair)] for pair in offsets]
        out=io.StringIO()
        with patch.object(tf,'cycle_clock',side_effect=times+[AssertionError('extra clock read')]),contextlib.redirect_stdout(out):
            rc=tf.main(['cycle',*args],root=self.r)
        return rc,json.loads(out.getvalue())

    def assert_expired(self,result):
        rc,state=result
        self.assertEqual((rc,state['action'],state['seconds_left']),(1,'expired',0))

    def test_rollback_at_emit_is_durable(self):
        self.start()
        self.assert_expired(self.timed_cycle(['resume','batch'],(10,10),(9,11)))
        self.assert_expired(self.timed_cycle(['resume','batch'],(12,12),(12,12)))
        self.assertEqual(self.book()['runs']['batch']['end'],'expired')
        self.assertIsNone(self.book()['active'])
        self.assert_expired(self.timed_cycle(self.startargs))

    def test_budget_rollback_does_not_record_an_unstarted_check(self):
        self.start();self.work();current=self.book()['runs']['batch']['current']
        with self.assertRaisesRegex(SystemExit,'время'):
            self.timed_cycle(['check','batch','--expect',A,'--attempt','only'],(10,10),(9,11))
        self.assertFalse(self.store.exists())
        self.assertEqual(self.book()['runs']['batch']['current'],current)
        self.assert_expired(self.timed_cycle(['resume','batch'],(12,12),(12,12)))

    def test_rollback_before_reservation_compares_successive_samples(self):
        with self.assertRaisesRegex(SystemExit,'время'):
            self.timed_cycle(self.startargs,(0,0),(10,10),(11,9),(11,9),(11,9),(11,9))
        run=self.book()['runs']['batch']
        self.assertEqual((run['end'],run['taken'],run['current']),('expired',[],None))
        self.assertEqual(self.git('branch','--show-current'),'main')
        self.assert_expired(self.timed_cycle(['resume','batch']))

    def test_status_expiration_is_read_only(self):
        self.start();before=self.journal.read_bytes()
        for offsets in ([(10,10),(11,9)],[(600,600)]):
            with self.subTest(offsets=offsets):
                self.assert_expired(self.timed_cycle(['status','batch'],*offsets))
                self.assertEqual(self.journal.read_bytes(),before)
        self.assertEqual(self.resume()['action'],'work')

    def test_expired_key_never_clears_another_active_run(self):
        self.assert_expired(self.timed_cycle(self.startargs,(0,0),(600,600)))
        self.assertEqual(self.step('start','other',*self.startargs[2:])['action'],'work')
        before=self.journal.read_bytes()
        self.assert_expired(self.timed_cycle(['resume','batch']))
        self.assertEqual(self.journal.read_bytes(),before)
        self.assertEqual(self.step('resume','other')['action'],'work')

    def test_deadline_truncates_test_and_skips_control(self):
        self.start();self.work();self.rules.write_text(self.rules.read_text().replace('verify.py','-c').replace('"-c"]','"-c", "import time; time.sleep(2)"]'))
        import time
        # The target is a timeout during the command, not during Git setup.
        export = tf.check_export
        deadline = None
        def prepare(*args, **kwargs):
            nonlocal deadline
            export(*args, **kwargs)
            if deadline is None:
                deadline = time.monotonic() + 0.55
        def remaining(c):
            if deadline is None:
                return 600 * 10**9
            return max(0, int((deadline - time.monotonic()) * 10**9))
        with patch.object(tf, 'check_export', prepare), patch.object(tf.LocalCycle, 'left', remaining), \
                self.assertRaisesRegex(SystemExit, 'время'):
            tf.main(['cycle','check','batch','--expect',A,'--attempt','slow'],root=self.r)
        self.assertIsNotNone(deadline)
        self.assertLess(time.monotonic()-deadline,1);self.assertEqual(len(list(self.store.glob('*/ST1.log'))),1)
        self.assertFalse(list(self.store.glob('*/ST1-control.log')))
        for args in (['resume','batch'],self.startargs):
            self.assert_expired((1,json.loads(self.denied(*args))))
        self.assertIn('завершён',self.denied('check','batch','--expect',A,'--attempt','again'))
        self.assertEqual(len(list(self.store.glob('*/ST1.log'))),1)

    def test_no_progress_on_changed_proof(self):
        self.start();self.work();self.check();self.report();(self.record()/'ST1.log').write_text('pass')
        self.assertEqual(self.resume()['action'],'verify');self.denied('review','batch','--expect',A,'--pr',PR)
        self.assertIn('status: в работе',self.p.read_text())

    def test_closed_task_reopened_before_next_plan(self):
        self.start();self.finish();self.git('branch','-d','feat/T-01-work')
        self.denied('resume','batch')  # no plan for B yet
        self.cli('reopen',A,'--reason','more work');self.p.write_text(self.p.read_text().replace('priority: P2','priority: P3'));self.commit()
        self.next_plan();self.denied('resume','batch');self.assertEqual(self.git('branch','--show-current'),'main')

    def test_missing_critical_reviewer_before_start(self):
        self.policy(critical=True);self.assertIn('reviewer',self.denied(*self.startargs))
        self.assertEqual(self.git('branch','--show-current'),'main')

    def test_unavailable_executable_before_start(self):
        self.rules.write_text(self.rules.read_text().replace(sys.executable,str(self.r.parent/'no-such-tf-program')))
        self.assertIn('ST1',self.denied(*self.startargs));self.assertFalse(self.journal.exists())

    def test_missing_invariant_before_start(self):
        self.policy(algorithm=True);self.assertIn('invariant',self.denied(*self.startargs));self.assertFalse(self.journal.exists())

    def test_cached_reservation_ref_blocks_local_start(self):
        self.git('update-ref','refs/remotes/origin/taskflow-reservations','HEAD')
        self.assertIn('брон',self.denied(*self.startargs));self.assertFalse(self.journal.exists())

    def test_pending_in_linked_worktree_blocks_start(self):
        other=self.r.parent/(self.r.name+'-pending')
        self.git('worktree','add','-q','-b','docs/notes',str(other),'main');self.addCleanup(self.git,'worktree','remove',str(other))
        gd=Path(self.git('-C',str(other),'rev-parse','--absolute-git-dir'))
        (gd/'taskflow-pending-T-02').touch();self.assertIn('брон',self.denied(*self.startargs));self.assertFalse(self.journal.exists())

    def test_status_at_limit_never_advises_another_task(self):
        self.startargs[5]='1';self.start();self.finish();before=self.journal.read_bytes()
        self.assertEqual(self.step('status','batch')['action'],'limit');self.assertEqual(self.journal.read_bytes(),before)

    def test_failed_program_requires_a_new_attempt(self):
        self.start();self.product.write_text('ok?');self.commit()
        self.denied('check','batch','--expect',A,'--attempt','bad');self.assertEqual(self.resume()['action'],'verify')
        self.work();self.denied('check','batch','--expect',A,'--attempt','bad');self.assertEqual(self.check('fixed')['action'],'evidence')

    def test_critical_signoff_and_manual_acceptance_are_different(self):
        private,pub=qa.Quality.key(self,'peer')
        self.policy(f'reviewer="peer"\npublic_key="{pub}"\n',critical=True)
        self.start();self.work();self.check();self.report()
        self.assertIn('подпись',self.denied('review','batch','--expect',A,'--pr',PR))
        qa.Quality.sign(self,private);self.assertEqual(self.transfer()['action'],'acceptance')
        self.assertIn('[ ] MT1',self.p.read_text())

    def test_multiple_tasks_in_new_plan_must_not_skip_first(self):
        self.next_plan();self.denied(*self.startargs)
        self.assertFalse(self.journal.exists());self.assertNotIn(B,self.git('branch','--list','feat/*'))

    def test_custom_key_bounds(self):
        for key in ('../bad','-','.', 'a'*65):
            self.denied('start',key,*self.startargs[2:]);self.assertFalse(self.journal.exists())
        self.denied('start','other','--owner','Demo','--max-tasks','101','--seconds','1')
        self.denied('start','other','--owner','Demo','--max-tasks','1','--seconds','86401')
        self.assertEqual(self.step('start','k'*64,'--owner','Demo','--max-tasks','100','--seconds','86400')['action'],'work')

    def test_claim_during_switch_blocks_card_write(self):
        real=tf.checked
        def checkout(root,*args,**kwargs):
            value=real(root,*args,**kwargs)
            if args[0]=='switch':self.git('update-ref','refs/remotes/origin/taskflow-reservations','HEAD')
            return value
        with patch.object(tf,'checked',checkout),self.assertRaisesRegex(SystemExit,'брон'):
            tf.main(['cycle',*self.startargs],root=self.r)
        self.assertIn('status: готова',self.p.read_text())

    def test_plan_disappears_during_switch(self):
        real=tf.checked
        def checkout(root,*args,**kwargs):
            value=real(root,*args,**kwargs)
            if args[0]=='switch':self.quality.unlink()
            return value
        with patch.object(tf,'checked',checkout),self.assertRaisesRegex(SystemExit,'quality'):
            tf.main(['cycle',*self.startargs],root=self.r)
        self.assertIn('status: готова',self.p.read_text())

    def test_unavailable_permission_while_working(self):
        self.start();self.quality.unlink();self.assertIn('quality',self.denied('resume','batch'))
        self.assertEqual(self.step('stop','batch')['action'],'stopped')
