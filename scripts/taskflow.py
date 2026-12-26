#!/usr/bin/env python3
"""Очередь в Git. Запуск: python3 taskflow.py [--root DIR] --help. См. USAGE.md."""
import argparse
import datetime
import os
import re
import contextlib
import fcntl
import hashlib
import json
import uuid
import stat
import tempfile
import tomllib
import subprocess
import sys
from pathlib import Path

__version__ = "1.0.1"

BACKLOG = Path("docs/backlog")
CARDS = BACKLOG / "cards"
README = BACKLOG / "README.md"
TEMPLATE = CARDS / "_TEMPLATE.md"
VENDOR = BACKLOG / "taskflow.py"
HOOKS = Path(".githooks")
BOARD_START = "<!-- taskflow:board-start -->"
BOARD_END = "<!-- taskflow:board-end -->"
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

FREE = ('свободна', 'готова')  # read old 0.2 cards without rewriting history
DRAFT = ('черновик', 'уточняется')
STATUSES = FREE + ('черновик', 'принята', "в работе", "на проверке", "закрыта", "уточняется", "отменена")
ACTIVE = ("в работе", "на проверке", "принята")
TYPE_RE = re.compile(r"^[a-z][a-z0-9-]{0,15}$")   # feature, bug, chore, docs — или своё
PRIORITIES = ("P1", "P2", "P3")
ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-[0-9]+$")
REQUIRED_FM = ("id", "title", "status", "type", "priority", "created")
REQUIRED_SECTIONS = ("Цель", "Критерии приёмки", "Самопроверки", "Проверки оператором", "Доказательства")
CHECK_RE = re.compile(r"^\s*-\s+\[([ xX])\]\s*(.*)$")
LABEL_RE = re.compile(r"^(AC|ST|MT)\d*\s*(?:—|-)?\s*(.*)$", re.I)
MT_NA_RE = re.compile(r"^\s*-\s*Не требуются:\s*\S", re.I | re.M)
KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$")
PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z_]\w*)\}\}")
FIELDS_WHEN_TAKEN = ("owner", "branch")           # обязательны у взятых, пусты у невыбранных
EMPTY = ("—", "–", "-")                           # заглушка «пусто»
CLOSED_SHOWN = 10                                 # строк «Закрыта» на доске
BASE_BRANCHES = ("main", "master")
TRANSITIONS = {                                   # команда: (откуда, куда)
    "ready": (DRAFT, "готова"),
    "clarify": (FREE + ("черновик",), "уточняется"),
    "take": (FREE, "в работе"),
    "review": (("в работе",), "на проверке"),
    "accept": (("на проверке",), "принята"),
    "reopen": (("на проверке", "принята", "закрыта"), "в работе"),
    "close": (("принята",), "закрыта"),
    "release": (("в работе", "на проверке"), "свободна"),
    "cancel": (FREE + DRAFT + ("в работе", "на проверке"), "отменена"),
}
NEXT_STEP = {
    "ready": "Дальше: git add %s && git commit -m 'docs(%s): ready'",
    "clarify": "Дальше: git add %s && git commit -m 'docs(%s): clarify'",
    "take": "Дальше: обновите доску (board), проверьте diff; git add %s docs/backlog/README.md && git commit -m 'docs(%s): start'",
    "review": "Дальше: обновите доску (board), проверьте diff; git add %s docs/backlog/README.md && git commit -m 'docs(%s): review'; PR по правилам проекта",
    "reopen": "Дальше: git add %s && git commit -m 'docs(%s): reopen'",
    "accept": "Дальше: git add %s && git commit -m 'docs(%s): accept'; push и merge — только по разрешению",
    "close": "Дальше: git add %s && git commit -m 'docs(%s): close'; проверьте основную ветку",
    "release": "Дальше: git add %s && git commit -m 'docs(%s): release'",
    "cancel": "Дальше: git add %s && git commit -m 'docs(%s): cancel'",
}


class CardError(Exception):
    """Файл нельзя прочитать как карточку."""


# ---------- точка входа ----------

def find_root():
    """По умолчанию корень Git; вне репозитория — текущий каталог."""
    cwd = Path.cwd()
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, check=True).stdout.removesuffix(b'\n')
    except (OSError, subprocess.CalledProcessError):
        return cwd
    top = Path(os.fsdecode(top)).resolve()
    if not cwd.is_relative_to(top):
        sys.exit('taskflow: текущий каталог вне корня Git')
    return top


def git(root, *args):
    """Вывод git-команды в каталоге root или None, если git недоступен или команда ошиблась."""
    try:
        return subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, check=True).stdout.removesuffix(b'\n').decode()
    except (OSError, subprocess.CalledProcessError):
        return None


def today():
    return datetime.date.today().isoformat()


def guard(path):
    if path.is_symlink():
        raise CardError(f"символическая ссылка: {path}")


