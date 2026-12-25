#!/usr/bin/env python3
"""taskflow.py — очередь задач проекта в Git: карточки docs/backlog/cards/<ID>.md и доска docs/backlog/README.md.

Запуск из любого каталога проекта:  python3 <skill>/scripts/taskflow.py <команда> [--root КАТ]
  init                  создать недостающее в docs/backlog/: README.md (правила + доска), cards/_TEMPLATE.md
  new --title Т         завести карточку по cards/_TEMPLATE.md со следующим свободным ID;
                        опции: --prefix T --type feature --priority P2 --depends A,B --files p,q
  next                  что взять сейчас; заблокированные — с причиной
  validate [ID ...]     проверить карточки (по умолчанию все); при ошибках — список и exit 1
  board                 перегенерировать доску в README.md; при ошибках — exit 1 без записи
Корень проекта: --root, иначе текущий каталог, иначе `git rev-parse --show-toplevel`.
Только stdlib. Frontmatter карточки — плоский `key: value`, списки `[a, b]`. Даты в frontmatter — YYYY-MM-DD.
"""
import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

BACKLOG = Path("docs/backlog")
CARDS = BACKLOG / "cards"
README = BACKLOG / "README.md"
TEMPLATE = CARDS / "_TEMPLATE.md"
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
FIELDS_WHEN_TAKEN = ("owner", "branch")           # обязательны у взятых, пусты у невыбранных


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


