"""Тесты taskflow.py:  python3 -m unittest discover -s <skill>/scripts -p 'test_*.py' -v"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import taskflow  # noqa: E402

CARD = """---
id: {id}
title: {title}
status: {status}
type: {type}
priority: {priority}
created: {created}
depends_on: [{deps}]
files: [{files}]
owner: {owner}
branch: {branch}
pr: {pr}
closed: {closed}
---

# {id} · {title}

## Цель

Пользователь видит результат.

## Контекст

—

## Критерии приёмки

{ac}

## Самопроверки

{st}

## Проверки оператором

{mt}

## План

1. Шаг.

## Доказательства

{evid}

## Заметки

{notes}
"""

# Keep the whole fixture timeline in the past, including subprocess and hook tests.
DEFAULTS = dict(status="свободна", type="feature", priority="P2", created="2001-12-25", deps="", files="", owner="—",
                branch="—", pr="—", closed="—",
                ac="- [ ] AC1 — виден результат", st="- [ ] ST1 — команда: `pytest -q` → ожидаемо: `0 failed`",
                mt="- [ ] MT1 — открыть экран → виден результат", evid="—", notes="—")
CLOSED = dict(status="закрыта", owner="ассистент", branch="feat/x", pr="https://github.com/o/r/pull/1",
              closed="2001-12-25", ac="- [x] AC1 — ок", st="- [x] ST1 — ок",
              mt="- [x] MT1 — открыть — Оператор, 25.12.2001", evid="лог серии: 0 failed")
ON_REVIEW = dict(CLOSED, status="на проверке", closed="—", mt="- [ ] MT1 — открыть экран")
TAKEN = dict(status="в работе", owner="ассистент", branch="feat/x")


def make(root, cid, **overrides):
    """Записать карточку root/docs/backlog/cards/<cid>.md; overrides — поля frontmatter и тексты разделов."""
    values = {k: overrides.pop(k, v) for k, v in DEFAULTS.items()}
    folder = root / taskflow.CARDS
    if (folder / "planned").is_dir() and values["status"] != "закрыта":
        folder = folder / "planned"
    folder.mkdir(parents=True, exist_ok=True)
    text = CARD.format(id=cid, title=overrides.pop("title", "Задача " + cid), **values)
    (folder / (cid + ".md")).write_text(text, encoding="utf-8")


def make_closed(root, cid, **overrides):
    values = dict(CLOSED)
    values.update(overrides)
    make(root, cid, **values)


def make_review(root, cid, **overrides):
    values = dict(ON_REVIEW)
    values.update(overrides)
    make(root, cid, **values)


def run(root, *args):
    """CLI в каталоге root → (код выхода, stdout); SystemExit всплывает к тесту."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = taskflow.main(list(args), root=root)
    return code, out.getvalue()


def exit_code(root, *args):
    """SystemExit от CLI → его код (сообщение); без SystemExit — падение теста."""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            taskflow.main(list(args), root=root)
    except SystemExit as e:
        return str(e.code)
    raise AssertionError("ожидался SystemExit: %s" % (args,))


def git_repo(root):
    """Git-репозиторий с одним пустым коммитом на main и локальной идентичностью → функция git(...)."""
    cfg = ["git", "-C", str(root)]
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run(cfg + ["config", "user.name", "Тест"], check=True)
    subprocess.run(cfg + ["config", "user.email", "test@example.com"], check=True)
    subprocess.run(cfg + ["commit", "-q", "--allow-empty", "-m", "init"], check=True)

    def git(*args):
        return subprocess.run(cfg + list(args), check=True, capture_output=True, text=True).stdout.strip()
    return git


def rewrite(root, cid, replacements):
    """Заменить фрагменты текста карточки."""
    path = taskflow.load_cards(root)[cid]["path"]
    text = path.read_text(encoding="utf-8")
    for old, new in replacements.items():
        assert old in text, old
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