@contextlib.contextmanager
def serialized(root):
    # Lock a persistent directory, not the file whose inode we replace.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def atomic(path, data, before=None, mode=0o644):
    guard(path)
    fd, tmp = tempfile.mkstemp(prefix='.taskflow-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            os.fchmod(fd, mode if before is None else stat.S_IMODE(path.stat().st_mode))
            stream.flush()
            os.fsync(fd)
        if before is None:
            os.link(tmp, path)  # exclusive publish, never truncate an existing path
        else:
            guard(path)
            if path.read_bytes() != before:
                raise CardError(f'{path} изменён другим автором, повторите')
            os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def encode_like(text, before):
    if b'\r\n' in before:
        text = text.replace('\n', '\r\n')
    return text.encode('utf-8-sig' if before.startswith(bytes.fromhex('efbbbf')) else 'utf-8')


def main(argv=None, root=None):
    root = Path(root) if root else find_root()
    parser = argparse.ArgumentParser(prog="taskflow", description="Очередь задач проекта в docs/backlog")
    parser.add_argument("--version", action="version", version="taskflow " + __version__)
    parser.add_argument("--root", type=Path, default=None, help="корень проекта (по умолчанию текущий каталог или Git-корень)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init", help="создать docs/backlog/; --vendor — копия скрипта в проект, --hooks — проверки перед коммитом и слиянием")
    init.add_argument("--vendor", action="store_true", help="копировать taskflow.py в docs/backlog/ (для хуков и CI)")
    init.add_argument("--hooks", action="store_true", help="pre-commit и pre-merge-commit с validate (нужна копия скрипта: --vendor)")
    init.add_argument('--dry-run', action='store_true')
    upgrade = sub.add_parser('upgrade', help='обновить неизменённую проектную копию')
    upgrade.add_argument('--dry-run', action='store_true')
    new = sub.add_parser("new", help="завести карточку")
    new.add_argument("--title", required=True)
    new.add_argument("--prefix")
    new.add_argument("--type", default="feature")
    new.add_argument("--priority", choices=PRIORITIES)
    new.add_argument("--depends", default="", help="ID через запятую")
    new.add_argument("--files", default="", help="пути через запятую")
    new.add_argument("--strict", action="store_true", help="сохранить черновик, вернуть 1 до оформления")
    for cmd, (frm, to) in TRANSITIONS.items():
        hint = "`%s` → `%s`" % ("`/`".join(frm), to)
        if cmd == 'reopen':
            hint = 'из проверки/приёмки → в работе; из закрытой → готова'
        if cmd == 'accept':
            hint = 'подтвердить указанные MT; последний пункт → принята'
        p = sub.add_parser(cmd, help=hint)
        p.add_argument("id")
        if cmd == "take":
            p.add_argument("--publish", action="store_true", help="разрешить запись брони в origin")
            p.add_argument("--owner", help="кто ведёт (по умолчанию git config user.name)")
            p.add_argument("--branch", help="ветка (по умолчанию текущая, не основная)")
        if cmd == "review":
            p.add_argument("--pr", default='—', help="ссылка на PR/MR")
        if cmd == 'accept':
            p.add_argument('items', nargs='*', help='номера явно принятых MT')
            p.add_argument('--by', required=True, help='кто подтвердил')
        if cmd in ("reopen", "release", "cancel"):
            p.add_argument("--reason", required=(cmd == "cancel"), help="причина — одна строка, попадает в «Заметки»")
    for command, desc in VIEWS.items():
        view = sub.add_parser(command, help=desc)
        if command in ('show','history','handoff','unreserve'):
            view.add_argument('id')
        if command == 'unreserve':
            view.add_argument('--publish',action='store_true')
            view.add_argument('--abort-cycle',metavar='UUID',help='отменить прерванное взятие из этой копии')
    sub.add_parser("next", help="что взять сейчас")
    validate = sub.add_parser("validate", help="проверить карточки")
    mode = validate.add_mutually_exclusive_group()
    mode.add_argument("--index", action="store_true")
    mode.add_argument('--base', metavar='SHA', help='CI: проверить переходы от точной базы до HEAD')
    validate.add_argument("ids", nargs="*")
    sub.add_parser("board", help="перегенерировать доску")
    args = parser.parse_args(argv)
    if args.root:
        root = args.root
    root = root.resolve()
    try:
        with serialized(root):
            for path in (BACKLOG.parent, BACKLOG, CARDS, TEMPLATE, README, VENDOR, CONFIG, STAMP):
                guard(root / path)
            return dispatch(root, args)
    except BrokenPipeError:
        raise
    except (OSError, ValueError, CardError) as e:
        sys.exit(f'taskflow: {e}')


def dispatch(root, args):
    if args.cmd in VIEWS:
        return inspect_queue(root,args)
    if args.cmd == "new":
        return cmd_new(root, args)
    if args.cmd == "validate":
        if args.index:
            return validate_index(root, args.ids)
        return cmd_validate(root, args.ids, base=args.base)
    if args.cmd == "init":
        return cmd_init(root, args.vendor, args.hooks, args.dry_run)
    if args.cmd == 'upgrade':
        return upgrade_vendor(root, args.dry_run)
    if args.cmd in TRANSITIONS:
        return cmd_transition(root, args)
    return {"next": cmd_next, "board": cmd_board}[args.cmd](root)


# ---------- разбор текста ----------

def filled(value):
    """Значение задано: не пустое и не заглушка `—`."""
    s = str(value if value is not None else "").strip()
    return bool(s) and s not in EMPTY


def parse_paths(value, *, option='files'):
    # Only the card format has an outer list. Quotes belong to the filename.
    if option == 'files' and value.startswith('[') and value.endswith(']'):
        value = value[1:-1]
    if not value:
        return []
    paths = re.split(', *', value)
    if any(not p or p.strip() != p or not p.isprintable() for p in paths):
        raise CardError(f'{option}: пустой путь, управляющий символ или крайний пробел')
    return paths


def str_list(value):
    """Список: уже список, строка `[a, b]` или `a, b`."""
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    s = str(value if value is not None else "").strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    return [v.strip().strip("'\"") for v in s.split(",") if v.strip()]


def parse_frontmatter(text):
    """Вернуть (meta, body). meta — dict из плоских `key: value`; список — `[a, b]`. Иначе CardError."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise CardError("нет frontmatter: первая строка должна быть `---`")
    meta = {}
    for i in range(1, len(lines)):
        line = lines[i]
        if line.strip() == "---":
            return meta, "\n".join(lines[i + 1:])
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = KEY_RE.match(line)
        if not m:
            raise CardError("frontmatter: ожидалось `key: value`, получено `%s`" % line)
        key, raw = m.group(1), m.group(2).strip()
        if key in meta:
            raise CardError("frontmatter: ключ `%s` повторяется" % key)
        if key == 'files':
            meta[key] = parse_paths(raw)
        else:
            meta[key] = str_list(raw) if raw.startswith("[") else raw.strip("'\"")
    raise CardError("frontmatter не закрыт `---`")


def sections(body):
    """dict: имя раздела (без `## `) → текст раздела."""
    out, current = {}, None
    for line in body.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            out.setdefault(current, [])
        elif current is not None:
            out[current].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def checklist(text):
    """[(отмечена, текст пункта)] для строк `- [ ]` / `- [x]`."""
    found = []
    for line in text.splitlines():
        m = CHECK_RE.match(line)
        if m:
            found.append((m.group(1).lower() == "x", m.group(2).strip()))
    return found


def blank(text):
    """Строка без содержания: пустая или заглушка `—`."""
    return not filled(text)


def item_body(text):
    """Текст пункта чек-листа без метки `AC1 —`; пустой, если после метки ничего нет."""
    m = LABEL_RE.match(text.strip())
    return m.group(2).strip() if m else text.strip()


COMMENT_RE = re.compile(r"<!--.*?-->", re.S)             # подсказки шаблона — не содержимое карточки


def has_text(text):
    """Есть содержательная строка: не пустая, не заглушка `—`, не только скобки, не пункт чек-листа, не комментарий."""
    for line in COMMENT_RE.sub("", text).splitlines():
        s = line.strip()
        if blank(s) or re.fullmatch(r"\([^()]*\)", s) or CHECK_RE.match(line):
            continue
        return True
    return False


def first_line(text):
    """Первая содержательная строка (без `- `) или `—`."""
    for line in COMMENT_RE.sub("", text).splitlines():
        if not blank(line):
            return line.strip().removeprefix("- ").strip()
    return "—"


def cancel_reason(notes):
    """Причина отмены: строка `Отменена: …` из заметок, иначе первая содержательная строка."""
    for line in COMMENT_RE.sub("", notes).splitlines():
        s = line.strip().removeprefix("- ").strip()
        if s.startswith("Отменена:"):
            return s.removeprefix("Отменена: ").strip()
    return first_line(notes)


def fill(template, **values):
    """Подставить `{{key}}`; плейсхолдер без значения — ошибка (значения могут содержать `{{…}}`)."""
    unknown = sorted(set(PLACEHOLDER_RE.findall(template)) - set(values))
    if unknown:
        raise CardError("незаполненный плейсхолдер %s — проверьте cards/_TEMPLATE.md"
                        % ", ".join("`{{%s}}`" % u for u in unknown))
    return PLACEHOLDER_RE.sub(lambda m: str(values[m[1]]), template)


def template(name):
    """Текст шаблона из ../templates/<name>."""
    path = TEMPLATES / name
    if not path.is_file():
        sys.exit("taskflow: нет шаблона %s — навык установлен не полностью" % path)
    return path.read_text(encoding="utf-8")


def cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def link(value):
    """Ячейка доски для ссылки PR: `[#N](url)`, иначе как есть."""
    url = str(value)
    m = re.search(r"/(?:pull|merge_requests)/(\d+)", url)
    return "[%s](%s)" % ("#" + m.group(1), url) if m and url.startswith("http") else cell(url)


def norm_path(p):
    """Путь к сравнимому виду: без `./`, повторных `/`, хвостового `/`."""
    s = str(p).strip().replace("\\", "/")
    if s.startswith("/"):
        return s
    while s.startswith("./"):
        s = s[2:]
    while "//" in s:
        s = s.replace("//", "/")
    return '/'.join(part for part in s.split('/') if part not in ('', '.')) or '/'


def invalid_path(p):
    name = norm_path(p)
    return (name.startswith('/') or '..' in name.split('/') or
            any(c in name for c in '*?[]:') or not name.isprintable())


# ---------- чтение карточек ----------

class Backlog(dict):
    """ID → карточка; errors — ошибки загрузки, не привязанные к одной карточке (дубли ID)."""

    def __init__(self):
        super().__init__()
        self.errors = []
        self.obstacles = {}
        self.policy = {}


def read_card(path, raw=None):
    guard(path)
    raw = path.read_bytes() if raw is None else raw
    try:
        meta, body = parse_frontmatter(raw.decode('utf-8-sig'))
        body = COMMENT_RE.sub('', body)
        if '<!--' in body:
            raise CardError('незакрытый комментарий')
        heads = re.findall(r'^## (.+?)\s*$', body, re.M)
        if len(set(heads)) != len(heads):
            raise CardError('раздел повторяется')
    except (CardError, UnicodeDecodeError) as e:
        return {"error": str(e), "path": path}
    return {"raw": raw, "meta": meta, "body": body, "secs": sections(body), "path": path}


def load_cards(root):
    """Backlog: ID → карточка (первый файл с таким ID). `_*.md` — заготовки, пропускаются."""
    folder = root / CARDS
    if not folder.is_dir():
        sys.exit("taskflow: нет %s/ в %s — выполните `init` из корня проекта" % (CARDS, root))
    cards = Backlog()
    cards.policy = policy(root)
    for path in sorted(folder.glob("*.md")):
        if path.stem.startswith("_"):
            continue
        card = read_card(path)
        cid = str(card.get("meta", {}).get("id") or path.stem)
        if cid in cards:
            cards.errors.append("%s: ID уже занят файлом %s" % (cid, cards[cid]["path"].name))
            continue
        cards[cid] = card
    return cards


def meta_of(card):
    return card.get("meta", {})


def status_of(card):
    return str(meta_of(card).get("status", ""))


def deps_of(card):
    return str_list(meta_of(card).get("depends_on", []))


def files_of(card):
    return str_list(meta_of(card).get("files", []))


def cid_of(card):
    return str(meta_of(card).get("id") or card["path"].stem)


# ---------- проверки ----------

SIGN = re.compile(r' — ([^,—]+), (\d{2}\.\d{2}\.\d{4})$')


def valid_url(url):
    return bool(re.fullmatch(r'https?://[^/\s@]+/[^\s]+', url))


def validate_links(ac, st, mt, bad):
    labels, targets = set(), set()
    for kind, items in [('AC', ac), ('ST', st), ('MT', mt)]:
        for marked, line in items:
            match = re.fullmatch(r'(' + kind + r'[1-9][0-9]*) — (.+)', line)
            if not match or match[1] in labels:
                bad(f'{kind}: нужен уникальный номер и текст после тире')
                continue
            labels.add(match[1])
            if kind == 'AC':
                continue
            detail = SIGN.sub('',match[2]) if marked and kind == 'MT' else match[2]
            link = re.fullmatch(r'\[(AC\d+(?:, *AC\d+)*)\] (.+)→(.+)', detail)
            if not link or not filled(link[2]) or not filled(link[3]):
                bad(f'{match[1]}: ожидается [AC1] действие → результат')
                continue
            targets.update(a.strip() for a in link[1].split(','))
    defined = {a for a in labels if a.startswith('AC')}
    if defined != targets:
        bad('нет проверки или критерия: ' + ', '.join(sorted(defined ^ targets)))


def validate_card(cards, cid, card):
    """Ошибки одной карточки: формат, обязательные поля и разделы, предусловия статуса."""
    if "error" in card:
        return ["%s: %s" % (cid, card["error"])]
    meta, secs = meta_of(card), card["secs"]
    errs = []

    def bad(msg):
        errs.append("%s: %s" % (cid, msg))

    if str(meta.get("id", cid)) != card["path"].stem:
        bad("id `%s` ≠ имени файла `%s`" % (meta.get("id"), card["path"].stem))
    if not ID_RE.match(cid):
        bad("ID `%s` не вида `<ПРЕФИКС>-<NN>` (заглавная латиница, цифры)" % cid)
    for key in REQUIRED_FM:
        if not filled(meta.get(key)):
            bad("нет `%s:`" % key)
    if errs:
        return errs
    if any(not isinstance(meta.get(key, ''), str) for key in ('owner', 'branch', 'pr', 'closed', 'format', 'revision', 'seal', 'accepted_by')):
        bad('ожидалась строка вместо списка')
        return errs
    status = meta["status"]
    if status not in STATUSES:
        bad("статус `%s` не из: %s" % (status, ", ".join(STATUSES)))
    if not isinstance(meta.get("title"), str):
        bad("title должен быть одной строкой (без `[` в начале)")
    if not isinstance(meta.get("type"), str) or not TYPE_RE.match(meta["type"]):
        bad("type `%s` — слово латиницей: feature, bug, chore, docs или своё" % meta.get("type"))
    if meta["priority"] not in PRIORITIES:
        bad("priority `%s` не из: %s" % (meta["priority"], ", ".join(PRIORITIES)))
    try:
        created = datetime.date.fromisoformat(meta["created"])
        if created.isoformat()!=meta['created'] or created.isoformat()>today():
            raise ValueError
    except (ValueError, TypeError):
        created = None
        bad("created `%s` не дата YYYY-MM-DD" % meta.get("created"))
    for name in REQUIRED_SECTIONS:
        if name not in secs:
            bad("нет раздела `## %s`" % name)
    if errs:
        return errs

    for dep in deps_of(card):
        if dep not in cards:
            bad("неизвестная зависимость `%s`" % dep)
        elif status not in FREE + DRAFT + ("отменена",) and status_of(cards[dep]) != "закрыта":
            bad("зависимость `%s` не закрыта (`%s`), а карточка уже `%s`" % (dep, status_of(cards[dep]), status))
        elif status in FREE + DRAFT and status_of(cards[dep]) == "отменена":
            bad("зависимость `%s` отменена — уберите её из depends_on или замените" % dep)
    for p in files_of(card):
        if invalid_path(p):
            bad("files: `%s` — точный путь без глобов (каталог целиком — `src/`)" % p)

    if status in FREE + DRAFT:
        for key in FIELDS_WHEN_TAKEN + ('pr', 'closed'):
            if filled(meta.get(key)):
                bad('`%s`: `%s` должен быть `—` — карточку ещё не взяли' % (status, key))
    if meta.get('format','1') != '1':
        bad('неизвестный format')
    if status in DRAFT:
        return errs
    if status == 'отменена':
        if not has_text(secs.get('Заметки','')):
            bad('`отменена` требует причину в `## Заметки`')
        return errs
    if not has_text(secs['Цель']):
        bad('заполните `## Цель`')
    ac = checklist(secs["Критерии приёмки"])
    st = checklist(secs["Самопроверки"])
    mt = checklist(secs["Проверки оператором"])
    operator = secs['Проверки оператором'].strip()
    skip = re.fullmatch(r'-\s*Не требуются:[ \t]*(.*)', operator, re.I)
    mt_na = skip and filled(skip[1]) and any(c.isalnum() for c in skip[1])
    if mt and MT_NA_RE.search(operator):
        bad('нельзя одновременно назначить и исключить MT')
    if meta.get('format') == '1':
        if status in FREE and any(ok for ok, _ in ac + st + mt):
            bad('перед взятием снимите прежние отметки AC/ST/MT')
        if any(queue_path(norm_path(p)) for p in files_of(card)):
            bad('карточки и доска — служебные пути, не указывайте их в files')
        for name in ('Проверки оператором','Критерии приёмки','Самопроверки'):
            if name == 'Проверки оператором' and mt_na:
                continue
            if any(line.strip() and not CHECK_RE.match(line) for line in secs[name].splitlines()):
                bad('неверная строка чек-листа: ' + name)
        validate_links(ac, st, mt, bad)
    if filled(meta.get('pr')) and not valid_url(meta['pr']):
        bad('pr: нужна ссылка http(s)://…')
    if not ac:
        bad("нет критериев приёмки — нужны пункты `- [ ] ACn — …`")
    if any(blank(item_body(t)) for _, t in ac):
        bad("есть пустой критерий приёмки (после `ACn —` нет условия)")
    if not st:
        bad("нет самопроверок — нужны пункты `- [ ] STn — команда → ожидаемый вывод`")
    if any(blank(item_body(t)) for _, t in st):
        bad("есть пустая самопроверка (после `STn —` нет команды и ожидаемого вывода)")
    if not mt and not mt_na:
        bad("нет проверок оператором — пункты `- [ ] MTn — …` или строка `- Не требуются: <причина>`")
    if any(blank(item_body(t)) for _, t in mt):
        bad("есть пустая проверка оператором (после `MTn —` нет шагов и ожидаемого)")

    if status in ACTIVE + ("закрыта",):
        for key in FIELDS_WHEN_TAKEN:
            if not filled(meta.get(key)):
                bad("`%s` требует `%s:`" % (status, key))
    if status != "закрыта" and filled(meta.get("closed")):
        bad("`closed` заполнена, а статус `%s` — верните `—`" % status)
    if status in ("на проверке", "принята", "закрыта"):
        if any(not ok for ok, _ in ac):
            bad("не все критерии приёмки отмечены `[x]`")
        if any(not ok for ok, _ in st):
            bad("не все самопроверки отмечены `[x]`")
        if cards.policy.get("require_pr", True) and not filled(meta.get("pr")):
            bad("`%s` требует `pr:` (ссылка на PR)" % status)
        if not has_text(secs["Доказательства"]):
            bad("`%s` требует непустой `## Доказательства`" % status)
    if status in ('на проверке', 'принята', 'закрыта') and (meta.get('format') == '1' or filled(meta.get('seal')) or status == 'принята'):
        if meta.get('seal') != seal(card) or not filled(meta.get('revision')):
            bad('после review изменились условия или доказательства; выполните reopen')
        if status != 'на проверке' and not filled(meta.get('accepted_by')):
            bad('нужна явная приёмка accept')
    if status == "закрыта":
        if not filled(meta.get("closed")):
            bad("`закрыта` требует `closed:` (дата YYYY-MM-DD)")
        else:
            try:
                closed = datetime.date.fromisoformat(meta["closed"])
                if closed.isoformat()!=meta['closed']:
                    raise ValueError
            except (ValueError, TypeError):
                bad("closed `%s` не дата YYYY-MM-DD" % meta.get("closed"))
            else:
                if created and closed < created:
                    bad("closed `%s` раньше created `%s`" % (meta["closed"], meta["created"]))
                if closed.isoformat() > today():
                    bad("closed `%s` из будущего" % meta["closed"])
    for ok, line in mt:
        if not ok and status in ('закрыта','принята'):
            bad('проверка оператором не подтверждена: %s' % line[:70])
        if ok:
            sign = SIGN.search(line)
            if not sign or not filled(sign[1]) or not any(c.isalnum() for c in sign[1]):
                bad('нет даты `DD.MM.YYYY` и подтвердившего: %s' % line[:70])
                continue
            try:
                date = datetime.datetime.strptime(sign[2], '%d.%m.%Y').date().isoformat()
                if not meta['created'] <= date <= min(today(),meta['closed'] if status == 'закрыта' else today()):
                    raise ValueError
            except ValueError:
                bad('недопустимая дата приёмки')
    return errs


def paths_overlap(a, b):
    """Один и тот же путь или один — каталог другого (`src/` и `src/a.py`); `./`, `//`, хвостовой `/` не важны."""
    a, b = norm_path(a), norm_path(b)
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def validate_global(cards):
    """Ошибки между карточками: циклы зависимостей, пересекающиеся пути у карточек в работе."""
    errs, state = [], {}
    good = {cid for cid, c in cards.items() if "error" not in c}

    for start in sorted(good):
        if start in state:
            continue
        # Stack positions identify the active path. Finished vertices use -1.
        stack = [(start, iter(deps_of(cards[start])))]
        state[start] = 0
        while stack:
            cid, edges = stack[-1]
            dep = next(edges, None)
            if dep is None:
                state[cid] = -1
                stack.pop()
            elif dep in good:
                if dep not in state:
                    state[dep] = len(stack)
                    stack.append((dep, iter(deps_of(cards[dep]))))
                elif state[dep] >= 0:
                    cycle = [key for key, _ in stack[state[dep]:]] + [dep]
                    errs.append('цикл зависимостей: ' + ' → '.join(cycle))
    branches = {}
    for i in sorted(good):
        if status_of(cards[i]) in ACTIVE:
            branch = str(meta_of(cards[i]).get('branch',''))
            if filled(branch) and branch in branches:
                errs.append(f'{i}: ветка {branch} занята {branches[branch]}')
            branches[branch] = i
    active = [(cid, files_of(cards[cid])) for cid in sorted(good) if status_of(cards[cid]) in ACTIVE]
    for i, (cid_a, paths_a) in enumerate(active):
        for cid_b, paths_b in active[i + 1:]:
            hit = next(((a, b) for a in paths_a for b in paths_b if paths_overlap(a, b)), None)
            if hit:
                errs.append("пути `%s` и `%s` пересекаются у карточек в работе: %s, %s" % (hit[0], hit[1], cid_a, cid_b))
    return errs


def validate_all(cards):
    errs = list(getattr(cards, "errors", []))
    for cid in sorted(cards):
        errs += validate_card(cards, cid, cards[cid])
    return sorted(set(errs + validate_global(cards)))


# ---------- очередь ----------

def ready(cards, cid):
    return not blocked_reason(cards, cid)


def blocked_reason(cards, cid):
    reasons = list(cards.obstacles.get(cid, []))
    for dep in deps_of(cards[cid]):
        if dep in cards and status_of(cards[dep]) != 'закрыта':
            reasons.append(f'{dep} ({status_of(cards[dep])})')
    for other, card in cards.items():
        if other != cid and status_of(card) in ACTIVE:
            for path in files_of(cards[cid]):
                if any(paths_overlap(path, q) for q in files_of(card)):
                    reasons.append(f'{other}: занят {norm_path(path)}')
    return reasons


def sort_key(card):
    meta = meta_of(card)
    prio = PRIORITIES.index(meta["priority"]) if meta.get("priority") in PRIORITIES else len(PRIORITIES)
    return (prio, str(meta.get("created", "")), cid_of(card))


def count(cards, status):
    return sum(1 for c in cards.values() if status_of(c) == status)


def summary(cards):
    """Одна строка с числами по статусам."""
    free = [c for c in cards.values() if status_of(c) in FREE]
    now = sum(1 for c in free if ready(cards, cid_of(c)))
    return ("итог: карточек %d · свободна сейчас %d · в работе %d · на проверке %d · заблокировано %d · закрыта %d · "
            "уточняется %d · отменена %d" % (len(cards), now, count(cards, "в работе"), count(cards, "на проверке"),
                                              len(free) - now, count(cards, "закрыта"), count(cards, "уточняется"),
                                              count(cards, "отменена")) + f" · черновик {count(cards, 'черновик')} · принята {count(cards, 'принята')}")


def foreign_branches(root, cards):
    """[(ID, [ветки])]: у свободной карточки уже есть ветка `<что-то>/<ID>-…` — возможно, взята без `take`."""
    out = git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes") or ""
    names, seen = [], set()
    for name in out.split("\n"):
        short = name.strip().removeprefix("origin/")
        if short and short != "HEAD" and short not in seen:
            seen.add(short)
            names.append(short)
    found = []
    for cid in sorted(cards):
        if status_of(cards[cid]) in FREE:
            pat = re.compile(r"(^|/)%s-" % re.escape(cid), re.I)
            hit = [b for b in names if pat.search(b)]
            if hit:
                found.append((cid, hit))
    return found


def warn_branches(root, cards):
    rows = foreign_branches(root, cards)
    if rows:
        print("\n⚠ У СВОБОДНЫХ КАРТОЧЕК ЕСТЬ ВЕТКИ — возможно, взяты в другой ветке без `take`:")
        for cid, names in rows:
            print("  %-6s %s" % (cid, ", ".join(names)))
    return rows


# ---------- команды ----------

def report(errs):
    for e in errs:
        print("ERROR " + e)
    print("taskflow: ошибок %d" % len(errs))
    return 1


def mentions(errs, ids):
    """Ошибки, где назван хотя бы один из ID (точная граница: `T-1` не матчится в `T-10`)."""
    pats = [re.compile(r"(?<![\w-])" + re.escape(i) + r"(?!\d)") for i in ids]
    return [e for e in errs if any(p.search(e) for p in pats)]


def same_closure(root, card, ref):
    """A comment-only change is not a new acceptance or closure."""
    if status_of(card) != 'закрыта':
        return False
    name = str(CARDS / card['path'].name)
    old = subprocess.run(['git', 'cat-file', 'blob', ref + ':' + name],
                         cwd=root, capture_output=True)
    if old.returncode:
        return False
    previous = read_card(card['path'], old.stdout)
    return meta_of(previous) == meta_of(card) and previous.get('body') == card['body']


def closure_error(root, card, ref, base=None):
    """Check the tree that integrated this closure, not today's unrelated work."""
    expected = meta_of(card).get('revision')
    if status_of(card) != 'закрыта' or not filled(expected):
        return None
    path = str(CARDS / card['path'].name)
    cid = cid_of(card)
    if base and not same_closure(root,card,base):
        # CI compares the actual candidate, including commits after the close.
        tree = ref
    else:
        # Walk past archival comments, always on the integrating side of merges.
        while True:
            tree = git(root,'log','-1','--first-parent','--diff-merges=first-parent',
                       '--no-renames','--format=%H','--no-patch',ref,'--',path)
            if not tree:
                return f'{cid}: не удалось проверить историю закрытия'
            ref = tree + '^1'
            if not same_closure(root,card,ref):
                break
    if revision(root,card,tree) != expected:
        return f'{cid}: revision при закрытии не совпадает с результатом интеграции'
    return None


def cmd_validate(root, ids, *, base=None, snapshot=False):
    cards = load_cards(root)
    errs = validate_all(cards)
    head = None if snapshot else git(root,'rev-parse','--verify','HEAD')
    if base is not None:
        if (not head or not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', base)
                or git(root,'rev-parse','--verify',base+'^{commit}') != base
                or git(root,'merge-base','--is-ancestor',base,head) is None):
            raise CardError('нужен полный SHA доступной базы, предка HEAD')
        if git(root,'status','--porcelain','--untracked-files=all','--',str(CARDS),str(CONFIG)) != '':
            raise CardError('проверка --base требует чистую очередь из HEAD')
    if head and not errs:
        for cid,card in cards.items():
            if (ids and cid not in ids) or status_of(card) != 'закрыта':
                continue
            if not base and git(root,'rev-parse','--verify',head+':'+rel(card['path'],root)) != git(root,'hash-object','--',rel(card['path'],root)):
                continue  # Uncommitted edits are checked by validate --index.
            error = closure_error(root,card,head,base)
            if error:
                errs.append(error)
    errs += ["нет карточки `%s`" % i for i in ids if i not in cards]
    if ids:
        errs = mentions(errs, ids)
    if errs:
        return report(errs)
    print("taskflow: карточек %d, ошибок 0%s" % (len(cards), " (фильтр: %s)" % ", ".join(ids) if ids else ""))
    return 0


def cmd_next(root):
    cards = load_cards(root)
    errs = validate_all(cards)
    if errs:
        return report(errs)
    availability(root,cards)
    print(summary(cards))
    free = sorted((c for c in cards.values() if status_of(c) in FREE), key=sort_key)
    now = [c for c in free if ready(cards, cid_of(c))]
    print("\nСВОБОДНА СЕЙЧАС (зависимости закрыты):")
    for c in now:
        print("  %-6s %s  %s" % (cid_of(c), meta_of(c)["priority"], meta_of(c)["title"]))
    if not now:
        print("  —")
    print("\nВЗЯТО:")
    active = sorted((c for c in cards.values() if status_of(c) in ACTIVE), key=sort_key)
    for c in active:
        print("  %-6s %-11s %s" % (cid_of(c), status_of(c), meta_of(c)["title"]))
    if not active:
        print("  —")
    print("\nЗАБЛОКИРОВАНО (свободна, ждёт):")
    blocked = [c for c in free if not ready(cards, cid_of(c))]
    for c in blocked:
        print("  %-6s ждёт %s  %s" % (cid_of(c), ", ".join(blocked_reason(cards, cid_of(c))), meta_of(c)["title"]))
    if not blocked:
        print("  —")
    warn_branches(root, cards)
    return 0


def render_board(cards):
    by = {s: [] for s in STATUSES}
    for c in cards.values():
        by[status_of(c)].append(c)
    for s in by:
        by[s].sort(key=sort_key)
    free = sorted(by["свободна"] + by["готова"], key=sort_key)
    now = [c for c in free if ready(cards, cid_of(c))]
    blocked = [c for c in free if not ready(cards, cid_of(c))]
    closed = sorted(by["закрыта"], key=lambda c: str(meta_of(c).get("closed", "")), reverse=True)
    hidden = len(closed) - CLOSED_SHOWN
    none = "| — | — | — | — |"
    out = ["Доска генерируется командой `board`; руками не править — править карточки.",
           "", "## Свободна сейчас", "", "| ID | Задача | Тип | Приоритет | Создана |", "|---|---|---|---|---|"]
    out += ["| %s | %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c)["type"],
                                         meta_of(c)["priority"], meta_of(c)["created"]) for c in now] or ["| — | — | — | — | — |"]
    out += ["", "## В работе", "", "| ID | Задача | Владелец | Ветка |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | `%s` |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c).get("owner", "—"),
                                       meta_of(c).get("branch", "—")) for c in by["в работе"]] or [none]
    out += ["", "## На проверке", "", "| ID | Задача | PR | Владелец |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), link(meta_of(c).get("pr", "—")),
                                      meta_of(c).get("owner", "—")) for c in by["на проверке"]] or [none]
    out += ["", "## Уточняется", "", "| ID | Задача | Что уточнить |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), cell(first_line(card_secs(c, "Заметки"))))
            for c in by["уточняется"]] or ["| — | — | — |"]
    out += ["", "## Заблокировано (свободна, ждёт зависимости)", "", "| ID | Задача | Ждёт |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), ", ".join(blocked_reason(cards, cid_of(c))))
            for c in blocked] or ["| — | — | — |"]
    out += ["", "## Закрыта", "", "| ID | Задача | Закрыта | PR |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c).get("closed", "—"),
                                      link(meta_of(c).get("pr", "—"))) for c in closed[:CLOSED_SHOWN]] or [none]
    if hidden > 0:
        out += ["", "Ещё %d закрытых — файлы в `cards/`." % hidden]
    out += ["", "## Отменена", "", "| ID | Задача | Причина |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), cell(cancel_reason(card_secs(c, "Заметки"))))
            for c in by["отменена"]] or ["| — | — | — |"]
    for status in ('черновик', 'принята'):
        out += ['', '## ' + status.capitalize(), '']
        out += [f'- {cid_of(c)} · {cell(meta_of(c)["title"])}' for c in by[status]] or ['—']
    return "\n".join(out).replace('<!--', '&lt;!--') + "\n"


