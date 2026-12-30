"""Regression and integration checks. Isolated local Git repositories only."""
import datetime
import os
import subprocess as sp
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from test_taskflow import git_repo, make, make_review, make_closed, run, taskflow as tf

A = 'T-01'
B = 'T-02'
PR = 'https://example.org/team/project/pull/42'
CLI = Path(tf.__file__).resolve()


class Stable(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='two agents ')
        self.addCleanup(tmp.cleanup)
        # Match the CLI's canonical root when TMPDIR goes through a symlink.
        # Otherwise path-based crash injections can miss the card write.
        self.r = Path(tmp.name).resolve(strict=True)
        self.git = git_repo(self.r)
        self.p = self.r / tf.CARDS / (A + '.md')

    def cli(self, *args, cwd=None, ok=True, script=CLI):
        p = sp.run([sys.executable, '-I', '-B', script, *args], cwd=cwd or self.r,
                   capture_output=True, text=True, timeout=20)
        out = p.stdout + p.stderr
        self.assertNotIn('Traceback', out)
        if ok is not None:
            self.assertEqual(p.returncode, 0 if ok else 1, out)
        if args[0] == "new" and cwd is None and (self.r/tf.CARDS/"planned/T-01.md").exists():
            self.p = self.r/tf.CARDS/"planned/T-01.md"
        return out

    def preview_card(self, status, marks='', arrow='→', link='AC1', evidence=True):
        def box(label):
            return '[x]' if label in marks else '[ ]'
        work = status == 'в работе'
        make(self.r, A, status=status, files='result', owner='test' if work else '—',
             branch='feat/test' if work else '—', ac=f'- {box("AC")} AC1 — результат',
             st=f'- {box("ST")} ST1 — [{link}] touch forbidden {arrow} результат',
             mt=f'- {box("MT")} MT1 — [AC1] проверить → видно — Operator, 25.12.2001',
             evid='ST1: проверено' if evidence else 'нет отчёта')
        self.p.write_text(self.p.read_text().replace('type:', 'format: 1\ntype:'))

    def snapshot_preview(self):
        return {p.relative_to(self.r): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.r.rglob('*') if p.is_file()}

    def test_preview_ready_grid(self):
        from itertools import product
        for status, marks, arrow, link in product(('черновик','уточняется'),
                ('','AC','ST','MT'), ('→','->'), ('AC1','AC2')):
            with self.subTest(case=(status, marks, arrow, link)):
                self.preview_card(status, marks, arrow, link)
                ok = not marks and arrow == '→' and link == 'AC1'
                self.assertEqual(run(self.r, 'validate')[0], 0)
                before = self.snapshot_preview()
                self.assertEqual(run(self.r, 'preview', 'ready', A)[0], int(not ok))
                self.assertEqual(before, self.snapshot_preview())
                self.assertEqual(run(self.r, 'ready', A)[0], int(not ok))

    def preview_repo(self):
        self.git('switch','-c','feat/test')
        (self.r/'result').write_text('v1')
        self.git('add','result')
        self.git('commit','-m','result')
        self.preview_card('в работе','ACST')

    def test_preview_review_grid(self):
        from itertools import product
        self.preview_repo()
        for ac, st, evidence, mt in product((False, True), repeat=4):
            with self.subTest(case=(ac, st, evidence, mt)):
                self.preview_card('в работе', 'AC'*ac+'ST'*st+'MT'*mt, evidence=evidence)
                before = self.snapshot_preview()
                code, text = run(self.r,'preview','review',A,'--pr',PR)
                ok = ac and st and evidence and not mt
                self.assertEqual(code, int(not ok), text)
                for missing, label in ((not ac,'AC1'),(not st,'ST1'),(not evidence,'доказательства'),(mt,'MT1')):
                    if missing:
                        self.assertIn(label,text)
                self.assertEqual(before,self.snapshot_preview())
                self.cli('review',A,'--pr',PR,ok=ok)

    def test_preview_snapshot(self):
        from unittest.mock import patch
        self.preview_repo()
        head = self.git('rev-parse','HEAD')
        before = self.snapshot_preview()
        with patch.object(tf,'seal',side_effect=AssertionError), patch.object(tf,'atomic',side_effect=AssertionError):
            self.assertIn(head,self.cli_preview())
        self.assertEqual(before,self.snapshot_preview())
        (self.r/'result').write_text('v2')
        self.cli('review',A,'--pr',PR,ok=False)
        self.git('commit','-am','v2')
        self.cli('review',A,'--pr',PR,'--expect-head',head,ok=False)
        self.assertIn('status: в работе',self.p.read_text())
        self.cli('review',A,'--pr',PR,'--expect-head',self.git('rev-parse','HEAD'))

    def cli_preview(self):
        code, text = run(self.r,'preview','review',A,'--pr',PR)
        self.assertEqual(code,0,text)
        return text

    def test_preview_race(self):
        from argparse import Namespace
        self.preview_repo()
        before = self.p.read_bytes()
        args = Namespace(cmd='review', id=A, pr=PR, expect_head=self.git('rev-parse','HEAD'))
        self.assertIn(args.expect_head, self.cli_preview())
        def change_work():
            (self.r/'result').write_text('v2')
        with self.assertRaisesRegex(tf.CardError, 'закоммитьте|измен'):
            tf.cmd_transition(self.r, args, verify_start=change_work)
        self.assertEqual(self.p.read_bytes(), before)

    def test_preview_missing_section(self):
        self.preview_repo()
        self.preview_card('в работе','MT')
        self.p.write_text(self.p.read_text().replace('## Доказательства','## Other'))
        before = self.snapshot_preview()
        text = self.cli('preview','review',A,ok=False)
        for token in ('Доказательства','AC1','ST1','MT1','--pr'):
            self.assertIn(token,text)
        self.assertEqual(before,self.snapshot_preview())

    def test_preview_pr_field(self):
        self.preview_repo()
        before = self.snapshot_preview()
        for suffix in ('\u200b','\x01'):
            args = ('review',A,'--pr',PR+suffix)
            self.assertIn('pr: нужна одна строка',self.cli(*args,ok=False))
            self.assertIn('pr: нужна одна строка',self.cli('preview',*args,ok=False))
        self.assertEqual(before,self.snapshot_preview())

    def test_preview_incomplete_st(self):
        self.preview_repo()
        self.p.write_text(self.p.read_text().replace('ST1 — [AC1] touch forbidden → результат',''))
        self.assertIn('ST',self.cli('preview','review',A,'--pr',PR,ok=False))

    def test_preview_unknown(self):
        from unittest.mock import patch
        self.preview_repo()
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks = true\n[workflow]\nrequire_checks = true\n')
        self.preview_card('в работе','ST')
        before = self.snapshot_preview()
        with patch.object(tf,'Ledger',side_effect=AssertionError), patch.object(tf,'checked_run',side_effect=AssertionError):
            text = self.cli('preview','review',A,ok=False)
            for token in ('AC1','--pr','не проверено','бронь','check'):
                self.assertIn(token,text)
        self.assertEqual(before,self.snapshot_preview())

    def test_kit_version_matches_both_languages(self):
        import re
        root = CLI.parents[1]
        version = self.cli('--version').strip()
        self.assertRegex(version, r'^taskflow [0-9]+\.[0-9]+\.[0-9]+(?:-[\w.-]+)?$')
        for suffix in ('.md', '.ru.md'):
            with self.subTest(suffix=suffix):
                front = (root / ('SKILL' + suffix)).read_text(encoding='utf-8').split('---\n', 2)[1]
                self.assertEqual(re.findall(r'^version: (\S+)$', front, re.M), [version.split()[1]])
                log = (root / ('CHANGELOG' + suffix)).read_text(encoding='utf-8')
                self.assertEqual(re.search(r'^## (\d\S*)', log, re.M)[1], version.split()[1])

    def test_smoke_vendored_backlog(self):
        self.cli('init', '--vendor')
        vendor = self.r / tf.VENDOR
        self.assertEqual(vendor.read_bytes(), CLI.read_bytes())
        self.cli('new', '--title', 'Export CSV', '--files', 'report.csv', script=vendor)
        self.assertIn('Цель', self.cli('ready', A, script=vendor, ok=False))
        self.fill()
        self.cli('ready', A, script=vendor)
        self.assertIn('status: готова', self.p.read_text())
        self.cli('validate', script=vendor)
        self.cli('board', script=vendor)
        board = (self.r / tf.README).read_bytes()
        self.assertIn('T-01 | Export CSV', board.decode())
        self.cli('board', script=vendor)
        self.assertEqual((self.r / tf.README).read_bytes(), board)

    def test_existing_path_cannot_be_overwritten(self):
        make(self.r, A)
        self.p.write_text(self.p.read_text().replace('id: T-01', 'id: U-01'))
        saved = self.p.read_bytes()
        self.cli('new', '--title', 'other', ok=False)
        self.assertEqual(saved, self.p.read_bytes())

    def test_board_markers_in_title_and_reason_are_inert(self):
        self.cli('init')
        self.cli('new','--title','Поддержать '+tf.BOARD_END)
        self.cli('board')
        self.cli('board')
        self.cli('cancel',A,'--reason','Тест отмены')
        self.cli('board')
        doc=(self.r/tf.README).read_text()
        for marker in (tf.BOARD_START,tf.BOARD_END):
            self.assertEqual(doc.count(marker),1)

    def test_no_prechecked_ready_and_no_reserved_targets(self):
        self.cli('init')
        self.cli('new','--title','ready','--files','a')
        self.fill()
        good=self.p.read_text()
        for wrong in (good.replace('[ ] ST1','[x] ST1'),good.replace('[a]','[docs/backlog/README.md]')):
            self.assertNotEqual(wrong,good)
            self.p.write_text(wrong)
            self.cli('ready',A,ok=False)
        self.p.write_text(good)
        self.cli('ready',A)

    def test_denial_preserves_bytes_and_inode(self):
        make_review(self.r, A)
        old = bytes.fromhex('efbbbf') + self.p.read_bytes().replace(b'\n', b'\r\n')
        self.p.write_bytes(old)
        inode = self.p.stat().st_ino
        self.cli('close', A, ok=False)
        self.assertEqual(old, self.p.read_bytes())
        self.assertEqual(inode, self.p.stat().st_ino)

    def test_concurrent_new_and_take(self):
        self.cli('init')
        self.git('switch','-qc','feat/T-01-demo')
        def together(commands):
            sync = Barrier(len(commands), timeout=10)
            def invoke(args):
                sync.wait()
                return sp.run([sys.executable, CLI, *args], cwd=self.r, capture_output=True, timeout=15).returncode
            with ThreadPoolExecutor(len(commands)) as pool:
                return sorted(pool.map(invoke, commands))
        self.assertEqual(together([['new','--title',str(i)] for i in range(6)]), [0]*6)
        self.assertEqual(len(tf.load_cards(self.r)), 6)
        make(self.r,A)
        self.assertEqual(together([['take',A,'--owner',n] for n in ('alpha','beta')]), [0,1])

    def test_id_100_and_literal_braces(self):
        make(self.r,'T-99')
        self.cli('new','--title','fix {{priority}}')
        self.assertIn('title: fix {{priority}}', (self.r/tf.CARDS/'planned/T-100.md').read_text())
    def test_init_preview_preserves_config_and_vendor(self):
        sub = self.r/'nested'
        sub.mkdir()
        self.assertIn('taskflow.py',self.cli('init','--dry-run','--vendor',cwd=sub))
        self.assertFalse((self.r/'docs').exists())
        self.git('config','core.hooksPath','custom')
        self.assertIn('hooksPath', self.cli('init','--vendor','--hooks',ok=False))
        self.assertFalse((self.r/'docs').exists())
        self.assertEqual(self.git('config','core.hooksPath'),'custom')
        self.cli('init','--vendor',cwd=sub)
        v = self.r/tf.VENDOR
        self.cli('init','--vendor',script=v)
        v.write_bytes(v.read_bytes()+b'# custom')
        orig = v.stat().st_mtime_ns
        self.cli('init','--vendor')
        self.assertEqual(v.stat().st_mtime_ns,orig)
        self.assertIn('измен',self.cli('upgrade',ok=False))
        self.assertTrue(v.read_bytes().endswith(b'# custom'))

    def test_hook_index_matrix(self):
        self.cli('init','--vendor','--hooks')
        self.git('add','.')
        self.git('commit','-qm','scaffold')
        for idx,work in [('P9','P9'), ('P1','P1'), ('P9','P2'), ('P3','P9')]:
            with self.subTest(index=idx, work=work):
                make(self.r,A,priority=idx)
                self.git('add','.')
                make(self.r,A,priority=work)
                res=sp.run(['git','commit','-qm','matrix'],cwd=self.r,capture_output=True,text=True)
                self.assertEqual(res.returncode, int(idx=='P9'),res.stderr)
                if idx=='P9':
                    self.assertIn('P9',res.stderr+res.stdout)
                else:
                    self.assertIn('priority: '+idx,self.git('show','HEAD:'+self.p.relative_to(self.r).as_posix()))
                self.assertIn('priority: '+work,self.p.read_text())
    def test_draft_is_not_a_queue_failure_and_requires_links(self):
        self.cli('init')
        self.cli('new','--title','draft')
        make(self.r,B)
        self.assertIn('status: черновик',self.p.read_text())
        self.assertIn(B, self.cli('next'))
        self.cli('board')
        self.assertIn('Черновик', (self.r/tf.README).read_text())
        self.assertIn('Цель',self.cli('ready',A,ok=False))
        self.fill()
        full = self.p.read_text()
        for bad in [full.replace('[AC1]', '[AC3]'), full.replace('[AC1]', ''),
                    full.replace('AC1 — вывод виден','AC1 — <!-- пусто -->'),
                    full.replace('ST1 —', 'ST1 — x\n- [ ] ST1 —')]:
            self.p.write_text(bad)
            self.cli('ready',A,ok=False)
        self.p.write_text(full)
        self.assertIn('files',self.cli('ready',A,ok=False))
        self.p.write_text(full.replace('files: []','files: [report.txt]'))
        self.cli('ready',A)
        self.assertIn('status: готова',self.p.read_text())

    def fill(self):
        data = self.p.read_text().replace('\n—\n', '\nПолучить отчёт\n',1)
        data = data.replace('AC1 —\n','AC1 — вывод виден\n').replace('- [ ] AC2 —\n','')
        data = data.replace('ST1 —\n','ST1 — [AC1] test → ok\n').replace('- [ ] ST2 —\n','')
        self.p.write_text(data.replace('MT1 —\n','MT1 — [AC1] экран → виден\n'))

    def test_invalid_approval_never_passes(self):
        for mt in ['- [x] MT1 — экран — Владелец, 31.02.2001', '- [x] MT1 — экран 25.12.2001',
                   '- [x] MT1 — экран — Владелец, 01.01.2999', '- Не требуются: —',
                   '- Не требуются: <!-- пусто -->']:
            with self.subTest(mt=mt):
                make_closed(self.r,A,mt=mt)
                self.assertEqual(run(self.r,'validate')[0],1)
        make_closed(self.r,A,pr='not-a-link')
        self.assertEqual(run(self.r,'validate')[0],1)
        make_closed(self.r,A)
        self.assertEqual(run(self.r,'validate')[0],0)

    def test_paths_and_next_match_take(self):
        self.git('switch','-qc','feat/T-02-b')
        make(self.r,A,files='src/lib.py',status='в работе',owner='A',branch='feat/T-01-a')
        make(self.r,B,files='src/./lib.py')
        out = self.cli('next')
        self.assertNotIn(B,out.split('ВЗЯТО:')[0])
        self.assertIn('src/lib.py',out)
        self.cli('take',B,ok=False)
        make(self.r,B,files='src/other/../lib.py')
        self.cli('validate',ok=False)
        make(self.r,B,files='src/other.py')
        self.cli('take',B)
    def commit(self):
        self.git('add','.')
        self.git('commit','-qm','fixture')

    def review(self, manual=True):
        self.cli('init','--vendor','--hooks')
        self.cli('new','--title','report','--files','report.txt')
        self.fill()
        if not manual:
            self.p.write_text(self.p.read_text().replace('- [ ] MT1 — [AC1] экран → виден','- Не требуются: только CLI'))
        self.cli('ready',A)
        self.commit()
        self.git('switch','-qc','feat/T-01-demo')
        self.cli('take',A)
        (self.r/'report.txt').write_text('ok')
        self.commit()
        self.p.write_text(self.p.read_text().replace('[ ] AC1','[x] AC1').replace('[ ] ST1','[x] ST1')
                          .replace('## Доказательства','## Доказательства\n\nST1: test: ok'))
        self.cli('review',A,'--pr',PR)

    def test_diagnostics_accept(self):
        self.review()
        self.commit()
        original = self.p.read_bytes()
        self.git('switch','-qc','other')
        text = self.cli('accept',A,'MT1','--by','QA',ok=False)
        for part in ('ветку задачи','git branch --show-current','handoff T-01'):
            self.assertIn(part,text)
        self.assertNotIn('--by',text)
        self.assertEqual(self.git('branch','--show-current'),'other')
        self.assertEqual(self.p.read_bytes(),original)
        self.git('switch','-q','feat/T-01-demo')
        for name in ('QA, 01.01.2001','QA — team','\n','!!!'):
            text = self.cli('accept',A,'MT1','--by',name,ok=False)
            for part in ('--by','запят','длинного тире','дат','pending'):
                self.assertIn(part,text)
            self.assertEqual(self.p.read_bytes(),original)
        for ids in ((),('MT1','MT1'),('MT2',)):
            self.assertIn('pending',self.cli('accept',A,*ids,'--by','QA-1',ok=False))
            self.assertEqual(self.p.read_bytes(),original)
        self.cli('accept',A,'MT1','--by','QA-1')
        self.assertIn('accepted_by: QA-1, ',self.p.read_text())

    def test_diagnostics_base(self):
        self.cli('init')
        self.commit()
        base = self.git('rev-parse','HEAD')
        self.git('update-ref','refs/remotes/origin/main',base)
        self.git('switch','-qc','sibling')
        self.git('commit','--allow-empty','-qm','side')
        side = self.git('rev-parse','HEAD')
        self.git('switch','-q','main')
        self.git('commit','--allow-empty','-qm','next')
        for value in ('HEAD','main','origin/main',base[:10],side,'0'*40):
            text = self.cli('validate','--base',value,ok=False)
            for part in ('полный SHA','git rev-parse --verify','git merge-base --is-ancestor','validate --base'):
                self.assertIn(part,text)
        self.assertEqual(self.cli('validate','--base',base),self.cli('validate'))
        self.cli('new','--title','draft')
        self.assertIn('чистую очередь',self.cli('validate','--base',base,ok=False))

    def test_diagnostics_views(self):
        self.cli('init')
        for view in ('pending','resume'):
            for args,code in (([view,'--help'],0),(['--root',str(self.r),view,A],2)):
                p = sp.run([sys.executable,'-IB',CLI,*args],cwd=self.r,capture_output=True,text=True,timeout=20)
                self.assertEqual(p.returncode,code)
                for token in (view,'без ID','handoff ID','show ID'):
                    self.assertIn(token,p.stdout+p.stderr)
            self.cli(view)
            self.assertEqual(self.cli(view,A,'--help'),self.cli(view,'--help'))
            self.assertIn('без ID',self.cli(view,'--',ok=None))
        self.assertIn('a.py,b.py',self.cli('new','--help'))
        self.cli('new','--title','pair','--files','a.py,b.py')
        self.assertEqual(tf.files_of(tf.load_cards(self.r)[A]),['a.py','b.py'])
        for doc in ('USAGE.md','USAGE.ru.md'):
            text = (CLI.parents[1]/doc).read_text()
            for part in ('git merge-base --is-ancestor','handoff ID','show ID','--files \'a.py,b.py\''):
                self.assertIn(part,text)

    def test_accept_and_integrate(self):
        self.review()
        self.cli('close',A,ok=False)
        self.cli('accept',A,'MT1','--by','Owner')
        self.assertIn('status: принята',self.p.read_text())
        self.assertIn('основн',self.cli('close',A,ok=False))
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        self.cli('close',A)
        self.assertFalse(self.p.exists())
        archived = self.r/tf.CARDS/'completed'/tf.today()[:7]/self.p.name
        self.assertIn('status: закрыта',archived.read_text())
        self.assertRegex(archived.read_text(),r'(?m)^closed_at: '+tf.today()+r'T\d{2}:\d{2}:\d{2}Z$')
        self.cli('validate')
        self.commit()
        self.cli('reopen',A,'--reason','more work')
        self.assertIn('closed_at: —',(self.r/tf.CARDS/'planned'/self.p.name).read_text())

    def test_changed_criteria_and_build(self):
        self.review()
        before=self.p.read_bytes()
        self.p.write_text(self.p.read_text().replace('вывод виден','вывод иной'))
        self.cli('accept',A,'MT1','--by','QA',ok=False)
        self.p.write_bytes(before)
        self.commit()  # checkpoint the valid review before a separate change to the result
        (self.r/'report.txt').write_text('changed')
        self.cli('accept',A,'MT1','--by','QA',ok=False)
        self.commit()
        self.cli('accept',A,'MT1','--by','QA',ok=False)
        self.cli('reopen',A,'--reason','регрессия')
        self.assertIn('test: ok',self.p.read_text())
        self.assertNotIn('- [x]',self.p.read_text().split('## История')[0])
        self.cli('review',A,'--pr',PR,ok=False)

    def test_auto_checks_still_require_explicit_accept(self):
        self.review(False)
        self.cli('accept',A,'--by','QA')
        self.assertIn('status: принята',self.p.read_text())
        self.cli('reopen',A,'--reason','ещё раз')
        self.assertIn('status: в работе',self.p.read_text())
        self.cli('review',A,'--pr',PR,ok=False)
    def test_partial_decisions_and_handoff(self):
        self.cli('init')
        tpl=self.r/tf.TEMPLATE
        tpl.write_text(tpl.read_text().replace('- [ ] MT1 —','- [ ] MT2 — [AC1] ещё → ок\n- [ ] MT1 —'))
        self.review()
        self.cli('accept',A,'MT1','--by','One')
        self.assertIn('status: на проверке',self.p.read_text())
        pending=self.cli('pending')
        self.assertIn('MT2',pending)
        self.assertNotIn('MT1',pending)
        self.assertIn('MT2',self.cli('resume'))
        self.assertIn('MT2',self.cli('handoff',A))
        self.assertIn('test: ok',self.cli('show',A))
        self.cli('accept',A,'MT1','--by','One',ok=False)
        self.cli('accept',A,'MT2','--by','Two')
        self.commit()
        self.assertIn('fixture',self.cli('history',A))
        self.assertIn('принята',self.cli('resume'))
        self.assertNotIn('MT2',self.cli('pending'))
        self.cli('doctor')

    def test_policy_defaults_and_wrong_branch(self):
        self.cli('init')
        cfg=self.r/'docs/backlog/config.toml'
        cfg.write_text('[project]\nprefix="QA"\ndefault_priority="P1"\nbase_branch="integration"\n[workflow]\nrequire_pr=false\n')
        self.cli('new','--title','project')
        self.assertIn('priority: P1',(self.r/tf.CARDS/'planned/QA-01.md').read_text())
        self.git('switch','-qc','integration')
        make(self.r,A)
        make(self.r,B,deps=A)
        self.cli('take',A,'--branch','feat/imaginary',ok=False)
        self.cli('take',A,ok=False)
        self.assertIn(B,self.cli('blocked'))
        self.assertIn(B,self.cli('cancel',A,'--reason','duplicate',ok=False))
        cfg.write_text('[workflow]\nrequire_pr="no"')
        self.cli('doctor',ok=False)

    def test_remote_claims_two_clones(self):
        self.cli('init')
        make(self.r,A,files='app/./code')
        make(self.r,B,files='app')
        make(self.r,'T-03',files='docs/manual')
        (self.r/'docs/backlog/config.toml').write_text('[execution]\nparallel_tasks=true\n')
        self.commit()
        with tempfile.TemporaryDirectory() as d:
            remote=Path(d)/'origin.git'
            other=Path(d)/'other'
            self.git('clone','-q','--bare','.',str(remote))
            self.git('remote','add','origin',str(remote))
            self.git('clone','-q',str(remote),str(other))
            for i,repo in enumerate([self.r,other]):
                for cmd in [('config','user.name','User'+str(i)),('config','user.email','qa@example.invalid'),
                            ('switch','-qc','feat/T-01-demo')]:
                    sp.run(['git',*cmd],cwd=repo,check=True)
            self.assertIn('--publish',self.cli('take',A,ok=False))
            barrier=Barrier(2,timeout=10)
            def take(root):
                barrier.wait()
                return sp.run([sys.executable,CLI,'take',A,'--publish'],cwd=root,capture_output=True,text=True,timeout=20)
            with ThreadPoolExecutor(2) as pool:
                resp=list(pool.map(take,[self.r,other]))
            self.assertEqual(sorted(x.returncode for x in resp),[0,1],resp)
            winner,loser=([self.r,other] if resp[0].returncode==0 else [other,self.r])
            self.assertIn('в работе',(winner/tf.CARDS/'T-01.md').read_text())
            self.assertIn('свободна',(loser/tf.CARDS/'T-01.md').read_text())
            info=self.cli('blocked',cwd=loser)
            for item in (A,B,'User','origin'):
                self.assertIn(item,info)
            self.cli('take',A,'--publish',cwd=loser,ok=False)
            self.cli('take',B,'--publish',cwd=loser,ok=False)
            self.cli('unreserve',A,'--publish',cwd=loser,ok=False)
            sp.run(['git','switch','-qc','feat/T-03-docs'],cwd=loser,check=True)
            self.cli('take','T-03','--publish',cwd=loser)
            self.cli('unreserve',A,'--publish',cwd=winner,ok=False)
            self.cli('release',A,cwd=winner)
            self.cli('unreserve',A,'--publish',cwd=winner)
            self.cli('take',B,'--publish',cwd=winner)
            remote.rename(Path(d)/'offline')
            self.cli('next',cwd=loser,ok=False)
            self.cli('validate',cwd=loser)
    def test_interrupted_reserve_is_recoverable(self):
        from unittest.mock import patch
        self.cli('init')
        make(self.r,A,files='app')
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n')
        self.commit()
        with tempfile.TemporaryDirectory() as d:
            remote=Path(d)/'origin.git'
            self.git('clone','-q','--bare','.',str(remote))
            self.git('remote','add','origin',str(remote))
            self.git('switch','-qc','feat/T-01-demo')
            orig=tf.atomic
            def fail(path,*args,**kwargs):
                if path == self.p:
                    raise OSError('injected')
                return orig(path,*args,**kwargs)
            with patch.object(tf,'atomic',side_effect=fail),self.assertRaisesRegex(SystemExit,'injected'):
                run(self.r,'take',A,'--publish')
            before=self.git('ls-remote','origin',tf.LEDGER)
            self.assertTrue(before)
            self.assertIn('свободна',self.p.read_text())
            free=self.p.read_text()
            self.p.write_text(free.replace('priority: P2','priority: P1'))
            self.assertIn('брон',self.cli('unreserve',A,'--publish',ok=False))
            self.assertEqual(self.git('ls-remote','origin',tf.LEDGER),before)
            self.p.write_text(free)
            cycle=tf.Ledger(self.r,tf.load_cards(self.r)).claims[A]['cycle']
            self.assertEqual(uuid.UUID(cycle).version,4)
            self.cli('take',A,'--publish')
            self.assertEqual(self.git('ls-remote','origin',tf.LEDGER),before)
            self.assertEqual(tf.meta_of(tf.read_card(self.p))['cycle'],cycle)
            self.commit()
            self.git('switch','-q','main')
            self.cli('unreserve',A,'--publish',ok=False)
            self.git('switch','-q','feat/T-01-demo')
            self.p.write_text(self.p.read_text().replace('files: [app]','files: [other]'))
            self.assertIn('брон',self.cli('review',A,'--pr',PR,ok=False))

    def test_shared_queue_from_setup_to_downstream(self):
        """Two independent clones, concurrent work and a third dependent card."""
        self.cli('init','--vendor','--hooks')
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n[workflow]\nrequire_pr=false\n')
        for title, files, dep in [('count','count.txt',''),('report','report.txt',A),('help','help.txt','')]:
            self.cli('new','--title',title,'--files',files,'--depends',dep)
            cid = sorted(p.stem for p in (self.r/tf.CARDS/'planned').glob('T-*.md'))[-1]
            path = self.r/tf.CARDS/'planned'/(cid+'.md')
            data = path.read_text().replace('\n—\n','\nПроверить '+title+'\n',1)
            data = data.replace('AC1 —\n', 'AC1 — есть '+files+'\n').replace('- [ ] AC2 —\n','')
            data = data.replace('ST1 —\n','ST1 — [AC1] test -s '+files+' → 0\n').replace('- [ ] ST2 —\n','')
            path.write_text(data.replace('- [ ] MT1 —','- Не требуются: только текст'))
            self.cli('ready',cid)
        self.commit()
        with tempfile.TemporaryDirectory() as d:
            remote=Path(d)/'origin.git'
            other=Path(d)/'other'
            self.git('clone','-q','--bare','.',str(remote))
            self.git('remote','add','origin',str(remote))
            self.git('clone','-q',str(remote),str(other))
            def git(repo,*args):
                return sp.run(['git',*args],cwd=repo,check=True,capture_output=True,text=True).stdout.strip()
            git(other,'config','user.name','User2')
            git(other,'config','user.email','qa@example.invalid')
            git(other,'config','core.hooksPath','.githooks')
            def start(repo,cid):
                git(repo,'switch','-qc',f'feat/{cid}-job')
                self.assertIn('board',self.cli('take',cid,'--publish',cwd=repo))
                if cid == A:
                    self.assertIn('занята текущая ветка', self.cli('blocked',cwd=repo))
            def finish(repo,cid,file):
                def transition(*args):
                    if cid == A:
                        # Change only the claim, leaving the sealed card and base intact.
                        ledger=tf.Ledger(repo,tf.load_cards(repo))
                        cycle=ledger.claims[cid]['cycle']
                        ledger.claims[cid]['cycle']=uuid.uuid4().hex
                        ledger.publish()
                        self.assertIn('брон',self.cli(*args,cwd=repo,ok=False))
                        ledger=tf.Ledger(repo,tf.load_cards(repo))
                        ledger.claims[cid]['cycle']=cycle
                        ledger.publish()
                    self.cli(*args,cwd=repo)
                branch=f'feat/{cid}-job'
                target=repo/file
                target.write_text(cid+'\n')
                git(repo,'add',file)
                git(repo,'commit','-qm','result')
                self.assertGreater(target.stat().st_size,0)
                card=repo/tf.CARDS/'planned'/(cid+'.md')
                text=card.read_text().replace('- [ ]','- [x]').replace('## Доказательства','## Доказательства\nST1: не пуст')
                card.write_text(text)
                transition('review',cid)
                transition('accept',cid,'--by','Fixture')
                git(repo,'add',str(card))
                git(repo,'commit','-qm','accept')
                git(repo,'switch','-q','main')
                git(repo,'pull','-q','--ff-only','origin','main')
                git(repo,'merge','--no-edit',branch)
                git(repo,'push','-q','origin','main')
                transition('close',cid)
                git(repo,'add','-A','--',str(tf.CARDS))
                git(repo,'commit','-qm','close')
                self.cli('unreserve',cid,'--publish',cwd=repo,ok=False)
                git(repo,'push','-q','origin','main')
                transition('unreserve',cid,'--publish')
            start(self.r,A)
            self.assertIn('T-03',self.cli('next',cwd=other).split('ВЗЯТО:')[0])
            start(other,'T-03')
            finish(self.r,A,'count.txt')
            self.assertIn(B,self.cli('blocked',cwd=other))
            finish(other,'T-03','help.txt')
            self.assertIn(B,self.cli('next',cwd=other).split('ВЗЯТО:')[0])
            start(other,B)
            finish(other,B,'report.txt')
            self.git('pull','-q','--ff-only','origin','main')
            self.assertIn('закрыта 3',self.cli('board'))
            self.assertEqual(self.cli('pending').strip(),'')
            self.assertEqual(tf.Ledger(self.r,tf.load_cards(self.r)).claims,{})

    def test_release_after_merge_and_retake(self):
        self.cli('init')
        make(self.r,A,files='app')
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n')
        self.commit()
        with tempfile.TemporaryDirectory() as d:
            remote=Path(d)/'origin.git'
            self.git('clone','-q','--bare','.',str(remote))
            self.git('remote','add','origin',str(remote))
            self.git('switch','-qc','feat/T-01-demo')
            self.cli('take',A,'--publish')
            self.cli('release',A,'--reason','передача')
            self.commit()
            self.git('switch','-q','main')
            self.git('merge','--ff-only','feat/T-01-demo')
            self.git('push','origin','main')
            self.cli('unreserve',A,'--publish')
            self.git('switch','-qc','feat/T-01-next')
            self.cli('take',A,'--publish')
            second=tf.meta_of(tf.read_card(self.p))
            self.commit()
            self.git('switch','-q','main')
            self.cli('unreserve',A,'--publish',ok=False)
            before=self.git('ls-remote','origin',tf.LEDGER)
            self.p.write_text(self.p.read_text().replace('priority: P2','priority: P1'))
            self.commit()
            self.git('push','origin','main')
            self.assertIn('брон',self.cli('unreserve',A,'--publish',ok=False))
            self.assertEqual(self.git('ls-remote','origin',tf.LEDGER),before)
            self.assertNotEqual(tf.meta_of(tf.read_card(self.p))['cycle'],second['cycle'])

    def test_result_inside_backlog(self):
        self.cli('init','--vendor')
        make(self.r,A,status='в работе',owner='A',branch='feat/T-01-demo',files=str(tf.VENDOR),
             ac='- [x] AC1 — OK',st='- [x] ST1 — test → ok',mt='- Не требуются: CLI',evid='CLI ok')
        self.git('switch','-qc','feat/T-01-demo')
        self.commit()
        self.cli('review',A,'--pr',PR)
        v=self.r/tf.VENDOR
        v.write_bytes(v.read_bytes()+b'# change\n')
        self.cli('accept',A,'--by','QA',ok=False)
        self.commit()
        self.cli('accept',A,'--by','QA',ok=False)

    def test_staged_close_not_worktree(self):
        self.review(False)
        self.cli('accept',A,'--by','QA')
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        self.cli('close',A)
        target=self.r/'report.txt'
        target.write_text('v2')
        self.git('add','.')
        target.write_text('ok')
        result=sp.run(['git','commit','-qm','wrong result'],cwd=self.r,capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('revision',result.stderr)
        self.git('add','report.txt')
        target.write_text('v3')
        self.git('commit','-qm','correct staged result')
        self.assertEqual(self.git('show','HEAD:report.txt').strip(),'ok')
        self.commit()  # closed history cannot freeze the source forever

    def test_dependency_waits_for_close_on_base(self):
        self.review(False)
        self.cli('accept',A,'--by','owner')
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        self.git('switch','-qc','close/report')
        self.cli('close',A)
        make(self.r,B,deps=A,files='independent.txt')
        self.assertIn(B,self.cli('blocked'))
        self.cli('take',B,ok=False)
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','close/report')
        self.git('switch','-qc','feat/T-02-b')
        self.cli('take',B)

    def test_no_pr_and_recheck_after_integration(self):
        self.cli('init')
        (self.r/tf.CONFIG).write_text('[workflow]\nrequire_pr=false\n')
        make(self.r,A,files='a',status='в работе',owner='A',branch='feat/T-01-demo',
             ac='- [x] AC1 — OK', st='- [x] ST1 — test → ok',mt='- Не требуются: CLI',evid='CLI ok')
        self.git('switch','-qc','feat/T-01-demo')
        (self.r/'a').write_text('v1')
        self.commit()
        self.cli('review',A)
        self.cli('accept',A,'--by','QA')
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        (self.r/'a').write_text('v2')
        self.commit()
        self.cli('close',A,ok=False)

    def test_malformed_date_and_symlink(self):
        make_closed(self.r,A,closed='20011225')
        self.cli('validate',ok=False)
        make(self.r,A,created='2099-12-01')
        self.cli('validate',ok=False)
        self.p.unlink()
        outside=self.r/'protected'
        outside.write_text('safe')
        self.p.symlink_to(outside)
        self.cli('new','--title','attempt',ok=False)
        self.assertEqual(outside.read_text(),'safe')
    def test_missing_vendor_cannot_silence_hook(self):
        self.cli('init','--vendor','--hooks')
        self.commit()
        make(self.r,A,priority='P9')
        self.git('add','.')
        (self.r/tf.VENDOR).write_text('# unrelated script')
        result=sp.run(['git','commit','-qm','bad index'],cwd=self.r,capture_output=True)
        self.assertNotEqual(result.returncode,0)

    def test_blank_uncommitted_work_is_not_the_verified_result(self):
        self.cli('init')
        make(self.r,A,status='в работе',owner='A',branch='feat/T-01-demo',files='src',
             ac='- [x] AC1 — OK', st='- [x] ST1 — test → ok',mt='- Не требуются: CLI',evid='CLI ok')
        self.git('switch','-qc','feat/T-01-demo')
        self.commit()
        self.cli('review',A,'--pr',PR)
        self.cli('accept',A,'--by','QA')
        self.commit()
        self.git('switch','-q','main')
        self.git('merge','--ff-only','feat/T-01-demo')
        self.cli('close',A)
        self.cli('reopen',A)
        self.assertIn('status: готова',(self.r/tf.CARDS/'planned/T-01.md').read_text())

    def test_nested_root_and_default_hooks_are_preserved(self):
        nested=self.r/'nested'
        (nested/tf.CARDS).mkdir(parents=True)
        hook=self.r/'.git/hooks/pre-commit'
        hook.write_text('#!/bin/sh\nexit 0\n')
        hook.chmod(0o755)
        self.cli('init','--vendor','--hooks',cwd=nested,ok=False)
        self.assertFalse((self.r/tf.README).exists())
        self.cli('init',cwd=nested)
        self.assertTrue((self.r/tf.README).exists())
        self.assertFalse((nested/tf.README).exists())

    def test_parallel_mode_rejects_untrusted_config(self):
        self.cli('init')
        make(self.r,A)
        self.commit()
        self.git('switch','-qc','feat/T-01-demo')
        (self.r/tf.CONFIG).write_text('[execution]\nparallel_tasks=true\n')
        self.cli('take',A,ok=False)
        self.cli('take',A,'--publish',ok=False)

    def test_cli_upgrade_is_explicit(self):
        self.cli('init','--vendor')
        v,stamp=self.r/tf.VENDOR,self.r/tf.STAMP
        old=b'# prior version'
        v.write_bytes(old)
        stamp.write_text(tf.digest(old))
        self.cli('upgrade','--dry-run')
        self.assertEqual(v.read_bytes(),old)
        self.cli('upgrade')
        self.assertEqual(v.read_bytes(),CLI.read_bytes())
        self.cli('doctor')