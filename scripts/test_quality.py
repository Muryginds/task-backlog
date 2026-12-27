"""A3 uses real offline Git, disposable reviewer keys, and the CLI from this tree."""
import json
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
import test_checks as checks
from test_stable import A, PR, tf


class Quality(unittest.TestCase):
    cli = checks.Evidence.cli
    fill = checks.Evidence.fill
    commit = checks.Evidence.commit
    plan = checks.Evidence.plan
    report = checks.Evidence.report
    record = checks.Evidence.record
    review = checks.Evidence.review

    def setUp(self):
        checks.base.Stable.setUp(self)
        self.cli('init')
        self.config = self.r/tf.CONFIG
        self.config.write_text(self.config.read_text().replace('[workflow]', '[workflow]\nrequire_checks = true'))
        self.cli('new','--title','demo','--files','report.txt')
        self.fill()
        self.cli('ready',A)
        self.script = self.r/'verify.py'
        self.script.write_text("from pathlib import Path\nif Path('report.txt').read_text()!='ok':\n print('FAIL report.content');raise SystemExit(4)\nprint('PASS report')\n")
        self.product = self.r/'report.txt'
        self.product.write_text('broken')
        self.commit()
        self.base=self.git('rev-parse','HEAD')
        self.cli('take-next')
        self.product.write_text('ok')
        self.commit()
        self.rules = self.r/'.git/taskflow-checks.toml'
        self.store = self.r/'.git/taskflow-runs'/A
        self.plan()
        self.quality=self.r/'.git/taskflow-quality.toml'
        self.policy()

    def policy(self,extra='',critical=False,algorithm=False):
        self.quality.write_text(f'[tasks.T-01]\nbranch="main"\nbase="{self.base}"\n'
            f'critical={str(critical).lower()}\nalgorithm={str(algorithm).lower()}\n'+extra+
            '[tasks.T-01.regressions.ST1]\ncommand="unit"\ncovers=["report.txt"]\n'
            'path="report.txt"\nold="ok"\nnew="bad"\nexit=4\nfailure="FAIL report.content"\n')

    def reject(self,reason):
        before=self.p.read_bytes()
        msg=self.cli('check',A,ok=False)
        self.assertIn(reason,msg)
        self.assertEqual(self.p.read_bytes(),before)
        self.assertFalse(list(self.store.glob('*/*.log')))

    def test_out_of_scope_not_executed(self):
        (self.r/'report.txt.bak').write_text('extra');self.commit()
        self.reject('report.txt.bak')

    def test_empty_change_rejected(self):
        self.product.write_text('broken');self.commit();self.reject('diff')

    def test_wrong_failure_is_not_proof(self):
        self.quality.write_text(self.quality.read_text().replace('FAIL report.content','FAIL unrelated'))
        self.assertIn('control',self.cli('check',A,ok=False))
        self.report();self.assertIn('check',self.review())

    def test_missing_regression(self):
        self.quality.write_text(self.quality.read_text().split('[tasks.T-01.regressions')[0]);self.reject('regressions')

    def test_algorithm_needs_invariants(self):
        self.policy(algorithm=True);self.reject('invariant')

    def test_critical_needs_peer(self):
        self.policy(critical=True);self.reject('reviewer')

    def test_current_success_and_negative_control(self):
        self.cli('board');self.commit();self.cli('check',A)
        folder=self.record();self.assertTrue((folder/'ST1-control.log').is_file())
        self.assertEqual((folder/'ST1-control.log').read_text(),'FAIL report.content\n')
        self.assertEqual(self.product.read_text(),'ok')
        record=json.loads((folder/'report.json').read_text())
        self.assertEqual(record['results']['ST1-control']['exit'],4)
        self.assertEqual(record['inputs']['quality']['changed'],['report.txt'])
        self.report();self.review(True);self.assertIn('[ ] MT1',self.p.read_text())

    def test_base_cannot_be_widened_in_feature(self):
        self.p.write_text(self.p.read_text().replace('files: [report.txt]','files: [report.txt, other]'))
        (self.r/'other').touch();self.commit();self.reject('постановкой')

    def test_rename_checks_deleted_source(self):
        self.script.rename(self.r/'other.py');self.commit()
        self.reject('вне согласованных files')

    def test_board_header_not_exempt(self):
        self.cli('board');path=self.r/tf.README
        path.write_text('other instructions\n'+path.read_text());self.commit();self.reject('доска')

    def test_other_card_not_exempt(self):
        self.cli('new','--title','extra','--files','other');self.commit();self.reject('T-02.md')

    def test_base_moves_after_success(self):
        self.cli('check',A);self.report()
        self.git('branch','-f','main','HEAD');self.assertIn('base',self.review())

    def test_tracking_branch_disagrees(self):
        self.git('update-ref','refs/remotes/origin/main','HEAD');self.reject('base')

    def test_changed_criteria_cannot_pass(self):
        self.p.write_text(self.p.read_text().replace('вывод виден','вывод любой'));self.commit();self.reject('постановкой')

    def test_review_checks_quality_even_without_a2_flag(self):
        self.config.write_text(self.config.read_text().replace('require_checks = true','require_quality = true'))
        self.commit();self.git('branch','-f','main','HEAD');self.quality.unlink()
        self.config.write_text(self.config.read_text().replace('require_quality = true','require_quality = false'))
        self.commit();self.reject('taskflow-quality.toml');self.report();self.assertIn('check',self.review())

    def test_control_log_cannot_be_replaced(self):
        self.cli('check',A);self.report();folder=self.record()
        (folder/'ST1-control.log').write_bytes((folder/'ST1.log').read_bytes())
        self.assertIn('журнал',self.review())

    def test_control_must_change_one_literal_in_export(self):
        good=self.quality.read_text()
        for before,after in [('old="ok"','old="zzz"'),('new="bad"','new="ok"'),('exit=4','exit=true'),
                             ('path="report.txt"','path="../report.txt"'),('command="unit"','command="other"')]:
            with self.subTest(after=after):
                self.quality.write_text(good.replace(before,after));self.reject('quality')

    def test_control_cannot_pass_on_wrong_exit_or_success_line(self):
        good=self.quality.read_text()
        for change in (good.replace('exit=4','exit=1'),good.replace('new="bad"','new="ok "').replace('exit=4','exit=2')):
            self.quality.write_text(change);self.assertIn('control',self.cli('check',A,ok=False))
        self.assertEqual(self.product.read_text(),'ok')

    def test_expected_failure_marker_in_normal_log_is_ambiguous(self):
        self.rules.write_text(self.rules.read_text().replace('verify.py','driver.py'))
        (self.r/'driver.py').write_text("from pathlib import Path\nprint('FAIL report.content')\nif Path('report.txt').read_text()!='ok': raise SystemExit(4)\nprint('PASS report')")
        self.git('add','driver.py');self.git('commit','-qm','add driver')
        self.git('switch','main')
        self.git('checkout','@{-1}','--','driver.py');self.commit();self.base=self.git('rev-parse','HEAD')
        self.git('switch','-');self.git('merge','--no-edit','main');self.policy()
        self.assertIn('ambiguous',self.cli('check',A,ok=False))

    def key(self,name):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        private=Path(directory.name)/name
        sp.run(['/usr/bin/ssh-keygen','-q','-t','ed25519','-N','','-f',str(private)],check=True)
        return private,' '.join(private.with_suffix('.pub').read_text().split()[:2])

    def sign(self,key,namespace='taskflow-review-v1'):
        msg=self.record()/'approval.json'
        sig=msg.with_suffix('.json.sig');sig.unlink(missing_ok=True)
        sp.run(['/usr/bin/ssh-keygen','-Y','sign','-f',str(key),'-n',namespace,str(msg)],check=True,capture_output=True)
        return sig.read_bytes()

    def test_signed_review_only_for_exact_attempt(self):
        key,pub=self.key('peer');foreign,_=self.key('foreign')
        self.policy(f'reviewer="independent"\npublic_key="{pub}"\n',critical=True)
        self.cli('check',A);self.report();self.assertIn('подпись',self.review())
        self.sign(foreign);self.assertIn('подпись',self.review())
        self.sign(key,'wrong');self.assertIn('подпись',self.review())
        old=self.sign(key);self.cli('check',A)
        (self.record()/'approval.json.sig').write_bytes(old);self.assertIn('подпись',self.review())
        self.sign(key);self.review(True);self.assertIn(':independent:',self.p.read_text())
        self.assertIn('[ ] MT1',self.p.read_text());self.cli('validate')

    def test_owner_cannot_be_reviewer(self):
        self.p.write_text(self.p.read_text().replace('owner: Тест','owner: Author'));self.commit()
        _,pub=self.key('peer');self.policy(f'reviewer="author"\npublic_key="{pub}"\n',critical=True)
        self.reject('reviewer')

    def test_wrong_argv_is_not_invariant_check(self):
        self.policy('invariant="ST1"\n',algorithm=True);self.reject('invariant-check')

    def test_p1_cannot_opt_out(self):
        branch=self.git('branch','--show-current');self.git('switch','main')
        self.p.write_text(self.p.read_text().replace('priority: P2','priority: P1'));self.commit()
        self.base=self.git('rev-parse','HEAD');self.git('switch',branch);self.git('merge','--no-edit','main')
        self.policy(critical=False);self.reject('reviewer')

    def test_quality_mandatory_without_local_plan(self):
        self.quality.unlink()
        self.config.write_text(self.config.read_text().replace('require_checks = true','require_quality = true'))
        self.commit();self.reject('taskflow-quality.toml');self.report();self.assertIn('check',self.review())

    def test_control_survives_when_bad_value_ignored(self):
        self.rules.write_text(self.rules.read_text().replace('verify.py',str(self.script)))
        self.reject('аргумент')
        with tempfile.TemporaryDirectory() as d:
            probe=Path(d)/'constant.py';probe.write_text("print('PASS report')")
            self.plan();self.rules.write_text(self.rules.read_text().replace('verify.py',str(probe)))
            self.assertIn('control',self.cli('check',A,ok=False))
            self.report();self.assertIn('check',self.review())

    def test_mutation_must_hit_expected_assertion(self):
        self.plan();self.quality.write_text(self.quality.read_text().replace('exit=4','exit=1'))
        with tempfile.TemporaryDirectory() as d:
            driver=Path(d)/'driver.py'
            driver.write_text("from pathlib import Path\nif Path('report.txt').read_text()!='ok': import missing_module_for_check\nprint('PASS report')")
            self.rules.write_text(self.rules.read_text().replace('verify.py',str(driver)))
            self.assertIn('control',self.cli('check',A,ok=False))
            log,=self.store.glob('*/ST1-control.log')
            self.assertIn('ModuleNotFoundError',log.read_text())

    def test_review_without_approved_signature_after_retry(self):
        private,pub=self.key('qa');self.policy(f'reviewer="qa"\npublic_key="{pub}"\n',critical=True)
        self.cli('check',A);doc=self.record()/'approval.json';self.report()
        doc.write_text('{}');self.sign(private);self.assertIn('подпись',self.review())
        self.cli('check',A);self.sign(private);self.review(True)

    def test_old_quality_receipt_never_downgrades(self):
        self.cli('check',A);self.report();self.quality.unlink();self.assertIn('устарел',self.review())

    def test_covers_complete_and_exact(self):
        for path in ('report.txt.bak','missing'):
            self.policy();self.quality.write_text(self.quality.read_text().replace('covers=["report.txt"]',f'covers=["report.txt","{path}"]'))
            self.reject('covers')

    def test_control_failure_line_not_counted_as_success(self):
        self.assertEqual(tf.job_failure(dict(expect='pass',control=dict(exit=4,failure='fail')),b'pass\nfail\n',4),'control')
        self.assertEqual(tf.job_failure(dict(expect='pass',control=dict(exit=4,failure='fail')),b'fail\n',4),'')
