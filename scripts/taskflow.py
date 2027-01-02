#!/usr/bin/env python3
"""Очередь в Git. Запуск: python3 taskflow.py [--root DIR] --help. См. USAGE.md."""
import argparse
from copy import copy
import hmac
import selectors
import signal
import time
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

__version__ = "1.5.0"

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
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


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


class TaskParser(argparse.ArgumentParser):
    def parse_args(self, args=None, namespace=None):
        parsed, extra = self.parse_known_args(args, namespace)
        if extra:
            message = 'unrecognized arguments: ' + ' '.join(extra)
            if parsed.cmd in ('resume','pending'):
                message += '\n' + view_hint(parsed.cmd)
            self.error(message)
        return parsed


def view_hint(command):
    return f'taskflow {command} — без ID. Для одной задачи: handoff ID или show ID.'


BASE_HINT = ('нужен полный SHA доступной базы, предка HEAD. Для согласованной ссылки BASE_REF: '
             'git rev-parse --verify --end-of-options "${BASE_REF}^{commit}"; '
             'сверьте результат SHA, затем git merge-base --is-ancestor "$SHA" HEAD. '
             'Только при коде 0: taskflow validate --base "$SHA"')
BY_HINT = ('нужна подпись оператора: --by "QA-1" (пример); одна печатная строка с буквой '
           'или цифрой, без запятой и длинного тире (—); дату добавит CLI. '
           'Проверьте pending и укажите только подтверждённые MT')


def main(argv=None, root=None):
    root = Path(root) if root else find_root()
    parser = TaskParser(prog="taskflow", description="Очередь задач проекта в docs/backlog")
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
    new.add_argument("--key", help="устойчивый ключ результата для повторного импорта")
    new.add_argument("--type", default="feature")
    new.add_argument("--priority", choices=PRIORITIES)
    new.add_argument("--depends", default="", help="ID через запятую")
    new.add_argument("--files", default="", help="пути через запятую: 'a.py,b.py' — два пути; запятая в имени недопустима")
    new.add_argument("--strict", action="store_true", help="сохранить черновик, вернуть 1 до оформления")
    check = sub.add_parser('check',allow_abbrev=False,help='выполнить разрешённые локальные проверки для ID')
    check.add_argument('id')
    start = sub.add_parser('take-next', allow_abbrev=False, help='из чистой базы создать ветку и взять первую доступную задачу')
    start.add_argument('--expect', metavar='ID', help='отказ, если первой стала другая задача')
    start.add_argument('--owner', help='исполнитель (по умолчанию git config user.name)')
    start.add_argument('--publish', action='store_true', help='разрешить запись общей брони в origin')
    preview = sub.add_parser('preview', allow_abbrev=False, help='проверить переход без записи')
    preview.add_argument('target', choices=('ready','review'))
    preview.add_argument('id')
    preview.add_argument('--pr', default='—')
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
            p.add_argument('--expect-head', help='отказать при смене полного SHA HEAD')
        if cmd == 'accept':
            p.add_argument('items', nargs='*', help='номера явно принятых MT')
            p.add_argument('--by', required=True, help=BY_HINT)
        if cmd in ("reopen", "release", "cancel"):
            p.add_argument("--reason", required=(cmd == "cancel"), help="причина — одна строка, попадает в «Заметки»")
    for command, desc in VIEWS.items():
        view = sub.add_parser(command, help=desc)
        if command in ('resume','pending'):
            view.description = view_hint(command)
        if command in ('show','history','handoff','unreserve'):
            view.add_argument('id')
        if command == 'unreserve':
            view.add_argument('--publish',action='store_true')
            view.add_argument('--abort-cycle',metavar='UUID',help='отменить прерванное взятие из этой копии')
    series = sub.add_parser('series', allow_abbrev=False, help='независимые PR без автоматической приёмки')
    actions = series.add_subparsers(dest='step', required=True)
    actions.add_parser('report', help='только текущие карточки, без сети и захвата')
    for op in ('status', 'take'):
        part = actions.add_parser(op, allow_abbrev=False, help='сверить origin' + (' и взять задачу' if op == 'take' else ' без захвата'))
        part.add_argument('--owner', required=True)
        part.add_argument('--max-pr', type=int, required=True, help='предел открытых PR (1..100)')
        part.add_argument('--until', type=int, required=True, help='срок старта в секундах Unix')
        part.add_argument('--base-tip', required=True, help='полный SHA согласованной базы')
        if op == 'take':
            part.add_argument('--expect', required=True, metavar='ID')
            part.add_argument('--snapshot', required=True, help='отпечаток из series status')
            part.add_argument('--verified', action='append', default=[], metavar='ID=SHA',
                              help='исполнитель сверил открытый PR и проверки этой вершины; повторить для каждого')
    cycle = sub.add_parser('cycle',allow_abbrev=False,help='ограниченный локальный цикл A4')
    steps = cycle.add_subparsers(dest='step',required=True)
    for op in ('start','status','resume','check','review','stop'):
        part = steps.add_parser(op,allow_abbrev=False,help={
            'start':'новая серия; повтор показывает состояние без нового захвата',
            'status':'после закрытия или обрыва: проверить decision и resume_argv без захвата',
            'resume':'продолжить после проверки status (может взять задачу)',
            'check':'запустить согласованную проверку', 'review':'передать на проверку',
            'stop':'остановить серию без отката работы'}[op])
        part.add_argument('key')
        if op=='resume':
            part.add_argument('--expect',help='ID из cycle status, вместе с --base-tip')
            part.add_argument('--base-tip',help='полный SHA базы из cycle status, вместе с --expect')
        if op=='start':
            part.add_argument('--owner',required=True)
            part.add_argument('--max-tasks',type=int,required=True)
            part.add_argument('--seconds',type=int,required=True)
        if op in ('check','review'):
            part.add_argument('--expect',required=True)
        if op=='check':
            part.add_argument('--attempt',required=True)
        if op=='review':
            part.add_argument('--pr',default='—')
    org = sub.add_parser('organize', help='разложить карточки по статусу')
    org.add_argument('--dry-run', action='store_true')
    org.add_argument('--links', action='store_true', help='перенести простые ссылки из плоской очереди Git')
    sub.add_parser("next", help="что взять сейчас")
    validate = sub.add_parser("validate", help="проверить карточки")
    mode = validate.add_mutually_exclusive_group()
    mode.add_argument("--index", action="store_true")
    mode.add_argument('--base', metavar='SHA', help=BASE_HINT)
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
        if args.cmd in ('check','cycle','series'):
            # A partial report is never a successful check, even through a pipe.
            with open(os.devnull,'w') as sink:
                os.dup2(sink.fileno(),sys.stdout.fileno())
            sys.exit('taskflow: check: вывод прерван; проверьте журнал')
        raise
    except (OSError, ValueError, CardError, subprocess.TimeoutExpired) as e:
        sys.exit(f'taskflow: {e}')


def dispatch(root, args):
    if args.cmd == 'preview':
        return preview_transition(root, args)
    if args.cmd == 'series':
        return cmd_series(root, args)
    if args.cmd == 'cycle':
        return cmd_cycle(root,args)
    if args.cmd == 'check':
        return cmd_check(root,args.id)
    if args.cmd in VIEWS:
        return inspect_queue(root,args)
    if args.cmd == 'organize':
        return organize(root, args.dry_run, args.links)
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
    if args.cmd == 'take-next':
        return cmd_take_next(root, args)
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


def unquote(value):
    """Снять одну пару внешних кавычек; кавычки внутри или только с одного края — часть текста."""
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"" and value[0] not in value[1:-1]:
        return value[1:-1]
    return value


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
        elif key == 'title' and not raw.startswith('['):
            meta[key] = unquote(raw)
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
        self.dep_issues = {}  # one command only: ID зависимости → причины отказа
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


def card_location(card):
    if status_of(card) == 'закрыта':
        value = meta_of(card).get('closed')
        if not isinstance(value, str) or datetime.date.fromisoformat(value).isoformat() != value:
            raise CardError(f'{cid_of(card)}: требуется closed YYYY-MM-DD')
        return CARDS / 'completed' / value[:7] / card['path'].name
    return CARDS / 'planned' / card['path'].name


def card_paths(folder, level='root'):
    guard(folder)
    for path in sorted(folder.iterdir()):
        guard(path)
        if path.is_dir():
            if level == 'root' and path.name in ('planned','completed'):
                yield from card_paths(path, path.name)
            elif level == 'completed' and re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])',path.name) and not path.name.startswith('0000'):
                yield from card_paths(path, 'month')
            else:
                raise CardError(f'неподдерживаемая папка карточек: {path}')
        elif path.suffix == '.md' and not path.name.startswith('_'):
            if not path.is_file():
                raise CardError(f'необычный файл: {path}')
            yield path


def rebase_links(raw, dest, locations, tracked, parent=CARDS):
    """Only flat, unambiguous inline file links. Never rewrite the contract text."""
    def fail(url):
        raise CardError(f'{dest.name}: неоднозначная или недоступная ссылка: {url}')

    def replace(m):
        url = m[1]
        if url.startswith(('https://', 'http://', 'mailto:', '#')):
            return m[0]
        path, marker, fragment = url.partition('#')
        if not re.fullmatch(r'(?:\.\./)*[\w-][\w.-]*(?:/[\w-][\w.-]*)*', path):
            fail(url)
        old = Path(os.path.normpath(parent / path))
        if '..' in old.parts or old not in tracked:
            fail(url)
        if CARDS in old.parents and old.name in locations:
            target = locations[old.name]
        elif CARDS not in old.parents:
            target = old
        else:
            fail(url)
        return '](' + os.path.relpath(target, dest.parent) + marker + fragment + ')'

    text = raw.decode('utf-8')
    header = re.match(r'\A\ufeff?---\r?\n.*?\n---\r?\n', text, re.S)
    if not header:
        fail('frontmatter')
    lines = text[header.end():].splitlines(keepends=True)
    for i, line in enumerate(lines):
        if re.search(r'^\s*(?:```|~~~|\[[^]]+\]:)|\]\[|<a\s|<img\s', line, re.I):
            fail(line.strip())
        if '``' in line or '\\`' in line or line.count('`') % 2:
            fail(line.strip())
        if '](' not in line:
            continue
        pattern = r'\]\(([^()\s]+)\)'
        if (len(re.findall(pattern,line)) != line.count('](') or
                len(re.findall(r'(?<!\\)\[[^\[\]\\]*\]\(',line)) != line.count('](') or
                any('](' in part for part in line.split('`')[1::2]) or
                line.startswith(('    ','\t'))):
            fail(line.strip())
        lines[i] = re.sub(pattern, replace, line)
    return (text[:header.end()] + ''.join(lines)).encode('utf-8')


def link_files(root, ref):
    try:
        entries = checked(root, 'ls-tree', '-rz', ref).split('\0')
    except UnicodeError as error:
        raise CardError('имя файла Git не в UTF-8: перенос ссылок остановлен') from error
    return {Path(row.partition('\t')[2]) for row in entries if row.startswith(('100644 ', '100755 '))}


def link_proofs(root, cards, history):
    # The first signed Git version fixes the reference directory. In particular
    # reverting just the body to flat bytes must not revive the original seal.
    locations = {c['path'].name: c['path'].relative_to(root) for c in cards.values()}
    files = {}
    for card in cards.values():
        card.pop('link_source', None)
        card.pop('link_required', None)
        stamp = meta_of(card).get('seal')
        if 'error' in card or not re.fullmatch('[a-f0-9]{64}', str(stamp)) or '](' not in card['body']:
            continue
        dest = locations[card['path'].name]
        if dest.parent == CARDS:
            continue
        refs = checked(history,'log','--first-parent','--diff-merges=first-parent','--no-renames',
                   '--diff-filter=AM','--format=%H','--no-patch','-S'+stamp,'HEAD','--',
                   str(CARDS / dest.name),str(CARDS / 'planned' / dest.name),str(dest))
        for ref in reversed(refs.splitlines()):
            if ref not in files:
                files[ref] = link_files(history,ref)
            names = [p for p in files[ref] if CARDS in p.parents and p.name == dest.name]
            if len(names) != 1:
                continue
            old = names[0]
            src = subprocess.run(['git','cat-file','blob',ref+':'+str(old)],cwd=history,capture_output=True)
            if src.returncode:
                continue
            original = read_card(card['path'],src.stdout)
            if 'error' in original or meta_of(original).get('seal') != stamp or seal(original) != stamp:
                continue
            card['link_required'] = True
            try:
                projected = rebase_links(src.stdout,dest,locations,files[ref],old.parent)
            except CardError:
                if old == dest:
                    card.pop('link_required')
                break
            view = read_card(card['path'],projected)
            # Keep the existing rules for status and the independent closure clock.
            if view.get('body') == card['body'] and seal(dict(card,body=original['body'])) == stamp:
                card['link_source'] = original
                card['link_origin'] = (old.parent, files[ref])
                card['link_projection'] = card['raw']
            break


def valid_seal(card):
    stamp = meta_of(card).get('seal')
    if not card.get('link_required'):
        return stamp == seal(card)
    original = card.get('link_source')
    return bool(original and seal(dict(card,body=original['body'])) == stamp
                and card['raw'] == card.get('link_projection')
                and read_card(card['path'],card['raw']).get('body') == card['body'])