class Parse(unittest.TestCase):
    def test_frontmatter_scalars_and_lists(self):
        meta, body = taskflow.parse_frontmatter(
            "---\nid: T-01\ndepends_on: [A-01, B-02]\ntitle: Fix: игра\n---\n## Цель\nтекст\n")
        self.assertEqual(meta, {"id": "T-01", "depends_on": ["A-01", "B-02"], "title": "Fix: игра"})
        self.assertIn("## Цель", body)

    def test_frontmatter_errors(self):
        with self.assertRaises(taskflow.CardError):
            taskflow.parse_frontmatter("# нет frontmatter\n")
        with self.assertRaises(taskflow.CardError):
            taskflow.parse_frontmatter("---\nid: T-01\n")
        with self.assertRaises(taskflow.CardError):
            taskflow.parse_frontmatter("---\nid: T-01\nid: T-02\n---\n")
        with self.assertRaises(taskflow.CardError):
            taskflow.parse_frontmatter("---\nпросто строка\n---\n")

    def test_sections_checklist_and_text(self):
        secs = taskflow.sections("## Цель\nтекст\n## Доказательства\n—\n")
        self.assertEqual(secs["Доказательства"], "—")
        items = taskflow.checklist("- [ ] AC1 — одно\n- [x] AC2 — два\n- просто пункт\n")
        self.assertEqual(items, [(False, "AC1 — одно"), (True, "AC2 — два")])
        self.assertFalse(taskflow.has_text("—\n- [ ] AC1 — одно\n(скобки)\n"))
        self.assertTrue(taskflow.has_text("лог: 72 tests\n"))
        self.assertFalse(taskflow.filled("–"), "короткое тире — тоже заглушка")
        self.assertTrue(taskflow.filled("а"))

    def test_fill_rejects_unknown_placeholder_but_not_braces_in_values(self):
        self.assertEqual(taskflow.fill("{{a}}-{{b}}", a=1, b=2), "1-2")
        self.assertEqual(taskflow.fill("{{a}}", a="x {{zzz}}"), "x {{zzz}}")
        with self.assertRaises(taskflow.CardError) as cm:
            taskflow.fill("{{a}}-{{who}}", a=1)
        self.assertIn("`{{who}}`", str(cm.exception))

    def test_norm_path(self):
        self.assertEqual(taskflow.norm_path("./src//a.py/"), "src/a.py")
        self.assertEqual(taskflow.norm_path("src/"), "src")
        self.assertTrue(taskflow.paths_overlap("./src/a.py", "src//a.py"))
        self.assertFalse(taskflow.paths_overlap("src/a.py", "src/a/b.py"))