def card_secs(card, name):
    return card.get("secs", {}).get(name, "")


def cmd_board(root):
    cards = load_cards(root)
    errs = validate_all(cards)
    if errs:
        return report(errs)
    availability(root,cards)
    path = root / README
    before = path.read_bytes() if path.is_file() else b''
    text = before.decode('utf-8-sig').replace('\r\n', '\n')
    if text.count(BOARD_START) != 1 or text.count(BOARD_END) != 1 or text.index(BOARD_END) < text.index(BOARD_START):
        sys.exit("taskflow: в %s нет маркеров `%s` / `%s` — выполните `init`" % (README, BOARD_START, BOARD_END))
    head, rest = text.split(BOARD_START, 1)
    _, tail = rest.split(BOARD_END, 1)
    data = encode_like(head + BOARD_START + "\n" + render_board(cards) + BOARD_END + tail, before)
    if before != data:
        atomic(path, data, before)
    print(summary(cards) + " → " + str(README))
    warn_branches(root, cards)
    return 0


# ---------- переходы ----------

def set_fields(text, changes):
    """Обновить или добавить поля внутри первого блока frontmatter."""
    m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise CardError("нет frontmatter")
    block = m.group(1)
    for key, value in changes.items():
        if not str(value).isprintable():
            raise CardError(f'{key}: нужна одна строка')
        block, n = re.subn(r"^(%s):.*$" % re.escape(key), lambda _m, k=key, v=value: "%s: %s" % (k, v),
                           block, count=1, flags=re.M)
        if not n:
            block += f'\n{key}: {value}'
    return text[:m.start(1)] + block + text[m.end(1):]