def organize(root, dry, links=False):
    cards = load_cards(root)
    errors = validate_all(cards)
    if errors:
        return report(errors)
    moves = []
    for card in cards.values():
        source = card['path']
        target = root / card_location(card)
        if source != target:
            parent = root / CARDS
            for part in target.parent.relative_to(parent).parts:
                parent = parent / part
                guard(parent)
                if parent.exists() and not parent.is_dir():
                    raise CardError(f'не каталог: {parent}')
            if target.exists() or target.is_symlink():
                raise CardError(f'уже существует {target}')
            moves.append((source, target, card['raw']))
    projected = {}
    if links and moves:
        if any(old.parent != root/CARDS for old, _, _ in moves) or len(moves) != len(cards):
            raise CardError('--links: требуется плоская очередь')
        head = checked(root, 'rev-parse', '--verify', 'HEAD')
        locations = {old.name: new.relative_to(root) for old,new,_ in moves}
        committed_queue(root,cards,head)
        tracked = link_files(root,head)
        for old,new,raw in moves:
            projected[old] = rebase_links(raw,new.relative_to(root),locations,tracked)
    done = []
    try:
        for old, new, data in moves:
            print(f'{rel(old,root)} → {rel(new,root)}')
            if not dry:
                after = projected.get(old, data)
                relocate(root, old, new, data, after)
                done.append((old, new, data, after))
        if links and done:
            errors = validate_all(load_cards(root))
            if errors:
                raise CardError(errors[0])
    except (OSError, CardError, UnicodeError):
        for old, new, data, after in reversed(done):
            relocate(root, new, old, after, data)
        raise
    print('План:' if dry else 'Перенесено:', len(moves))
    return 0


def relocate(root, old, target, before, raw):
    prepare_folder(root, target)
    guard(old)
    mode = stat.S_IMODE(old.stat().st_mode)
    if old.read_bytes() != before:
        raise CardError(f'{old} изменён другим автором')
    atomic(target, raw, mode=mode)
    try:
        guard(old)
        if old.read_bytes() != before:
            raise CardError(f'{old} изменён другим автором')
        old.unlink()
    except (OSError, CardError):
        guard(target)
        if target.read_bytes() == raw:
            target.unlink()
        raise


def prepare_folder(root, path):
    current = root
    for part in path.parent.relative_to(root).parts:
        current = current / part
        guard(current)
        current.mkdir(exist_ok=True)


def load_cards(root, *, history=None):
    """Backlog: ID → карточка (первый файл с таким ID). `_*.md` — заготовки, пропускаются."""
    folder = root / CARDS
    if not folder.is_dir():
        sys.exit("taskflow: нет %s/ в %s — выполните `init` из корня проекта" % (CARDS, root))
    cards = Backlog()
    cards.policy = policy(root)
    for path in card_paths(folder):
        card = read_card(path)
        if path.parent != folder and 'error' not in card:
            try:
                expected = card_location(card)
            except (ValueError, CardError):
                cards.errors.append(f'{path.stem}: неверная дата closed')
            else:
                if path != root / expected:
                    cards.errors.append(f'{path.stem}: ожидается {expected}')
        cid = str(card.get("meta", {}).get("id") or path.stem)
        if cid in cards:
            cards.errors.append("%s: ID уже занят файлом %s" % (cid, cards[cid]["path"].name))
            continue
        cards[cid] = card
    link_proofs(root, cards, history or root)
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


def review_fields(cards, card, status, ac, st, bad):
    meta, secs = meta_of(card), card['secs']
    if any(not ok for ok, _ in ac):
        bad("не все критерии приёмки отмечены `[x]`")
    if any(not ok for ok, _ in st):
        bad("не все самопроверки отмечены `[x]`")
    if cards.policy.get("require_pr", True) and not filled(meta.get("pr")):
        bad("`%s` требует `pr:` (ссылка на PR)" % status)
    if not has_text(secs.get("Доказательства", "")):
        bad("`%s` требует непустой `## Доказательства`" % status)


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
    stamp = meta.get('closed_at', '—')
    if stamp != '—':
        if status != 'закрыта':
            bad('closed_at допускается только для закрытой карточки')
        elif (not isinstance(stamp, str) or not re.fullmatch(
                r'[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z', stamp)
                or stamp[:10] != meta.get('closed')):
            bad('closed_at: требуется YYYY-MM-DDTHH:MM:SSZ с датой closed')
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
        review_fields(cards, card, status, ac, st, bad)
    if status in ('на проверке', 'принята', 'закрыта') and (meta.get('format') == '1' or filled(meta.get('seal')) or status == 'принята'):
        if not valid_seal(card) or not filled(meta.get('revision')):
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
    keys = {}
    for cid in sorted(good):
        key = meta_of(cards[cid]).get('result_key')
        if key is not None:
            if not valid_key(key):
                errs.append(f'{cid}: неверный result_key')
            elif key in keys:
                errs.append(f'{cid}: result_key уже у {keys[key]}')
            else:
                keys[key] = cid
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

def needs_scope(card):
    # Pre-format queues had no mandatory scope. Leave their history readable.
    return meta_of(card).get('format')=='1' and not files_of(card)


def ready(cards, cid):
    return not blocked_reason(cards, cid)


def blocked_reason(cards, cid):
    reasons = list(cards.obstacles.get(cid, []))
    if needs_scope(cards[cid]):
        reasons.append('уточните files')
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


def closure_paths(card):
    return (str(card_location(card)), str(CARDS / card['path'].name))


def same_closure(root, card, ref):
    """A comment-only change is not a new acceptance or closure."""
    if status_of(card) != 'закрыта':
        return False
    for name in closure_paths(card):
        old = subprocess.run(['git', 'cat-file', 'blob', ref + ':' + name],
                             cwd=root, capture_output=True)
        if not old.returncode:
            break
    if old.returncode:
        return False
    previous = read_card(card['path'], old.stdout)
    if meta_of(previous) != meta_of(card):
        return False
    if 'link_source' not in card:
        return previous.get('body') == card['body']
    if not valid_seal(card):
        return False
    # A linked card may have moved again since this closure. Verify the
    # previous text against its own tree, not the current link destinations.
    locations = {}
    for path in link_files(root, ref):
        if CARDS not in path.parents or path.suffix != '.md':
            continue
        if path.name in locations:
            return False
        locations[path.name] = path
    parent, tracked = card['link_origin']
    if Path(name).parent == parent == CARDS:
        return previous.get('body') == card['link_source']['body']
    try:
        raw = rebase_links(card['link_source']['raw'], Path(name), locations, tracked, parent)
    except CardError:
        return False
    return previous.get('body') == read_card(card['path'], raw).get('body')


def check_closure_clock(root, card, ref):
    """Follow this closed interval only, across moves and intervening edits."""
    stamp = meta_of(card).get('closed_at', '—')
    while ref:
        name = previous_card(root, ref, card)
        if not name:
            break
        raw = subprocess.check_output(['git','cat-file','blob',ref+':'+name],cwd=root)
        old = read_card(card['path'], raw)
        if status_of(old) != 'закрыта':
            break
        if meta_of(old).get('closed_at', '—') != stamp:
            raise CardError(f'{cid_of(card)}: нельзя менять closed_at без reopen')
        commit = checked(root,'log','-1','--first-parent','--diff-merges=first-parent',
                         '--no-renames','--format=%H','--no-patch',ref,'--',name).strip()
        if not commit:
            raise CardError(f'{cid_of(card)}: нет истории closed_at')
        ref = git(root,'rev-parse','--verify','-q',commit+'^1')


def closure_error(root, card, ref, base=None):
    """Check the tree that integrated this closure, not today's unrelated work."""
    if status_of(card) == 'закрыта':
        check_closure_clock(root, card, ref)
    expected = meta_of(card).get('revision')
    if status_of(card) != 'закрыта' or not filled(expected):
        return None
    paths = closure_paths(card)
    cid = cid_of(card)
    if base and not same_closure(root,card,base):
        # CI compares the actual candidate, including commits after the close.
        tree = ref
    else:
        # Walk past archival comments, always on the integrating side of merges.
        while True:
            tree = git(root,'log','-1','--first-parent','--diff-merges=first-parent',
                       '--no-renames','--format=%H','--no-patch',ref,'--',*paths)
            if not tree:
                return f'{cid}: не удалось проверить историю закрытия'
            ref = tree + '^1'
            if not same_closure(root,card,ref):
                break
    if revision(root,card,tree) != expected:
        return f'{cid}: revision при закрытии не совпадает с результатом интеграции'
    return None


def review_drift(root, card, head, base):
    """Catch a reviewed result changed by this candidate, before it is merged."""
    expected = meta_of(card).get('revision')
    if status_of(card) not in ('на проверке', 'принята') or not filled(expected):
        return None
    current = revision(root, card, head)
    if current == expected:
        return None
    # Do not blame an unrelated PR for drift that is already in its base.
    name = rel(card['path'], root)
    if (git(root, 'rev-parse', '--verify', '-q', base + ':' + name) == git(root, 'rev-parse', '--verify', head + ':' + name)
            and revision(root, card, base) == current):
        return None
    return f'{cid_of(card)}: revision не совпадает — результат изменён после review; выполните reopen'


def cmd_validate(root, ids, *, base=None, snapshot=False, loaded=None):
    cards = load_cards(root) if loaded is None else loaded
    errs = validate_all(cards)
    head = None if snapshot else git(root,'rev-parse','--verify','HEAD')
    if base is not None:
        if (not head or not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', base)
                or git(root,'rev-parse','--verify',base+'^{commit}') != base
                or git(root,'merge-base','--is-ancestor',base,head) is None):
            raise CardError(BASE_HINT)
        if git(root,'status','--porcelain','--untracked-files=all','--',str(CARDS),str(CONFIG)) != '':
            raise CardError('проверка --base требует чистую очередь из HEAD')
    if head and not errs:
        for cid,card in cards.items():
            if ids and cid not in ids:
                continue
            drift = review_drift(root,card,head,base) if base else None
            if drift:
                errs.append(drift)
            if status_of(card) != 'закрыта':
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


def queue_order(cards):
    free = sorted((c for c in cards.values() if status_of(c) in FREE), key=sort_key)
    return free, [c for c in free if ready(cards, cid_of(c))]


def clean_start(root, base, branch, tip, *, intent=None):
    if (git(root, 'symbolic-ref', '-q', 'HEAD') != 'refs/heads/' + branch or
            git(root, 'rev-parse', '--verify', 'HEAD') != tip or
            git(root, 'rev-parse', '--verify', 'refs/heads/' + base) != tip):
        raise CardError(f'проверьте ветку {branch} и вершину базы {base}')
    if git(root, '--no-optional-locks', 'status', '--porcelain', '--untracked-files=all',
           '--ignore-submodules=none') != '':
        raise CardError('нужна чистая рабочая копия и индекс, без новых файлов')
    gitdir = Path(checked(root, 'rev-parse', '--absolute-git-dir'))
    for marker in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG',
                   'rebase-merge', 'rebase-apply', 'sequencer'):
        if (gitdir / marker).exists():
            raise CardError(f'сначала завершите операцию Git: {marker}')
    if any(p != intent for p in gitdir.glob('taskflow-pending-*')):
        raise CardError('возможен прерванный take: сверьте blocked, ветку и прежнюю бронь')


def committed_queue(root, cards, tip):
    # Status alone misses ignored new cards, sparse checkout and assume-unchanged.
    raw = {rel(c['path'],root): c['raw'] for c in cards.values()}
    if (root / CONFIG).is_file():
        raw[str(CONFIG)] = (root / CONFIG).read_bytes()
    tracked = {}
    entries = checked(root, 'ls-tree', '-r', '-z', tip, '--', str(CARDS), str(CONFIG))
    for row in entries.split('\0'):
        if not row:
            continue
        info, name = row.split('\t', 1)
        path = Path(name)
        if path == CONFIG or (CARDS in path.parents and path.suffix == '.md' and not path.name.startswith('_')):
            mode, kind, oid = info.split()
            if mode not in ('100644','100755') or kind != 'blob':
                raise CardError(f'необычный файл в HEAD: {name}')
            tracked[name] = oid
    if raw.keys() != tracked.keys():
        raise CardError('состав очереди отличается от HEAD')
    for name, data in raw.items():
        # Compare the bytes just parsed, not the result of a project clean filter.
        expected = tracked[name]
        algorithm = 'sha256' if len(expected) == 64 else 'sha1'
        blob = b'blob %d\0' % len(data) + data
        if hashlib.new(algorithm, blob).hexdigest() != expected:
            raise CardError(f'{name} отличается от HEAD')
    if cards.policy != policy(root):
        raise CardError('настройки изменились во время чтения')


def visible_index(root, paths):
    if git(root,'rev-parse','--git-dir') is None:
        return
    entries = checked(root, 'ls-files', '-v', '-z', '--', *paths)
    for item in entries.split('\0'):
        if item and (item[0].islower() or item[0]=='S'):
            raise CardError(f'флаги индекса скрывают изменения {item[2:]}')


def local_start(root, cards, base, tip, own=None):
    known = git(root,'rev-parse','--verify','-q','refs/remotes/origin/'+base)
    if known and known != tip:
        raise CardError(f'локальная база отличается от известной origin/{base}')
    refs = checked(root,'for-each-ref','--format=%(refname)','refs/heads','refs/remotes/origin')
    for ref in refs.splitlines():
        if ref in ('refs/heads/'+base, 'refs/heads/'+str(own), LEDGER):
            continue
        name = ref.removeprefix('refs/heads/').removeprefix('refs/remotes/origin/')
        if any(name==f'feat/{cid}-work' for cid in cards):
            raise CardError(f'сначала сверьте {name} и resume')
        if not name or name in ('HEAD',base):
            continue
        # A manual branch need not be named like an automatic one. Inspect
        # cards changed against the base; a retained released branch is OK.
        changed = checked(root,'diff','--no-renames','--name-only','-z',tip,ref,'--',str(CARDS))
        for path in changed.split('\0'):
            if CARDS not in Path(path).parents or not path.endswith('.md') or Path(path).name.startswith('_'):
                continue
            data = git(root,'show',ref+':'+path)
            if data is None:
                continue  # Deleted on that branch.
            other = read_card(root/path,data.encode())
            if 'error' in other or status_of(other) in ACTIVE:
                raise CardError(f'проверьте {name}: {Path(path).stem}, resume')


# ---------- A4: one local, bounded continuation per Git repository ----------