def main(argv=None, root=None):
    root = Path(root) if root else find_root()
    parser = argparse.ArgumentParser(prog="taskflow", description="Очередь задач проекта в docs/backlog")
    parser.add_argument("--root", type=Path, default=None, help="корень проекта (по умолчанию текущий каталог или Git-корень)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="создать docs/backlog/")
    new = sub.add_parser("new", help="завести карточку")
    new.add_argument("--title", required=True)
    new.add_argument("--prefix", default="T")
    new.add_argument("--type", default="feature")
    new.add_argument("--priority", default="P2", choices=PRIORITIES)
    new.add_argument("--depends", default="", help="ID через запятую")
    new.add_argument("--files", default="", help="пути через запятую")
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
    return {"init": cmd_init, "next": cmd_next, "board": cmd_board}[args.cmd](root)


# ---------- разбор текста ----------

def filled(value):
    """Значение задано: не пустое и не заглушка `—`."""
    s = str(value if value is not None else "").strip()
    return bool(s) and s not in ("—", "-")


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


def has_text(text):
    """Есть содержательная строка: не пустая, не заглушка `—`, не только скобки, не пункт чек-листа."""
    for line in text.splitlines():
        s = line.strip()
        if blank(s) or re.fullmatch(r"\([^()]*\)", s) or CHECK_RE.match(line):
            continue
        return True
    return False


def first_line(text):
    """Первая содержательная строка или `—`."""
    for line in text.splitlines():
        if not blank(line):
            return line.strip()
    return "—"


def fill(template, **values):
    """Подставить `{{key}}`; оставшийся плейсхолдер — ошибка."""
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", str(value))
    if "{{" in template:
        raise CardError("в шаблоне остался незаполненный плейсхолдер `{{...}}`")
    return template


def template(name):
    """Текст шаблона из ../templates/<name>."""
    path = TEMPLATES / name
    if not path.is_file():
        sys.exit("taskflow: нет шаблона %s — навык установлен не полностью" % path)
    return path.read_text(encoding="utf-8")


def cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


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
        datetime.date.fromisoformat(meta["created"])
    except (ValueError, TypeError):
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
        for ok, line in mt:
            if not ok:
                bad("проверка оператором не подтверждена: %s" % line[:70])
            elif not RU_DATE.search(line):
                bad("у подтверждённой проверки оператором нет даты `DD.MM.YYYY` и подтвердившего: %s" % line[:70])
    if status == "отменена" and not has_text(secs.get("Заметки", "")):
        bad("`отменена` требует причину в `## Заметки`")
    return errs


def paths_overlap(a, b):
    """Один и тот же путь или один — каталог другого (`src/` и `src/a.py`)."""
    a, b = a.rstrip("/"), b.rstrip("/")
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
    active = [(cid, str_list(meta_of(cards[cid]).get("files", []))) for cid in sorted(good) if status_of(cards[cid]) in ACTIVE]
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
    free = [c for c in cards.values() if status_of(c) == "свободна"]
    now = sum(1 for c in free if ready(cards, cid_of(c)))
    return ("backlog: %d cards, %d free now, %d in progress, %d on review, %d blocked, %d closed, "
            "%d уточняется, %d отменена" % (len(cards), now, count(cards, "в работе"), count(cards, "на проверке"),
                                           len(free) - now, count(cards, "закрыта"), count(cards, "уточняется"),
                                           count(cards, "отменена")))


# ---------- команды ----------

def report(errs):
    for e in errs:
        print("ERROR " + e)
    print("taskflow: %d error(s)" % len(errs))
    return 1


def cmd_validate(root, ids):
    cards = load_cards(root)
    errs = validate_all(cards)
    errs += ["нет карточки `%s`" % i for i in ids if i not in cards]
    if ids:
        exact = [re.compile(r"(?<![\w-])" + re.escape(i) + r"(?!\d)") for i in ids]
        errs = [e for e in errs if any(p.search(e) for p in exact)]
    if errs:
        return report(errs)
    print("taskflow: %d cards OK%s" % (len(cards), " (фильтр: %s)" % ", ".join(ids) if ids else ""))
    return 0


def cmd_next(root):
    cards = load_cards(root)
    errs = validate_all(cards)
    if errs:
        return report(errs)
    print(summary(cards))
    free = sorted((c for c in cards.values() if status_of(c) == "свободна"), key=sort_key)
    now = [c for c in free if ready(cards, cid_of(c))]
    print("\nFREE NOW — свободна, зависимости закрыты:")
    for c in now:
        print("  %-6s %s  %s" % (cid_of(c), meta_of(c)["priority"], meta_of(c)["title"]))
    if not now:
        print("  —")
    print("\nIN PROGRESS:")
    active = sorted((c for c in cards.values() if status_of(c) in ACTIVE), key=sort_key)
    for c in active:
        print("  %-6s %-11s %s" % (cid_of(c), status_of(c), meta_of(c)["title"]))
    if not active:
        print("  —")
    print("\nBLOCKED — свободна, ждёт:")
    blocked = [c for c in free if not ready(cards, cid_of(c))]
    for c in blocked:
        print("  %-6s ждёт %s  %s" % (cid_of(c), ", ".join(blocked_reason(cards, cid_of(c))), meta_of(c)["title"]))
    if not blocked:
        print("  —")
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
    none = "| — | — | — | — |"
    out = ["Доска генерируется командой `board`; руками не править — править карточки.",
           "", "## Свободна сейчас", "", "| ID | Задача | Тип | Приоритет | Создана |", "|---|---|---|---|---|"]
    out += ["| %s | %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c)["type"],
                                         meta_of(c)["priority"], meta_of(c)["created"]) for c in now] or ["| — | — | — | — | — |"]
    out += ["", "## В работе", "", "| ID | Задача | Владелец | Ветка |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | `%s` |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c).get("owner", "—"),
                                       meta_of(c).get("branch", "—")) for c in by["в работе"]] or [none]
    out += ["", "## На проверке", "", "| ID | Задача | PR | Владелец |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c).get("pr", "—"),
                                      meta_of(c).get("owner", "—")) for c in by["на проверке"]] or [none]
    out += ["", "## Уточняется", "", "| ID | Задача | Что уточнить |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), cell(first_line(card_secs(c, "Заметки"))))
            for c in by["уточняется"]] or ["| — | — | — |"]
    out += ["", "## Заблокировано (свободна, ждёт зависимости)", "", "| ID | Задача | Ждёт |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), ", ".join(blocked_reason(cards, cid_of(c))))
            for c in blocked] or ["| — | — | — |"]
    out += ["", "## Закрыта", "", "| ID | Задача | Закрыта | PR |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), meta_of(c).get("closed", "—"),
                                      meta_of(c).get("pr", "—")) for c in closed] or [none]
    out += ["", "## Отменена", "", "| ID | Задача | Причина |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (cid_of(c), cell(meta_of(c)["title"]), cell(first_line(card_secs(c, "Заметки"))))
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
    return 0


def cmd_init(root):
    """Дополнить docs/backlog/ недостающим; существующее не перезаписывает."""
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
    nums = [int(m.group(1)) for cid in cards for m in [re.fullmatch(re.escape(prefix) + r"-(\d+)", str(cid))] if m]
    cid = "%s-%02d" % (prefix, max(nums, default=0) + 1)
    if cid in cards or not ID_RE.match(cid):
        sys.exit("taskflow: для префикса %s нет свободного ID до %s-99" % (prefix, prefix))
    path = root / CARDS / (cid + ".md")
    project_template = root / TEMPLATE
    text = project_template.read_text(encoding="utf-8-sig") if project_template.is_file() else template("card.md")
    path.write_text(fill(text, id=cid, title=title, type=args.type, priority=args.priority,
                         created=datetime.date.today().isoformat(), depends=", ".join(str_list(args.depends)),
                         files=", ".join(str_list(args.files))), encoding="utf-8")
    print("taskflow: заведена %s" % path)
    print("Дальше: заполнить разделы → `taskflow.py validate %s` → `git add %s && git commit -m 'docs(%s): add card'`"
          % (cid, path, cid))
    return cmd_validate(root, [cid])


if __name__ == "__main__":
    sys.exit(main())
