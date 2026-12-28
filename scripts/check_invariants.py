"""Offline independent oracles. Run: python3 scripts/check_invariants.py."""
import contextlib
import io
import itertools
import random
import tempfile
from collections import Counter
from pathlib import Path

from test_taskflow import make, make_closed, taskflow as tf


def require(value, *details):
    if not value:
        raise AssertionError(details)


def path_checks():
    names = ('src', 'src/a', 'src/aa', 'src/a/b', 'src/a/b.py', 'src2', 'a', 'lib/math', 'тест/я')
    variants = [v for p in names for v in (p, './' + p, p + '/', p.replace('/', '/./'), p.replace('/', '//'))]
    variants = sorted(set(variants))
    count = 0
    for a,b in itertools.product(variants, repeat=2):
        x,y = Path(a),Path(b)
        wanted = x == y or x in y.parents or y in x.parents
        require(tf.paths_overlap(a,b) is wanted, 'overlap',a,b,wanted)
        count += 1
    require(count==len(variants)**2,'coverage')
    print(f'paths: {count} comparisons; violations=0')


def decision_matrix():
    checked = allowed = 0
    labels = ('P1','P3','P9')
    items = ('- [ ] MT1 — экран', '- [x] MT1 — экран — QA, 25.12.2001',
             '- [x] MT1 — экран — QA, 31.02.2001','- [x] MT1 — экран 25.12.2001',
             '- Не требуются: только CLI','- Не требуются: <!--...-->','- Не требуются: —')
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for p,(i,mt),proof,ok in itertools.product(labels, enumerate(items), ('PASS','—','<!-- PASS -->'), (False,True)):
            make_closed(root,'T-01',priority=p,mt=mt,evid=proof,st='- [%s] ST1 — run'%('x' if ok else ' '))
            expected = p!='P9' and i in (1,4) and proof=='PASS' and ok
            actual = not tf.validate_all(tf.load_cards(root))
            require(actual==expected,'acceptance',p,i,proof,ok,expected)
            checked += 1
            allowed += int(actual)
    require((checked,allowed)==(126,4),'decision coverage',checked,allowed)
    print(f'legacy close: {checked} comparisons; accepted={allowed}; violations=0')


def walk(seed):
    rng = random.Random(seed)
    counts = Counter()
    ids = ('T-01','T-02','T-03')
    states = dict.fromkeys(ids,'свободна')
    paths = dict(zip(ids,('src','src/app','other')))
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        for cid in ids:
            make(root,cid,files=paths[cid])
        def snapshot():
            return {f.name:f.read_bytes() for f in (root/tf.CARDS).iterdir()}
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(120):
                cid = rng.choice(ids)
                op = rng.choice(('take','release','clarify','ready','close'))
                state = states[cid]
                other = 'T-02' if cid=='T-01' else 'T-01'
                collision = cid!='T-03' and states[other]=='в работе'
                allowed = {'take':state in ('готова','свободна') and not collision,
                           'release':state=='в работе','clarify':state in ('готова','свободна'),
                           'ready':state=='уточняется','close':False}[op]
                args = [op,cid]
                if op=='take':
                    args += ['--owner','QA','--branch','feat/'+cid+'-work']
                before = snapshot()
                try:
                    result = tf.main(args,root=root)
                except SystemExit as exc:
                    require(isinstance(exc.code,str),seed,i,exc.code)
                    result = 1
                where = (seed,i,cid,op,state,collision)
                require((result==0)==allowed,'decision',where)
                counts['decision']+=1
                after = snapshot()
                if allowed:
                    counts['success']+=1
                    states[cid]={'take':'в работе','release':'свободна','clarify':'уточняется','ready':'готова'}[op]
                    require([f for f in before if before[f]!=after[f]]==[cid+'.md'],'wrong write',where)
                else:
                    counts['refusal']+=1
                    require(before==after,'rollback',where)
                cards=tf.load_cards(root)
                require({k:tf.status_of(v) for k,v in cards.items()}==states,'persistence',where)
                counts['persistence']+=1
                for name,val in states.items():
                    if val in ('готова','свободна'):
                        other = 'T-02' if name=='T-01' else 'T-01'
                        expect = name=='T-03' or states[other]!='в работе'
                        require(tf.ready(cards,name)==expect,'mirror',where,name)
                        counts['mirror']+=1
    require(min(counts['success'],counts['refusal'],counts['mirror'])>0,'unreached branch')
    print(f'seed={seed}: {dict(counts)}; violations=0')
    return tuple(sorted(counts.items()))


def series_matrix():
    count = 0
    for used, maximum, now, options in itertools.product(range(4), (1, 2, 3), (9, 10, 11),
                                                          ([], ['T-02'], ['T-02', 'T-01'])):
        wanted = ('take', options[0]) if options else ('blocked', None)
        if maximum <= used:
            wanted = ('limit', None)
        if not now < 10:
            wanted = ('expired', None)
        require(tf.series_decision(options, used, maximum, 10, now) == wanted,
                'series', used, maximum, now, options)
        count += 1
    require(count == 108, 'incomplete series matrix')
    print('series decisions:', count)


if __name__=='__main__':
    series_matrix()
    require(Path(tf.__file__).resolve()==Path(__file__).with_name('taskflow.py').resolve(),'wrong module')
    print(tf.__file__)
    path_checks()
    decision_matrix()
    require(len({walk(seed) for seed in (2,7,23,41,97)})==5,'degenerate traces')