CYCLE_KEY = re.compile('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}')
CYCLE_HINTS = {
    'reserved':'Сверьте ветку и карточку; resume продолжит только этот захват.',
    'work':'Продолжайте ту же задачу. После коммита результата — cycle check.',
    'verify':'Попытка не подтверждена. Сверьте журнал; повтор только с новым --attempt.',
    'evidence':'Сверьте журнал, AC и доказательства, при необходимости получите подпись; затем cycle review.',
    'acceptance':'Остановитесь. Передайте pending оператору и дождитесь решения именно по этой версии.',
    'integration':'Остановитесь. Сверьте разрешения, интеграцию и закрытие в основной ветке.',
    'next':'Сверьте разрешение и resume_argv. Продолжение — cycle resume, не повторный start.',
    'limit':'Лимит задач достигнут. Не начинайте новую задачу.',
    'expired':'Время исчерпано или часы изменились. Сверьте незавершённое; продолжение не разрешено.',
    'stopped':'Цикл остановлен. Ветки и карточки сохранены. Сверьте состояние вручную.',
}


def cycle_decision(action, seconds_left, key, target=None, obstacle=None):
    """An advisory command, never an authorization. Unknown states fail closed."""
    hint = CYCLE_HINTS.get(action,'Неизвестное состояние. Остановитесь.')
    if action in ('limit','expired','stopped') or action not in CYCLE_HINTS:
        return 'stop',None,hint
    if seconds_left<=0:
        return 'stop',None,'Не осталось целой секунды. Не продолжайте.'
    if action in ('next','reserved'):
        if obstacle or not target:
            return 'blocked',None,'Остановитесь и сверьте status: '+(obstacle or 'нет подтверждённой цели')
        cid,tip = target
        return 'resume',['cycle','resume',key,'--expect',cid,'--base-tip',tip],hint
    decision = {'work':'work','verify':'inspect','evidence':'inspect',
                'acceptance':'wait','integration':'wait'}
    return decision[action],None,hint


def cycle_left(seconds, started, seen, now):
    # Both wall time (suspend) and monotonic time (wall clock adjustments).
    if any(n<s for n,s in zip(now,seen)):
        return 0
    return max(0,seconds*1_000_000_000-max(n-s for n,s in zip(now,started)))


def cycle_clock():
    return [time.time_ns(),time.monotonic_ns()]


def cycle_gate(used,maximum,left,open_task):
    if left<=0:
        return 'expired'
    if open_task:
        return 'continue'
    return 'limit' if used>=maximum else 'next'


def cycle_plan(root,cid,base,tip,card,owner):
    # A missing personal policy is not permission to fall back to A2.
    plans = []
    for file in (quality_file(root),check_dir(root)/'taskflow-checks.toml'):
        guard(file)
        if not file.is_file() or file.stat().st_uid!=os.getuid() or file.stat().st_mode & 0o022:
            raise CardError(f'cycle: нужен личный {file.name}')
        plans.append(tomllib.loads(file.read_text('utf-8-sig')))
    spec = plans[0].get('tasks')
    spec = spec.get(cid) if isinstance(spec,dict) else None
    if (meta_of(card).get('format')!='1' or not isinstance(spec,dict) or spec.get('base')!=tip
            or spec.get('branch')!=base or not spec.get('regressions')):
        raise CardError(f'cycle: согласуйте план A3 и базу для {cid}')
    labels = [line.split()[0] for _,line in checklist(card_secs(card,'Самопроверки'))]
    jobs = check_plan(plans[1],cid,labels)
    bind_programs(root,jobs)
    if set(plans[0])!={'tasks'} or not isinstance(spec['regressions'],dict):
        raise CardError('cycle: проверьте настройки A3')
    proposed = set()
    for rule in spec['regressions'].values():
        if not isinstance(rule,dict) or not isinstance(rule.get('covers'),list) or not all(
                isinstance(p,str) for p in rule['covers']):
            raise CardError('cycle: проверьте covers')
        proposed.update(rule['covers'])
    scope_paths(proposed,[norm_path(p) for p in files_of(card)])
    control_plan(spec['regressions'],proposed,jobs)
    quality_requirements(spec,jobs,card,owner)


class LocalCycle:
    def __init__(self,root,path,args):
        self.root,self.path,self.args = root,path,args
        guard(path)
        if path.exists() and (not path.is_file() or path.stat().st_mode & 0o077 or path.stat().st_uid!=os.getuid()):
            raise CardError('cycle: проверьте владельца и права журнала')
        self.raw = path.read_bytes() if path.exists() else None
        self.book = {'version':1,'active':None,'runs':{}}
        if self.raw is not None:
            try:
                saved = json.loads(self.raw)
                self.book = saved['book']
                if (self.book['version']!=1 or saved['sha256']!=self.checksum()
                        or not isinstance(self.book['runs'],dict)
                        or self.book['active'] not in (None,*self.book['runs'])):
                    raise ValueError
            except (TypeError,KeyError,ValueError):
                raise CardError('cycle: повреждён журнал, не перезапускайте работу') from None
        self.run = self.book['runs'].get(args.key)
        self.gitdir = str(check_dir(root))

    def checksum(self):
        return digest(json.dumps(self.book,sort_keys=True).encode())

    def save(self):
        data = json.dumps(dict(book=self.book,sha256=self.checksum()),sort_keys=True).encode()
        atomic(self.path,data,self.raw,mode=0o600)
        self.raw = data

    def left(self):
        r = self.run
        now = cycle_clock()
        remaining = cycle_left(r['seconds'],r['started'],r['seen'],now)
        if remaining>0:
            r['seen'] = now  # Compare successive samples even between journal writes.
        return remaining

    def end(self,reason):
        self.run['end'] = reason
        if self.book['active']==self.args.key:
            self.book['active'] = None
        self.save()

    def budget(self, *, taking=False):
        remaining = self.left()
        if remaining<=0:
            self.end('expired')
            raise CardError('cycle: время истекло; проверьте cycle status и незавершённую работу')
        if taking and self.args.step=='resume' and remaining<1_000_000_000:
            raise CardError('cycle: для продолжения не осталось целой секунды; сверьте status')
        return remaining/1_000_000_000

    def emit(self,action):
        r = self.run
        action = r['end'] or action
        target = obstacle = None
        if action=='next' and len(r['taken'])>=r['maximum']:
            action = 'limit'
        if action in ('next','reserved'):
            try:
                current = r['current'] if action=='reserved' else None
                branch = checked(self.root,'branch','--show-current')
                args = argparse.Namespace(owner=r['owner'],publish=False,expect=current['id'] if current else None)
                candidate = select_next(self.root,args,cycle=self,recover=branch!=r['base'] and bool(current))
                card,base,tip,dest,_,_ = candidate
                self.validate_target(card,base,tip,dest,current)
                target = cid_of(card),tip
            except (CardError,OSError,ValueError,subprocess.TimeoutExpired) as e:
                obstacle = str(e) or 'не удалось проверить очередь'
        left = 0 if action=='expired' else self.left()
        if not r['end'] and left<=0:
            action = 'expired'
            if self.args.step!='status':
                self.end(action)
        seconds_left = left//1_000_000_000
        decision,argv,hint = cycle_decision(action,seconds_left,self.args.key,target,obstacle)
        current = r['current'] or {}
        print(json.dumps(dict(key=self.args.key,action=action,task=current.get('id'),
                              branch=current.get('branch'),owner=r['owner'],used=len(r['taken']),
                              max_tasks=r['maximum'],seconds_left=seconds_left,
                              attempt=current.get('attempt'),next=hint,decision=decision,resume_argv=argv),ensure_ascii=False),flush=True)
        return int(action=='expired')

    def validate_target(self,card,base,tip,branch,current):
        r = self.run
        cid = cid_of(card)
        if base!=r['base']:
            raise CardError('cycle: изменилась основная ветка')
        cycle_plan(self.root,cid,base,tip,card,r['owner'])
        if current:
            if (current['id'],current['tip'],current['branch'],current['phase'])!=(cid,tip,branch,'reserved'):
                raise CardError('cycle: другая задача или изменена база; остановитесь')
        else:
            if (len(r['taken'])>=r['maximum'] or cid in r['taken'] or
                    git(self.root,'rev-parse','--verify','-q','refs/heads/'+branch)):
                raise CardError('cycle: лимит или повтор задачи/ветки')

    def guard_target(self,cid,tip):
        a = self.args
        if a.step=='resume' and a.expect is not None and (a.expect,a.base_tip)!=(cid,tip):
            raise CardError('cycle: ожидался другой ID или изменилась база; повторите cycle status')

    def prepare(self,card,base,tip,branch):
        r = self.run
        current = r['current']
        cid = cid_of(card)
        self.guard_target(cid,tip)
        self.validate_target(card,base,tip,branch,current)
        if not current:
            self.budget(taking=True)
            r['taken'].append(cid)
            current = r['current'] = dict(id=cid,branch=branch,tip=tip,token=uuid.uuid4().hex,
                                          phase='reserved',attempts=[],attempt=None,receipt=None,marker=None)
            self.save()  # A slot is durably reserved BEFORE switch; never reassign on uncertainty.
        self.budget(taking=True)
        return current['token']

    def context(self):
        root = self.root
        cards = load_cards(root)
        errors = validate_all(cards)
        if errors:
            raise CardError('; '.join(errors))
        base = cards.policy.get('base_branch') or base_branch(root)
        if cards.policy.get('review_series'):
            raise CardError('cycle: review_series требует series take')
        if strict_review(root,cards,'parallel_tasks'):
            raise CardError('cycle: общий режим требует отдельной сверки брони и разрешения; публикации нет')
        common = self.path.parent
        if (any(common.glob('taskflow-pending-*')) or any(common.glob('worktrees/*/taskflow-pending-*'))):
            raise CardError('cycle: незавершённая бронь; сверьте blocked')
        for ref in (LEDGER,'refs/remotes/origin/taskflow-reservations'):
            if git(root,'rev-parse','--verify','-q',ref):
                raw = git(root,'show',ref+':reservations.json')
                if raw is None or json.loads(raw)!={'schema':1,'claims':{}}:
                    raise CardError('cycle: сверьте известную ветку брони перед автономным стартом')
        if checked(root,'for-each-ref','--format=%(refname)','refs/replace') or os.getenv('GIT_REPLACE_REF_BASE'):
            raise CardError('cycle: нельзя использовать Git replace')
        if self.run and base!=self.run['base']:
            raise CardError('cycle: изменилась основная ветка')
        return cards,base,checked(root,'branch','--show-current')

    def advance(self,base,branch):
        r = self.run
        current = r['current']
        gate = cycle_gate(len(r['taken']),r['maximum'],self.left(),bool(current))
        if gate in ('expired','limit'):
            self.end(gate)
            return self.emit(gate)
        if branch!=base and (not current or branch!=current['branch']):
            raise CardError('cycle: проверьте основную ветку и предыдущую задачу')
        args = argparse.Namespace(owner=r['owner'],publish=False,expect=current['id'] if current else None)
        with contextlib.redirect_stdout(sys.stderr):
            if cmd_take_next(self.root,args,cycle=self,recover=branch!=base):
                raise CardError('cycle: захват не подтверждён')
        cards,base,branch = self.context()
        current = r['current']
        if self.observe(cards,base,branch)!='work':
            raise CardError('cycle: проверьте результат захвата')
        current['phase']='taken'
        self.save()
        return self.emit('work')

    def observe(self,cards,base,branch):
        r = self.run
        c = r['current']
        if not c:
            return 'next'
        card = cards.get(c['id'])
        if not card:
            raise CardError('cycle: потеряна карточка; проверьте историю')
        meta = meta_of(card)
        status = status_of(card)
        if c['phase']=='reserved' and status in FREE:
            return 'reserved'
        if (meta.get('autonomy')!=c['token'] or meta.get('owner')!=r['owner'] or
                meta.get('branch')!=c['branch'] or meta.get('format')!='1'):
            raise CardError('cycle: другая работа или исполнитель; сверьте show и history')
        if status=='на проверке':
            return 'acceptance'
        if status=='принята':
            return 'integration'
        if status=='закрыта':
            if branch!=base:
                return 'integration'
            if not c['receipt'] or meta.get('checked_run')!=c['receipt']:
                raise CardError('cycle: нет подтверждённого cycle review этой версии')
            tip = checked(self.root,'rev-parse','--verify','refs/heads/'+base)
            clean_start(self.root,base,base,tip)
            committed_queue(self.root,cards,tip)
            integrated(self.root,card,base)
            error = closure_error(self.root,card,tip)
            if error or git(self.root,'merge-base','--is-ancestor',c['tip'],tip) is None:
                raise CardError(error or 'cycle: потеряна история базы')
            return 'next'
        if status!='в работе' or branch!=c['branch']:
            raise CardError('cycle: проверьте ветку задачи, другую задачу не брать')
        if checked(self.root,'rev-parse','--verify','refs/heads/'+base)!=c['tip']:
            raise CardError('cycle: изменилась база задачи')
        if git(self.root,'merge-base','--is-ancestor',c['tip'],'HEAD') is None:
            raise CardError('cycle: потеряна история базы в ветке задачи')
        cycle_plan(self.root,c['id'],base,c['tip'],card,r['owner'])
        if c['marker']:
            try:
                receipt = checked_run(self.root,card,peer=False)
                if receipt.split(':')[0]==c['marker']:
                    return 'evidence'
            except (CardError,ValueError,OSError):
                pass
            return 'verify'
        return 'work'

    def perform(self,action,card):
        a = self.args
        c = self.run['current']
        if not c or a.expect!=c['id'] or action not in ('work','verify','evidence'):
            raise CardError('cycle: ожидаемый ID или этап не совпадает; проверьте status')
        if a.step=='check':
            if not CYCLE_KEY.fullmatch(a.attempt):
                raise CardError('cycle: неверный --attempt')
            if a.attempt in c['attempts']:
                if a.attempt==c['attempt'] and action=='evidence':
                    return self.emit(action)
                raise CardError('cycle: эта попытка уже использована; сверьте журналы')
            inputs = check_inputs(self.root,card)
            if not inputs['quality'] or inputs['quality']['base']!=c['tip']:
                raise CardError('cycle: обязателен согласованный A3')
            self.budget()
            c.update(attempt=a.attempt,marker=uuid.uuid4().hex,receipt=None)
            c['attempts'].append(a.attempt)
            self.save()
            with contextlib.redirect_stdout(sys.stderr):
                if cmd_check(self.root,c['id'],cycle=self,planned=inputs):
                    raise CardError('cycle: проверьте результат check')
            if checked_run(self.root,card,peer=False).split(':')[0]!=c['marker']:
                raise CardError('cycle: не подтверждена текущая попытка')
            return self.emit('evidence')
        if action!='evidence':
            raise CardError('cycle: нужен успешный cycle check текущей версии')
        receipt = checked_run(self.root,card)
        if receipt.split(':')[0]!=c['marker']:
            raise CardError('cycle: изменилась попытка')
        self.budget()
        c['receipt'] = receipt
        self.save()
        with contextlib.redirect_stdout(sys.stderr):
            step = argparse.Namespace(cmd='review',id=c['id'],pr=a.pr)
            if cmd_transition(self.root,step,cycle=self):
                raise CardError('cycle: передача не состоялась')
        return self.emit('acceptance')

    def execute(self):
        a,r = self.args,self.run
        if a.step=='resume' and (a.expect is None)!=(a.base_tip is None):
            raise CardError('cycle: --expect и --base-tip указываются вместе')
        if a.step=='start':
            if (not 1<=a.max_tasks<=100 or not 1<=a.seconds<=86400 or not filled(a.owner)
                    or not a.owner.isprintable() or a.owner!=a.owner.strip() or a.owner.startswith('[')):
                raise CardError('cycle: нужны --owner, --max-tasks 1..100 и --seconds 1..86400')
            if r and (r['owner'],r['maximum'],r['seconds'])!=(a.owner,a.max_tasks,a.seconds):
                raise CardError('cycle: нельзя менять условия прежнего запуска')
        if not r:
            if a.step!='start' or self.book['active'] is not None:
                raise CardError('cycle: неизвестный ключ или уже есть активный цикл; проверьте status')
            started = cycle_clock()
            cards,base,branch = self.context()
            if branch!=base:
                raise CardError('cycle: начните с основной ветки')
            self.book['active'] = a.key
            self.run = self.book['runs'][a.key] = dict(owner=a.owner,maximum=a.max_tasks,seconds=a.seconds,
                started=started,seen=started,base=base,worktree=self.gitdir,taken=[],current=None,end=None)
            return self.advance(base,branch)
        if r['worktree']!=self.gitdir:
            raise CardError('cycle: вернитесь в исходный worktree')
        if r['end']:
            if a.step in ('check','review'):
                raise CardError('cycle: завершён')
            return self.emit(r['end'])
        if self.book['active']!=a.key:
            raise CardError('cycle: несовпадение активного ключа')
        if a.step=='stop':
            self.end('stopped')
            return self.emit('stopped')
        if self.left()<=0:
            return self.emit('expired')
        if a.step not in ('status','start'):
            self.save()
        cards,base,branch = self.context()
        action = self.observe(cards,base,branch)
        if a.step in ('status','start'):
            return self.emit(action)
        if a.step in ('check','review'):
            return self.perform(action,cards.get(a.expect))
        if action!='next':
            self.guard_target(r['current']['id'],r['current']['tip'])
        if action=='next':
            if len(r['taken'])>=r['maximum']:
                self.end('limit')
                return self.emit('limit')
            # Keep the last closure as the durable anchor until prepare saves the next ID.
            r['current']=None
        if action in ('next','reserved'):
            return self.advance(base,branch)
        if r['current']['phase']=='reserved':
            r['current']['phase']='taken'
            self.save()
        return self.emit(action)


