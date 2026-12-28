"""Card placement, migration and Git visibility."""
import unittest
import test_stable as base
from test_stable import tf, A, B
from test_taskflow import make, make_closed


class Folders(unittest.TestCase):
    setUp = base.Stable.setUp
    cli = base.Stable.cli
    commit = base.Stable.commit

    def test_new(self):
        self.cli('init')
        self.cli('new','--title','demo')
        self.assertTrue((self.r/tf.CARDS/'planned/T-01.md').is_file())
        self.cli('show', A)
        self.cli('validate')

    def test_move(self):
        make_closed(self.r,A)
        folder = self.r/tf.CARDS
        old = folder/'T-01.md'
        archived = folder/'completed/2001-12/T-01.md'
        archived.parent.mkdir(parents=True)
        old.rename(archived)
        self.cli('validate')
        self.commit()
        out = self.cli('reopen',A,'--reason','test')
        self.assertIn('git add docs/backlog/cards/completed/2001-12/T-01.md docs/backlog/cards/planned/T-01.md',out)
        self.assertTrue((folder/'planned/T-01.md').exists())
        self.assertFalse(archived.exists())

    def test_organize(self):
        make_closed(self.r,A)
        make(self.r,B, deps=A)
        self.commit()
        base_sha = self.git('rev-parse','HEAD').strip()
        root = self.r/tf.CARDS
        saved = {p.name:p.read_bytes() for p in root.glob('*.md')}
        self.assertIn('completed/2001-12',self.cli('organize','--dry-run'))
        self.assertTrue((root/'T-01.md').exists())
        self.cli('organize')
        for name in ['completed/2001-12/T-01.md','planned/T-02.md']:
            self.assertEqual((root/name).read_bytes(),saved[(root/name).name])
        self.assertIn('0',self.cli('organize'))
        self.git('add','-A')
        self.cli('validate','--index')
        self.git('commit','-qm','organized')
        self.cli('validate','--base',base_sha)
        self.assertIn('organized',self.cli('history',A))
        self.assertIn(B,self.cli('next'))

    def test_uncommitted_move_keeps_only_identical_prerequisite(self):
        make_closed(self.r,A)
        make(self.r,B,deps=A)
        self.commit()
        before = self.cli('next')
        self.assertIn(B, before.split('ВЗЯТО:')[0])
        self.cli('organize')
        self.assertEqual(self.cli('next'), before)
        archived = self.r/tf.CARDS/'completed/2001-12/T-01.md'
        archived.write_bytes(archived.read_bytes()+b'\n')
        self.assertIn('ещё не подтверждено',self.cli('blocked'))

    def test_reserved_folder_is_file(self):
        make_closed(self.r,A)
        make(self.r,B)
        folder = self.r/tf.CARDS
        for name in ('planned','completed','completed/2001-12'):
            with self.subTest(name=name):
                path = folder/name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b'protected')
                try:
                    for flags in [('--dry-run',), ()]:
                        self.assertIn('не каталог',self.cli('organize',*flags,ok=False))
                        self.assertEqual(path.read_bytes(),b'protected')
                        self.assertTrue(all((folder/(cid+'.md')).exists() for cid in (A,B)))
                finally:
                    path.unlink()

    def test_duplicates_and_wrong_month(self):
        from test_taskflow import run
        make_closed(self.r,A)
        folder = self.r/tf.CARDS
        old = folder/'T-01.md'
        data = old.read_bytes()
        wrong = folder/'completed/2001-11/T-01.md'
        wrong.parent.mkdir(parents=True)
        old.rename(wrong)
        rc, out = run(self.r,'validate')
        self.assertEqual(rc,1)
        self.assertIn('2001-12',out)
        old.write_bytes(data)
        rc,out = run(self.r,'organize')
        self.assertEqual(rc,1)
        self.assertIn('ID уже занят',out)
        self.assertEqual([old.read_bytes(),wrong.read_bytes()],[data,data])

    def test_reject_symlink_before_write(self):
        from test_taskflow import exit_code
        make(self.r,A)
        folder = self.r/tf.CARDS
        (folder/'planned').symlink_to(self.r,target_is_directory=True)
        self.assertIn('символическая ссылка',exit_code(self.r,'organize'))
        self.assertFalse((self.r/'T-01.md').exists())
        self.assertTrue((folder/'T-01.md').exists())

    def test_rollback_on_second_unlink(self):
        from pathlib import Path
        from unittest.mock import patch
        from test_taskflow import exit_code
        make(self.r,A)
        make(self.r,B)
        folder = self.r/tf.CARDS
        def snapshot():
            return {p:p.read_bytes() for p in folder.rglob('*.md')}
        before = snapshot()
        unlink = Path.unlink
        def fail(path,*args,**kwargs):
            if path == folder/'T-02.md':
                raise OSError('injected unlink')
            return unlink(path,*args,**kwargs)
        with patch.object(Path,'unlink',fail):
            self.assertIn('injected unlink',exit_code(self.r,'organize'))
        self.assertEqual(snapshot(),before)

    def test_cancelled_and_drafts_not_archived(self):
        from test_taskflow import run
        make(self.r,A,status='отменена',notes='duplicate')
        make(self.r,B,status='черновик')
        rc,out = run(self.r,'organize')
        self.assertEqual(rc,0,out)
        self.assertEqual(sorted(p.stem for p in (self.r/tf.CARDS/'planned').glob('*.md')),[A,B])

    def test_move_cannot_hide_base_scope_change(self):
        make(self.r,A,files='app')
        self.commit()
        self.git('switch','-qc','feat/T-01-demo')
        self.cli('organize')
        make(self.r,A,files='different')
        self.commit()
        self.assertIn('условия задачи отличаются',self.cli('take',A,ok=False))