def add_note(text, note):
    """Дописать `- заметка` в `## Заметки`: заглушку `—` заменить (комментарии сохранить), иначе добавить строку; раздела нет — создать."""
    m = re.search(r"(## Заметки[ \t]*\n)(.*?)(?=\n## |\Z)", text, re.S)
    if not m:
        return text.rstrip("\n") + "\n\n## Заметки\n\n- %s\n" % note
    body = m.group(2)
    if not has_text(body):
        new = "- %s" % note if blank(body) else re.sub(r"^[ \t]*[—–-][ \t]*$", lambda _: "- %s" % note, body, count=1, flags=re.M)
        if "- %s" % note not in new:
            new = body.rstrip("\n") + "\n- %s\n" % note
    else:
        new = body.rstrip("\n") + "\n- %s\n" % note
    return text[:m.start(2)] + new + text[m.end(2):]


def rel(path, root):
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def base_branch(root):
    """Основная ветка проекта: origin/HEAD, иначе первая из main/master, иначе main."""
    head = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head:
        return head.removeprefix("origin/")
    for name in BASE_BRANCHES:
        if git(root, "rev-parse", "--verify", "-q", name) is not None:
            return name
    return BASE_BRANCHES[0]


def seal(card):
    # Bind the actual contract, evidence, code fingerprint and operator decisions.
    fields = {k: v for k, v in meta_of(card).items() if k not in ('seal', 'closed', 'status')}
    return digest(json.dumps([fields, card['body']], sort_keys=True).encode())


