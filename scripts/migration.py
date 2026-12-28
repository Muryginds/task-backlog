"""Read-only transfer gates. Use the trusted kit, never a candidate's Python."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import unquote, urlsplit

sys.path.insert(0,str(Path(__file__).resolve().parent))
import taskflow as tf


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(items):
    data = {}
    for key,value in items:
        require(key not in data, f'повтор: {key}')
        data[key] = value
    return data


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'),object_pairs_hook=unique)


def queue(root):
    for path in (tf.BACKLOG.parent, tf.BACKLOG, tf.CARDS, tf.CONFIG, tf.README):
        tf.guard(root/path)
    cards = tf.load_cards(root)
    require(cards, 'empty backlog')
    errors = tf.validate_all(cards)
    require(not errors,'; '.join(errors))
    return cards


def verify(root,approved,mapping):
    spec = load(approved)
    sources,expected = spec['sources'],spec['cards']
    require(isinstance(sources,dict) and isinstance(expected,dict),'ожидается объект JSON')
    cards = queue(root)
    rows = mapping.read_text(encoding='utf-8-sig').splitlines()
    require(rows and rows[0]=='key\tdecision\tids\tsource\tevidence\treason','неверный заголовок карты')
    seen,covered = set(),set()
    for line in rows[1:]:
        fields = line.split('\t')
        require(len(fields)==6 and all(v.strip() for v in fields),'неполная строка карты')
        key,decision,ids = fields[:3]
        require(key not in seen,'повтор: '+key)
        seen.add(key)
        targets = [] if ids=='-' else ids.split(',')
        require(sources.get(key)==[decision,targets],f'{key}: решение или адресаты не совпали')
        require(len(set(targets))==len(targets),key+': повтор ID')
        if targets:
            require(decision in ('task','covered','parked','question'),key+': неверное решение')
        else:
            require(decision in ('done','superseded','context'),key+': потерян адресат')
        for cid in targets:
            require(cid in cards, key+': неизвестный ID '+cid)
            if decision in ('parked','question'):
                require(tf.status_of(cards[cid]) in tf.DRAFT,cid+': нужен черновик или уточнение')
            covered.add(cid)
    require(seen==set(sources),f'источники: {sorted(seen^set(sources))}')
    require(set(cards)==covered==set(expected),'не совпал набор ID: '+str(sorted((covered^set(cards))|(covered^set(expected)))))
    keys = set()
    for cid,card in cards.items():
        record = expected[cid]
        meta = tf.meta_of(card)
        key = record['key']
        labels = re.findall(r'^Ключ результата: (.+)$',card['body'],re.M)
        require(tf.valid_key(key) and key not in keys and
                (meta.get('result_key',key)==key and labels==[key] or
                 meta.get('result_key')==key and not labels and not record.get('require_label',False)),
                cid+': неверный или повторный key')
        keys.add(key)
        require(tf.status_of(card)==record['status'],cid+': status не совпал')
        deps = tf.deps_of(card)
        require(isinstance(record['depends_on'],list) and sorted(deps)==sorted(record['depends_on'])
                and len(set(deps))==len(deps),f"{cid}: depends_on ожидалось {record['depends_on']}, получено {deps}")
        mt = [v for _,v in tf.checklist(tf.card_secs(card,'Проверки оператором'))]
        require(mt==record['mt'],cid+': MT не совпали')
        if meta.get('format')=='1':
            require(meta['status'] in tf.DRAFT or not tf.needs_scope(card),cid+': уточните files')
    print(f'сверено: {len(seen)} источников, {len(cards)} карточек')


def git(root,*args):
    p = subprocess.run(['git','--no-optional-locks',*args],cwd=root,capture_output=True,
                       env=dict(os.environ,GIT_TERMINAL_PROMPT='0',GIT_ALLOW_PROTOCOL=''),timeout=45)
    require(p.returncode==0,f'worktree: не удалось проверить {root} ({args[0]})')
    return p.stdout


def fingerprint(root, name):
    p = root/name
    require(p.parent.resolve()==p.parent and p.is_relative_to(root),'worktree: изменён каталог '+name)
    try:
        mode = p.lstat().st_mode
    except FileNotFoundError:
        return 'missing'
    if stat.S_ISLNK(mode):
        data = hashlib.sha256(os.fsencode(os.readlink(p)))
    else:
        require(stat.S_ISREG(mode),'worktree: требуется отдельный разбор пути '+name)
        with p.open('rb') as stream:
            data = hashlib.file_digest(stream,'sha256')
    return str(mode)+':'+data.hexdigest()


def snapshot(root,out):
    raw = git(root,'worktree','list','--porcelain','-z')
    dirs = [Path(os.fsdecode(row[9:])) for row in raw.split(b'\0') if row.startswith(b'worktree ')]
    require(root in dirs,'запускайте из корня рабочей копии')
    refs = git(root,'for-each-ref','--format=%(refname) %(objectname)')
    stash = git(root,'stash','list','--format=%H')
    result = {'refs':tf.digest(refs+raw+stash),'trees':{}}
    for path in dirs:
        require(not out.resolve().is_relative_to(path),'сохраните контрольный файл вне всех worktree')
        require(path.is_dir() and git(path,'rev-parse','--show-toplevel').removesuffix(b'\n')==os.fsencode(path),
                f'worktree: недоступна рабочая копия {path}')
        index = git(path,'ls-files','-v','--stage','-z')
        names = git(path,'ls-files','--cached','--others','--exclude-standard','-z')
        files = {os.fsdecode(n):fingerprint(path,os.fsdecode(n)) for n in names.split(b'\0') if n}
        result['trees'][str(path)] = {'index':tf.digest(index),'files':files}
    return result


def check_snapshot(root,out,create):
    before = snapshot(root,out)
    require(before==snapshot(root,out),'worktree: изменения при чтении, повторите проверку')
    if create:
        tf.atomic(out,json.dumps(before,sort_keys=True).encode(),mode=0o600)
    else:
        old = load(out)
        require(old['refs']==before['refs'],'worktree: изменились ветки, stash или список копий')
        for tree,state in before['trees'].items():
            previous = old['trees'][tree]
            require(state['index']==previous['index'],'worktree: изменён индекс '+tree)
            for name in sorted(set(previous['files'])|set(state['files'])):
                require(previous['files'].get(name)==state['files'].get(name),f'worktree: изменился {tree}/{name}')
        require(old==before,'worktree: контрольный файл не совпадает')
    print('worktree:',len(before['trees']))


def visible_markdown(text):
    # Only ordinary inline links outside code/comments count as navigation.
    text = re.sub(r'(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[ \t]*$|\Z)','',text)
    text = tf.COMMENT_RE.sub('',text)
    return re.sub(r'`[^`\n]*`','',text)


def markdown_links(doc):
    # Indented code cannot interrupt a paragraph. Still check its local paths.
    block_start = True
    columns = [0]  # Content columns of open list items, relative to the page.
    for line in doc.split('\n'):
        expanded = line.expandtabs(4)
        content = expanded.lstrip(' ')
        if not content:
            block_start = True
            continue
        indent = len(expanded)-len(content)
        while indent < columns[-1]:
            columns.pop()
        deep = indent >= columns[-1]+4
        indented = block_start and deep
        if not deep and (marker := re.match(r'(?:[-+*]|[0-9]{1,9}[.)])( +|$)',content)):
            # Five or more spaces after a marker start code inside the item.
            padding = len(marker[1]) if marker.end() < len(content) else 1
            indented = padding > 4
            columns.append(indent+marker.start(1)+(1 if indented else padding))
        for target in re.findall(r'(?<!!)\[[^\]\n]+\]\(([^)\n]+)\)',line):
            yield target,not indented
        block_start = indented


def ci(root,indexes,retired):
    for name in retired+indexes:
        require(name and not tf.invalid_path(name) and (root/name).resolve().is_relative_to(root),'путь вне проекта: '+name)
    for name in retired:
        p = root/name
        require(not p.exists() and not p.is_symlink(),'legacy: '+name)
    cards = queue(root)
    for f in (tf.VENDOR,tf.README,tf.TEMPLATE,tf.CONFIG,tf.STAMP):
        tf.guard(root/f)
        require((root/f).is_file() and (root/f).stat().st_size>0,'missing: '+str(f))
    wanted = tf.digest(Path(tf.__file__).read_bytes())
    require(tf.digest((root/tf.VENDOR).read_bytes())==wanted==(root/tf.STAMP).read_text().strip(),'FAILED: taskflow.py')
    require(not cards.policy.get('parallel_tasks'),'проверяйте миграцию в изолированном локальном режиме')
    board = (root/tf.README).read_text(encoding='utf-8-sig')
    require(board.count(tf.BOARD_START)==board.count(tf.BOARD_END)==1 and
            board.split(tf.BOARD_START)[1].split(tf.BOARD_END)[0]=='\n'+tf.render_board(cards),
            'доска отличается от карточек: обновите board')
    found = set()
    def fail(err):
        raise err
    for folder,dirs,files in os.walk(root,onerror=fail):
        dirs[:] = [d for d in dirs if d!='.git']
        for d in dirs:
            require(not (Path(folder)/d).is_symlink(),'разберите ссылку каталога '+d)
        for name in files:
            if not name.lower().endswith(('.md','.markdown','.mdx')):
                continue
            page = Path(folder)/name
            rel = page.relative_to(root).as_posix()
            tf.guard(page)
            doc = visible_markdown(page.read_text(encoding='utf-8-sig'))
            if rel not in {c['path'].relative_to(root).as_posix() for c in cards.values()} and rel!=str(tf.TEMPLATE):
                modern = re.search(r'^id: *[A-Z][A-Z0-9]*-\d+\s*$',doc,re.M) and re.search(r'^status:',doc,re.M)
                legacy = re.search(r'^Статус:',doc,re.M) and re.search(r'^(Нужны|Бронь):',doc,re.M)
                require(not (modern or legacy),'вторая карточка: '+rel)
            if rel in indexes:
                require(not tf.checklist(doc),'второй список на странице '+rel)
            for target,navigation in markdown_links(doc):
                url = urlsplit(target.split(' "',1)[0].strip('<>'))
                if url.scheme or url.netloc or not url.path:
                    continue
                path = unquote(url.path)
                dest = ((root if path.startswith('/') else page.parent)/path.lstrip('/')).resolve()
                require(dest.is_relative_to(root) and dest.exists(),f'legacy link или нет пути: {rel}: {target}')
                if navigation and dest==root/tf.README:
                    found.add(rel)
    for name in indexes:
        require(name in found,'index: '+name)
    print('очередь и ссылки проверены:',len(cards))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command',required=True)
    verify_args = sub.add_parser('verify')
    verify_args.add_argument('approved',type=Path)
    verify_args.add_argument('mapping',type=Path)
    for name in ('snapshot','check'):
        sub.add_parser(name).add_argument('file',type=Path)
    gate = sub.add_parser('ci')
    gate.add_argument('--index',action='append',default=[])
    gate.add_argument('--retired',action='append',default=[])
    args = parser.parse_args()
    root = Path.cwd()
    if args.command=='verify':
        verify(root,args.approved,args.mapping)
    elif args.command=='ci':
        ci(root,args.index,args.retired)
    else:
        check_snapshot(root,args.file,args.command=='snapshot')


if __name__=='__main__':
    try:
        main()
    except (tf.CardError,OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
        sys.exit(f'migration: {error}')