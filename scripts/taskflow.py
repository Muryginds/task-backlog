#!/usr/bin/env python3
"""taskflow.py — очередь задач проекта в Git: карточки docs/backlog/cards/<ID>.md и доска docs/backlog/README.md.

Запуск из любого каталога проекта:  python3 <skill>/scripts/taskflow.py <команда> [--root КАТ]
  init [--vendor] [--hooks]   создать недостающее в docs/backlog/; --vendor — копия скрипта в docs/backlog/ (проект
                              и CI не зависят от навыка), --hooks — pre-commit с validate (нужна копия)
  new --title Т [--strict]    завести карточку по cards/_TEMPLATE.md со следующим свободным ID;
                              опции: --prefix T --type feature --priority P2 --depends A,B --files p,q
  take ID [--owner И] [--branch И]   свободна → в работе (зависимости закрыты; owner/branch — по умолчанию из git)
  review ID --pr URL          в работе → на проверке (все AC/ST [x], доказательства)
  reopen ID [--reason Т]      на проверке → в работе
  close ID                    на проверке → закрыта (все MT [x] с датой)
  release ID [--reason Т]     в работе/на проверке → свободна
  cancel ID --reason Т        → отменена (причина — в Заметки)
  next                        что взять сейчас; заблокированные — с причиной; чужие ветки — предупреждение
  validate [ID ...]           проверить карточки (по умолчанию все); при ошибках — список и exit 1
  board                       перегенерировать доску в README.md; при ошибках — exit 1 без записи
Переходы меняют только frontmatter (и «Заметки»), проверяют карточку для нового статуса и при ошибке откатывают файл;
коммит делает исполнитель. Корень проекта: --root, иначе текущий каталог, иначе `git rev-parse --show-toplevel`.
Только stdlib. Frontmatter карточки — плоский `key: value`, списки `[a, b]`. Даты в frontmatter — YYYY-MM-DD.
"""
import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

__version__ = "0.2.0"

BACKLOG = Path("docs/backlog")
CARDS = BACKLOG / "cards"
README = BACKLOG / "README.md"
TEMPLATE = CARDS / "_TEMPLATE.md"
VENDOR = BACKLOG / "taskflow.py"
HOOKS = Path(".githooks")
BOARD_START = "<!-- taskflow:board-start -->"
BOARD_END = "<!-- taskflow:board-end -->"
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

STATUSES = ("свободна", "в работе", "на проверке", "закрыта", "уточняется", "отменена")
ACTIVE = ("в работе", "на проверке")
TYPE_RE = re.compile(r"^[a-z][a-z0-9-]{0,15}$")   # feature, bug, chore, docs — или своё
PRIORITIES = ("P1", "P2", "P3")
ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d{1,2}$")
REQUIRED_FM = ("id", "title", "status", "type", "priority", "created")
REQUIRED_SECTIONS = ("Цель", "Критерии приёмки", "Самопроверки", "Проверки оператором", "Доказательства")
RU_DATE = re.compile(r"\d{2}\.\d{2}\.\d{4}")
CHECK_RE = re.compile(r"^\s*-\s+\[([ xX])\]\s*(.*)$")
LABEL_RE = re.compile(r"^(AC|ST|MT)\d*\s*(?:—|-)?\s*(.*)$", re.I)
MT_NA_RE = re.compile(r"^\s*-\s*Не требуются:\s*\S", re.I | re.M)
KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$")
PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z_]\w*)\}\}")
FIELDS_WHEN_TAKEN = ("owner", "branch")           # обязательны у взятых, пусты у невыбранных
EMPTY = ("—", "–", "-")                           # заглушка «пусто»
CLOSED_SHOWN = 10                                 # строк «Закрыта» на доске
SKEL_RE = re.compile(r"есть пуст\w*|нет критериев|нет самопроверок|нет проверок оператором")   # красный скелет после new
BASE_BRANCHES = ("main", "master")
TRANSITIONS = {                                   # команда: (откуда, куда)
    "take": (("свободна",), "в работе"),
    "review": (("в работе",), "на проверке"),
    "reopen": (("на проверке", "закрыта"), "в работе"),
    "close": (("на проверке",), "закрыта"),
    "release": (("в работе", "на проверке"), "свободна"),
    "cancel": (("свободна", "уточняется", "в работе", "на проверке"), "отменена"),
}
NEXT_STEP = {
    "take": "Дальше: git add %s && git commit -m 'docs(%s): start'",
    "review": "Дальше: PR по правилу проекта; git add %s && git commit -m 'docs(%s): review'",
    "reopen": "Дальше: git add %s && git commit -m 'docs(%s): reopen'",
    "close": "Дальше: слить PR, удалить ветку; git add %s && git commit -m 'docs(%s): close'",
    "release": "Дальше: git add %s && git commit -m 'docs(%s): release'",
    "cancel": "Дальше: у зависимых карточек убрать depends_on; git add %s && git commit -m 'docs(%s): cancel'",
}