def queue_path(name):
    return name in (str(README), str(CARDS)) or name.startswith(str(CARDS) + '/')


def revision(root, card, ref='HEAD'):
    if git(root, 'rev-parse', '--git-dir') is None:
        raise CardError('для приёмки нужен Git')
    targets = [norm_path(p) for p in files_of(card)]
    # Queue metadata changes on every transition; the vendor and config are real deliverables.
    if any(queue_path(p) for p in targets):
        raise CardError('карточки и доска — служебные пути, не указывайте их в files')
    paths = [':(top,literal)' + p for p in targets] or ['.']
    paths.extend(':(exclude,top,literal)' + str(p) for p in (README, CARDS))
    if ref == 'HEAD' and git(root, 'status', '--porcelain', '--untracked-files=all', '--', *paths) != '':
        raise CardError('сначала закоммитьте проверяемые изменения')
    # ls-tree does not support exclude pathspecs; scope the raw Git entries here.
    raw = git(root, 'ls-tree', '-rz', ref)
    listing = None if raw is None else '\0'.join(
        row for row in raw.split('\0') if row and not queue_path(row.partition('\t')[2])
        and (not targets or any(paths_overlap(row.partition('\t')[2], p) for p in targets)))
    if listing is None:
        raise CardError('не удалось прочитать дерево Git')
    return digest(listing.encode())


def replace_section(text, name, transform):
    match = re.search(r'^## ' + re.escape(name) + r'[ \t]*\n(.*?)(?=^## |\Z)', text, re.S | re.M)
    if not match:
        raise CardError(f'нет раздела {name}')
    return text[:match.start(1)] + transform(match[1]) + text[match.end(1):]


def reset_checks(text, card):
    def clear(body):
        def reset(match):
            line = match[0]
            if name == 'Проверки оператором':
                line = SIGN.sub('', line)
            return re.sub(r'\[[xX]\]', '[ ]', line, count=1)
        return re.sub(r'(?m)^[ \t]*-[ \t]+\[[xX]\].*$', reset, body)
    fields = ('Критерии приёмки', 'Самопроверки', 'Проверки оператором', 'Доказательства')
    record = [f'{today()} · {status_of(card)}']
    m = meta_of(card)
    record += [f'{k}: {m[k]}' for k in ('owner','branch','pr','revision','accepted_by','closed') if filled(m.get(k))]
    for name in fields:
        record.extend([name, card_secs(card, name)])
        text = replace_section(text, name, clear if name != 'Доказательства' else lambda _: '\n—\n\n')
    archive = '\n'.join('> ' + line for line in '\n'.join(record).splitlines())
    if '\n## История\n' not in text:
        text = text.rstrip() + '\n\n## История\n'
    return replace_section(text, 'История', lambda old: old.rstrip() + '\n\n' + archive + '\n\n')


def accept(root, card, text, args, changes):
    meta = meta_of(card)
    if meta.get('seal') != seal(card) or meta.get('revision') != revision(root, card):
        raise CardError('другая версия результата; выполните reopen')
    if not re.fullmatch(r'[^,—\n\r]+', args.by) or not args.by.isprintable() or not any(c.isalnum() for c in args.by):
        raise CardError('нужна подпись оператора')
    mt = checklist(card_secs(card, 'Проверки оператором'))
    pending = {line.split()[0] for ok,line in mt if not ok}
    selected = set(args.items)
    if (mt and not selected) or not selected <= pending or len(selected) != len(args.items):
        raise CardError('укажите только явно принятые неповторяющиеся MT')
    date = datetime.date.today().strftime('%d.%m.%Y')
    def sign(body):
        for item in sorted(selected):
            pattern = r'^(\s*-\s+)\[ \](\s*' + re.escape(item) + r'\b.*)$'
            body, n = re.subn(pattern, lambda m: f'{m[1]}[x]{m[2]} — {args.by}, {date}', body, flags=re.M)
            if n != 1:
                raise CardError('неоднозначный пункт ' + item)
        return body
    if pending - selected:
        changes['status'] = 'на проверке'
    else:
        changes['accepted_by'] = f'{args.by}, {date}'
    return replace_section(text, 'Проверки оператором', sign)


def integrated(root, card, base):
    ref = 'refs/heads/' + base
    name = rel(card['path'], root)
    saved = git(root, 'rev-parse', '--verify', f'{ref}:{name}')
    if not saved or saved != git(root, 'hash-object', '--', name):
        raise CardError(f'принятая карточка ещё не в основной ветке {base}; обновите её')
    if any(revision(root, card, r) != meta_of(card).get('revision') for r in (ref,'HEAD')):
        raise CardError('основная ветка или локальная версия отличается от проверенной')


