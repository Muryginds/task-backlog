"""Import gates use only throwaway Git repositories and approved test data."""
import json
from pathlib import Path
import subprocess as sp
import sys
import unittest
import test_stable as base
from test_stable import A,B,tf
from test_taskflow import make


class Migration(unittest.TestCase):
    setUp = base.Stable.setUp
    cli = base.Stable.cli
    commit = base.Stable.commit
    fill = base.Stable.fill

    def gate(self,*args,ok=True):
        proc = sp.run([sys.executable,'-I','-B',Path(__file__).with_name('migration.py'),*args],
                      cwd=self.r,text=True,capture_output=True,timeout=25)
        self.assertEqual(proc.returncode,0 if ok else 1,proc.stdout+proc.stderr)
        self.assertNotIn('Traceback',proc.stderr)
        return proc.stdout+proc.stderr

    def test_import_contract(self):
        self.cli('init');self.cli('new','--title','demo','--key','scope:a','--depends','','--files','app')
        self.fill();make(self.r,B,files='lib')
        self.p.write_text(self.p.read_text().replace('depends_on: []','depends_on: [T-02]'))
        b=self.p.with_name(B+'.md');b.write_text(b.read_text().replace('## Контекст','## Контекст\nКлюч результата: scope:b'))
        self.cli('ready',A)
        contract={'sources':{'box:a':['task',[A]],'box:b':['covered',[B]]},
                  'cards':{A:{'key':'scope:a','status':'готова','depends_on':[B],'mt':['MT1 — [AC1] экран → виден']},
                           B:{'key':'scope:b','status':'свободна','depends_on':[],'mt':['MT1 — открыть экран → виден результат']}}}
        (self.r/'approved.json').write_text(json.dumps(contract))
        mapping=self.r/'coverage.tsv'
        rows='key\tdecision\tids\tsource\tevidence\treason\nbox:a\ttask\tT-01\told\tproof\tok\nbox:b\tcovered\tT-02\told\tproof\tok\n'
        mapping.write_text(rows);args=('verify','approved.json','coverage.tsv')
        self.gate(*args);before=self.p.read_text()
        for old,new,msg in [('depends_on: [T-02]','depends_on: []','depends_on'),('экран → виден','экран → пуст','MT'),('scope:a','wrong','key'),('status: готова','status: черновик','status')]:
            self.p.write_text(before.replace(old,new));self.assertIn(msg,self.gate(*args,ok=False))
        self.p.write_text(before);mapping.write_text(rows.replace('task','parked'))
        self.assertIn('box:a',self.gate(*args,ok=False))
        mapping.write_text(rows);self.gate(*args)

    def test_snapshot(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.cli('init');self.commit()
            wt=Path(d)/'second tree';self.git('worktree','add','--detach',str(wt),'HEAD')
            target=Path(d)/'stamp.json';file=wt/tf.README
            self.gate('snapshot',target);self.gate('check',target)
            before=file.read_bytes();file.write_bytes(before+b'one')
            self.assertIn('worktree',self.gate('check',target,ok=False))
            second=Path(d)/'second.json';self.gate('snapshot',second);file.write_bytes(before+b'two')
            self.assertIn('worktree',self.gate('check',second,ok=False))
            self.git('-C',str(wt),'add',str(tf.README));file.write_bytes(before)
            self.assertIn('worktree',self.gate('check',target,ok=False))
            self.git('-C',str(wt),'restore','--staged',str(tf.README));self.gate('check',target)
            (wt/'new.md').write_text('TODO');self.assertIn('worktree',self.gate('check',target,ok=False))
            self.assertIn('вне',self.gate('snapshot',self.r/'bad.json',ok=False))

    def test_ci_index_indented_code(self):
        self.cli('init','--vendor');self.cli('new','--title','doc');self.cli('board')
        index=self.r/'README.md';link='[board](docs/backlog/README.md)'
        args=('ci','--index','README.md')
        for prefix in ('','Intro\n\n'):
            for indent in ('',' ','  ','   ','    ','\t',' \t','   \t'):
                with self.subTest(prefix=prefix,indent=indent):
                    index.write_text(prefix+indent+link)
                    if indent in ('',' ','  ','   '):
                        self.gate(*args)
                    else:
                        self.assertIn('index: README.md',self.gate(*args,ok=False))
        index.write_text('    example\n    '+link)
        self.assertIn('index: README.md',self.gate(*args,ok=False))
        for prefix in ('Intro\n','- Navigation\n'):
            index.write_text(prefix+'    '+link);self.gate(*args)

    def test_ci_index_list_indent(self):
        self.cli('init','--vendor');self.cli('new','--title','doc');self.cli('board')
        index=self.r/'README.md';link='[board](docs/backlog/README.md)'
        args=('ci','--index','README.md')
        for item,visible,code in [('- Navigation','    ','      '),('* Navigation','\t ','\t  '),
                                  ('1. Navigation','      ','       '),('12) Navigation','\t   ','\t\t'),
                                  ('+\tNavigation','       ','        '),('  - Navigation','\t','\t\t'),
                                  ('- Parent\n  - Child','      ','        ')]:
            with self.subTest(item=item):
                index.write_text(item+'\n\n'+code+link)
                self.assertIn('index: README.md',self.gate(*args,ok=False))
                index.write_text(item+'\n\n'+visible+link);self.gate(*args)
        for prefix in ('- Navigation\n\nOutside\n\n    ','    - Example\n\n    ',
                       '- Parent\n\n      - Example\n\n      ','-     '):
            with self.subTest(prefix=prefix):
                index.write_text(prefix+link)
                self.assertIn('index: README.md',self.gate(*args,ok=False))

    def test_ci(self):
        self.cli('init','--vendor');self.cli('new','--title','doc');self.cli('board')
        index=self.r/'README.md';link='[board](docs/backlog/README.md)';index.write_text(link)
        args=('ci','--index','README.md');self.gate(*args)
        index.write_text('`'+link+'`');self.assertIn('index',self.gate(*args,ok=False))
        index.write_text(link+'\n- [ ] another task');self.assertIn('список',self.gate(*args,ok=False))
        index.write_text(link);copy=self.r/'other.md';copy.write_bytes(self.p.read_bytes())
        self.assertIn('карточка',self.gate(*args,ok=False));copy.write_text('## QA\n- [ ] technical check');self.gate(*args)
        board=self.r/tf.README;before=board.read_bytes();board.write_bytes(before+b'\n[old](coverage.tsv)')
        self.assertIn('coverage.tsv',self.gate(*args,ok=False))
        board.write_bytes(before.replace(b'T-01',b'X-99'));stale=board.read_bytes()
        self.assertIn('доск',self.gate(*args,ok=False));self.assertEqual(board.read_bytes(),stale)
        board.write_bytes(before);self.gate(*args)