class CardError(Exception):
    """Файл нельзя прочитать как карточку."""


# ---------- точка входа ----------

def find_root():
    """Корень проекта: текущий каталог с docs/backlog/cards/, иначе верхушка Git, иначе текущий каталог."""
    cwd = Path.cwd()
    if (cwd / CARDS).is_dir():
        return cwd
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return cwd
    top = Path(top)
    return top if (top / CARDS).is_dir() else cwd


def git(root, *args):
    """Вывод git-команды в каталоге root или None, если git недоступен или команда ошиблась."""
    try:
        return subprocess.run(["git"] + list(args), cwd=str(root), capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def today():
    return datetime.date.today().isoformat()


def main(argv=None, root=None):
    root = Path(root) if root else find_root()
    parser = argparse.ArgumentParser(prog="taskflow", description="Очередь задач проекта в docs/backlog")
    parser.add_argument("--version", action="version", version="taskflow " + __version__)
    parser.add_argument("--root", type=Path, default=None, help="корень проекта (по умолчанию текущий каталог или Git-корень)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init", help="создать docs/backlog/; --vendor — копия скрипта в проект, --hooks — pre-commit")
    init.add_argument("--vendor", action="store_true", help="копировать taskflow.py в docs/backlog/ (для хуков и CI)")
    init.add_argument("--hooks", action="store_true", help="pre-commit с validate (нужна копия скрипта: --vendor)")
    new = sub.add_parser("new", help="завести карточку")
    new.add_argument("--title", required=True)
    new.add_argument("--prefix", default="T")
    new.add_argument("--type", default="feature")
    new.add_argument("--priority", default="P2", choices=PRIORITIES)
    new.add_argument("--depends", default="", help="ID через запятую")
    new.add_argument("--files", default="", help="пути через запятую")
    new.add_argument("--strict", action="store_true", help="выход 1, если скелет после создания красный")
    for cmd, (frm, to) in TRANSITIONS.items():
        p = sub.add_parser(cmd, help="`%s` → `%s`" % ("`/`".join(frm), to))
        p.add_argument("id")
        if cmd == "take":
            p.add_argument("--owner", help="кто ведёт (по умолчанию git config user.name)")
            p.add_argument("--branch", help="ветка (по умолчанию текущая, не основная)")
        if cmd == "review":
            p.add_argument("--pr", required=True, help="ссылка на PR/MR")
        if cmd in ("reopen", "release", "cancel"):
            p.add_argument("--reason", required=(cmd == "cancel"), help="причина — одна строка, попадает в «Заметки»")
    sub.add_parser("next", help="что взять сейчас")
    validate = sub.add_parser("validate", help="проверить карточки")
    validate.add_argument("ids", nargs="*")
    sub.add_parser("board", help="перегенерировать доску")
    args = parser.parse_args(argv)
    if args.root:
        root = args.root
    if args.cmd == "new":
        return cmd_new(root, args)
    if args.cmd == "validate":
        return cmd_validate(root, args.ids)
    if args.cmd == "init":
        return cmd_init(root, args.vendor, args.hooks)
    if args.cmd in TRANSITIONS:
        return cmd_transition(root, args)
    return {"next": cmd_next, "board": cmd_board}[args.cmd](root)


# ---------- разбор текста ----------

def filled(value):
    """Значение задано: не пустое и не заглушка `—`."""
    s = str(value if value is not None else "").strip()
    return bool(s) and s not in EMPTY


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
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", str(value))
    return template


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
    while s.startswith("./"):
        s = s[2:]
    while "//" in s:
        s = s.replace("//", "/")
    return s.rstrip("/") or "/"


# ---------- чтение карточек ----------

class Backlog(dict):
    """ID → карточка; errors — ошибки загрузки, не привязанные к одной карточке (дубли ID)."""

    def __init__(self):
        super().__init__()
        self.errors = []


def read_card(path):
    try:
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8-sig"))
    except (CardError, UnicodeDecodeError) as e:
        return {"error": str(e), "path": path}
    return {"meta": meta, "body": body, "secs": sections(body), "path": path}


def load_cards(root):
    """Backlog: ID → карточка (первый файл с таким ID). `_*.md` — заготовки, пропускаются."""
    folder = root / CARDS
    if not folder.is_dir():
        sys.exit("taskflow: нет %s/ в %s — выполните `init` из корня проекта" % (CARDS, root))
    cards = Backlog()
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
        bad("ID `%s` не вида `<ПРЕФИКС>-<NN>` (заглавная латиница, до двух цифр)" % cid)
    for key in REQUIRED_FM:
        if not filled(meta.get(key)):
            bad("нет `%s:`" % key)
    if errs:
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
        elif status not in ("свободна", "уточняется", "отменена") and status_of(cards[dep]) != "закрыта":
            bad("зависимость `%s` не закрыта (`%s`), а карточка уже `%s`" % (dep, status_of(cards[dep]), status))
        elif status in ("свободна", "уточняется") and status_of(cards[dep]) == "отменена":
            bad("зависимость `%s` отменена — уберите её из depends_on или замените" % dep)
    for p in files_of(card):
        if any(ch in p for ch in "*?["):
            bad("files: `%s` — точный путь без глобов (каталог целиком — `src/`)" % p)

    ac = checklist(secs["Критерии приёмки"])
    st = checklist(secs["Самопроверки"])
    mt = checklist(secs["Проверки оператором"])
    mt_na = bool(MT_NA_RE.search(secs["Проверки оператором"]))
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
    if status in ("свободна", "уточняется"):
        for key in FIELDS_WHEN_TAKEN + ("pr", "closed"):
            if filled(meta.get(key)):
                bad("`%s`: `%s` должен быть `—` — карточку ещё не взяли" % (status, key))
    elif status != "закрыта" and filled(meta.get("closed")):
        bad("`closed` заполнена, а статус `%s` — верните `—`" % status)
    if status in ("на проверке", "закрыта"):
        if any(not ok for ok, _ in ac):
            bad("не все критерии приёмки отмечены `[x]`")
        if any(not ok for ok, _ in st):
            bad("не все самопроверки отмечены `[x]`")
        if not filled(meta.get("pr")):
            bad("`%s` требует `pr:` (ссылка на PR)" % status)
        if not has_text(secs["Доказательства"]):
            bad("`%s` требует непустой `## Доказательства`" % status)
    if status == "закрыта":
        if not filled(meta.get("closed")):
            bad("`закрыта` требует `closed:` (дата YYYY-MM-DD)")
        else:
            try:
                closed = datetime.date.fromisoformat(meta["closed"])
            except (ValueError, TypeError):
                bad("closed `%s` не дата YYYY-MM-DD" % meta.get("closed"))
            else:
                if created and closed < created:
                    bad("closed `%s` раньше created `%s`" % (meta["closed"], meta["created"]))
                if closed.isoformat() > today():
                    bad("closed `%s` из будущего" % meta["closed"])
        for ok, line in mt:
            if not ok:
                bad("проверка оператором не подтверждена: %s" % line[:70])
            elif not RU_DATE.search(line):
                bad("у подтверждённой проверки оператором нет даты `DD.MM.YYYY` и подтвердившего: %s" % line[:70])
    if status == "отменена" and not has_text(secs.get("Заметки", "")):
        bad("`отменена` требует причину в `## Заметки`")
    return errs


def paths_overlap(a, b):
    """Один и тот же путь или один — каталог другого (`src/` и `src/a.py`); `./`, `//`, хвостовой `/` не важны."""
    a, b = norm_path(a), norm_path(b)
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def validate_global(cards):
    """Ошибки между карточками: циклы зависимостей, пересекающиеся пути у карточек в работе."""
    errs, state = [], {}
    good = {cid for cid, c in cards.items() if "error" not in c}

    def visit(cid, chain):
        if state.get(cid) == 2:
            return
        if state.get(cid) == 1:
            errs.append("цикл зависимостей: " + " → ".join(chain[chain.index(cid):] + [cid]))
            return
        state[cid] = 1
        for dep in deps_of(cards[cid]):
            if dep in good:
                visit(dep, chain + [cid])
        state[cid] = 2

    for cid in sorted(good):
        visit(cid, [])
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
    return all(status_of(cards[d]) == "закрыта" for d in deps_of(cards[cid]) if d in cards)


def blocked_reason(cards, cid):
    return ["%s (%s)" % (d, status_of(cards[d])) for d in deps_of(cards[cid])
            if d in cards and status_of(cards[d]) != "закрыта"]


def sort_key(card):
    meta = meta_of(card)
    prio = PRIORITIES.index(meta["priority"]) if meta.get("priority") in PRIORITIES else len(PRIORITIES)
    return (prio, str(meta.get("created", "")), cid_of(card))


def count(cards, status):
    return sum(1 for c in cards.values() if status_of(c) == status)


def summary(cards):
    """Одна строка с числами по статусам."""
    free = [c for c in cards.values() if status_of(c) == "свободна"]
    now = sum(1 for c in free if ready(cards, cid_of(c)))
    return ("итог: карточек %d · свободна сейчас %d · в работе %d · на проверке %d · заблокировано %d · закрыта %d · "
            "уточняется %d · отменена %d" % (len(cards), now, count(cards, "в работе"), count(cards, "на проверке"),
                                              len(free) - now, count(cards, "закрыта"), count(cards, "уточняется"),
                                              count(cards, "отменена")))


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
        if status_of(cards[cid]) == "свободна":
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


def cmd_validate(root, ids):
    cards = load_cards(root)
    errs = validate_all(cards)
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
    print(summary(cards))
    free = sorted((c for c in cards.values() if status_of(c) == "свободна"), key=sort_key)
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
    free = by["свободна"]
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
    return "\n".join(out) + "\n"


def card_secs(card, name):
    return card.get("secs", {}).get(name, "")


def cmd_board(root):
    cards = load_cards(root)
    errs = validate_all(cards)
    if errs:
        return report(errs)
    path = root / README
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if BOARD_START not in text or BOARD_END not in text:
        sys.exit("taskflow: в %s нет маркеров `%s` / `%s` — выполните `init`" % (README, BOARD_START, BOARD_END))
    head, rest = text.split(BOARD_START, 1)
    _, tail = rest.split(BOARD_END, 1)
    path.write_text(head + BOARD_START + "\n" + render_board(cards) + BOARD_END + tail, encoding="utf-8")
    print(summary(cards) + " → " + str(README))
    warn_branches(root, cards)
    return 0


# ---------- переходы ----------

def set_fields(text, changes):
    """Заменить `key: value` в первом блоке `---`; ключа нет — CardError."""
    m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise CardError("нет frontmatter")
    block = m.group(1)
    for key, value in changes.items():
        block, n = re.subn(r"^(%s):.*$" % re.escape(key), lambda _m, k=key, v=value: "%s: %s" % (k, v),
                           block, count=1, flags=re.M)
        if not n:
            raise CardError("в frontmatter нет `%s:`" % key)
    return text[:m.start(1)] + block + text[m.end(1):]


def add_note(text, note):
    """Дописать `- заметка` в `## Заметки`: заглушку `—` заменить (комментарии сохранить), иначе добавить строку; раздела нет — создать."""
    m = re.search(r"(## Заметки[ \t]*\n)(.*?)(?=\n## |\Z)", text, re.S)
    if not m:
        return text.rstrip("\n") + "\n\n## Заметки\n\n- %s\n" % note
    body = m.group(2)
    if not has_text(body):
        new = "- %s" % note if blank(body) else re.sub(r"^[ \t]*[—–-][ \t]*$", "- %s" % note, body, count=1, flags=re.M)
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
    """Основная ветка проекта: origin/HEAD, иначе первая из main/master, иначе текущая."""
    head = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head:
        return head.removeprefix("origin/")
    for name in BASE_BRANCHES:
        if git(root, "rev-parse", "--verify", "-q", name) is not None:
            return name
    return git(root, "branch", "--show-current") or BASE_BRANCHES[0]


def cmd_transition(root, args):
    """Сменить статус: проверить карточку сейчас, записать поля, проверить для нового статуса; ошибка — откат."""
    cmd, cid = args.cmd, args.id
    cards = load_cards(root)
    if cid not in cards:
        sys.exit("taskflow: нет карточки `%s`" % cid)
    pre = mentions(validate_all(cards), [cid])
    if pre:
        print("taskflow: `%s` — сначала исправьте карточку:" % cmd)
        return report(pre)
    frm, to = TRANSITIONS[cmd]
    status = status_of(cards[cid])
    if status not in frm:
        sys.exit("taskflow: `%s` — только из %s, а `%s` сейчас `%s`"
                 % (cmd, ", ".join("`%s`" % s for s in frm), cid, status))
    changes, note, existing = {"status": to}, None, []
    if cmd == "take":
        existing = (foreign_branches(root, {cid: cards[cid]}) or [(cid, [])])[0][1]
        owner = args.owner or git(root, "config", "user.name")
        if not owner:
            sys.exit("taskflow: укажите `--owner` (git config user.name пуст)")
        branch = args.branch or git(root, "branch", "--show-current")
        if not branch or branch == base_branch(root) or branch in BASE_BRANCHES:
            sys.exit("taskflow: сначала создайте ветку `feat/%s-<slug>` (или укажите `--branch`), затем `take`" % cid)
        changes.update(owner=owner, branch=branch)
    elif cmd == "review":
        if not re.match(r"https?://\S+$", args.pr):
            sys.exit("taskflow: `--pr` — ссылка http(s)://… на PR/MR")
        changes["pr"] = args.pr
    elif cmd == "close":
        changes["closed"] = today()
    elif cmd == "release":
        changes.update(owner="—", branch="—", pr="—")
        note = "Освобождена: %s" % args.reason if args.reason else None
    elif cmd == "reopen":
        changes["closed"] = "—"
        note = "Возвращена в работу: %s" % args.reason if args.reason else None
    elif cmd == "cancel":
        changes.update(owner="—", branch="—", pr="—")
        note = "Отменена: %s" % args.reason
    if note and ("\n" in note or blank(args.reason)):
        sys.exit("taskflow: `--reason` — одна содержательная строка")
    path = cards[cid]["path"]
    old = path.read_text(encoding="utf-8-sig")
    try:
        new = set_fields(old, changes)
        if note:
            new = add_note(new, note)
    except CardError as e:
        sys.exit("taskflow: %s" % e)
    path.write_text(new, encoding="utf-8")
    errs = mentions(validate_all(load_cards(root)), [cid])
    if errs:
        path.write_text(old, encoding="utf-8")
        print("taskflow: `%s` не выполнен — карточка не проходит проверку для `%s`:" % (cmd, to))
        return report(errs)
    extra = ", ".join("%s %s" % (k, changes[k]) for k in ("owner", "branch", "pr", "closed") if k in changes)
    print("taskflow: %s → `%s`%s" % (cid, to, "  (%s)" % extra if extra else ""))
    print(NEXT_STEP[cmd] % (rel(path, root), cid))
    if cmd == "take":
        others = [b for b in existing if b != changes["branch"]]
        if others:
            print("⚠ у `%s` уже была ветка %s — проверьте, не ведёт ли её кто-то ещё" % (cid, ", ".join(others)))
    return 0


# ---------- создание ----------

def cmd_init(root, vendor=False, hooks=False):
    """Дополнить docs/backlog/ недостающим; существующее не перезаписывает (кроме устаревшей копии скрипта)."""
    made = []
    if not (root / CARDS).is_dir():
        (root / CARDS).mkdir(parents=True)
    if not (root / TEMPLATE).is_file():
        (root / TEMPLATE).write_text(template("card.md"), encoding="utf-8")
        made.append(str(TEMPLATE))
    path = root / README
    if not path.is_file():
        path.write_text(template("README-header.md") + "\n" + BOARD_START + "\n" + render_board(Backlog())
                       + BOARD_END + "\n", encoding="utf-8")
        made.append(str(README))
    text = path.read_text(encoding="utf-8-sig")
    if BOARD_START not in text or BOARD_END not in text:
        sys.exit("taskflow: в %s нет маркеров `%s` / `%s` — добавьте их в файл" % (README, BOARD_START, BOARD_END))
    script = Path(__file__).resolve()
    if vendor:
        mine = script.read_text(encoding="utf-8")
        if not (root / VENDOR).is_file():
            made.append(str(VENDOR))
        elif (root / VENDOR).read_text(encoding="utf-8-sig") != mine:
            made.append(str(VENDOR) + " (обновлена)")
        shutil.copyfile(script, root / VENDOR)
        (root / VENDOR).chmod(0o755)
    if hooks:
        if not (root / VENDOR).is_file():
            sys.exit("taskflow: `--hooks` нужна копия скрипта в %s — выполните `init --vendor --hooks`" % VENDOR)
        (root / HOOKS).mkdir(exist_ok=True)
        hook = root / HOOKS / "pre-commit"
        if not hook.is_file():
            hook.write_text(template("pre-commit").replace("{{TF}}", VENDOR.as_posix()), encoding="utf-8")
            hook.chmod(0o755)
            made.append((HOOKS / "pre-commit").as_posix())
        if git(root, "rev-parse", "--git-dir") is None:
            print("taskflow: не Git-репозиторий — подключите хук сами: git config core.hooksPath %s" % HOOKS)
        elif git(root, "config", "--get", "core.hooksPath") != HOOKS.as_posix():
            git(root, "config", "core.hooksPath", HOOKS.as_posix())
            print("taskflow: core.hooksPath = %s" % HOOKS)
    print("taskflow: создано %s" % ", ".join(sorted(made)) if made else "taskflow: docs/backlog/ уже есть")
    return 0


def cmd_new(root, args):
    cards = load_cards(root)
    prefix = args.prefix.upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]*", prefix):
        sys.exit("taskflow: префикс `%s` не `[A-Z][A-Z0-9]*`" % prefix)
    if not TYPE_RE.match(args.type):
        sys.exit("taskflow: type `%s` — слово латиницей: feature, bug, chore, docs или своё" % args.type)
    title = args.title.strip()
    if not title or title.startswith("[") or "\n" in title:
        sys.exit("taskflow: title пуст, начинается с `[` или многострочный")
    deps, files = str_list(args.depends), [norm_path(p) for p in str_list(args.files)]
    unknown = [d for d in deps if d not in cards]
    if unknown:
        sys.exit("taskflow: зависимость %s не найдена — заведите её раньше (`new --prefix …`)"
                 % ", ".join("`%s`" % d for d in unknown))
    if any(any(ch in p for ch in "*?[") for p in files):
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
    path.write_text(text, encoding="utf-8")
    print("taskflow: заведена %s" % path)
    print("Дальше: заполнить разделы → `taskflow.py validate %s` → `git add %s && git commit -m 'docs(%s): add card'`"
          % (cid, path, cid))
    errs = mentions(validate_all(load_cards(root)), [cid])
    if not errs:
        return 0
    report(errs)
    if not args.strict and all(SKEL_RE.search(e) for e in errs):
        print("taskflow: скелет красный, пока не заполнены разделы (норма после `new`)")
        return 0
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:          # вывод уходит в `head`/`less` — не печатать traceback
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