def cmd_cycle(root,args):
    if not CYCLE_KEY.fullmatch(args.key) or checked(root,'rev-parse','--show-toplevel')!=str(root):
        raise CardError('cycle: проверьте корень Git и ключ (буквы ASCII, цифры, дефис, подчёркивание)')
    common = Path(checked(root,'rev-parse','--path-format=absolute','--git-common-dir'))
    with serialized(common):
        return LocalCycle(root,common/'taskflow-cycle.json',args).execute()


def select_next(root, args, *, cycle=None, recover=False):
    """Preflight under the caller’s lock; no reservation, switch or take."""
    if git(root, 'rev-parse', '--show-toplevel') != str(root):
        raise CardError('нужен корень Git')
    cards = load_cards(root)
    base = cards.policy.get('base_branch') or base_branch(root)
    tip = checked(root, 'rev-parse', '--verify', 'refs/heads/' + base)
    if cards.policy.get('review_series'):
        raise CardError('review_series: используйте только series take')
    initial = cycle.run['current']['branch'] if recover else base
    clean_start(root, base, initial, tip)
    errors = validate_all(cards)
    if errors:
        raise CardError('; '.join(errors))
    committed_queue(root, cards, tip)
    shared = cards.policy.get('parallel_tasks', False)
    if shared != args.publish:
        raise CardError('--publish нужен только в общем режиме с разрешением на запись брони')
    owner = args.owner if args.owner is not None else git(root, 'config', 'user.name')
    if (not filled(owner) or not owner.isprintable() or owner != owner.strip() or
            owner.startswith('[') or owner != owner.strip("'\"")):
        raise CardError('укажите --owner: имя одной строкой')
    if shared:
        if not all(git(root, 'var', key) for key in ('GIT_AUTHOR_IDENT', 'GIT_COMMITTER_IDENT')):
            raise CardError('для общей брони проверьте git user.name и user.email')
    else:
        if any(status_of(c) in ACTIVE for c in cards.values()):
            raise CardError('уже есть активная работа: проверьте resume и pending')
        local_start(root,cards,base,tip,initial)
    ledger = availability(root, cards)
    if shared:
        if ledger.tip != tip:
            raise CardError('локальная база отличается от origin')
        identity = Path(checked(root,'rev-parse','--absolute-git-dir')) / 'taskflow-worktree'
        if identity.exists():
            mine = ledger.identity()
            if any(row['worktree'] == mine for row in ledger.claims.values()):
                raise CardError('у этой копии уже есть бронь: сверьте blocked и resume в её ветке')
    _, candidates = queue_order(cards)
    if not candidates:
        if any(status_of(c) in FREE and needs_scope(c) for c in cards.values()):
            raise CardError('уточните files, проверьте blocked')
        raise CardError('нет доступных задач: проверьте blocked и pending')
    card = candidates[0]
    cid = cid_of(card)
    if args.expect is not None and args.expect != cid:
        raise CardError(f'первая доступная задача {cid}, не {args.expect}; повторите next')
    if not files_of(card):
        raise CardError(f'{cid}: для автоматического старта укажите files')
    visible_index(root,[str(CARDS),str(CONFIG)])
    branch = f'feat/{cid}-work'
    if any(meta_of(c).get('branch') == branch and status_of(c) in ACTIVE for c in cards.values()):
        raise CardError(f'ветка {branch} занята')
    if shared and any(row['branch'] == branch for row in ledger.claims.values()):
        raise CardError(f'ветка {branch} занята в origin')
    clean_start(root, base, initial, tip)
    return card,base,tip,branch,owner,ledger


def cmd_take_next(root, args, *, cycle=None, recover=False):
    """Select afresh under the lock, even after a successful status."""
    card,base,tip,branch,owner,ledger = select_next(root,args,cycle=cycle,recover=recover)
    cid = cid_of(card)
    shared = args.publish
    token = cycle.prepare(card,base,tip,branch) if cycle else None
    try:
        if not recover:
            checked(root, 'switch', '--no-track', '-c', branch, tip)
        clean_start(root, base, branch, tip)
        fresh = load_cards(root)
        errors = validate_all(fresh)
        if errors:
            raise CardError('; '.join(errors))
        committed_queue(root, fresh, tip)
        take = argparse.Namespace(cmd='take', id=cid, owner=owner, branch=branch, publish=shared,autonomy=token)

        def verify_start(intent=None):
            ref = 'refs/heads/' + base
            if shared and checked(root, 'ls-remote', '--heads', 'origin', ref).split() != [tip, ref]:
                raise CardError('база origin изменилась во время бронирования')
            if not shared:
                local_start(root,fresh,base,tip,branch)
            visible_index(root,[str(CARDS),str(CONFIG)])
            # Keep network waits outside the final local check/write interval.
            clean_start(root, base, branch, tip, intent=intent)
            if cycle:
                cycle.context()
                cycle_plan(root,cid,base,tip,card,owner)
                clean_start(root,base,branch,tip)
                cycle.budget(taking=True)

        return cmd_transition(root, take, selected=fresh, snapshot=ledger, verify_start=verify_start)
    except (OSError, ValueError, CardError, SystemExit) as exc:
        raise CardError(f'{exc}; сверьте git status, {branch}, show {cid} и blocked; '
                        'не берите другую задачу до сверки') from exc


# ---------- Independent review PRs; acceptance is never a series action ----------

def pending_notes(card):
    notes = COMMENT_RE.sub('', card_secs(card, 'Заметки'))
    return '\n'.join(line.strip().removeprefix('- ').strip() for line in notes.splitlines()
                     if not blank(line)) or '—'


def series_report(cards):
    errors = validate_all(cards)
    if errors:
        raise CardError('; '.join(errors))
    active = {i: c for i, c in cards.items() if status_of(c) in ACTIVE}
    blocked, questions, reviews, eligible = {}, [], [], []
    for c in sorted(cards.values(), key=sort_key):
        cid, m, state = cid_of(c), meta_of(c), status_of(c)
        if state in FREE or state == 'уточняется':
            deps = [d for d in deps_of(c) if status_of(cards[d]) != 'закрыта']
            occupied = {}
            for other, claim in active.items():
                paths = [p for p in files_of(c) if any(paths_overlap(p, q) for q in files_of(claim))]
                if paths:
                    occupied[other] = paths
            if state == 'уточняется':
                questions.append(dict(id=cid, title=m['title'], question=pending_notes(c),
                                      dependencies=deps, occupied=occupied))
                continue
            reasons = blocked_reason(cards, cid)
            if not files_of(c) and not needs_scope(c):
                reasons.append('уточните files')
            if reasons:
                blocked[cid] = dict(dependencies=deps, occupied=occupied, reasons=reasons)
            else:
                eligible.append(cid)
        elif state == 'на проверке':
            manual = [t for ok, t in checklist(card_secs(c, 'Проверки оператором')) if not ok]
            reviews.append(dict(id=cid, pr=m.get('pr'), manual=manual, branch=m['branch']))
    return dict(decision='inspect', eligible=eligible, blocked=blocked, questions=questions,
                reviews=reviews, active={i: status_of(c) for i, c in active.items()})


def series_refs(root, base, tip, own):
    # Compare live heads to the remote-tracking snapshot; do not fetch or push.
    raw = checked(root, 'ls-remote', '--heads', 'origin')
    live = {}
    for line in raw.split('\n'):
        oid, sep, ref = line.partition('\t')
        name = ref.removeprefix('refs/heads/')
        if (not sep or name == ref or not name or name in live or len(oid) != len(tip)
                or not re.fullmatch('[0-9a-f]+', oid) or '\t' in name):
            raise CardError('series: не проверено — неполный или неоднозначный список origin')
        live[name] = oid
    refs = checked(root, 'for-each-ref', '--format=%(refname)%09%(objectname)',
                   'refs/heads', 'refs/remotes', 'refs/replace')
    local, tracked = {}, {}
    for line in refs.splitlines():
        ref, oid = line.split('\t')
        if ref.startswith('refs/heads/'):
            local[ref.removeprefix('refs/heads/')] = oid
        elif ref.startswith('refs/remotes/origin/'):
            if ref != 'refs/remotes/origin/HEAD':
                tracked[ref.removeprefix('refs/remotes/origin/')] = oid
        else:
            raise CardError(f'series: проверьте дополнительную ссылку {ref}')
    if live.get(base) != tip or local.get(base) != tip or live != tracked:
        raise CardError('series: база или ветки origin изменились; сверьте все ссылки (не проверено)')
    if own and (local.pop(own, None) != tip or own in live):
        raise CardError('series: изменилась новая ветка')
    if 'taskflow-reservations' in local or 'taskflow-reservations' in live:
        raise CardError('series: сверьте общую бронь')
    return local, live


def series_preflight(root, common, cards, base, tip, own):
    if not cards.policy.get('review_series') or strict_review(root, cards, 'parallel_tasks'):
        raise CardError('series: нужен согласованный локальный режим [execution] review_series = true')
    clean_start(root, base, own or base, tip)
    if any(status_of(c) in ACTIVE for c in cards.values()):
        raise CardError('series: активная задача в базе; проверьте resume и pending')
    if LocalCycle(root, common/'taskflow-cycle.json', argparse.Namespace(key='')).book['active'] is not None:
        raise CardError('series: есть активный cycle')
    if (os.getenv('GIT_REPLACE_REF_BASE') or any(common.glob('taskflow-pending-*'))
            or any(common.glob('worktrees/*/taskflow-pending-*'))):
        raise CardError('series: проверьте Git replace и незавершённые брони')
    committed_queue(root, cards, tip)
    visible_index(root, ['.'])
    for field in checked(root, 'worktree', 'list', '--porcelain', '-z').split('\0'):
        if field == 'detached':
            raise CardError('series: проверьте рабочую копию с detached HEAD')
        if field.startswith('worktree '):
            other = Path(field.removeprefix('worktree ')).resolve(strict=True)
            if other != root:
                if (checked(other, 'rev-parse', '--show-toplevel') != str(other) or
                        checked(other, '--no-optional-locks', 'status', '--porcelain', '-uall',
                                '--ignore-submodules=none')):
                    raise CardError(f'series: проверьте рабочую копию {other}')
                visible_index(other, ['.'])