def cmd_transition(root, args):
    """Проверить переход в памяти до публикации и атомарной замены карточки."""
    cmd, cid = args.cmd, args.id
    cards = load_cards(root)
    if cid not in cards:
        sys.exit("taskflow: нет карточки `%s`" % cid)
    card = cards[cid]
    pre = validate_all(cards)
    if cmd == 'reopen' and 'error' not in card:
        # Allow recovery after the contract or evidence was edited.
        pre = [e for e in pre if not e.startswith(cid + ': ')]
    if pre:
        print("taskflow: `%s` — сначала исправьте карточку:" % cmd)
        return report(pre)
    frm, to = TRANSITIONS[cmd]
    status = status_of(cards[cid])
    if status not in frm:
        sys.exit("taskflow: `%s` — только из %s, а `%s` сейчас `%s`"
                 % (cmd, ", ".join("`%s`" % s for s in frm), cid, status))
    changes, note, existing = {"status": to}, None, []
    shared = cards.policy.get('parallel_tasks',False)
    if cmd in ('review','accept') and git(root,'branch','--show-current') != meta_of(card).get('branch'):
        raise CardError('переключитесь на ветку задачи')
    if cmd in ('take','review','accept','close') and git(root,'rev-parse','--git-dir') is not None:
        conflict = policy_conflict(root,cards)
        if conflict:
            raise CardError(conflict)
    if shared and cmd in ('review','accept','close'):
        live = Ledger(root,cards)
        row = live.claim(cid)
        if (not row or row['files']!=files_of(card) or
                any(row[k]!=meta_of(card).get(k) for k in ('owner','branch','cycle'))):
            raise CardError('состав работы отличается от общей брони')
        if cmd == 'close' and (not live.matches(card) or revision(root,card,live.tip)!=meta_of(card)['revision']):
            raise CardError('сначала проверьте интеграцию в origin')
    if cmd == 'take':
        if shared != args.publish:
            raise CardError('флаг --publish нужен только в общем режиме, после разрешения на запись брони')
        existing = (foreign_branches(root, {cid: cards[cid]}) or [(cid, [])])[0][1]
        owner = args.owner or git(root, "config", "user.name")
        if not owner:
            sys.exit("taskflow: укажите `--owner` (git config user.name пуст)")
        current = git(root, 'branch','--show-current')
        if current is not None and args.branch and args.branch != current:
            raise CardError('--branch должна совпадать с текущей веткой')
        branch = args.branch or current
        base = cards.policy.get('base_branch') or base_branch(root)
        if not branch or branch == base or branch in BASE_BRANCHES or "refs/heads/" + branch == LEDGER:
            sys.exit("taskflow: сначала создайте ветку `feat/%s-<slug>` (или укажите `--branch`), затем `take`" % cid)
        pending = missing_in_base(root,cards,card)
        if pending:
            raise CardError('; '.join(pending))
        if any(b != branch for b in existing) and not shared:
            raise CardError('есть другая ветка задачи: проверьте занятость до take')
        changes.update(owner=owner, branch=branch)
        if shared:
            live = Ledger(root,cards)
            # Reuse requires matching local intent, identity and scope in reserve.
            prior = live.claim(cid)
            changes['cycle'] = prior['cycle'] if prior else uuid.uuid4().hex
    elif cmd == "review":
        if (cards.policy.get('require_pr',True) or filled(args.pr)) and not valid_url(args.pr):
            sys.exit("taskflow: `--pr` — ссылка http(s)://… на PR/MR")
        changes['pr'] = args.pr
        if any(ok for ok,_ in checklist(card_secs(card,'Проверки оператором'))):
            raise CardError('до review снимите прежние отметки MT')
        changes.update(revision=revision(root, card), accepted_by='—')
    elif cmd == "close":
        integrated(root, card, cards.policy.get('base_branch') or base_branch(root))
        changes['closed'] = today()
    elif cmd == "release":
        changes.update(owner="—", branch="—", pr="—")
        note = "Освобождена: %s" % args.reason if args.reason else None
    elif cmd == "reopen":
        changes.update(closed='—', pr='—')
        if status == 'закрыта':
            changes.update(status='готова', owner='—', branch='—')
        note = "Возвращена в работу: %s" % args.reason if args.reason else None
    elif cmd == "cancel":
        changes.update(owner="—", branch="—", pr="—")
        note = "Отменена: %s" % args.reason
    if cmd == 'cancel':
        dependents = [i for i,c in cards.items() if cid in deps_of(c) and status_of(c) != 'отменена']
        if dependents:
            raise CardError('сначала замените зависимость у: ' + ', '.join(dependents))
    if note and (not note.isprintable() or blank(COMMENT_RE.sub('',args.reason))):
        sys.exit("taskflow: `--reason` — одна содержательная строка")
    path = cards[cid]["path"]
    before = cards[cid]['raw']
    old = before.decode('utf-8-sig').replace('\r\n', '\n')
    try:
        if cmd in ('reopen','release'):
            old = reset_checks(old, card)
            changes.update(seal='—', revision='—', accepted_by='—')
        elif cmd == 'accept':
            old = accept(root, card, old, args, changes)
        to = changes['status']
        new = set_fields(old, changes)
        if cmd in ('accept','review'):
            new = set_fields(new, {'seal': seal(read_card(path,new.encode()))})
        if note:
            new = add_note(new, note)
    except CardError as e:
        sys.exit("taskflow: %s" % e)
    raw = encode_like(new, before)
    cards[cid] = read_card(path, raw)
    errs = validate_all(cards)
    if errs:
        print("taskflow: `%s` не выполнен — карточка не проходит проверку для `%s`:" % (cmd, to))
        return report(errs)
    if shared and cmd == 'take':
        intent = reserve(live, cards, cid, card)
        try:
            atomic(path, raw, before)
        except (OSError,CardError) as e:
            raise CardError(f'бронь записана, карточка нет: {e}; сверьте blocked и повторите take') from e
        intent.unlink()
    else:
        atomic(path, raw, before)
    extra = ", ".join("%s %s" % (k, changes[k]) for k in ("owner", "branch", "pr", "closed") if k in changes)
    print("taskflow: %s → `%s`%s" % (cid, to, "  (%s)" % extra if extra else ""))
    if cmd == 'accept' and to == 'на проверке':
        print('Сохраните частичное подтверждение; оставшиеся пункты: pending')
    else:
        print(NEXT_STEP[cmd] % (rel(path, root), cid))
    if shared and cmd in ('cancel','release','close'):
        print('После сверки и по разрешению снимите бронь: unreserve ' + cid + ' --publish')
    return 0


# ---------- создание ----------

STAMP = BACKLOG / '.taskflow.sha256'
HOOK = HOOKS / 'pre-commit'
CHECK_HOOKS = (HOOK, HOOKS / 'pre-merge-commit')
CONFIG = BACKLOG / 'config.toml'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_index(root, ids):
    def fetch(*args):
        result = subprocess.run(['git', *args], cwd=root, capture_output=True)
        if result.returncode:
            raise CardError('не удалось прочитать индекс Git')
        return result.stdout

    # ls-files includes intent-to-add placeholders that cannot enter a commit.
    tree = fetch('write-tree').decode('ascii').strip()
    entries = fetch('ls-tree', '-r', '-z', tree, '--', str(CARDS), str(CONFIG))
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp)
        for entry in entries.split(b'\0'):
            if not entry:
                continue
            fields, name = entry.split(b'\t', 1)
            mode, kind, oid = fields.split()
            path = Path(name.decode())
            if path != CONFIG and path.parent != CARDS:
                raise CardError('вложенный путь в cards/ не поддерживается')
            if mode not in (b'100644', b'100755') or kind != b'blob':
                raise CardError(f'необычный файл или конфликт в индексе: {path}')
            (snapshot / path).parent.mkdir(parents=True, exist_ok=True)
            (snapshot / path).write_bytes(fetch('cat-file', 'blob', oid.decode('ascii')))
        # Check only transitions staged now. Historical approvals do not freeze later work.
        head = git(root,'rev-parse','--verify','HEAD')
        changed = set(fetch('diff', '--name-only', '--no-renames', '-z', head, tree,
                            '--', str(CARDS)).split(b'\0')) if head else set()
        cards = load_cards(snapshot)
        for cid, card in cards.items():
            if ids and cid not in ids:
                continue
            if head and (str(card['path'].relative_to(snapshot)).encode() not in changed
                         or same_closure(root,card,head)):
                if 'error' not in card:
                    error = closure_error(root,card,head)
                    if error:
                        raise CardError(error)
                continue
            expected = meta_of(card).get('revision')
            if status_of(card) not in ('на проверке', 'принята', 'закрыта') or not filled(expected):
                continue
            if revision(root, card, tree) != expected:
                raise CardError(f'{cid}: revision не совпадает с индексом; перепроверьте результат')
        return cmd_validate(snapshot, ids, snapshot=True)


def upgrade_vendor(root, dry):
    script = Path(__file__).resolve()
    stamp, target = root / STAMP, root / VENDOR
    guard(stamp)
    old, new = target.read_bytes(), script.read_bytes()
    if script == target.resolve():
        raise CardError('для upgrade запустите новую версию из комплекта навыка')
    if not stamp.is_file() or stamp.read_bytes() != digest(old).encode():
        raise CardError('копия изменена или нет контрольной суммы; сравните вручную')
    if old == new:
        print('taskflow: копия актуальна')
        return 0
    if not dry:
        atomic(target, new, old)
        atomic(stamp, digest(new).encode(), digest(old).encode())
    print('taskflow: ' + ('будет обновлена ' if dry else 'обновлена ') + str(VENDOR))
    return 0


# Shared mode: one fast-forward log for all claims, including overlapping paths.
LEDGER = 'refs/heads/taskflow-reservations'


def checked(root,*args,data=None):
    try:
        proc = subprocess.run(['git',*args],cwd=root,input=data,text=True,capture_output=True,
                              env=dict(os.environ, GIT_TERMINAL_PROMPT='0'),timeout=30)
    except subprocess.TimeoutExpired:
        raise CardError(f'таймаут git {args[0]}; сверьте origin перед повтором') from None
    if proc.returncode:
        raise CardError(f'git {args[0]}: проверьте доступ, занятость и состояние origin')
    return proc.stdout.removesuffix('\n')


