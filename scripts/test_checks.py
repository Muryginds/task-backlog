"""A2: exercise the real CLI, real Git and fixed, local test programs."""
import json
from pathlib import Path
import sys
import unittest
import test_stable as base
from test_stable import A, PR, tf


class Evidence(unittest.TestCase):
    cli = base.Stable.cli
    commit = base.Stable.commit
    fill = base.Stable.fill

    def setUp(self):
        base.Stable.setUp(self)
        self.cli('init')
        self.config = self.r/tf.CONFIG
        self.config.write_text(self.config.read_text().replace('[workflow]', '[workflow]\nrequire_checks = true'))
        self.cli('new','--title','demo','--files','report.txt')
        self.fill()
        self.cli('ready',A)
        self.commit()
        self.cli('take-next')
        self.script = self.r/'verify.py'
        self.script.write_text("from pathlib import Path\nassert Path('report.txt').read_text()=='ok'\nprint('PASS report')\n")
        (self.r/'report.txt').write_text('ok')
        self.commit()
        self.rules = self.r/'.git/taskflow-checks.toml'
        self.store = self.r/'.git/taskflow-runs'/A
        self.plan()

    def plan(self,assignment='ST1 = "unit"',timeout=3):
        argv = json.dumps([sys.executable,'-I','-B','verify.py'])
        self.rules.write_text(f'[tasks.T-01]\n{assignment}\n[commands.unit]\nargv = {argv}\ntimeout = {timeout}\nexpect = "PASS report"\n')

    def report(self):
        self.p.write_text(self.p.read_text().replace('[ ] AC1','[x] AC1').replace('[ ] ST1','[x] ST1')
                          .replace('## Доказательства','## Доказательства\nST1: проверен отчёт'))

    def review(self,ok=False):
        before=self.p.read_bytes()
        msg=self.cli('review',A,'--pr',PR,ok=ok)
        if not ok:
            self.assertEqual(self.p.read_bytes(),before)
        return msg

    def test_text_alone_is_not_execution(self):
        self.report()
        self.assertIn('check',self.review())

    def test_approved_program_only(self):
        for assignment in ('','ST1 = "unknown"','ST2 = "unit"'):
            self.plan(assignment)
            self.assertIn('ST1',self.cli('check',A,ok=False))
        self.assertFalse(list(self.store.glob('*/*.log')))
        self.plan()
        self.assertIn('ST1',self.cli('check',A))
        self.assertEqual([p.read_text() for p in self.store.glob('*/ST1.log')],['PASS report\n'])
        self.report(); self.review(True)
        self.assertIn('checked_run:',self.p.read_text())
        self.assertIn('status: на проверке',self.p.read_text())
        self.assertIn('[ ] MT1',self.p.read_text())

    def record(self):
        marker=(self.store/'latest').read_text().split()[0]
        return self.store/marker

    def test_log_and_report_are_checked(self):
        self.cli('check',A); self.report()
        folder=self.record(); log=folder/'ST1.log'; summary=folder/'report.json'
        data=summary.read_bytes(); good=log.read_bytes()
        log.write_bytes(good+b'edited\n')
        self.assertIn('журнал',self.review())
        log.write_bytes(good);summary.write_bytes(data+b' ')
        self.assertIn('отчёт',self.review())
        summary.write_bytes(data);log.unlink()
        self.assertIn('журнал',self.review())
        log.write_bytes(good);self.review(True)

    def test_declared_file_and_unrelated_commit(self):
        self.cli('check',A); self.report()
        changed=self.r/'report.txt'; changed.write_text('v2')
        self.assertIn('закоммитьте',self.review())
        changed.write_text('ok')
        self.git('commit','--allow-empty','-qm','next')
        self.assertIn('устарел',self.review())
        self.cli('check',A); self.review(True)

    def test_changed_rules_and_contract(self):
        self.cli('check',A);self.report()
        self.plan(timeout=4);self.assertIn('устарел',self.review())
        self.plan(); original=self.p.read_text()
        self.p.write_text(original.replace('test → ok','test → other'))
        self.assertIn('условия',self.review())
        self.p.write_text(original);self.review(True)

    def test_failed_attempt_supersedes_success(self):
        self.cli('check',A); self.report()
        first=self.record();self.plan(timeout=0)
        self.assertIn('timeout',self.cli('check',A,ok=False))
        self.plan();self.assertIn('check',self.review())
        self.cli('check',A);self.assertNotEqual(first,self.record());self.review(True)

    def test_check_result_boundaries(self):
        self.plan(timeout=1)
        for code,reason,exitcode in [("print('PASS report');raise SystemExit(7)",'exit',7),
              ("print('NOT PASS report')",'expect',0),
              ("import time;print('started',flush=True);time.sleep(30)",'timeout',None),
              ("print('X'*1048577)",'output-limit',None)]:
            with self.subTest(reason=reason):
                self.script.write_text(code);self.commit()
                self.assertIn(reason,self.cli('check',A,ok=False))
                latest=max(self.store.glob('*/report.json'),key=lambda p:p.stat().st_mtime_ns)
                result=json.loads(latest.read_text())['results']['ST1']
                self.assertEqual(result['error'],reason)
                if exitcode is not None:self.assertEqual(result['exit'],exitcode)
                if reason=='timeout':self.assertIn(b'started',latest.with_name('ST1.log').read_bytes())
                self.assertLessEqual(latest.with_name('ST1.log').stat().st_size,1048576)
        self.report();self.assertIn('check',self.review())

    def test_multiple_jobs_private_exports(self):
        self.p.write_text(self.p.read_text().replace('test → ok','test → ok\n- [ ] ST2 — [AC1] `touch unsafe` → done'))
        self.plan('ST1 = "unit"\nST2 = "unit"')
        self.script.write_text("import os\nfrom pathlib import Path\nassert 'FAKE_TOKEN' not in os.environ\n"
                               "assert not Path('.git').exists()\nassert not Path('created').exists()\n"
                               "Path('created').touch()\nprint('PASS report')\n")
        self.commit(); before=self.p.read_bytes()
        from unittest.mock import patch
        with patch.dict('os.environ',{'FAKE_TOKEN':'synthetic'}):
            self.cli('check',A)
        self.assertEqual(self.p.read_bytes(),before)
        self.assertFalse((self.r/'created').exists());self.assertFalse((self.r/'unsafe').exists())
        self.assertEqual(sorted(p.name for p in self.record().glob('*.log')),['ST1.log','ST2.log'])
        self.report();self.p.write_text(self.p.read_text().replace('[ ] ST2','[x] ST2').replace('ST1: проверен отчёт','ST1: проверен отчёт\nST2: проверен файл'))
        self.review(True)

    def test_policy_cannot_be_removed_on_feature_branch(self):
        self.config.write_text(self.config.read_text().replace('require_checks = true','require_checks = false'))
        self.commit();self.rules.unlink();self.report()
        self.assertIn('check',self.review())

    def test_bad_program_produces_failure_record(self):
        self.plan();self.rules.write_text(self.rules.read_text().replace(sys.executable,str(self.r.parent/'no-such-tf-check')))
        self.assertIn('ST1',self.cli('check',A,ok=False))

    def test_no_launch_before_every_job_is_approved(self):
        self.p.write_text(self.p.read_text().replace('test → ok','test → ok\n- [ ] ST2 — [AC1] second → done'))
        self.commit();self.plan('ST1 = "unit"\nST2 = "unknown"')
        self.assertIn('ST2',self.cli('check',A,ok=False))
        self.assertFalse(list(self.store.glob('*/*.log')))

    def test_disallow_git_symlinks(self):
        (self.r/'link').symlink_to('report.txt');self.commit()
        self.assertIn('обычный файл',self.cli('check',A,ok=False))
        self.assertFalse(list(self.store.glob('*/*.log')))

    def test_receipt_replay_after_failure(self):
        self.cli('check',A);self.report();latest=self.store/'latest';old=latest.read_bytes()
        self.plan(timeout=0);self.cli('check',A,ok=False);self.plan()
        latest.write_bytes(old)
        self.assertIn('отчёт',self.review())
        self.cli('check',A);self.review(True)

    def test_real_non_executable_refused_before_any_launch(self):
        self.rules.write_text(self.rules.read_text().replace(sys.executable,str(self.rules)))
        self.assertIn('ST1',self.cli('check',A,ok=False))
        self.assertFalse(list(self.store.glob('*/*.log')))

    def test_rules_cannot_be_symlink_or_group_writable(self):
        other=self.rules.with_suffix('.copy');self.rules.rename(other);self.rules.symlink_to(other)
        self.assertIn('ссылка',self.cli('check',A,ok=False))
        self.rules.unlink();other.rename(self.rules);self.rules.chmod(0o660)
        self.assertIn('групп',self.cli('check',A,ok=False))
        self.rules.chmod(0o600);self.cli('check',A)

    def test_race_after_job(self):
        from unittest.mock import patch
        from test_taskflow import run
        real = tf.run_job
        def changed(*args):
            outcome = real(*args)
            self.plan(timeout=4)
            return outcome
        with patch.object(tf,'run_job',changed),self.assertRaisesRegex(SystemExit,'изменён'):
            run(self.r,'check',A)
        self.plan();self.report();self.assertIn('check',self.review())

    def test_interruption_after_output_before_receipt(self):
        from unittest.mock import patch
        from test_taskflow import run
        self.cli('check',A);self.report()
        real = tf.atomic
        def stop(path,data,*args,**kwargs):
            if path.name=='latest' and not data.startswith(b'pending '):
                raise OSError('interrupted')
            return real(path,data,*args,**kwargs)
        with patch.object(tf,'atomic',stop),self.assertRaisesRegex(SystemExit,'interrupted'):
            run(self.r,'check',A)
        self.assertIn('check',self.review())
        self.cli('check',A);self.review(True)

    def test_change_branch_during_review(self):
        from unittest.mock import patch
        from test_taskflow import run
        self.cli('check',A);self.report();before=self.p.read_bytes()
        original=tf.validate_all
        def changed(cards):
            result=original(cards)
            if tf.status_of(cards[A])=='на проверке':
                self.git('switch','-q','-c','other')
            return result
        with patch.object(tf,'validate_all',changed), self.assertRaisesRegex(SystemExit,'check'):
            run(self.r,'review',A,'--pr',PR)
        self.assertEqual(self.p.read_bytes(),before)

    def test_external_program_input_is_bound(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            program=Path(d)/'probe.py';program.write_bytes(self.script.read_bytes())
            self.rules.write_text(self.rules.read_text().replace('verify.py',str(program)))
            self.cli('check',A);self.report();program.write_text('raise SystemExit(2)')
            self.assertIn('устарел',self.review())

    def test_no_accidental_gate_on_legacy_queue(self):
        self.config.write_text(self.config.read_text().replace('require_checks = true\n',''))
        self.commit();self.git('branch','-f','main','HEAD');self.rules.unlink()
        self.assertIn('taskflow-checks.toml',self.cli('check',A,ok=False))
        self.assertFalse(self.store.exists());self.report();self.review(True)

    def test_check_without_next_step_edit_in_commit(self):
        self.cli('check',A);self.report()
        self.p.write_text(self.p.read_text().replace('## Следующий шаг','## Следующий шаг\nПередать на проверку'))
        self.review(True)

    def test_replace_refs_disallowed(self):
        self.git('replace','HEAD','HEAD~1')
        self.assertIn('replace',self.cli('check',A,ok=False))
        self.assertFalse(list(self.store.glob('*/*.log')))

    def test_launch_error_is_recorded(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            exe=Path(d)/'invalid-executable';exe.write_text('not a binary');exe.chmod(0o700)
            self.rules.write_text(self.rules.read_text().replace(sys.executable,str(exe)))
            self.assertIn('launch',self.cli('check',A,ok=False))
            report,=self.store.glob('*/report.json')
            self.assertEqual(json.loads(report.read_text())['results']['ST1']['error'],'launch')
            self.report();self.assertIn('check',self.review())

    def test_timeout_after_closed_output(self):
        self.plan(timeout=1)
        self.script.write_text("import os,time\nprint('PASS report',flush=True)\nos.close(1); os.close(2); time.sleep(4)")
        self.commit();self.assertIn('timeout',self.cli('check',A,ok=False))
        self.report();self.assertIn('check',self.review())

    def test_equal_limit_and_hidden_changes(self):
        self.script.write_text("import sys\nsys.stdout.buffer.write(b'X'*(1048576-13)+b'\\nPASS report\\n')")
        self.commit();self.cli('check',A);self.report()
        self.assertEqual((self.record()/'ST1.log').stat().st_size,1048576)
        self.git('update-index','--assume-unchanged','verify.py')
        self.assertIn('флаги',self.review())
        self.git('update-index','--no-assume-unchanged','verify.py');self.review(True)

    def test_bad_card_on_retry_invalidates_earlier_success(self):
        self.cli('check',A);before=self.p.read_bytes()
        self.p.write_bytes(before.replace(b'ST1 ',b'ST0 '))
        self.assertIn('ST',self.cli('check',A,ok=False))
        self.p.write_bytes(before);self.report();self.assertIn('check',self.review())

    def test_linked_worktree_has_separate_authority(self):
        import tempfile
        self.cli('check',A);self.report();self.review(True)
        self.cli('accept',A,'MT1','--by','Owner')
        self.cli('reopen',A,'--reason','Новая версия')
        self.assertIn('checked_run: —',self.p.read_text())
        self.assertIn('[ ] MT1',self.p.read_text());self.commit()
        with tempfile.TemporaryDirectory() as d:
            repo=Path(d)/'linked'
            branch=self.git('branch','--show-current').strip()
            self.git('switch','--detach');self.git('worktree','add',str(repo),branch)
            self.assertIn('taskflow-checks.toml',self.cli('check',A,cwd=repo,ok=False))
            target=Path(self.git('-C',str(repo),'rev-parse','--absolute-git-dir').strip())
            self.assertNotEqual(target,self.rules.parent)
            (target/self.rules.name).write_bytes(self.rules.read_bytes())
            self.cli('check',A,cwd=repo)
            self.assertTrue((target/'taskflow-runs'/A/'latest').is_file())

    def test_process_failure_cannot_restore_previous_pass(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            flag=Path(d)/'fail'
            self.script.write_text("from pathlib import Path\nprint('PASS report')\nraise SystemExit(int(Path("+repr(str(flag))+").exists()))")
            self.commit();self.cli('check',A);self.report();flag.touch()
            self.assertIn('exit=1',self.cli('check',A,ok=False));flag.unlink()
            self.assertIn('check',self.review());self.cli('check',A);self.review(True)

    def test_real_parallel_attempts_are_serialized(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            outputs=list(pool.map(lambda _:self.cli('check',A),range(2)))
        self.assertTrue(all('exit=0' in msg for msg in outputs))
        self.assertEqual(len(list(self.store.glob('*/report.json'))),2)
        self.report();self.review(True);self.assertIn(self.record().name,self.p.read_text())

    def test_interruption_after_key_rotation(self):
        from unittest.mock import patch
        from test_taskflow import run
        self.cli('check',A);self.report();real=tf.atomic
        def stop(path,data,*args,**kwargs):
            if path.name=='latest' and data.startswith(b'pending '):
                raise OSError('stopped-before-pending')
            return real(path,data,*args,**kwargs)
        with patch.object(tf,'atomic',stop),self.assertRaisesRegex(SystemExit,'stopped-before-pending'):
            run(self.r,'check',A)
        self.assertIn('check',self.review())
        self.cli('check',A);self.review(True)

    def test_closed_pipe_never_reports_false_success(self):
        import os,subprocess
        read_fd,write_fd=os.pipe();os.close(read_fd)
        self.script.write_text('raise SystemExit(8)');self.commit()
        try:
            r=subprocess.run([sys.executable,'-I','-B',base.CLI,'check',A],cwd=self.r,
                             stdout=write_fd,stderr=subprocess.PIPE,timeout=10)
        finally:
            os.close(write_fd)
        self.assertNotEqual(r.returncode,0,'closed pipe falsely reported successful check')
        self.assertNotIn(b'Traceback',r.stderr)
        self.report();self.assertIn('check',self.review())
