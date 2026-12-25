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
created: 2026-12-25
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

DEFAULTS = dict(status="свободна", type="feature", priority="P2", deps="", files="", owner="—", branch="—", pr="—", closed="—",
                ac="- [ ] AC1 — виден результат", st="- [ ] ST1 — команда: `pytest -q` → ожидаемо: `0 failed`",
                mt="- [ ] MT1 — открыть экран → виден результат", evid="—", notes="—")
CLOSED = dict(status="закрыта", owner="ассистент", branch="feat/x", pr="https://github.com/o/r/pull/1",
              closed="2026-12-25", ac="- [x] AC1 — ок", st="- [x] ST1 — ок",
              mt="- [x] MT1 — открыть — Димон, 25.12.2026", evid="лог серии: 0 failed")


def make(root, cid, **overrides):
    """Записать карточку root/docs/backlog/cards/<cid>.md; overrides — поля frontmatter и тексты разделов."""
    values = {k: overrides.pop(k, v) for k, v in DEFAULTS.items()}
    folder = root / taskflow.CARDS
    folder.mkdir(parents=True, exist_ok=True)
    text = CARD.format(id=cid, title=overrides.pop("title", "Задача " + cid), **values)
    (folder / (cid + ".md")).write_text(text, encoding="utf-8")


def make_closed(root, cid, **overrides):
    values = dict(CLOSED)
    values.update(overrides)
    make(root, cid, **values)


def run(root, *args):
    """CLI в каталоге root → (код выхода, stdout)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = taskflow.main(list(args), root=root)
    return code, out.getvalue()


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
        self.assertTrue(taskflow.has_text("лог: 72 cards\n"))

    def test_fill_rejects_leftover_placeholder(self):
        self.assertEqual(taskflow.fill("{{a}}-{{b}}", a=1, b=2), "1-2")
        with self.assertRaises(taskflow.CardError):
            taskflow.fill("{{a}}-{{b}}", a=1)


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
        self.assertIn("taskflow: 1 cards OK", out)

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
        make(self.root, "T-01", status="на проверке", owner="а", branch="feat/T-01-x", pr="https://x/1",
             ac="- [x] AC1 — ок", st="- [x] ST1 — ок", evid="лог серии: 0 failed")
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

    def test_cancelled_requires_reason(self):
        make(self.root, "T-01", status="отменена")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: `отменена` требует причину в `## Заметки`", out)
        make(self.root, "T-01", status="отменена", notes="Дублирует A-01")
        self.assertEqual(self.validate()[0], 0)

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
        make(self.root, "T-01", owner="ассистент", pr="https://x/1", closed="2026-12-25")
        code, out = self.validate()
        self.assertEqual(code, 1)
        for key in ("owner", "pr", "closed"):
            self.assertIn("T-01: `свободна`: `%s` должен быть `—`" % key, out)
        make(self.root, "T-01", status="в работе", owner="а", branch="feat/x", closed="2026-12-25")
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
        path.write_text(path.read_text(encoding="utf-8").replace("created: 2026-12-25", "created: [2026-12-25]"),
                        encoding="utf-8")
        code, out = self.validate()
        self.assertEqual(code, 1)
        self.assertIn("T-01: title должен быть одной строкой", out)
        self.assertIn("T-01: created `['2026-12-25']` не дата YYYY-MM-DD", out)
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

    def test_next_ready_sorted_by_priority_and_blocked_reason(self):
        make(self.root, "T-01", priority="P2")
        make(self.root, "T-02", priority="P1")
        make(self.root, "T-03", deps="T-01")
        code, out = run(self.root, "next")
        self.assertEqual(code, 0)
        self.assertIn("3 cards, 2 free now, 0 in progress, 0 on review, 1 blocked", out)
        self.assertLess(out.index("T-02"), out.index("T-01"))
        self.assertIn("T-03   ждёт T-01 (свободна)", out)

    def test_board_writes_sections_and_is_idempotent(self):
        self.readme()
        make(self.root, "T-01")
        make_closed(self.root, "A-01")
        code, out = run(self.root, "board")
        self.assertEqual(code, 0, out)
        text = (self.root / taskflow.README).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Очередь\n\n" + taskflow.BOARD_START))
        for frag in ("## Свободна сейчас", "| T-01 | Задача T-01 | feature | P2 | 2026-12-25 |", "## В работе",
                     "## На проверке", "## Закрыта", "| A-01 | Задача A-01 | 2026-12-25 | https://github.com/o/r/pull/1 |",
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

    def test_escapes_pipe_in_title(self):
        self.readme()
        make(self.root, "T-01", title="A | B")
        run(self.root, "board")
        self.assertIn("| T-01 | A \\| B |", (self.root / taskflow.README).read_text(encoding="utf-8"))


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
        self.assertIn("## Жизненный цикл", text)
        self.assertIn("## Закрыта", text)
        code, out = run(self.root, "init")
        self.assertEqual((code, out.strip()), (0, "taskflow: docs/backlog/ уже есть"))
        self.assertEqual((self.root / taskflow.README).read_text(encoding="utf-8"), text)
        (self.root / taskflow.README).write_text("# Свой README без маркеров\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            run(self.root, "init")

    def test_new_uses_project_template_and_rejects_bad_title(self):
        run(self.root, "init")
        tpl = self.root / taskflow.TEMPLATE
        tpl.write_text(tpl.read_text(encoding="utf-8") + "\n## Ссылки\n\n—\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            run(self.root, "new", "--title", "[список]")
        with self.assertRaises(SystemExit):
            run(self.root, "new", "--title", "Ссылки", "--type", "Big Task")
        code, out = run(self.root, "new", "--title", "Ссылки", "--type", "infra")
        text = (self.root / taskflow.CARDS / "T-01.md").read_text(encoding="utf-8")
        self.assertIn("## Ссылки", text)
        self.assertIn("type: infra", text)
        self.assertEqual(code, 1)

    def test_empty_backlog_commands(self):
        run(self.root, "init")
        code, out = run(self.root, "validate")
        self.assertEqual((code, out.strip()), (0, "taskflow: 0 cards OK"))
        code, out = run(self.root, "next")
        self.assertEqual(code, 0)
        self.assertIn("backlog: 0 cards, 0 free now, 0 in progress, 0 on review, 0 blocked, 0 closed, "
                      "0 уточняется, 0 отменена", out)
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
        self.assertIn("0 cards OK", out.getvalue())

    def test_new_assigns_ids_by_prefix_and_validates_new_card(self):
        run(self.root, "init")
        code, out = run(self.root, "new", "--title", "Кнопка", "--prefix", "WN", "--depends", "X-01")
        self.assertEqual(code, 1)
        self.assertIn("WN-01: неизвестная зависимость `X-01`", out)
        code, out = run(self.root, "new", "--title", "Кнопка открытия", "--priority", "P1",
                        "--files", "src/a.py, tests/test_a.py")
        path = self.root / taskflow.CARDS / "T-01.md"
        self.assertTrue(path.is_file())
        # Скелет из шаблона красный, пока не заполнены AC/ST/MT
        self.assertEqual(code, 1)
        for frag in ("T-01: есть пустой критерий приёмки", "T-01: есть пустая самопроверка", "T-01: есть пустая проверка оператором"):
            self.assertIn(frag, out)
        text = path.read_text(encoding="utf-8")
        self.assertIn("status: свободна", text)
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
        self.assertTrue((self.root / taskflow.CARDS / "T-02.md").is_file())
        with self.assertRaises(SystemExit):
            run(self.root, "new", "--title", "Плохой префикс", "--prefix", "wn-1")


if __name__ == "__main__":
    unittest.main()