class Ledger:
    def __init__(self,root,cards):
        self.root = root
        self.base = 'refs/heads/' + (cards.policy.get('base_branch') or base_branch(root))
        if self.base == LEDGER:
            raise CardError('ветка брони не может быть основной')
        refs = checked(root,'ls-remote','--heads','origin',self.base,LEDGER)
        tips = {name:oid for oid,name in (row.split() for row in refs.splitlines())}
        self.parent = tips.get(LEDGER)
        self.tip = tips.get(self.base)
        if not self.tip:
            raise CardError('нет основной ветки origin')
        objects = [self.tip] + ([self.parent] if self.parent else [])
        checked(root,'fetch','--no-tags','--no-write-fetch-head','--no-recurse-submodules','origin',*objects)
        self.claims = {}
        if self.parent:
            document = json.loads(checked(root,'cat-file','blob',self.parent+':reservations.json'))
            if not isinstance(document,dict) or document.get('schema')!=1 or not isinstance(document.get('claims'),dict):
                raise CardError('неизвестный формат брони')
            self.claims = document['claims']
            for key,record in self.claims.items():
                if (not ID_RE.fullmatch(key) or not isinstance(record,dict) or
                        any(not isinstance(record.get(k),str) or not record[k].isprintable() or not filled(record[k])
                            for k in ('owner','branch','worktree','source')) or not isinstance(record.get('files'),list) or
                        any(not isinstance(p,str) or invalid_path(p) for p in record['files'])):
                    raise CardError('повреждена запись брони')

    def claim(self,cid):
        # Older claims still block conflicts, but cannot authorize a transition.
        row = self.claims.get(cid)
        if row and (not isinstance(row.get('cycle'),str) or not re.fullmatch('[0-9a-f]{32}',row['cycle'])):
            raise CardError('нет корректного идентификатора цикла брони')
        return row

    def identity(self,create=False):
        path = Path(checked(self.root,'rev-parse','--absolute-git-dir'))/'taskflow-worktree'
        guard(path)
        if not path.exists():
            if not create:
                raise CardError('в этой рабочей копии нет своей брони')
            atomic(path,uuid.uuid4().hex.encode(),mode=0o600)
        return path.read_text().strip()

    def intent_path(self, cid):
        path = Path(checked(self.root,'rev-parse','--absolute-git-dir')) / ('taskflow-pending-' + cid)
        guard(path)
        return path

    def pending(self, cid, claim):
        path = self.intent_path(cid)
        return path.is_file() and json.loads(path.read_bytes()) == claim

    def recovery_path(self, cid):
        path = self.intent_path(cid).with_name('taskflow-recovered-' + cid)
        guard(path)
        return path

    def recovered_source(self, cid, lock):
        path = self.recovery_path(cid)
        if path.is_file():
            saved = json.loads(path.read_bytes())
            if saved['claim'] == lock:
                return saved['source']
        return lock['source']

    def publish(self):
        root = self.root
        urls = checked(root,'remote','get-url','--push','--all','origin').splitlines()
        if urls != [checked(root,'remote','get-url','origin')] or git(root,'config','--bool','remote.origin.mirror')=='true':
            raise CardError('нужен один совпадающий origin для чтения и записи')
        data = json.dumps({'schema':1,'claims':self.claims},sort_keys=True,ensure_ascii=False)
        blob = checked(root,'hash-object','-w','--stdin',data=data)
        tree = checked(root,'mktree',data=f'100644 blob {blob}\treservations.json\n')
        parents = ['-p',self.parent] if self.parent else []
        commit = checked(root,'commit-tree',tree,*parents,'-m','taskflow: reservations')
        # Never force. Concurrent writers have the same parent; at most one fast-forward wins.
        checked(root,'push','--no-follow-tags','--recurse-submodules=no','origin',commit+':'+LEDGER)
        if checked(root,'ls-remote','--heads','origin',LEDGER).split() != [commit,LEDGER]:
            raise CardError('после записи бронь изменилась: проверьте blocked, повторите take')

    def current(self,card):
        name = rel(card['path'],self.root)
        return git(self.root,'rev-parse','--verify',self.tip+':'+name)

    def matches(self,card):
        return self.current(card) == checked(self.root,'hash-object','--',rel(card['path'],self.root))

    def prerequisites(self, cards, card):
        hits = []
        if git(self.root,'rev-parse','--verify',self.tip+':'+str(CONFIG)) != checked(self.root,'hash-object','--',str(CONFIG)):
            hits.append('настройки отличаются от основной ветки origin')
        if git(self.root,'merge-base','--is-ancestor',self.tip,'HEAD') is None or not self.matches(card):
            hits.append('сначала обновите ветку и карточку из основной ветки origin')
        for dep in deps_of(card):
            if not self.matches(cards[dep]):
                hits.append('зависимость не подтверждена в origin: '+dep)
            else:
                error = closure_error(self.root, cards[dep], self.tip)
                if error:
                    hits.append('origin: ' + error)
        return hits

    def conflicts(self,cid,card):
        hits = []
        paths = files_of(card)
        branch = git(self.root,'branch','--show-current')
        for key,row in self.claims.items():
            if cid == key:
                reason = 'задача занята'
                if row['branch'] == branch and self.pending(cid,row):
                    reason += ' · прервано: повторите take или проверьте --abort-cycle ' + row['cycle']
            elif row['branch'] == branch:
                reason = 'занята текущая ветка; выберите отдельную ветку от базы'
            elif not paths or not row['files'] or any(paths_overlap(p,q) for p in paths for q in row['files']):
                reason = 'пересекаются пути'
            else:
                continue
            hits.append(f"origin: {key} · {row['owner']} · {row['branch']} · {', '.join(row['files']) or 'весь проект'} · {reason}")
        return hits

    def abort(self,cid,card,cycle):
        lock = self.claim(cid)
        if (not lock or lock['cycle'] != cycle or not self.pending(cid,lock)
                or lock['worktree'] != self.identity() or status_of(card) not in FREE
                or git(self.root,'branch','--show-current') != lock['branch']
                or not self.matches(card) or meta_of(card).get('cycle') == cycle
                or git(self.root,'rev-parse','--verify','HEAD:'+rel(card['path'],self.root)) != self.current(card)):
            raise CardError('нет подтверждённого прерывания этой брони в исходной ветке')
        del self.claims[cid]
        self.publish()
        self.intent_path(cid).unlink()

    def release(self,cid,card):
        lock = self.claim(cid)
        if not lock or lock['worktree'] != self.identity() or status_of(card) not in FREE + ('закрыта','отменена'):
            raise CardError('нет своей брони или работа ещё активна')
        if meta_of(card).get('cycle') != lock['cycle']:
            raise CardError('карточка не относится к текущему циклу брони')
        if status_of(card) in FREE:
            # A checkout of the original free blob is not a release. A newer free
            # blob may already have reached the base by the time we unreserve.
            if self.current(card) == self.recovered_source(cid,lock):
                if git(self.root,'branch','--show-current') != lock['branch'] or self.matches(card):
                    raise CardError('сначала выполните release в своей рабочей ветке')
            elif not self.matches(card):
                raise CardError('обновите освобождённую карточку из origin')
        elif not self.matches(card):
            raise CardError('сначала сверьте статус с основной веткой origin')
        del self.claims[cid]
        self.publish()
        self.recovery_path(cid).unlink(missing_ok=True)


def reserve(ledger,cards,cid,previous):
    obstacles = ledger.prerequisites(cards,previous)
    if obstacles:
        raise CardError('; '.join(obstacles))
    record = {k:meta_of(cards[cid])[k] for k in ('branch','owner','cycle')}
    record.update(worktree=ledger.identity(create=True),source=ledger.current(previous),files=files_of(previous))
    intent = ledger.intent_path(cid)
    prior = ledger.claim(cid)
    if prior and ledger.pending(cid,prior) and dict(record, source=prior['source']) == prior:
        # Keep the remote claim and pending intent intact through another crash.
        # Local release compares origin with the blob actually taken on retry.
        receipt = ledger.recovery_path(cid)
        atomic(receipt, json.dumps({'claim':prior, 'source':record['source']}).encode(),
               receipt.read_bytes() if receipt.exists() else None, mode=0o600)
        return intent
    conflicts = ledger.conflicts(cid,previous)
    if conflicts:
        raise CardError('; '.join(conflicts))
    atomic(intent, json.dumps(record, sort_keys=True).encode(),
           intent.read_bytes() if intent.exists() else None, mode=0o600)
    ledger.claims[cid] = record
    ledger.publish()
    return intent


DEFAULT_CONFIG = """[project]
prefix = "T"
default_priority = "P2"
# base_branch = "main"  # иначе определяется по Git

[workflow]
require_pr = true

[execution]
parallel_tasks = false  # true: отдельная ветка брони в origin
"""

VIEWS = {'show':'карточка', 'resume':'активные задачи и следующий шаг',
         'pending':'что ждёт решения владельца', 'blocked':'причины блокировки',
         'handoff':'передача контекста', 'history':'история карточки в Git',
         'doctor':'диагностика проекта', 'unreserve':'снять свою опубликованную бронь'}


def policy(root):
    file = root / CONFIG
    if not file.exists():
        return {}
    return parse_policy(root, file.read_text(encoding='utf-8'))


def parse_policy(root, text):
    rules = tomllib.loads(text.removeprefix('\ufeff'))
    supported = tomllib.loads(DEFAULT_CONFIG)
    supported['project']['base_branch'] = ''
    flat = {}
    for group, values in rules.items():
        if group not in supported or not isinstance(values,dict):
            raise CardError(f'неизвестный раздел: {group}')
        for k, v in values.items():
            if k not in supported[group] or type(v) is not type(supported[group][k]):
                raise CardError(f'неверный параметр {group}.{k}')
            flat[k] = v
    if (flat.get('default_priority', 'P2') not in PRIORITIES or
            not re.fullmatch('[A-Z][A-Z0-9]*',flat.get('prefix','T'))):
        raise CardError('проверьте default_priority и prefix')
    if 'base_branch' in flat:
        name = flat['base_branch']
        if name.startswith('-') or git(root,'check-ref-format','refs/heads/'+name) is None or 'refs/heads/'+name == LEDGER:
            raise CardError('неверная base_branch')
    return flat


def policy_conflict(root, cards):
    if not cards.policy.get('parallel_tasks'):
        committed = git(root,'show','HEAD:'+str(CONFIG))
        if committed and parse_policy(root, committed).get('parallel_tasks'):
            return 'нельзя отключить общую бронь незакоммиченной правкой'
    return None


def missing_in_base(root,cards,card):
    result = []
    for dep in deps_of(card):
        required = cards.get(dep)
        if not required or status_of(required) != 'закрыта' or git(root,'rev-parse','--git-dir') is None:
            continue
        ref = 'refs/heads/' + (cards.policy.get('base_branch') or base_branch(root))
        path = rel(required['path'],root)
        blob = git(root,'rev-parse','--verify',ref+':'+path)
        if not blob or git(root,'hash-object','--',path)!=blob:
            result.append(f'закрытие {dep} ещё не подтверждено в {ref}')
        else:
            error = closure_error(root,required,ref)
            if error:
                result.append(error)
    return result


def availability(root,cards):
    if cards.policy.get('parallel_tasks'):
        current = Ledger(root,cards)
        for cid,card in cards.items():
            if status_of(card) in FREE:
                cards.obstacles[cid] = current.prerequisites(cards,card) + current.conflicts(cid,card)
    else:
        branch = git(root,'branch','--show-current')
        for cid,names in foreign_branches(root,cards):
            cards.obstacles[cid] = ['уточнить занятость: ' + n for n in names if n != branch]
    conflict = policy_conflict(root,cards)
    for cid,card in cards.items():
        if status_of(card) in FREE:
            reasons = cards.obstacles.setdefault(cid,[])
            if conflict:
                reasons.append(conflict)
            reasons.extend(missing_in_base(root,cards,card))