def series_reviews(root, cards, args, base, local, live):
    tip = args.base_tip
    pending, heads, urls = {}, {}, set()
    issues = set()
    automatic = {f'feat/{cid}-work': cid for cid in cards}
    for name in sorted((set(local) | set(live)) - {base}):
        refs = {refs[name] for refs in (local, live) if name in refs}
        seen = set()
        for oid in sorted(refs):
            changed = checked(root, 'diff', '--name-only', '--no-renames', '-z', tip, oid, '--', str(CARDS))
            for path in changed.split('\0'):
                p = Path(path)
                if CARDS not in p.parents or p.suffix != '.md' or p.name.startswith('_'):
                    continue
                if not checked(root, 'ls-tree', oid, '--', ':(literal)' + path):
                    continue
                card = read_card(root / p, git_blob(root, oid, path))
                if 'error' in card:
                    raise CardError(f'series: проверьте {name}: {path}')
                if status_of(card) not in ACTIVE:
                    continue
                cid, meta = p.stem, meta_of(card)
                seen.add(cid)
                if (cid not in cards or status_of(cards[cid]) not in FREE or
                        status_of(card) != 'на проверке' or meta.get('owner') != args.owner or
                        name != f'feat/{cid}-work' or meta.get('branch') != name or
                        local.get(name) != oid or live.get(name) != oid or len(refs) != 1):
                    issues.add((name, cid, 'сверьте назначение, публикацию и resume'))
                    continue
                view = Backlog()
                view.update(cards)
                view.policy = cards.policy
                view[cid] = card
                errors = validate_all(view)
                if errors:
                    issues.add((name, cid, '; '.join(errors) + '; проверьте show и resume'))
                    continue
                if (meta.get('format') != '1' or not files_of(card) or not valid_url(meta.get('pr', ''))
                        or meta['pr'] in urls or filled(meta.get('autonomy')) or
                        meta.get('revision') != revision(root, card, oid)):
                    issues.add((name, cid, 'проверьте PR, формат, цикл и revision'))
                    continue
                try:
                    agreed_diff(root, card, oid, tip, base, board_cards=view)
                except ScopeMismatch as exc:
                    issues.add((name, cid, f'{exc}; сверьте diff и files'))
                    continue
                pending[cid], heads[cid] = card, oid
                urls.add(meta['pr'])
        if name in automatic and automatic[name] not in seen:
            issues.add((name, automatic[name], 'незавершённая или старая ветка, проверьте resume'))
    if issues:
        raise SeriesBlockers('\n'.join(f'series: {name} / {cid}: {why}'
                                       for name, cid, why in sorted(issues)))
    return pending, heads


class SeriesBlockers(CardError):
    """Only complete scans may report multiple branch diagnostics."""


def series_decision(eligible, used, maximum, until, now):
    if now >= until:
        return 'expired', None
    if used >= maximum:
        return 'limit', None
    if not eligible:
        return 'blocked', None
    return 'take', eligible[0]


def series_state(root, common, args, own=None):
    cards = load_cards(root)
    errors = validate_all(cards)
    if errors:
        raise CardError('; '.join(errors))
    base, tip, owner = cards.policy.get('base_branch') or base_branch(root), args.base_tip, args.owner
    if (not filled(owner) or not owner.isprintable() or owner != owner.strip() or owner.startswith('[')
            or owner != owner.strip("'\"") or not 1 <= args.max_pr <= 100):
        raise CardError('series: проверьте --owner и --max-pr (1..100)')
    series_preflight(root, common, cards, base, tip, own)
    local, live = series_refs(root, base, tip, own)
    original = cards

    def verify_scan():
        if series_refs(root, base, tip, own) != (local, live):
            raise CardError('series: не проверено — локальные ссылки или origin изменились во время сверки')
        series_preflight(root, common, original, base, tip, own)

    try:
        pending, heads = series_reviews(root, cards, args, base, local, live)
    except SeriesBlockers:
        verify_scan()
        raise
    availability(root, cards)
    cards = copy(cards)
    cards.update(pending)
    for cid, card in cards.items():
        if status_of(card) in FREE and meta_of(card).get('format') != '1':
            cards.obstacles.setdefault(cid, []).append('нужна постановка format: 1')
    state = series_report(cards)
    for review in state['reviews']:
        review['head'] = heads[review['id']]
    state.update(owner=owner, base=base, base_tip=tip, maximum=args.max_pr, until=args.until)
    verify_scan()
    state['decision'], state['target'] = series_decision(state['eligible'], len(heads),
                                                         args.max_pr, args.until, time.time())
    state['snapshot'] = digest(json.dumps([state, local, live], sort_keys=True).encode())
    return state


def series_check(state, args):
    if (state['decision'] != 'take' or state['target'] != args.expect or state['snapshot'] != args.snapshot):
        raise CardError('series: изменились условия или цель; сверьте series status')
    required = [r['id'] + '=' + r['head'] for r in state['reviews']]
    if sorted(required) != sorted(args.verified):
        raise CardError('series: нужны точные --verified ID=SHA всех проверенных открытых PR')


