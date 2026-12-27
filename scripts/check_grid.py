"""Run an owner-approved invariant-check adapter in an isolated task export."""
import importlib.util
from pathlib import Path
import sys


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    if spec is None or spec.loader is None:
        raise ValueError('invalid Python module')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main(engine, adapter, count):
    if not sys.flags.isolated or not __debug__ or not 1 <= count <= 100000:
        raise SystemExit('require -I, assertions and a finite domain')
    inv = load('invariants', engine)
    suite = load('taskflow_adapter', adapter)
    result = inv.grid(suite.axes, suite.reference, suite.candidate,
                      declared_axes=suite.required, limit=count)
    if (result.get('status')!='EXHAUSTIVE' or not inv.decision_card(result)['complete']
            or result['checked']!=count or result['declared_total']!=count):
        raise SystemExit('invariant-check: '+str(result.get('status'))+' checked='+str(result.get('checked')))
    print(f'invariant-check EXHAUSTIVE {count}/{count}')


if __name__ == '__main__':
    if len(sys.argv)!=4:
        raise SystemExit('check_grid.py ENGINE ADAPTER COUNT')
    main(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