def inspect_queue(root,args):
    cards = load_cards(root)
    cmd = args.cmd
    if hasattr(args,'id') and args.id not in cards:
        raise CardError('нет такой карточки')
    if cmd == 'history':
        log = git(root,'log','--format=%h %as %s','--',str(CARDS/(args.id+'.md')))
        if log is None:
            raise CardError('история Git недоступна')
        print(log or 'Ещё нет коммитов')
        return 0
    if cmd == 'show':
        print(cards[args.id]['path'].read_text(encoding='utf-8-sig'))
    errors = validate_all(cards)
    if cmd == 'doctor':
        print(f'Копия: {root}; база: ' + (cards.policy.get('base_branch') or base_branch(root)))
        print('Бронь: ' + ('origin' if cards.policy.get('parallel_tasks') else 'только локальная'))
        if git(root,'rev-parse','--show-toplevel') != str(root):
            errors.append('нужен корень Git')
        if not (root/TEMPLATE).is_file():
            errors.append('нет шаблона карточки')
        text = (root/README).read_text() if (root/README).is_file() else ''
        if text.count(BOARD_START)!=1 or text.count(BOARD_END)!=1 or text.index(BOARD_START)>text.index(BOARD_END):
            errors.append('нет пары маркеров доски')
        stamp, script = root/STAMP, root/VENDOR
        if stamp.exists() or script.exists():
            if not (stamp.is_file() and script.is_file() and stamp.read_text().strip()==digest(script.read_bytes())):
                errors.append('проверьте локальные изменения скрипта и контрольную сумму')
        hooks = git(root,'config','--get','core.hooksPath')
        print('core.hooksPath:', hooks or 'по умолчанию')
        if hooks == str(HOOKS) and (any(not os.access(root/h,os.X_OK) for h in CHECK_HOOKS) or not script.is_file()):
            errors.append('проверьте pre-commit, pre-merge-commit и копию скрипта')
    if errors:
        return report(errors)
    if cmd == 'unreserve':
        if not args.publish or not cards.policy.get('parallel_tasks'):
            raise CardError('нужен общий режим и --publish')
        ledger = Ledger(root,cards)
        if args.abort_cycle is not None:
            ledger.abort(args.id,cards[args.id],args.abort_cycle)
        else:
            ledger.release(args.id,cards[args.id])
        print(f'Бронь {args.id} снята')
        return 0
    if cmd in ('blocked','doctor','handoff','resume'):
        availability(root,cards)
    if cmd == 'doctor':
        print(summary(cards))
        return 0
    for card in sorted(cards.values(),key=sort_key):
        m = meta_of(card)
        cid, status = m['id'], m['status']
        heading = f"{cid} · {m['title']} · {status}"
        wait = [t for ok,t in checklist(card_secs(card,'Проверки оператором')) if not ok]
        if cmd == 'pending':
            if status == 'уточняется':
                print(heading, first_line(card_secs(card,'Заметки')))
            elif status == 'на проверке':
                print(heading, *wait or ['подтвердить результат без MT'], sep='\n  ')
        elif cmd == 'blocked' and status in FREE and not ready(cards,cid):
            print(heading, *blocked_reason(cards,cid), sep='\n  ')
        elif (cmd=='handoff' and cid==args.id) or (cmd=='resume' and status in ACTIVE + ('уточняется',)):
            print(heading)
            for k in ('owner','branch','pr','revision','files','depends_on','accepted_by'):
                if filled(m.get(k)):
                    print(f'{k}: {m[k]}')
            for name in ('Цель','Контекст','Границы','Риски и откат','План','Критерии приёмки','Самопроверки',
                         'Проверки оператором','Доказательства','Заметки','Следующий шаг'):
                body = card_secs(card,name).strip()
                if filled(body):
                    print(name+':',body)
            if status in FREE and not ready(cards,cid):
                print('Ждёт:',*blocked_reason(cards,cid))
            print('Дальше:',{'в работе':'завершить проверки → review','на проверке':'ждать решения → accept',
                'принята':'проверить интеграцию → close','черновик':'заполнить → ready',
                'уточняется':'ответить на вопросы → ready'}.get(status,'проверить next' if status in FREE else 'архив'))
    return 0


def cmd_init(root, vendor=False, hooks=False, dry=False):
    pending = {}
    switch = False
    guard(root / STAMP)
    if not (root / CONFIG).exists():
        pending[CONFIG] = DEFAULT_CONFIG.encode()
    else:
        policy(root)
    if not (root / TEMPLATE).exists():
        pending[TEMPLATE] = template('card.md').encode()
    if not (root / README).exists():
        pending[README] = (template('README-header.md') + '\n' + BOARD_START + '\n' +
                           render_board(Backlog()) + BOARD_END + '\n').encode()
    else:
        text = (root / README).read_text(encoding='utf-8-sig')
        if text.count(BOARD_START) != 1 or text.count(BOARD_END) != 1 or text.index(BOARD_END) < text.index(BOARD_START):
            raise CardError('в README.md нет корректной пары маркеров taskflow:board')
    if vendor and not (root / VENDOR).exists():
        if (root / STAMP).exists():
            raise CardError('есть контрольная сумма без скрипта')
        pending[VENDOR] = Path(__file__).resolve().read_bytes()
        pending[STAMP] = digest(pending[VENDOR]).encode()
    if hooks:
        if VENDOR not in pending and not (root / VENDOR).is_file():
            raise CardError('`--hooks` нужна копия скрипта: init --vendor --hooks')
        if git(root, 'rev-parse', '--show-toplevel') != str(root):
            raise CardError('для --hooks нужен корень Git')
        previous = git(root, 'config', '--get', 'core.hooksPath')
        if previous not in (None, str(HOOKS)):
            raise CardError('уже настроен core.hooksPath; подключите проверку вручную')
        guard(root / HOOKS)
        for hook in CHECK_HOOKS:
            guard(root / hook)
        switch = previous is None
        if switch:
            current = Path(checked(root,'rev-parse','--path-format=absolute','--git-common-dir')) / 'hooks'
            if current.parent != Path(checked(root,'rev-parse','--absolute-git-dir')):
                raise CardError('не меняйте общий hooksPath из дополнительного worktree')
            managed = {root / h for h in CHECK_HOOKS}
            for folder in (current, root / HOOKS):
                if folder.exists() and any(p.is_file() and not p.name.endswith('.sample') and
                                           os.access(p, os.X_OK) and p not in managed for p in folder.iterdir()):
                    raise CardError('существующие хуки Git: подключите проверку вручную')
        expected = template('pre-commit').encode()
        for hook in CHECK_HOOKS:
            if (root / hook).exists():
                if (root / hook).read_bytes() != expected or not os.access(root / hook, os.X_OK):
                    raise CardError(f'другой или неисполняемый {hook}; настройте вручную')
            else:
                pending[hook] = expected
        if (root / VENDOR).is_file() and (root / VENDOR).read_bytes() != Path(__file__).resolve().read_bytes():
            raise CardError('сначала проверьте версию проектного скрипта')
    if not dry:
        for path, data in pending.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            atomic(root / path, data, mode=0o755 if path in (VENDOR, *CHECK_HOOKS) else 0o644)
        if switch and (git(root, 'config', '--local', 'core.hooksPath', str(HOOKS)) is None or
                       git(root, 'config', '--get', 'core.hooksPath') != str(HOOKS)):
            raise CardError('не подключён core.hooksPath; проверьте git config')
    names = sorted(map(str, pending)) + (['core.hooksPath = .githooks'] if switch else [])
    print('taskflow: ' + (('план: ' if dry else 'создано ') + ', '.join(names) if names else 'docs/backlog/ уже есть'))
    return 0


def cmd_new(root, args):
    cards = load_cards(root)
    prefix = (args.prefix or cards.policy.get('prefix','T')).upper()
    args.priority = args.priority or cards.policy.get('default_priority','P2')
    if not re.fullmatch(r"[A-Z][A-Z0-9]*", prefix):
        sys.exit("taskflow: префикс `%s` не `[A-Z][A-Z0-9]*`" % prefix)
    if not TYPE_RE.match(args.type):
        sys.exit("taskflow: type `%s` — слово латиницей: feature, bug, chore, docs или своё" % args.type)
    title = args.title.strip()
    if not title or title.startswith("[") or not title.isprintable():
        sys.exit("taskflow: title пуст, начинается с `[` или многострочный")
    deps = str_list(args.depends)
    files = [norm_path(p) for p in parse_paths(args.files, option='--files')]
    unknown = [d for d in deps if d not in cards]
    if unknown:
        sys.exit("taskflow: зависимость %s не найдена — заведите её раньше (`new --prefix …`)"
                 % ", ".join("`%s`" % d for d in unknown))
    if any(invalid_path(p) for p in files):
        sys.exit("taskflow: `--files` — точные пути без глобов (каталог целиком — `src/`)")
    nums = [int(m.group(1)) for cid in cards for m in [re.fullmatch(re.escape(prefix) + r"-(\d+)", str(cid))] if m]
    cid = "%s-%02d" % (prefix, max(nums, default=0) + 1)
    if cid in cards or not ID_RE.match(cid):
        sys.exit("taskflow: для префикса %s нет свободного ID до %s-99" % (prefix, prefix))
    path = root / CARDS / (cid + ".md")
    project_template = root / TEMPLATE
    text = project_template.read_text(encoding="utf-8-sig") if project_template.is_file() else template("card.md")
    try:
        text = fill(text, id=cid, title=title, type=args.type, priority=args.priority, created=today(),
                    depends=", ".join(deps), files=", ".join(files))
    except CardError as e:
        sys.exit("taskflow: %s" % e)
    if not text.lstrip("\ufeff").startswith("---"):
        sys.exit("taskflow: шаблон %s не даёт frontmatter (`---` … `---`) — исправьте его" % TEMPLATE)
    text = set_fields(text, {'status':'черновик'})
    if not re.search(r'^format:', text.partition('\n---\n')[0], re.M):
        text = text.replace('---\n', '---\nformat: 1\n', 1)
    candidate = read_card(path, text.encode())
    if cid_of(candidate) != cid or 'error' in candidate:
        raise CardError('неверный шаблон: ID или структура')
    if files_of(candidate) != files:
        raise CardError('шаблон изменил список files')
    cards[cid] = candidate
    errors = validate_all(cards)
    if errors:
        return report(errors)
    atomic(path, text.encode())
    print("taskflow: заведена %s" % path)
    print(f'Черновик: заполните разделы → ready {cid}')
    return int(args.strict)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:          # вывод уходит в `head`/`less` — не печатать traceback
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)