def cmd_series(root, args):
    if args.step == 'report':
        print(json.dumps(series_report(load_cards(root)), ensure_ascii=False))
        return 0
    if checked(root, 'rev-parse', '--show-toplevel') != str(root):
        raise CardError('series: нужен корень Git')
    common = Path(checked(root, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    with serialized(common):
        state = series_state(root, common, args)
        if args.step == 'status':
            print(json.dumps(state, ensure_ascii=False))
            return 0
        series_check(state, args)
        cid, base, tip = args.expect, state['base'], args.base_tip
        branch = f'feat/{cid}-work'
        take = argparse.Namespace(cmd='take', id=cid, owner=args.owner, branch=branch, publish=False)

        def verify():
            # Recompute after checkout (including hooks), never copy a sibling claim to disk.
            series_check(series_state(root, common, args, branch), args)
            clean_start(root, base, branch, tip)
            if time.time() >= args.until:
                raise CardError('series: срок старта истёк')

        try:
            checked(root, 'switch', '--no-track', '-c', branch, tip)
            with contextlib.redirect_stdout(sys.stderr):
                result = cmd_transition(root, take, verify_start=verify)
            if result:
                raise CardError('series: захват не подтверждён')
        except (OSError, ValueError, CardError, SystemExit) as exc:
            raise CardError(f'{exc}; проверьте {branch}, git status и show {cid}; не повторяйте захват') from exc
        print(json.dumps(dict(decision='work', task=cid, branch=branch, owner=args.owner,
                              base_tip=tip), ensure_ascii=False))
        return 0


def cmd_next(root):
    cards = load_cards(root)
    errs = validate_all(cards)
    if errs:
        return report(errs)
    availability(root,cards)
    print(summary(cards))
    free, now = queue_order(cards)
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


def closure_stamp(card):
    m = meta_of(card)
    return m['closed_at'] if filled(m.get('closed_at')) else str(m.get('closed', '—'))


def render_board(cards):
    by = {s: [] for s in STATUSES}
    for c in cards.values():
        by[status_of(c)].append(c)
    for s in by:
        by[s].sort(key=sort_key)
    free = sorted(by["свободна"] + by["готова"], key=sort_key)
    now = [c for c in free if ready(cards, cid_of(c))]
    blocked = [c for c in free if not ready(cards, cid_of(c))]
    # Stable second pass keeps ascending IDs for ties, including date-only records.
    closed = sorted(by['закрыта'], key=cid_of)
    closed.sort(key=closure_stamp, reverse=True)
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
    out += ["| %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), closure_stamp(c).replace("T", " ").replace("Z", " UTC"),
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
    # An open series can have several sibling PRs. Keep each board branch-local
    # and reproducible from its own cards, independent of the reviewer’s refs.
    if not cards.policy.get('review_series'):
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
    fields = {k: v for k, v in meta_of(card).items() if k not in ('seal', 'closed', 'closed_at', 'status')}
    if isinstance(fields.get('title'), str):
        # Seals issued before titles kept their edge quotes must stay valid.
        fields['title'] = fields['title'].strip("'\"")
    return digest(json.dumps([fields, card['body']], sort_keys=True).encode())


def queue_path(name):
    return name in (str(README), str(CARDS)) or name.startswith(str(CARDS) + '/')


# ---------- локальные свидетельства запуска ----------

CHECK_LIMIT = 1024 * 1024


def check_dir(root):
    return Path(checked(root,'rev-parse','--absolute-git-dir'))


def strict_review(root, cards, key='require_checks'):
    if cards.policy.get(key):
        return True
    # Do not let a local edit or a feature commit turn off an agreed gate.
    bases = {base_branch(root), cards.policy.get('base_branch')}
    refs = ['HEAD'] + [prefix + b for b in sorted(bases - {None})
                       for prefix in ('refs/heads/', 'refs/remotes/origin/')]
    for ref in refs:
        if git(root,'rev-parse','--verify','-q',ref) is None:
            continue
        if checked(root,'ls-tree',ref,'--',str(CONFIG)):
            if parse_policy(root,checked(root,'show',ref+':'+str(CONFIG))).get(key):
                return True
    return False


def check_plan(plan,cid,labels):
    commands = plan.get('commands')
    tasks = plan.get('tasks')
    if not isinstance(tasks,dict) or not isinstance(commands,dict) or set(plan)!={'commands','tasks'}:
        raise CardError('check: нужны таблицы tasks и commands')
    mapping = tasks.get(cid)
    if not labels or not isinstance(mapping,dict) or sorted(mapping)!=sorted(labels):
        raise CardError('check: нужен точный набор ST: '+', '.join(labels))
    result = {}
    for label in labels:
        name = mapping[label]
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',name) or name not in commands:
            raise CardError(f'check: {label}: нет разрешённой команды')
        cmd = commands[name]
        if not isinstance(cmd,dict) or set(cmd)!={'argv','timeout','expect'}:
            raise CardError(f'check: {label}: нужны argv, timeout, expect')
        argv,timeout,expect = cmd['argv'],cmd['timeout'],cmd['expect']
        if not (isinstance(argv,list) and argv and all(type(a) is str and '\x00' not in a for a in argv)
                and Path(argv[0]).is_absolute() and type(timeout) is int and 1<=timeout<=900
                and type(expect) is str and expect.strip() and expect.isprintable()):
            raise CardError(f'check: {label}: проверьте абсолютный argv, timeout 1..900 и строку expect')
        result[label] = dict(cmd,name=name)
    return result


def check_contract(card):
    # Recording observations after check is OK; rewriting an ST or its AC is not.
    body = replace_section(card['body'],'Доказательства',lambda _: '\n')
    if 'Следующий шаг' in card['secs']:
        body = replace_section(body,'Следующий шаг',lambda _: '\n')
    for section in ('Критерии приёмки','Самопроверки'):
        body = replace_section(body,section,lambda s: re.sub(r'(?m)^([ \t]*-[ \t]+)\[[xX]\]',r'\1[ ]',s))
    return digest(json.dumps([meta_of(card),body],sort_keys=True).encode())


# ---------- A3: scope, live controls and independent review ----------


def quality_file(root):
    path = check_dir(root)/'taskflow-quality.toml'
    guard(path)
    return path


def git_blob(root,commit,path):
    process = subprocess.run(['git','--no-replace-objects','cat-file','blob',commit+':'+str(path)],
                             cwd=root,capture_output=True,timeout=30)
    if process.returncode:
        raise CardError(f'quality: нет файла {path} в проверяемой версии')
    return process.stdout


class ScopeMismatch(CardError):
    """A known scope violation, not a failure to read Git data."""


def scope_paths(paths, declared):
    if not paths:
        raise ScopeMismatch('quality: пустой diff результата')
    for name in sorted(paths):
        if (invalid_path(name) or name!=norm_path(name) or name.startswith(str(CARDS)+'/')
                or name in (str(CONFIG),str(README)) or not any(
                    name==p or name.startswith(p+'/') for p in declared)):
            raise ScopeMismatch(f'quality: вне согласованных files: {name!r}')
    return sorted(paths)


def agreed_diff(root,card,tip,base,branch, *, board_cards=None):
    if (not isinstance(base,str) or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})',base)
            or branch!=(policy(root).get('base_branch') or base_branch(root))
            or branch==meta_of(card).get('branch')):
        raise CardError('quality: проверьте branch и полный SHA base')
    local = 'refs/heads/'+branch
    remote = 'refs/remotes/origin/'+branch
    if (checked(root,'rev-parse','--verify',local)!=base or
            git(root,'rev-parse','--verify','-q',remote) not in (None,base) or
            git(root,'merge-base','--is-ancestor',base,tip) is None):
        raise CardError('quality: base устарела или не входит в HEAD')
    name = rel(card['path'],root)
    prior = read_card(card['path'],git_blob(root,base,name))
    if 'error' in prior or status_of(prior) not in ('готова','свободна'):
        raise ScopeMismatch('quality: нужна согласованная карточка в базе')
    fixed = ('id','format','type','priority','depends_on','files','deleted','title')
    if (any(meta_of(prior).get(k)!=meta_of(card).get(k) for k in fixed)
            or any(card_secs(prior,k)!=card_secs(card,k) for k in ('Цель','Границы'))
            or any([line for _,line in checklist(card_secs(prior,k))]!=
                   [line for _,line in checklist(card_secs(card,k))]
                   for k in ('Критерии приёмки','Самопроверки','Проверки оператором'))):
        raise ScopeMismatch('quality: условия не совпадают с постановкой в базе')
    raw = subprocess.run(['git','--no-replace-objects','diff','--name-only','-z','--no-renames',
                          '--no-ext-diff','--no-textconv','--ignore-submodules=none',base,tip,'--'],
                         cwd=root,capture_output=True,timeout=30)
    if raw.returncode:
        raise CardError('quality: не удалось прочитать diff')
    paths = set(raw.stdout.decode('utf-8').split('\0')) - {'',name}
    for ref in (base,tip):
        for p in (name,str(README)):
            if p==name or p in paths:
                if not checked(root,'ls-tree',ref,'--',p).startswith('100644 blob '):
                    raise ScopeMismatch('quality: изменён режим служебного файла '+p)
    if str(README) in paths:
        source = git_blob(root,base,README)
        original = source.decode('utf-8-sig').replace('\r\n', '\n')
        if original.count(BOARD_START)!=1 or original.count(BOARD_END)!=1 or original.index(BOARD_END)<original.index(BOARD_START):
            raise CardError('quality: повреждены маркеры доски')
        head,tail = original.split(BOARD_START)[0],original.split(BOARD_END)[1]
        board = render_board(load_cards(root) if board_cards is None else board_cards)
        expected = encode_like(head + BOARD_START + '\n' + board + BOARD_END + tail, source)
        if git_blob(root,tip,README) != expected:
            raise ScopeMismatch('quality: изменена доска, сверьте board и заголовок')
        paths.remove(str(README))
    return scope_paths(paths,[norm_path(p) for p in files_of(prior)])


def control_plan(regressions,changed,jobs):
    if not isinstance(regressions,dict) or not regressions:
        raise CardError('quality: нужны обязательные regressions')
    covered = set()
    controls = {}
    fields = {'command','covers','path','old','new','exit','failure'}
    for label,rule in regressions.items():
        if (label not in jobs or not isinstance(rule,dict) or set(rule)!=fields
                or rule['command']!=jobs[label]['name']):
            raise CardError(f'quality: обязательная регрессия {label}: проверьте команду и поля')
        names = rule['covers']
        if (not isinstance(names,list) or not names or not all(isinstance(p,str) for p in names)
                or len(set(names))!=len(names) or not set(names)<=set(changed) or rule['path'] not in names):
            raise CardError(f'quality: {label}: проверьте covers и path')
        if not (all(type(rule[k]) is str for k in ('old','new','failure')) and rule['old']
                and rule['old']!=rule['new'] and type(rule['exit']) is int and 1<=rule['exit']<=125
                and rule['failure'].strip() and rule['failure'].isprintable()
                and rule['failure']!=jobs[label]['expect']):
            raise CardError(f'quality: {label}: неверный контроль')
        covered.update(names)
        controls[label+'-control'] = dict(jobs[label],control=rule)
    if covered!=set(changed):
        raise CardError('quality: нет регрессии для '+', '.join(sorted(set(changed)-covered)))
    return controls


def invariant_job(spec,jobs,regressions):
    label = spec.get('invariant')
    if not isinstance(label,str) or label not in jobs or label in regressions:
        raise CardError('quality: нужен отдельный ST invariant-check')
    job = jobs[label]
    argv = job['argv']
    runner = Path(__file__).resolve().with_name('check_grid.py')
    if (len(argv)!=7 or argv[1:3]!=['-I','-B'] or not all(Path(p).is_absolute() for p in argv[3:6])
            or Path(argv[0]).resolve()!=Path(sys.executable).resolve() or Path(argv[3]).resolve()!=runner
            or Path(argv[4]).name!='invariants.py' or not re.fullmatch('[1-9][0-9]{0,5}',argv[6])
            or int(argv[6])>100000 or job['expect']!=f'invariant-check EXHAUSTIVE {argv[6]}/{argv[6]}'
            or job['external_files'][argv[4]]!=spec.get('engine_sha256')
            or job['external_files'][argv[5]]!=spec.get('adapter_sha256')):
        raise CardError('quality: проверьте invariant-check, адаптер, хеши и охват')


def bind_programs(root,jobs):
    for label,job in jobs.items():
        executable = Path(job['argv'][0])
        if (executable.resolve().is_relative_to(root) or not executable.is_file()
                or not os.access(executable,os.X_OK)):
            raise CardError(f'check: {label}: нужен исполняемый файл вне проекта')
        with executable.open('rb') as f:
            job['binary'] = hashlib.file_digest(f,'sha256').hexdigest()
        job['external_files'] = {}
        for arg in job['argv'][1:]:
            path = Path(arg)
            if not path.is_absolute():
                continue
            if path.resolve().is_relative_to(root) or not path.is_file():
                raise CardError(f'check: {label}: абсолютный аргумент должен быть файлом вне проекта')
            with path.open('rb') as f:
                job['external_files'][arg] = hashlib.file_digest(f,'sha256').hexdigest()


def quality_requirements(spec,jobs,card,owner):
    if type(spec.get('critical')) is not bool or type(spec.get('algorithm')) is not bool:
        raise CardError('quality: укажите critical и algorithm')
    keys = {'branch','base','critical','algorithm','regressions'}
    if spec['algorithm']:
        keys.update(('invariant','engine_sha256','adapter_sha256'))
        invariant_job(spec,jobs,spec['regressions'])
    peer = None
    if spec['critical'] or meta_of(card).get('priority')=='P1':
        keys.update(('reviewer','public_key'))
        user,key = spec.get('reviewer'),spec.get('public_key')
        if not (isinstance(user,str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',user)
                and user.casefold()!=owner.strip().casefold()
                and isinstance(key,str) and re.fullmatch(r'ssh-ed25519 [a-zA-Z0-9+/]{68}',key)):
            raise CardError('quality: нужен отдельный reviewer и публичный ключ Ed25519')
        peer = dict(reviewer=user,public_key=key)
    if set(spec)!=keys:
        raise CardError('quality: лишние или отсутствующие поля задачи')
    return peer


def quality_inputs(root,card,tip,jobs):
    path = quality_file(root)
    if not path.exists() and not strict_review(root,load_cards(root),'require_quality'):
        return None
    if not path.is_file() or path.stat().st_mode & 0o022 or path.stat().st_uid!=os.getuid():
        raise CardError('quality: нужен личный taskflow-quality.toml')
    raw = path.read_bytes()
    plan = tomllib.loads(raw.decode('utf-8-sig'))
    cid = cid_of(card)
    if set(plan)!={'tasks'} or not isinstance(plan['tasks'],dict) or not isinstance(plan['tasks'].get(cid),dict):
        raise CardError('quality: нет утверждённой постановки '+cid)
    spec = plan['tasks'][cid]
    changed = agreed_diff(root,card,tip,spec.get('base'),spec.get('branch'))
    controls = control_plan(spec.get('regressions'),changed,jobs)
    peer = quality_requirements(spec,jobs,card,meta_of(card)['owner'])
    for label,job in controls.items():
        rule = job['control']
        if git_blob(root,tip,rule['path']).count(rule['old'].encode())!=1:
            raise CardError(f'quality: {label}: ожидается одно вхождение old')
    for label,job in controls.items():
        jobs[label.removesuffix('-control')]['reject_line'] = job['control']['failure']
    jobs.update(controls)
    return dict(base=spec['base'],changed=changed,peer=peer,algorithm=spec['algorithm'],policy=digest(raw))


def approval(inputs,marker,data):
    quality = inputs['quality']
    content = dict(decision='approve',task=inputs['id'],base=quality['base'],head=inputs['head'],
                   run=marker,reviewer=quality['peer']['reviewer'],report_sha256=digest(data))
    return (json.dumps(content,sort_keys=True)+'\n').encode()


def verify_peer(folder,inputs,marker,data):
    quality = inputs.get('quality')
    if not quality or not quality['peer']:
        return ''
    peer = quality['peer']
    message = approval(inputs,marker,data)
    path = folder/'approval.json'
    sig = folder/'approval.json.sig'
    guard(path);guard(sig)
    if (not path.is_file() or path.read_bytes()!=message or not sig.is_file() or sig.stat().st_size>8192):
        raise CardError('quality: нужна подпись reviewer на approval.json текущей попытки')
    signature = sig.read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        allowed = Path(tmp)/'allowed'
        signed = Path(tmp)/'signature'
        allowed.write_text(peer['reviewer']+' '+peer['public_key']+'\n',encoding='ascii')
        signed.write_bytes(signature)
        result = subprocess.run(['/usr/bin/ssh-keygen','-Y','verify','-f',str(allowed),'-I',peer['reviewer'],
                                 '-n','taskflow-review-v1','-s',str(signed)],env={'PATH':os.defpath},
                                cwd=tmp,input=message,capture_output=True,timeout=10)
        if result.returncode:
            raise CardError('quality: подпись reviewer не подтверждена')
    return ':'+peer['reviewer']+':'+digest(signature)


def check_inputs(root,card):
    cid = cid_of(card)
    branch = checked(root,'branch','--show-current')
    if (meta_of(card).get('format')!='1' or status_of(card)!='в работе' or
            not branch or branch!=meta_of(card).get('branch') or needs_scope(card)):
        raise CardError('check: нужна взятая задача format: 1 с files в её ветке')
    rules = check_dir(root)/'taskflow-checks.toml'
    guard(rules)
    if not rules.is_file() or rules.stat().st_mode & 0o022 or rules.stat().st_uid != os.getuid():
        raise CardError('check: нужен личный taskflow-checks.toml без прав записи группы и остальных')
    if checked(root,'for-each-ref','--format=%(refname)','refs/replace') or os.getenv('GIT_REPLACE_REF_BASE'):
        raise CardError('check: Git replace несовместим с проверкой исходного коммита')
    raw = rules.read_bytes()
    labels = [line.split()[0] for _,line in checklist(card_secs(card,'Самопроверки'))]
    jobs = check_plan(tomllib.loads(raw.decode('utf-8-sig')),cid,labels)
    bind_programs(root,jobs)
    if checked(root,'rev-parse','--show-toplevel') != str(root):
        raise CardError('check: запустите в корне проекта')
    visible_index(root,['.'])
    path = rel(card['path'],root)
    tip = checked(root,'rev-parse','--verify','HEAD')
    if (checked(root,'status','--porcelain','--untracked-files=all','--ignore-submodules=none',
                '--','.',':(exclude,top,literal)'+path) or checked(root,'diff','--cached','--name-only',tip)):
        raise CardError('check: зафиксируйте изменения, оставьте только отчёт в карточке')
    # Preserve the last newline; history appended by reopen can end in blank lines.
    blob = subprocess.run(['git','--no-replace-objects','cat-file','blob',tip+':'+path],
                          cwd=root,capture_output=True)
    if blob.returncode:
        raise CardError('check: карточка не найдена в HEAD')
    original = read_card(card['path'],blob.stdout)
    if 'error' in original or check_contract(original)!=check_contract(card):
        raise CardError('check: сначала зафиксируйте условия карточки')
    quality = quality_inputs(root,card,tip,jobs)
    return dict(id=cid,head=tip,branch=branch,contract=check_contract(card),rules=digest(raw),quality=quality,
                tool=digest(Path(__file__).read_bytes()),jobs=jobs,revision=revision(root,card))


def check_export(root,tip,dest):
    # Materialize exact blobs, without checkout hooks, filters or export-ignore.
    entries = checked(root,'--no-replace-objects','ls-tree','-rz',tip)
    with subprocess.Popen(['git','--no-replace-objects','cat-file','--batch'],cwd=root,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE) as gitproc:
        for row in entries.split('\0'):
            if not row:
                continue
            info,_,name = row.partition('\t')
            mode,kind,oid = info.split()
            if (kind!='blob' or mode not in ('100644','100755') or Path(name).is_absolute()
                    or any(p in ('','..','.') or p.lower()=='.git' for p in name.split('/'))):
                raise CardError('check: требуется обычный файл в экспорте: '+name)
            gitproc.stdin.write(oid.encode()+b'\n')
            gitproc.stdin.flush()
            header = gitproc.stdout.readline().split()
            if len(header)!=3 or header[:2]!=[oid.encode(),b'blob']:
                raise CardError('check: не удалось прочитать Git blob')
            file = dest/name
            file.parent.mkdir(parents=True,exist_ok=True)
            remaining = int(header[2])
            with file.open('xb') as f:
                while remaining:
                    block = gitproc.stdout.read(min(remaining,65536))
                    if not block:
                        raise CardError('check: оборван экспорт')
                    f.write(block)
                    remaining -= len(block)
            if gitproc.stdout.read(1)!=b'\n':
                raise CardError('check: неверная длина файла')
            file.chmod(int(mode[-3:],8))
        gitproc.stdin.close()
        if gitproc.wait(timeout=10):
            raise CardError('check: ошибка экспорта')


def job_failure(job,output,code):
    lines = output.splitlines()
    if 'control' in job:
        rule = job['control']
        if (code!=rule['exit'] or lines.count(rule['failure'].encode())!=1
                or job['expect'].encode() in lines):
            return 'control'
        return ''
    if code:
        return 'exit'
    if 'reject_line' in job and job['reject_line'].encode() in lines:
        return 'ambiguous'
    if job['expect'].encode() not in lines:
        return 'expect'
    return ''


def run_job(root,tip,job,*,budget=None):
    with tempfile.TemporaryDirectory(prefix='taskflow-check-') as tmp:
        work = Path(tmp)/'src'
        home = Path(tmp)/'home'
        work.mkdir(); home.mkdir()
        check_export(root,tip,work)
        if 'control' in job:
            rule = job['control']
            target = work/rule['path']
            before = target.read_bytes()
            if before.count(rule['old'].encode())!=1:
                raise CardError('quality: контроль не применим')
            target.write_bytes(before.replace(rule['old'].encode(),rule['new'].encode(),1))
        env = dict(PATH=os.defpath,HOME=str(home),TMPDIR=tmp,GIT_CONFIG_NOSYSTEM='1',
                   GIT_CONFIG_GLOBAL=os.devnull,GIT_TERMINAL_PROMPT='0',GIT_ALLOW_PROTOCOL='')
        if budget:
            job = dict(job,timeout=min(job['timeout'],budget()))
        start = time.monotonic()
        output = bytearray()
        reason = ''
        with subprocess.Popen(job['argv'],cwd=work,env=env,stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout,selectors.EVENT_READ)
                    while True:
                        left = job['timeout'] - (time.monotonic()-start)
                        if left<=0 or not selector.select(left):
                            reason = 'timeout'
                            break
                        chunk = os.read(proc.stdout.fileno(),65536)
                        if not chunk:
                            proc.wait(timeout=max(0,job['timeout']-(time.monotonic()-start)))
                            break
                        output.extend(chunk)
                        if len(output)>CHECK_LIMIT:
                            reason = 'output-limit'
                            break
            except subprocess.TimeoutExpired:
                reason = 'timeout'
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid,signal.SIGKILL)
                proc.wait()
        elapsed = time.monotonic()-start
        if not reason and elapsed>=job['timeout']:
            reason = 'timeout'
        if not reason:
            reason = job_failure(job,output,proc.returncode)
        return bytes(output[:CHECK_LIMIT]),proc.returncode,reason,round(elapsed,4)


def proof_store(root,cid):
    path = check_dir(root)/'taskflow-runs'
    guard(path); guard(path/cid)
    return path/cid


def proof_key(root,cid):
    path = check_dir(root)/('taskflow-proof-'+cid+'.key')
    guard(path)
    if path.exists() and (not path.is_file() or path.stat().st_mode & 0o077 or path.stat().st_uid!=os.getuid()):
        raise CardError('check: небезопасный файл ключа')
    return path


def proof_mac(root,cid,data):
    path = proof_key(root,cid)
    if not path.is_file():
        raise CardError('check: нет личного ключа журнала')
    key = path.read_bytes()
    if len(key)!=32:
        raise CardError('check: повреждён ключ журнала')
    return hmac.digest(key,data,'sha256').hex()


def begin_attempt(root,cid,store,pending):
    store.mkdir(mode=0o700,parents=True,exist_ok=True)
    latest = store/'latest'
    guard(latest)
    # Rotate first. An interruption between writes must not revive the old receipt.
    key = proof_key(root,cid)
    atomic(key,os.urandom(32),key.read_bytes() if key.exists() else None,mode=0o600)
    atomic(latest,pending,latest.read_bytes() if latest.exists() else None,mode=0o600)


def cmd_check(root,cid,*,cycle=None,planned=None):
    if not ID_RE.fullmatch(cid):
        raise CardError('check: неверный ID')
    store = proof_store(root,cid)
    latest = store/'latest'
    marker = cycle.run['current']['marker'] if cycle else uuid.uuid4().hex
    pending = ('pending '+marker).encode()
    retry = store.exists()
    if retry:
        begin_attempt(root,cid,store,pending)
    cards = load_cards(root)
    errors = validate_all(cards)
    if errors:
        return report(errors)
    if cid not in cards:
        raise CardError('check: неизвестная карточка')
    card = cards[cid]
    inputs = check_inputs(root,card)
    if cycle and inputs!=planned:
        raise CardError('cycle: изменились входы запуска')
    if not retry:
        # An invalid first probe must not opt an old queue into mandatory checks.
        begin_attempt(root,cid,store,pending)
    attempt = store/marker
    attempt.mkdir(mode=0o700)
    print(f'check: {cid} {inputs["head"]} → {attempt}',flush=True)
    results = {}
    for label,job in inputs['jobs'].items():
        try:
            if cycle:
                cycle.budget()
                output,code,error,elapsed = run_job(root,inputs['head'],job,budget=cycle.budget)
            else:
                output,code,error,elapsed = run_job(root,inputs['head'],job)
        except OSError as exc:
            output,code,error,elapsed = f'launch error: {exc.errno}'.encode(),None,'launch',0.0
        atomic(attempt/(label+'.log'),output,mode=0o600)
        results[label] = dict(exit=code,error=error,seconds=elapsed,sha256=digest(output))
        print(f'{label}: {job["name"]} exit={code} {elapsed}s {error or "OK"}',flush=True)
    record = dict(run=marker,inputs=inputs,results=results,utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
    data = json.dumps(record,sort_keys=True,ensure_ascii=False).encode()
    atomic(attempt/'report.json',data,mode=0o600)
    if any(entry['error'] for entry in results.values()):
        raise CardError('check: не все проверки успешны')
    if card['path'].read_bytes()!=card['raw'] or inputs!=check_inputs(root,card):
        raise CardError('check: вход изменён во время проверки')
    receipt = (marker+' '+proof_mac(root,cid,data)).encode()
    if inputs['quality'] and inputs['quality']['peer']:
        atomic(attempt/'approval.json',approval(inputs,marker,data),mode=0o600)
        print('quality: требуется независимая подпись reviewer на approval.json')
    if cycle:
        cycle.budget()
    atomic(latest,receipt,pending)
    print('check: результат записан; сверьте журнал и AC, оформите доказательства самостоятельно')
    return 0


def checked_run(root,card,*,peer=True):
    store = proof_store(root,cid_of(card))
    latest = store/'latest'
    guard(latest)
    receipt = latest.read_bytes() if latest.is_file() else b''
    if not re.fullmatch(rb'[0-9a-f]{32} [0-9a-f]{64}',receipt):
        raise CardError('check: нет завершённого успешного запуска')
    marker,mac = receipt.decode().split()
    folder = store/marker
    report_path = folder/'report.json'
    guard(folder); guard(report_path)
    data = report_path.read_bytes()
    if not hmac.compare_digest(mac,proof_mac(root,cid_of(card),data)):
        raise CardError('check: изменён отчёт')
    record = json.loads(data)
    inputs = check_inputs(root,card)
    if (record['run']!=marker or inputs!=record['inputs'] or
            set(record['results'])!=set(inputs['jobs'])):
        raise CardError('check: запуск устарел, повторите проверки')
    for label,job in inputs['jobs'].items():
        path = folder/(label+'.log')
        guard(path)
        entry = record['results'][label]
        if not path.is_file() or path.stat().st_size>CHECK_LIMIT:
            raise CardError(f'check: {label}: нет корректного журнала')
        output = path.read_bytes()
        if entry['error'] or digest(output)!=entry['sha256'] or job_failure(job,output,entry['exit']):
            raise CardError(f'check: {label}: изменён журнал или нет успеха')
    return marker+':'+digest(data)+(verify_peer(folder,inputs,marker,data) if peer else '')


def review_contract(root, card, base):
    issue = next(contract_issues(root, card, base), None)
    if issue:
        raise CardError(issue)


def contract_issues(root, card, base):
    if meta_of(card).get('format')!='1':
        return
    expected = {line.split()[0] for _,line in checklist(card_secs(card,'Самопроверки')) if line.split()}
    evidence = card_secs(card,'Доказательства')
    found = set()
    for key,detail in re.findall(r'^[ \t]*(?:- )?(ST[0-9]+):[ \t]*(.*)$',evidence,re.M):
        if key in found or key not in expected or not has_text(detail):
            yield f'{key}: проверьте доказательство и номер самопроверки'
        found.add(key)
    if expected-found:
        yield 'нужны отдельные доказательства: '+', '.join(sorted(expected-found))
    targets = {norm_path(p) for p in files_of(card)}
    deleted = {norm_path(p) for p in str_list(meta_of(card).get('deleted',[]))}
    if not deleted <= targets:
        yield 'deleted: перечислите удаляемые пути в files'
    entries = set(checked(root,'ls-tree','-r','--name-only','-z','HEAD').split('\0'))
    for target in sorted(targets):
        present = any(p==target or p.startswith(target+'/') for p in entries)
        if target in deleted:
            if present or not git(root,'rev-parse','--verify','refs/heads/'+base+':'+target):
                yield f'{target}: удаление не подтверждено относительно базы'
        elif not present:
            yield f'{target}: нет результата в HEAD; для удаления укажите deleted'


def revision(root, card, ref='HEAD'):
    if git(root, 'rev-parse', '--git-dir') is None:
        raise CardError('для приёмки нужен Git')
    targets = [norm_path(p) for p in files_of(card)]
    # Queue metadata changes on every transition; the vendor and config are real deliverables.
    if any(queue_path(p) for p in targets):
        raise CardError('карточки и доска — служебные пути, не указывайте их в files')
    paths = [':(top,literal)' + p for p in targets] or ['.']
    paths.extend(':(exclude,top,literal)' + str(p) for p in (README, CARDS))
    if ref == 'HEAD':
        visible_index(root,paths)
    if ref == 'HEAD' and git(root, '--no-optional-locks', 'status', '--porcelain', '--untracked-files=all', '--', *paths) != '':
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
    record += [f'{k}: {m[k]}' for k in ('owner','branch','pr','revision','checked_run','accepted_by','closed','closed_at','autonomy') if filled(m.get(k))]
    for name in fields:
        record.extend([name, card_secs(card, name)])
        text = replace_section(text, name, clear if name != 'Доказательства' else lambda _: '\n—\n\n')
    archive = '\n'.join('> ' + line for line in '\n'.join(record).splitlines())
    if '\n## История\n' not in text:
        text = text.rstrip() + '\n\n## История\n'
    return replace_section(text, 'История', lambda old: old.rstrip() + '\n\n' + archive + '\n\n')


def accept(root, card, text, args, changes):
    meta = meta_of(card)
    if not valid_seal(card) or meta.get('revision') != revision(root, card):
        raise CardError('другая версия результата; выполните reopen')
    if not re.fullmatch(r'[^,—\n\r]+', args.by) or not args.by.isprintable() or not any(c.isalnum() for c in args.by):
        raise CardError(BY_HINT)
    mt = checklist(card_secs(card, 'Проверки оператором'))
    pending = {line.split()[0] for ok,line in mt if not ok}
    selected = set(args.items)
    if (mt and not selected) or not selected <= pending or len(selected) != len(args.items):
        raise CardError('укажите только явно принятые неповторяющиеся MT из pending; '
                        'например MT1, если он подтверждён; без MT номера не нужны')
    date = datetime.date.fromisoformat(today()).strftime('%d.%m.%Y')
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


def transition_links(root, cards, cid, target):
    # Recompute inbound and outbound paths in memory; validate before any write.
    current = {c['path'].name: c['path'].relative_to(root) for c in cards.values()}
    locations = dict(current)
    locations[target.name] = target.relative_to(root)
    tracked = link_files(root, 'HEAD') | set(current.values())
    edits = []
    for key, item in list(cards.items()):
        path = item['path']
        dest = locations[path.name]
        raw = item['raw']
        if '](' in item['body'] and (key == cid or target.name in item['body']):
            raw = rebase_links(raw,dest,locations,tracked,path.relative_to(root).parent)
        if key == cid or raw != item['raw']:
            if key != cid and checked(root,'status','--porcelain','--',str(path)):
                raise CardError(f'есть локальные изменения входящей ссылки: {path.name}')
            cards[key] = read_card(root / dest,raw)
            if key != cid:
                edits.append((path,item['raw'],raw))
    link_proofs(root,cards,root)
    return edits


def requires_receipt(root, cards, cid):
    return (strict_review(root,cards) or strict_review(root,cards,'require_quality')
            or quality_file(root).exists() or proof_store(root,cid).exists())


def expect_head(root, args):
    expected = getattr(args, 'expect_head', None)
    if expected is not None and (not expected or git(root, 'rev-parse', '--verify', 'HEAD') != expected):
        raise CardError('HEAD изменился или не указан полный SHA; повторите preview')


def preview_transition(root, args):
    cards = load_cards(root)
    cid, cmd = args.id, args.target
    if cid not in cards:
        raise CardError(f'нет карточки `{cid}`')
    card = cards[cid]
    errors, unknown = validate_all(cards), []
    allowed, target = TRANSITIONS[cmd]
    if status_of(card) not in allowed:
        errors.append(f'{cmd}: требуется статус из {allowed}')
    if ID_RE.fullmatch(cid) and 'error' not in card:
        ac, st, mt = (checklist(card_secs(card,k)) for k in
                      ('Критерии приёмки','Самопроверки','Проверки оператором'))
        if needs_scope(card):
            errors.append('уточните files до начала работы')
        if cmd == 'ready':
            text = card['raw'].decode('utf-8-sig').replace('\r\n','\n')
            raw = encode_like(set_fields(text, {'status': target}), card['raw'])
            cards[cid] = read_card(card['path'], raw)
            errors.extend(validate_all(cards))
            if meta_of(card).get('format') == '1':
                errors.extend(line.split()[0]+': снимите отметку' for ok,line in ac+st+mt if ok and line.split())
        else:
            try:
                set_fields(card['raw'].decode('utf-8-sig').replace('\r\n','\n'), {'pr': args.pr})
            except CardError as exc:
                errors.append(str(exc))
            proposed = dict(card, meta=dict(meta_of(card), pr=args.pr))
            review_fields(cards, proposed, target, ac, st, errors.append)
            if (cards.policy.get('require_pr',True) or filled(args.pr)) and not valid_url(args.pr):
                errors.append('--pr: нужна ссылка http(s)://…')
            errors.extend(line.split()[0]+': не отмечено' for ok,line in ac+st if not ok and line.split())
            errors.extend(line.split()[0]+': снимите отметку' for ok,line in mt if ok and line.split())
            preview_git(root, cards, cid, errors, unknown)
    for issue in sorted(set(errors)):
        print(issue if issue.startswith(cid+':') else f'{cid}: {issue}')
    for issue in unknown:
        print(f'{cid}: не проверено: {issue}')
    if errors or unknown:
        return 1
    print(f'{cid}: {cmd}: локальных препятствий нет; переход не выполнен')
    return 0


def preview_git(root, cards, cid, errors, unknown):
    card = cards[cid]
    if cards.policy.get('parallel_tasks'):
        unknown.append('общая бронь')
    head = git(root,'rev-parse','--verify','HEAD')
    if not head:
        unknown.append('Git: HEAD, ветка, индекс, ревизия и check')
    else:
        print('HEAD:', head)
        if git(root,'branch','--show-current') != meta_of(card).get('branch'):
            errors.append('переключитесь на ветку задачи')
        conflict = policy_conflict(root,cards)
        if conflict:
            errors.append(conflict)
        for check in (lambda: visible_index(root,[str(CARDS),str(CONFIG)]),
                      lambda: revision(root,card)):
            try:
                check()
            except CardError as exc:
                errors.append(str(exc))
        if requires_receipt(root,cards,cid):
            unknown.append('check: квитанция и независимая проверка')
    try:
        errors.extend(contract_issues(root,card,cards.policy.get('base_branch') or base_branch(root)))
    except CardError as exc:
        unknown.append(str(exc))
    if head and git(root,'rev-parse','--verify','HEAD') != head:
        unknown.append('HEAD изменился; повторите preview')


def cmd_transition(root, args, *, selected=None, snapshot=None, verify_start=None, cycle=None):
    """Проверить переход в памяти до публикации и атомарной замены карточки."""
    cmd, cid = args.cmd, args.id
    cards = load_cards(root) if selected is None else selected
    if cid not in cards:
        sys.exit("taskflow: нет карточки `%s`" % cid)
    card = cards[cid]
    pre = validate_all(cards)
    if cmd == 'reopen' and 'error' not in card and not cards.errors:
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
    if ('autonomy' in meta_of(card) and (cmd in ('take','release','cancel') or
                                        (cmd=='reopen' and status=='закрыта'))):
        changes['autonomy']='—'
    shared = cards.policy.get('parallel_tasks',False)
    if cmd == 'take' and verify_start is None and strict_review(root, cards, 'review_series'):
        raise CardError('review_series: используйте только series take')
    if cmd == 'review':
        expect_head(root, args)
    if cmd in ('review','accept','close'):
        visible_index(root,[str(CARDS),str(CONFIG)])
    if cmd in ('take','review') and needs_scope(card):
        raise CardError('уточните files до начала работы')
    if cmd in ('review','accept') and git(root,'branch','--show-current') != meta_of(card).get('branch'):
        raise CardError('переключитесь на ветку задачи: сравните git branch --show-current '
                        f'с полем branch в taskflow handoff {cid}; используйте рабочую копию задачи')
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
        visible_index(root,[str(CARDS),str(CONFIG)])
        pending = missing_in_base(root,cards,card)
        if pending:
            raise CardError('; '.join(pending))
        if any(b != branch for b in existing) and not shared:
            raise CardError('есть другая ветка задачи: проверьте занятость до take')
        changes.update(owner=owner, branch=branch)
        if getattr(args,'autonomy',None):
            changes['autonomy'] = args.autonomy
        if shared:
            live = Ledger(root,cards)
            if snapshot is not None and (live.tip, live.parent) != (snapshot.tip, snapshot.parent):
                raise CardError('задача могла быть занята: база или состав брони изменились')
            # Reuse requires matching local intent, identity and scope in reserve.
            prior = live.claim(cid)
            changes['cycle'] = prior['cycle'] if prior else uuid.uuid4().hex
    elif cmd == "review":
        if (cards.policy.get('require_pr',True) or filled(args.pr)) and not valid_url(args.pr):
            sys.exit("taskflow: `--pr` — ссылка http(s)://… на PR/MR")
        changes['pr'] = args.pr
        if any(ok for ok,_ in checklist(card_secs(card,'Проверки оператором'))):
            raise CardError('до review снимите прежние отметки MT')
        review_contract(root,card,cards.policy.get('base_branch') or base_branch(root))
        changes.update(revision=revision(root, card), accepted_by='—')
        if requires_receipt(root, cards, cid):
            changes['checked_run'] = checked_run(root,card)
    elif cmd == "close":
        integrated(root, card, cards.policy.get('base_branch') or base_branch(root))
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        changes.update(closed=stamp[:10], closed_at=stamp)
    elif cmd == "release":
        changes.update(owner="—", branch="—", pr="—")
        note = "Освобождена: %s" % args.reason if args.reason else None
    elif cmd == "reopen":
        changes.update(closed='—', closed_at='—', pr='—')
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
            if 'checked_run' in meta_of(card):
                changes['checked_run'] = '—'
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
    target = root / card_location(cards[cid]) if cmd in ('close','reopen') else path
    edits = []
    if path != target and any('](' in c['body'] for c in cards.values()):
        edits = transition_links(root,cards,cid,target)
        raw = cards[cid]['raw']
    errs = validate_all(cards)
    if errs:
        print("taskflow: `%s` не выполнен — карточка не проходит проверку для `%s`:" % (cmd, to))
        return report(errs)
    if cmd=='ready' and needs_scope(card):
        raise CardError('уточните files до начала работы')
    if shared and cmd == 'take':
        intent = reserve(live, cards, cid, card)
        try:
            if verify_start:
                verify_start(intent)
            atomic(path, raw, before)
        except (OSError,CardError) as e:
            raise CardError(f'бронь записана; проверьте карточку, show и blocked: {e}; повторите take только для невзятой задачи') from e
        intent.unlink()
    else:
        if verify_start:
            verify_start()
        if cmd == 'review':
            if (('checked_run' in changes and checked_run(root,card)!=changes['checked_run'])
                    or revision(root,card)!=changes['revision']
                    or git(root,'branch','--show-current') != meta_of(card).get('branch')):
                raise CardError('check: вход изменён до записи review')
            expect_head(root, args)
        if cycle:
            if changes.get('checked_run')!=cycle.run['current']['receipt']:
                raise CardError('cycle: изменилась квитанция review')
            cycle.budget()
        if path == target:
            atomic(path, raw, before)
        else:
            done = []
            try:
                for other, old_data, data in edits:
                    atomic(other, data, old_data)
                    done.append((other, old_data, data))
                relocate(root, path, target, before, raw)
            except (OSError, CardError, SystemExit):
                for other, old_data, data in reversed(done):
                    atomic(other, old_data, data)
                raise
            cards[cid]['path'] = target
    extra = ", ".join("%s %s" % (k, changes[k]) for k in ("owner", "branch", "pr", "closed") if k in changes)
    print("taskflow: %s → `%s`%s" % (cid, to, "  (%s)" % extra if extra else ""))
    if cmd == 'accept' and to == 'на проверке':
        print('Сохраните частичное подтверждение; оставшиеся пункты: pending')
    else:
        staged = [rel(cards[cid]['path'], root)] + [rel(other,root) for other,_,_ in edits]
        if path != cards[cid]['path'] and git(root,'ls-files','--',rel(path, root)):
            staged.insert(0,rel(path,root))
        print(NEXT_STEP[cmd] % (' '.join(staged), cid))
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
            if path != CONFIG and (CARDS not in path.parents or '..' in path.parts):
                raise CardError('вложенный путь в cards/ не поддерживается')
            if mode not in (b'100644', b'100755') or kind != b'blob':
                raise CardError(f'необычный файл или конфликт в индексе: {path}')
            (snapshot / path).parent.mkdir(parents=True, exist_ok=True)
            (snapshot / path).write_bytes(fetch('cat-file', 'blob', oid.decode('ascii')))
        # Check only transitions staged now. Historical approvals do not freeze later work.
        head = git(root,'rev-parse','--verify','HEAD')
        changed = set(fetch('diff', '--name-only', '--no-renames', '-z', head, tree,
                            '--', str(CARDS)).split(b'\0')) if head else set()
        cards = load_cards(snapshot, history=root)
        for cid, card in cards.items():
            if ids and cid not in ids:
                continue
            if head and status_of(card) == 'закрыта' and str(card['path'].relative_to(snapshot)).encode() in changed:
                check_closure_clock(root, card, head)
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
        return cmd_validate(snapshot, ids, snapshot=True, loaded=cards)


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
        # Release already proved both ownership and the completed cycle.
        # Clean a matching pending receipt before dropping the remote claim:
        # a failure here leaves a verifiable, retryable release.
        intent = self.intent_path(cid)
        if intent.exists():
            if not self.pending(cid,lock):
                raise CardError('не совпадает прерванный цикл; проверьте blocked')
            intent.unlink()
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
# require_checks = true  # только после настройки личного списка команд
# require_quality = true  # A3: согласованная база, регрессии, контрольные ошибки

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
    supported['execution']['review_series'] = False
    supported['workflow']['require_checks'] = False
    supported['workflow']['require_quality'] = False
    supported['project']['base_branch'] = ''
    flat = {}
    for group, values in rules.items():
        if group not in supported or not isinstance(values,dict):
            raise CardError(f'неизвестный раздел: {group}')
        for k, v in values.items():
            if k not in supported[group] or type(v) is not type(supported[group][k]):
                raise CardError(f'неверный параметр {group}.{k}')
            flat[k] = v
    if flat.get('review_series') and flat.get('parallel_tasks'):
        raise CardError('review_series несовместим с parallel_tasks')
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


def previous_card(root, ref, card):
    entries = checked(root,'ls-tree','-r','--name-only','-z',ref,'--',str(CARDS))
    paths = [name for name in entries.split('\0') if Path(name).name == card['path'].name]
    if len(paths) > 1:
        raise CardError(f'{cid_of(card)}: дубликат в {ref}')
    return paths[0] if paths else None


def missing_in_base(root,cards,card):
    result = []
    base_ref = 'refs/heads/' + (cards.policy.get('base_branch') or base_branch(root))
    # The local branch may predate a new prerequisite, including a first one.
    if git(root,'rev-parse','--verify','-q',base_ref):
        if git(root,'merge-base','--is-ancestor',base_ref,'HEAD') is None:
            result.append(f'обновите ветку от базы {base_ref}')
        contents = git(root,'show',base_ref+':'+rel(card['path'],root))
        if contents is None:
            # Moving a card must not turn it into a new ID with different scope.
            previous = previous_card(root,base_ref,card)
            if previous:
                contents = checked(root,'show',base_ref+':'+previous)
        if contents is not None:
            original = read_card(card['path'],contents.encode())
            if ('error' in original or deps_of(original)!=deps_of(card) or
                    status_of(original) not in FREE or files_of(original)!=files_of(card)):
                result.append(f'условия задачи отличаются от базы {base_ref}')
    for dep in deps_of(card):
        # Many tasks may share a prerequisite; its history walk is the same for all.
        if dep not in cards.dep_issues:
            cards.dep_issues[dep] = dependency_issue(root,cards,dep)
        if cards.dep_issues[dep]:
            result.append(cards.dep_issues[dep])
    return result


def dependency_issue(root,cards,dep):
    """Почему закрытие зависимости ещё не подтверждено в локальной базе, или None."""
    required = cards.get(dep)
    if not required or status_of(required) != 'закрыта' or git(root,'rev-parse','--git-dir') is None:
        return None
    ref = 'refs/heads/' + (cards.policy.get('base_branch') or base_branch(root))
    path = rel(required['path'],root)
    blob = git(root,'rev-parse','--verify',ref+':'+path)
    projected = False
    if not blob and git(root,'rev-parse','--verify','-q',ref):
        previous = previous_card(root,ref,required)
        if previous in closure_paths(required):
            blob = git(root,'rev-parse','--verify',ref+':'+previous)
            if previous == str(CARDS / required['path'].name) and 'link_source' in required:
                # Confirm the closed blob here, not the earlier acceptance with the same seal.
                old = subprocess.run(['git','cat-file','blob',ref+':'+previous],
                                     cwd=root,capture_output=True)
                if not old.returncode and valid_seal(required):
                    locations = {c['path'].name: c['path'].relative_to(root) for c in cards.values()}
                    try:
                        projected = (rebase_links(old.stdout,Path(path),locations,link_files(root,ref))
                                     == required['raw'] == required['path'].read_bytes())
                    except CardError:
                        projected = False
    if not blob or (not projected and git(root,'hash-object','--',path)!=blob):
        return f'закрытие {dep} ещё не подтверждено в {ref}'
    return closure_error(root,required,ref)


def availability(root,cards):
    current = None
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
    return current


def inspect_queue(root,args):
    cards = load_cards(root)
    cmd = args.cmd
    if hasattr(args,'id') and args.id not in cards:
        raise CardError('нет такой карточки')
    if cmd == 'history':
        log = git(root,'log','--format=%h %as %s','--',str(CARDS/(args.id+'.md')), ':(glob)'+str(CARDS/'**'/(args.id+'.md')))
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
                print(heading, pending_notes(card))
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


def valid_key(key):
    return isinstance(key,str) and bool(re.fullmatch(r'[\w][\w.:/@+-]{0,199}',key))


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
    if args.key is not None:
        if not valid_key(args.key):
            raise CardError('неверный --key')
        errors = validate_all(cards)
        if errors:
            return report(errors)
        for old_id,old in cards.items():
            meta = meta_of(old)
            if meta.get('result_key') != args.key:
                continue
            if (old_id.split('-')[0]!=prefix or meta['title']!=unquote(title) or meta['type']!=args.type
                    or meta['priority']!=args.priority or deps_of(old)!=deps or files_of(old)!=files):
                raise CardError(f'конфликт --key: сверьте {old_id}, новая карточка не создана')
            print(f'taskflow: уже существует {old_id} ({status_of(old)})')
            return int(args.strict and status_of(old) in DRAFT)
    nums = [int(m.group(1)) for cid in cards for m in [re.fullmatch(re.escape(prefix) + r"-(\d+)", str(cid))] if m]
    cid = "%s-%02d" % (prefix, max(nums, default=0) + 1)
    if cid in cards or not ID_RE.match(cid):
        sys.exit("taskflow: для префикса %s нет свободного ID до %s-99" % (prefix, prefix))
    path = root / CARDS / "planned" / (cid + ".md")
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
    if args.key is not None:
        text = set_fields(text, {'result_key':args.key})
    if not re.search(r'^format:', text.partition('\n---\n')[0], re.M):
        text = text.replace('---\n', '---\nformat: 1\n', 1)
    candidate = read_card(path, text.encode())
    if cid_of(candidate) != cid or 'error' in candidate:
        raise CardError('неверный шаблон: ID или структура')
    if meta_of(candidate).get('result_key') != args.key:
        raise CardError('шаблон изменил result_key')
    if deps_of(candidate) != deps:
        raise CardError('шаблон изменил depends_on')
    if files_of(candidate) != files:
        raise CardError('шаблон изменил список files')
    cards[cid] = candidate
    errors = validate_all(cards)
    if errors:
        return report(errors)
    prepare_folder(root, path)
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