class Cards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def validate(self, *ids):
        return run(self.root, "validate", *ids)

    def readme(self, text=""):
        (self.root / taskflow.BACKLOG).mkdir(parents=True, exist_ok=True)
        (self.root / taskflow.README).write_text("# Очередь\n\n" + taskflow.BOARD_START + "\n(пусто)\n"
                                                 + taskflow.BOARD_END + "\n" + text, encoding="utf-8")

    def test_valid_minimal_card_passes(self):
        make(self.root, "T-01")
        code, out = self.validate()
        self.assertEqual(code, 0, out)
        self.assertIn("taskflow: карточек 1, ошибок 0", out)

    def test_requires_filled_ac_st_and_mt(self):
        make(self.root, "T-01", ac="- [ ] AC1 —", st="—", mt="—")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: есть пустой критерий приёмки", out)
        self.assertIn("T-01: нет самопроверок", out)
        self.assertIn("T-01: нет проверок оператором", out)

    def test_mt_not_required_with_reason(self):
        make(self.root, "T-01", mt="- Не требуются: только документация")
        self.assertEqual(self.validate()[0], 0)
        make(self.root, "T-01", mt="- Не требуются:")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("нет проверок оператором", out)

    def test_active_requires_owner_branch_and_closed_deps(self):
        make(self.root, "A-01")
        make(self.root, "T-01", status="в работе", deps="A-01")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: зависимость `A-01` не закрыта (`свободна`), а карточка уже `в работе`", out)
        self.assertIn("T-01: `в работе` требует `owner:`", out)
        self.assertIn("T-01: `в работе` требует `branch:`", out)
        make_closed(self.root, "A-01")
        make(self.root, "T-01", status="в работе", deps="A-01", owner="ассистент", branch="feat/T-01-x")
        code, out = self.validate()
        self.assertEqual(code, 0, out)

    def test_review_requires_ticks_pr_evidence(self):
        make(self.root, "T-01", status="на проверке", owner="а", branch="feat/T-01-x")
        code, out = self.validate()
        self.assertEqual(code, 1)
        for frag in ("не все критерии приёмки", "не все самопроверки", "требует `pr:`", "требует непустой `## Доказательства`"):
            self.assertIn(frag, out)
        make_review(self.root, "T-01", ac="- [x] AC1 — ок", st="- [x] ST1 — ок", evid="лог серии: 0 failed")
        self.assertEqual(self.validate()[0], 0)

    def test_closed_requires_operator_confirmation_with_date(self):
        base = dict(CLOSED, mt="- [ ] MT1 — открыть")
        make(self.root, "T-01", **base)
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: проверка оператором не подтверждена: MT1 — открыть", out)
        base["mt"] = "- [x] MT1 — открыть"
        make(self.root, "T-01", **base)
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("нет даты `DD.MM.YYYY` и подтвердившего", out)
        make_closed(self.root, "T-01")
        self.assertEqual(self.validate()[0], 0)
        base["closed"] = "—"
        make(self.root, "T-01", **base)
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: `закрыта` требует `closed:`", out)

    def test_fixture_and_acceptance_dates_with_an_earlier_clock(self):
        from unittest.mock import patch
        with patch.object(taskflow, 'today', return_value='2024-02-29'):
            make_closed(self.root, 'T-01')
            self.assertEqual(self.validate()[0], 0)
            for day, expected in [('2024-02-28', 0), ('2024-02-29', 0), ('2024-03-01', 1)]:
                with self.subTest(day=day):
                    stamp = '.'.join(reversed(day.split('-')))
                    make_closed(self.root, 'T-01', created='2024-02-28', closed=day,
                                mt=f'- [x] MT1 — экран — QA, {stamp}')
                    code, out = self.validate()
                    self.assertEqual(code, expected, out)
                    if expected:
                        self.assertIn('closed `2024-03-01` из будущего', out)
                        self.assertIn('недопустимая дата приёмки', out)

    def test_closed_date_is_real_and_not_before_created(self):
        make_closed(self.root, "T-01", closed="soon")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: closed `soon` не дата YYYY-MM-DD", out)
        make_closed(self.root, "T-01", closed="2001-01-01")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: closed `2001-01-01` раньше created `2001-12-25`", out)
        make_closed(self.root, "T-01", closed="2999-01-01")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: closed `2999-01-01` из будущего", out)
        make_closed(self.root, "T-01", created="2001-01-01", mt="- [x] MT1 — экран — QA, 01.01.2001", closed="2001-01-01")
        self.assertEqual(self.validate()[0], 0)

    def test_cancelled_requires_reason(self):
        make(self.root, "T-01", status="отменена")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: `отменена` требует причину в `## Заметки`", out)
        make(self.root, "T-01", status="отменена", notes="<!-- подсказка шаблона -->\n\n—\n")
        code, out = self.validate()
        self.assertEqual(code, 1, "комментарий шаблона — не причина")
        self.assertIn("T-01: `отменена` требует причину в `## Заметки`", out)
        make(self.root, "T-01", status="отменена", notes="<!-- подсказка -->\n\n- Отменена: Дублирует A-01\n")
        self.assertEqual(self.validate()[0], 0)

    def test_evidence_must_be_real_not_template_hint(self):
        make_review(self.root, "T-01", evid="<!-- К `на проверке`: что сделано и чем проверено -->\n\n—\n")
        code, out = self.validate()
        self.assertEqual(code, 1, "подсказка шаблона не считается доказательством")
        self.assertIn("T-01: `на проверке` требует непустой `## Доказательства`", out)
        make_review(self.root, "T-01", evid="<!-- подсказка -->\n\npytest: 12 passed\n")
        self.assertEqual(self.validate()[0], 0)

    def test_board_cancelled_shows_reason_without_prefix(self):
        (self.root / taskflow.BACKLOG).mkdir(parents=True, exist_ok=True)
        (self.root / taskflow.README).write_text("# Очередь\n\n" + taskflow.BOARD_START + "\n" + taskflow.BOARD_END + "\n",
                                                 encoding="utf-8")
        make(self.root, "T-01", status="отменена", notes="<!-- подсказка -->\n\n- Освобождена: нет времени\n- Отменена: Дубликат A-01\n")
        code, out = run(self.root, "board")
        self.assertEqual(code, 0, out)
        self.assertIn("| T-01 | Задача T-01 | Дубликат A-01 |", (self.root / taskflow.README).read_text(encoding="utf-8"))
        make(self.root, "T-01", status="отменена", notes="Вручную: не нужно")
        run(self.root, "board")
        self.assertIn("| T-01 | Задача T-01 | Вручную: не нужно |", (self.root / taskflow.README).read_text(encoding="utf-8"))

    def test_new_from_skill_template_has_comment_hints_only(self):
        code, out = run(self.root, "init")
        self.assertEqual(code, 0, out)
        code, out = run(self.root, "new", "--title", "Проверка")
        self.assertEqual(code, 0, out)
        text = (self.root / taskflow.CARDS / "planned" / "T-01.md").read_text(encoding="utf-8")
        self.assertIn("<!-- Goal: describe one observable change", text)
        self.assertIn("/templates/card.ru.md)", text)
        ru = (taskflow.TEMPLATES / "card.ru.md").read_text(encoding="utf-8")
        self.assertIn("<!-- Одно наблюдаемое изменение", ru)
        self.assertIn("/templates/card.md)", ru)
        self.assertEqual([s for s in text.splitlines() if s.startswith("## ")],
                         [s for s in ru.splitlines() if s.startswith("## ")])
        self.assertEqual(taskflow.first_line(text.split("## Заметки")[1]), "—", "подсказка не должна считаться заметкой")

    def test_id_must_match_filename_and_be_well_formed(self):
        make(self.root, "T-01")
        path = self.root / taskflow.CARDS / "T-01.md"
        path.write_text(path.read_text(encoding="utf-8").replace("id: T-01", "id: T-02"), encoding="utf-8")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-02: id `T-02` ≠ имени файла `T-01`", out)
        make(self.root, "task 1")
        code, out = self.validate()
        self.assertIn("task 1: ID `task 1` не вида", out)

    def test_cycle_and_shared_paths(self):
        make(self.root, "A-01", deps="B-01", files="src/x.py", status="в работе", owner="а", branch="feat/a")
        make(self.root, "B-01", deps="A-01", files="src/x.py", status="в работе", owner="б", branch="feat/b")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("цикл зависимостей", out)
        self.assertIn("пути `src/x.py` и `src/x.py` пересекаются у карточек в работе: A-01, B-01", out)

    def test_shared_paths_found_through_normalization_and_globs_rejected(self):
        make(self.root, "A-01", files="./src//a.py/", status="в работе", owner="а", branch="feat/a")
        make(self.root, "B-01", files="src/a.py", status="в работе", owner="б", branch="feat/b")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("пути `./src//a.py/` и `src/a.py` пересекаются у карточек в работе: A-01, B-01", out)
        make(self.root, "B-01", files="docs/", status="в работе", owner="б", branch="feat/b")
        make(self.root, "T-01", files="src/*.py")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: files: `src/*.py` — точный путь без глобов", out)

    def test_validate_filter_by_id(self):
        make(self.root, "T-01", st="—")
        make(self.root, "T-02")
        code, out = self.validate("T-02")
        self.assertEqual(code, 0, out)
        self.assertIn("(фильтр: T-02)", out)
        code, out = self.validate("T-99")
        self.assertEqual(code, 1)
        self.assertIn("нет карточки `T-99`", out)

    def test_validate_filter_matches_id_exactly(self):
        make(self.root, "T-1", st="—")
        make(self.root, "T-10", st="—")
        code, out = self.validate("T-1")
        self.assertEqual(code, 1)
        self.assertIn("T-1: нет самопроверок", out)
        self.assertNotIn("T-10", out)

    def test_duplicate_id_keeps_first_file_and_reports_second(self):
        make(self.root, "T-01")
        (self.root / taskflow.CARDS / "T-02.md").write_text(
            (self.root / taskflow.CARDS / "T-01.md").read_text(encoding="utf-8"), encoding="utf-8")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: ID уже занят файлом T-01.md", out)
        self.assertNotIn("T-02", out)

    def test_self_dependency_is_a_cycle(self):
        make(self.root, "T-01", deps="T-01")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("цикл зависимостей: T-01 → T-01", out)

    def test_cancelled_dependency_must_be_removed(self):
        make(self.root, "A-01", status="отменена", notes="Не нужно")
        make(self.root, "T-01", deps="A-01")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: зависимость `A-01` отменена — уберите её из depends_on или замените", out)

    def test_untaken_card_has_no_owner_branch_pr_closed(self):
        make(self.root, "T-01", owner="ассистент", pr="https://x/1", closed="2001-12-25")
        code, out = self.validate()
        self.assertEqual(code, 1)
        for key in ("owner", "pr", "closed"):
            self.assertIn("T-01: `свободна`: `%s` должен быть `—`" % key, out)
        make(self.root, "T-01", status="в работе", owner="а", branch="feat/x", closed="2001-12-25")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: `closed` заполнена, а статус `в работе` — верните `—`", out)

    def test_files_overlap_by_directory(self):
        make(self.root, "A-01", files="src/", status="в работе", owner="а", branch="feat/a")
        make(self.root, "B-01", files="src/b.py, docs/", status="в работе", owner="б", branch="feat/b")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("пути `src/` и `src/b.py` пересекаются у карточек в работе: A-01, B-01", out)
        make(self.root, "B-01", files="docs/, tests/", status="в работе", owner="б", branch="feat/b")
        self.assertEqual(self.validate()[0], 0)

    def test_list_values_and_bom_do_not_crash(self):
        make(self.root, "T-01", title="[a, b]")
        path = self.root / taskflow.CARDS / "T-01.md"
        path.write_text(path.read_text(encoding="utf-8").replace("created: 2001-12-25", "created: [2001-12-25]"),
                        encoding="utf-8")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: title должен быть одной строкой", out)
        self.assertIn("T-01: created `['2001-12-25']` не дата YYYY-MM-DD", out)
        make(self.root, "T-01")
        path.write_text("\ufeff" + path.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(self.validate()[0], 0)

    def test_type_is_free_lowercase_word(self):
        make(self.root, "T-01", type="infra")
        self.assertEqual(self.validate()[0], 0)
        make(self.root, "T-01", type="Big Task")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: type `Big Task` — слово латиницей", out)


class NextBoard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def readme(self, text=""):
        (self.root / taskflow.BACKLOG).mkdir(parents=True, exist_ok=True)
        (self.root / taskflow.README).write_text("# Очередь\n\n" + taskflow.BOARD_START + "\n(пусто)\n"
                                                 + taskflow.BOARD_END + "\n" + text, encoding="utf-8")

    def test_next_ready_sorted_by_priority_and_blocked_reason(self):
        make(self.root, "T-01", priority="P2")
        make(self.root, "T-02", priority="P1")
        make(self.root, "T-03", deps="T-01")
        code, out = run(self.root, "next")
        self.assertEqual(code, 0)
        self.assertIn("итог: карточек 3 · свободна сейчас 2 · в работе 0 · на проверке 0 · заблокировано 1 · закрыта 0", out)
        self.assertLess(out.index("T-02"), out.index("T-01"))
        self.assertIn("T-03   ждёт T-01 (свободна)", out)
        self.assertNotIn("У СВОБОДНЫХ КАРТОЧЕК ЕСТЬ ВЕТКИ", out)

    def test_next_and_board_warn_about_foreign_branch(self):
        git = git_repo(self.root)
        run(self.root, "init")
        make(self.root, "T-01")
        make(self.root, "T-02")
        git("branch", "feat/T-01-export")
        code, out = run(self.root, "next")
        self.assertEqual(code, 0)
        warn = out[out.index("У СВОБОДНЫХ КАРТОЧЕК ЕСТЬ ВЕТКИ"):]
        self.assertIn("T-01   feat/T-01-export", warn)
        self.assertNotIn("T-02", warn)
        code, out = run(self.root, "board")
        self.assertIn("T-01   feat/T-01-export", out)
        self.assertIn("--branch", exit_code(self.root, "take", "T-01", "--branch", "feat/T-01-mine"))
        git('switch','-q','feat/T-01-export')
        self.assertEqual(run(self.root,'take','T-01')[0],0)
        code, out = run(self.root, "next")
        self.assertNotIn("У СВОБОДНЫХ КАРТОЧЕК ЕСТЬ ВЕТКИ", out)

    def test_board_writes_sections_and_is_idempotent(self):
        self.readme()
        make(self.root, "T-01")
        make_closed(self.root, "A-01")
        code, out = run(self.root, "board")
        self.assertEqual(code, 0, out)
        text = (self.root / taskflow.README).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Очередь\n\n" + taskflow.BOARD_START))
        for frag in ("## Свободна сейчас", "| T-01 | Задача T-01 | feature | P2 | 2001-12-25 |", "## В работе",
                     "## На проверке", "## Закрыта", "| A-01 | Задача A-01 | 2001-12-25 | [#1](https://github.com/o/r/pull/1) |",
                     "## Отменена"):
            self.assertIn(frag, text)
        self.assertTrue(text.rstrip().endswith(taskflow.BOARD_END))
        run(self.root, "board")
        self.assertEqual((self.root / taskflow.README).read_text(encoding="utf-8"), text)
        make(self.root, "T-02", st="—")
        code, out = run(self.root, "board")
        self.assertEqual(code, 1)
        self.assertEqual((self.root / taskflow.README).read_text(encoding="utf-8"), text)
        (self.root / taskflow.CARDS / "T-02.md").unlink()
        (self.root / taskflow.README).write_text("нет маркеров", encoding="utf-8")
        with self.assertRaises(SystemExit):
            run(self.root, "board")

    def test_board_shows_last_ten_closed(self):
        self.readme()
        for n in range(1, 13):
            make_closed(self.root, "A-%02d" % n, created="2001-01-01", mt="- [x] MT1 — экран — QA, 01.01.2001", closed="2001-%02d-01" % n)
        code, out = run(self.root, "board")
        self.assertEqual(code, 0, out)
        text = (self.root / taskflow.README).read_text(encoding="utf-8")
        self.assertIn("Ещё 2 закрытых — файлы в `cards/`.", text)
        self.assertEqual(text.count("[#1](https://github.com/o/r/pull/1)"), 10)
        self.assertLess(text.index("| A-12 |"), text.index("| A-03 |"), "свежие закрытые — первыми")

    def test_escapes_pipe_in_title(self):
        self.readme()
        make(self.root, "T-01", title="A | B")
        run(self.root, "board")
        self.assertIn("| T-01 | A \\| B |", (self.root / taskflow.README).read_text(encoding="utf-8"))


class Transitions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def text(self, cid):
        return taskflow.load_cards(self.root)[cid]["path"].read_text(encoding="utf-8")

    def test_take_requires_closed_deps_and_sets_fields(self):
        make(self.root, "A-01")
        make(self.root, "T-01", deps="A-01")
        before = self.text("T-01")
        code, out = run(self.root, "take", "T-01", "--owner", "ассистент", "--branch", "feat/T-01-x")
        self.assertEqual(code, 1)
        self.assertIn("зависимость `A-01` не закрыта", out)
        self.assertIn("не проходит проверку для `в работе`", out)
        self.assertEqual(self.text("T-01"), before, "ошибка — файл откатан")
        make_closed(self.root, "A-01")
        code, out = run(self.root, "take", "T-01", "--owner", "ассистент", "--branch", "feat/T-01-x")
        self.assertEqual(code, 0, out)
        self.assertIn("T-01 → `в работе`  (owner ассистент, branch feat/T-01-x)", out)
        self.assertIn("git commit -m 'docs(T-01): start'", out)
        text = self.text("T-01")
        for frag in ("status: в работе\n", "owner: ассистент\n", "branch: feat/T-01-x\n", "## Цель\n\nПользователь видит результат."):
            self.assertIn(frag, text)
        self.assertEqual(run(self.root, "validate")[0], 0)

    def test_take_defaults_from_git_and_refuses_base_branch(self):
        git = git_repo(self.root)
        make(self.root, "T-01")
        self.assertIn("создайте ветку", exit_code(self.root, "take", "T-01"))
        git("checkout", "-q", "-b", "feat/T-01-y")
        code, out = run(self.root, "take", "T-01")
        self.assertEqual(code, 0, out)
        self.assertIn("owner: Тест\n", self.text("T-01"))
        self.assertIn("branch: feat/T-01-y\n", self.text("T-01"))

    def test_review_close_reopen_flow(self):
        git = git_repo(self.root)
        make(self.root, 'T-01', status='в работе', owner='а', branch='feat/T-01-demo')
        git('add','.')
        git('commit','-qm','fixture')
        git('switch','-qc','feat/T-01-demo')
        pr = 'https://github.com/o/r/pull/42'
        self.assertIn('ссылка', exit_code(self.root,'review','T-01','--pr','42'))
        self.assertEqual(run(self.root,'review','T-01','--pr',pr)[0],1)
        rewrite(self.root,'T-01',{'[ ] AC1':'[x] AC1','[ ] ST1':'[x] ST1','## Доказательства':'## Доказательства\nпроверено'})
        self.assertEqual(run(self.root,'review','T-01','--pr',pr)[0],0)
        self.assertIn('принята', exit_code(self.root,'close','T-01'))
        self.assertEqual(run(self.root,'reopen','T-01','--reason','требуются изменения')[0],0)
        self.assertIn('status: в работе', self.text('T-01'))
        self.assertIn('Возвращена в работу: требуются изменения', self.text('T-01'))
        self.assertEqual(run(self.root,'review','T-01','--pr',pr)[0],1)

    def test_release_and_cancel_clear_fields_and_keep_reason(self):
        make(self.root, "T-01")
        run(self.root, "take", "T-01", "--owner", "а", "--branch", "feat/x")
        code, out = run(self.root, "release", "T-01", "--reason", "нет времени")
        self.assertEqual(code, 0, out)
        text = self.text("T-01")
        for frag in ("status: свободна\n", "owner: —\n", "branch: —\n", "pr: —\n", "Освобождена: нет времени"):
            self.assertIn(frag, text)
        self.assertEqual(run(self.root, "validate")[0], 0)
        with self.assertRaises(SystemExit):
            run(self.root, "cancel", "T-01")
        self.assertIn("одна содержательная строка", exit_code(self.root, "cancel", "T-01", "--reason", "—"))
        code, out = run(self.root, "cancel", "T-01", "--reason", "Дублирует A-01")
        self.assertEqual(code, 0, out)
        self.assertIn("status: отменена\n", self.text("T-01"))
        self.assertIn("Освобождена: нет времени\n- Отменена: Дублирует A-01", self.text("T-01"))
        self.assertEqual(run(self.root, "validate")[0], 0)

    def test_reopen_from_closed_clears_date_and_archives_confirmation(self):
        make_closed(self.root,'T-01')
        self.assertEqual(run(self.root,'reopen','T-01','--reason','регрессия')[0],0)
        current, history = self.text('T-01').split('## История')
        for item in ('status: готова','closed: —','owner: —','branch: —','pr: —','[ ] MT1'):
            self.assertIn(item,current)
        self.assertNotIn('лог серии', current)
        self.assertIn('лог серии', history)
        self.assertIn('Оператор, 25.12.2001', history)
        self.assertNotIn('Оператор, 25.12.2001', current)
        self.assertIn('только из',exit_code(self.root,'review','T-01','--pr','https://example.org/1'))

    def test_transitions_refuse_wrong_status_or_missing_card(self):
        make(self.root, "T-01")
        self.assertIn("`close` — только из `принята`, а `T-01` сейчас `свободна`", exit_code(self.root, "close", "T-01"))
        self.assertIn("`review` — только из `в работе`", exit_code(self.root, "review", "T-01", "--pr", "https://x/1"))
        make_closed(self.root, "A-01")
        self.assertIn("`cancel` — только из", exit_code(self.root, "cancel", "A-01", "--reason", "x"))
        self.assertIn("нет карточки `T-99`", exit_code(self.root, "take", "T-99"))

    def test_transition_on_broken_card_is_refused(self):
        make(self.root, "T-01", ac="- [ ] AC1 —")
        code, out = run(self.root, "take", "T-01", "--owner", "а", "--branch", "feat/x")
        self.assertEqual(code, 1)
        self.assertIn("сначала исправьте карточку", out)
        self.assertIn("status: свободна", self.text("T-01"))


class InitNew(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_init_creates_files_and_is_idempotent(self):
        code, out = run(self.root, "init")
        self.assertEqual(code, 0, out)
        self.assertIn("создано docs/backlog/README.md, docs/backlog/cards/_TEMPLATE.md", out)
        self.assertTrue((self.root / taskflow.TEMPLATE).is_file())
        text = (self.root / taskflow.README).read_text(encoding="utf-8")
        self.assertIn(taskflow.BOARD_START, text)
        self.assertIn("## Task lifecycle", text)
        self.assertIn("/templates/README-header.ru.md)", text)
        ru = (taskflow.TEMPLATES / "README-header.ru.md").read_text(encoding="utf-8")
        self.assertIn("## Жизненный цикл", ru)
        self.assertIn("/templates/README-header.md)", ru)
        self.assertIn("## Закрыта", text)
        code, out = run(self.root, "init")
        self.assertEqual((code, out.strip()), (0, "taskflow: docs/backlog/ уже есть"))
        self.assertEqual((self.root / taskflow.README).read_text(encoding="utf-8"), text)
        (self.root / taskflow.README).write_text("# Свой README без маркеров\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            run(self.root, "init")

    def test_init_vendor_and_hooks(self):
        git = git_repo(self.root)
        self.assertIn("нужна копия скрипта", exit_code(self.root, "init", "--hooks"))
        code, out = run(self.root, "init", "--vendor", "--hooks")
        self.assertEqual(code, 0, out)
        copy = self.root / taskflow.VENDOR
        self.assertEqual(copy.read_text(encoding="utf-8"), Path(taskflow.__file__).read_text(encoding="utf-8"))
        hook = self.root / taskflow.HOOKS / "pre-commit"
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertIn("docs/backlog/taskflow.py", hook.read_text(encoding="utf-8"))
        self.assertEqual(git("config", "--get", "core.hooksPath"), ".githooks")
        code, out = run(self.root, "init", "--vendor", "--hooks")
        self.assertEqual(out.strip(), "taskflow: docs/backlog/ уже есть")
        # Хук работает: битая карточка не коммитится, целая — коммитится
        make(self.root, "T-01", st="—")
        git("add", "docs/backlog")
        bad = subprocess.run(["git", "-C", str(self.root), "commit", "-q", "-m", "bad"], capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("коммит отменён", bad.stdout + bad.stderr)
        make(self.root, "T-01")
        git("add", "docs/backlog")
        good = subprocess.run(["git", "-C", str(self.root), "commit", "-q", "-m", "good"], capture_output=True, text=True)
        self.assertEqual((good.returncode, good.stderr.strip()), (0, ""), good.stderr)

    def test_new_uses_project_template_and_rejects_bad_title(self):
        run(self.root, "init")
        tpl = self.root / taskflow.TEMPLATE
        tpl.write_text(tpl.read_text(encoding="utf-8") + "\n## Ссылки\n\n—\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            run(self.root, "new", "--title", "[список]")
        with self.assertRaises(SystemExit):
            run(self.root, "new", "--title", "Ссылки", "--type", "Big Task")
        code, out = run(self.root, "new", "--title", "Ссылки", "--type", "infra")
        text = (self.root / taskflow.CARDS / "planned" / "T-01.md").read_text(encoding="utf-8")
        self.assertIn("## Ссылки", text)
        self.assertIn("type: infra", text)
        self.assertEqual(code, 0)
        self.assertIn("Черновик", out)

    def test_new_reports_bad_template_and_unknown_dependency_without_traceback(self):
        run(self.root, "init")
        tpl = self.root / taskflow.TEMPLATE
        tpl.write_text("# Шаблон без плейсхолдеров\n", encoding="utf-8")
        self.assertIn("не даёт frontmatter", exit_code(self.root, "new", "--title", "Проверка"))
        tpl.write_text("---\nid: {{id}}\nowner: {{who}}\n---\n# {{id}}\n", encoding="utf-8")
        self.assertIn("незаполненный плейсхолдер `{{who}}`", exit_code(self.root, "new", "--title", "Проверка"))
        self.assertFalse((self.root / taskflow.CARDS / "planned" / "T-01.md").exists())
        tpl.unlink()
        run(self.root, "init")
        self.assertIn("зависимость `NOPE-01` не найдена", exit_code(self.root, "new", "--title", "Проверка", "--depends", "NOPE-01"))
        self.assertFalse((self.root / taskflow.CARDS / "planned" / "T-01.md").exists())
        self.assertIn("без глобов", exit_code(self.root, "new", "--title", "Проверка", "--files", "src/*.py"))
        code, out = run(self.root, "new", "--title", "Рефакторинг {{zzz}}")
        self.assertEqual(code, 0, out)
        self.assertIn("title: Рефакторинг {{zzz}}", (self.root / taskflow.CARDS / "planned" / "T-01.md").read_text(encoding="utf-8"))

    def test_empty_backlog_commands(self):
        run(self.root, "init")
        code, out = run(self.root, "validate")
        self.assertEqual((code, out.strip()), (0, "taskflow: карточек 0, ошибок 0"))
        code, out = run(self.root, "next")
        self.assertEqual(code, 0)
        self.assertIn("итог: карточек 0 · свободна сейчас 0 · в работе 0 · на проверке 0 · заблокировано 0 · закрыта 0 · "
                      "уточняется 0 · отменена 0", out)
        code, out = run(self.root, "board")
        self.assertEqual(code, 0)
        self.assertIn("| — | — | — | — | — |", (self.root / taskflow.README).read_text(encoding="utf-8"))

    def test_root_autodetect_from_subdirectory(self):
        run(self.root, "init")
        sub = self.root / "src" / "deep"
        sub.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        cwd = os.getcwd()
        os.chdir(sub)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = taskflow.main(["validate"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertIn("карточек 0, ошибок 0", out.getvalue())

    def test_new_assigns_ids_by_prefix_exit_zero_unless_strict(self):
        run(self.root, "init")
        code, out = run(self.root, "new", "--title", "Кнопка", "--prefix", "WN")
        self.assertEqual(code, 0, out)
        for frag in ("Черновик", "ready WN-01"):
            self.assertIn(frag, out)
        code, out = run(self.root, "new", "--title", "Кнопка открытия", "--priority", "P1",
                        "--files", "./src//a.py, tests/test_a.py/", "--strict")
        path = self.root / taskflow.CARDS / "planned" / "T-01.md"
        self.assertTrue(path.is_file())
        self.assertEqual(code, 1, "--strict: красный скелет даёт exit 1")
        text = path.read_text(encoding="utf-8")
        self.assertIn("status: черновик", text)
        self.assertIn("files: [src/a.py, tests/test_a.py]", text)
        self.assertIn("depends_on: []", text)
        self.assertIn("# T-01 · Кнопка открытия", text)
        path.write_text(text.replace("- [ ] AC1 —\n", "- [ ] AC1 — кнопка открывает панель\n")
                        .replace("- [ ] AC2 —\n", "")
                        .replace("- [ ] ST1 —\n", "- [ ] ST1 — pytest → 0 failed\n")
                        .replace("- [ ] ST2 —\n", "")
                        .replace("- [ ] MT1 —\n", "- [ ] MT1 — открыть в игре → панель видна\n"), encoding="utf-8")
        code, out = run(self.root, "validate", "T-01")
        self.assertEqual(code, 0, out)
        code, out = run(self.root, "new", "--title", "Вторая")
        self.assertTrue((self.root / taskflow.CARDS / "planned" / "T-02.md").is_file())
        with self.assertRaises(SystemExit):
            run(self.root, "new", "--title", "Плохой префикс", "--prefix", "wn-1")

    def test_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            taskflow.main(["--version"], root=self.root)
        self.assertEqual((cm.exception.code, out.getvalue().strip()), (0, "taskflow " + taskflow.__version__))


if __name__ == "__main__":
    unittest.main()