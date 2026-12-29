# task-backlog · Development queue

Use a trusted external release for transitions, not a CLI under development. The first milestone is **TB-08** (baseline), then **TB-01** (routing). Implementation changes require a PR. This queue tracks development of the toolkit, not tasks in projects that use it.

Only `закрыта` goes to `cards/completed/YYYY-MM/<ID>.md`, using the `closed` date. Every other status, including accepted and cancelled, belongs in `cards/planned/<ID>.md`. `new`, `close` and `reopen` handle placement. Keep `_TEMPLATE.md` in `cards/`. The `board` command updates the board between the markers. A dash (`—`) or a hint in an HTML comment is not a result. In `files`, use paths relative to the Git root without globs or `..`. Settings live in `config.toml`.

## Task lifecycle

1. `new --title '…'` → **draft**. State the goal, scope, and how to verify the result. If information is missing, put a specific question in the notes and run `clarify ID`. Don’t guess critical requirements.
2. `ready ID` → **ready**. Fill in `files` before `ready`. Unknown paths are acceptable in a draft. For repeatable imports, use `new --key` with the same key and parameters. Before review, add a separate `STn: fact` line to the evidence for each self-check. For intentional deletions, list the path in both `files` and `deleted: [old/report.csv]`. Each acceptance criterion (AC) needs a self-check (ST) or manual check (MT) that references it (`[AC1]` or `[AC1, AC2]`) and specifies an action and expected result separated by `→`. Get the card into the base branch under project rules before branching for implementation.
3. `next` → `take-next --expect ID` → **in progress**. Alternatively, create a separate branch from the current base and run `take ID`. After `take` and `review`, update `board` before committing. One work branch holds one claim, even when file paths don’t overlap. Check `next` from the current base, not an occupied branch. The tool calculates blockers: a prerequisite’s closure must land on the base branch. In local mode, work sequentially without parallel clones. In shared mode, claiming a task requires `take ID --publish` and permission to write to `origin`.
4. Implement the change, test boundaries and errors, and commit the code. If `require_quality = true` or a personal A3 plan exists, check the diff against the base, regression coverage, and control failures. Algorithms require a verified `invariant-check` grid. P1 and critical tasks require independent sign-off on the current run before review. If A3 applies, `require_checks = true`, or a local check has started for this ID, run `check ID` using the approved personal list and compare every log with the AC. Stop if a program isn’t approved. Never execute ST text as code. Rerun checks if HEAD or the requirements change. Mark the AC met and ST passed, attach evidence, and update the next step. `review ID --pr URL` → **in review**. Omit the PR only if `require_pr = false`. The files under review must be committed.
5. `pending` → send only outstanding manual checks to the owner. After explicit confirmation, run `accept ID MT1 --by 'Operator'`. Confirming one item does not accept any others. With no manual checks, provide one line, `- Не требуются: reason`, keeping the Russian prefix and supplying an actual reason. Once the owner decides, use `accept ID --by 'Operator'`. The result is **accepted**, not closed.
6. Commit the card and board. With the appropriate permissions only, push the final commit, verify the PR head SHA, check CI, and merge. Update the local base branch and verify the result before `close ID` → **closed**. Deliver the closure to the base branch under project rules. Verify the base before releasing a shared claim or deleting a branch. Acceptance does not authorize publication, merging, deletion, or installation.

## Autonomous work

- **Review series.** With `review_series = true`, use only `series take` even for one task: `take`, `take-next` and starting `cycle` are disabled. One worker only. Require owner approval and `review_series = true` under `[execution]` on the base, without shared claims or an active `cycle`. Agree on the base, deadline, PR cap and publication rights. Verify each final PR head and CI, then return to the clean base. Run `series status`; only for `decision=take` use `series take` with the target, snapshot and confirmation of each open PR. Repeat without waiting for acceptance. Keep PR paths occupied and dependencies unmet until closure. The board shows this branch only. When stopped, group questions and blockers, listing manual checks separately. Never auto-accept or merge. The `cycle` rules below describe batches through closure.

- **Scope.** “Show me the backlog” does not authorize claiming a task. “Take the next one” means one task up to the agreed stage. For a local batch, agree on the task count, time limit, and stop conditions together. Check `cycle resume --help` in the trusted kit and review the A3 plan. Instead of the individual commands below, run `cycle start` once, then `cycle check` and `cycle review`. After closure or interruption, run `cycle status` with the same key. Only for `decision=resume` should you check the log, ID, SHA, and permissions and then run `cycle resume` using `resume_argv`. Repeating `start` does not claim the next task. Before working, verify `decision=work`, ID, branch, and owner. Don’t resume automatically when blocked or waiting for the owner. Without an agreed batch, do only one task. Batch approval does not authorize pushing, acceptance, or merging.
- **Start.** First check `resume`, `pending`, `doctor`, `next`, `blocked`, and `show ID`. For your own ongoing task, verify the branch, card, and last checked result. Otherwise run `take-next --expect ID` from a clean, up-to-date base branch. In shared mode, add `--publish` only with permission to publish the claim. Success requires exit code 0, branch `feat/ID-work` from the verified base, and `show ID` confirming `в работе` (in progress), the intended owner, and branch. Don’t retry selection in a loop. A refusal doesn’t authorize a manual workaround or switching to the next task.
- **Algorithms.** For each affected algorithm, even in a read-only review, check the current profile for `invariant-check`. If installed, use it in addition to the regular tests. Record the property, inputs, version, coverage, and result. If absent, use project tools to check the properties and identify the substitute. A failed launch is not a pass.
- **Development.** Before editing, map each AC to a check, expected outcome, and files. Reproduce the failure with a test, fix the cause, then rerun the test, regular suite, and invariant checks. For each check record the version, command, exit code, observations, and omissions. Compare all added, changed, and deleted files with the approved scope. An unexpected path, unavailable mandatory check, or failure blocks `review` until resolved. Never run card contents as a script.
- **Handoff.** Report self-checks, independent review, and manual acceptance separately. Don’t stand in for an unavailable reviewer. Recheck affected criteria after a version change. When stopping, give the ID, branch, SHA, uncommitted changes, claim status, verified facts, open question, and next safe action.
- **Resume.** Continue the same local batch with `cycle status` and `cycle resume` after checking closure, claims, a clean base, and permissions. Shared claims use a different procedure. If the claim is on `origin` but the card is still available, check `blocked`, `show`, Git, the original working tree, marker, branch, owner, UUID, base, scope, and permission. Recover only with `take ID --owner NAME --publish`, not `take-next`. Stop if you are in a different clone. A blocked prerequisite blocks dependent work, not independent tasks. Stop if no work is available, the owner must decide, there is a conflict or interruption, or a limit is reached. Never discard someone else’s changes, delete a branch, or blindly repeat a push.

## Reopening and handing off work

- `reopen ID --reason '…'` returns a task in review or acceptance to the person doing the work. A closed task returns to the backlog for reassignment. Previous checkmarks and evidence move into history. If dependent work has already been completed, file a separate regression task.
- `release ID --reason '…'` returns work to the backlog. Before `cancel ID --reason '…'`, agree on replacements and update dependent cards. In shared mode, release the claim separately with `unreserve ID --publish` from the original working tree.
- Before a break, record the facts, open questions, and next step. Share the branch and SHA. To resume, check `resume`, `handoff ID`, `history ID`, and Git. `validate` checks cards, not the truth of the recorded results. Update `board` before committing and run `validate --index` after `git add`. In CI, run `validate --base "$BASE_SHA"` on a clean checkout of the proposed merge result against the current base. Rerun if the base changes. Don’t remove an interrupted claim without verifying the UUID, working tree, and owner’s approval.

<!-- taskflow:board-start -->
Доска генерируется командой `board`; руками не править — править карточки.

## Свободна сейчас

| ID | Задача | Тип | Приоритет | Создана |
|---|---|---|---|---|
| — | — | — | — | — |

## В работе

| ID | Задача | Владелец | Ветка |
|---|---|---|---|
| — | — | — | — |

## На проверке

| ID | Задача | PR | Владелец |
|---|---|---|---|
| TB-02 | Проверять допуск к ready и review без изменения карточки | [#6](https://github.com/Muryginds/task-backlog/pull/6) | Hermes |

## Уточняется

| ID | Задача | Что уточнить |
|---|---|---|
| — | — | — |

## Заблокировано (свободна, ждёт зависимости)

| ID | Задача | Ждёт |
|---|---|---|
| TB-03 | Сделать ошибки accept и validate --base исправимыми с первого раза | TB-02: занят scripts/taskflow.py, TB-02: занят scripts/test_stable.py, TB-02: занят USAGE.md, TB-02: занят USAGE.ru.md |
| TB-04 | Показывать все независимые причины остановки серии PR | TB-02: занят scripts/taskflow.py |
| TB-05 | Развести режимы и синтаксис команд в EN и RU | TB-02: занят USAGE.md, TB-02: занят USAGE.ru.md |
| TB-06 | Сравнить сводку brief с реальными маршрутами двух режимов | TB-02 (на проверке), TB-04 (готова), TB-05 (готова), TB-02: занят scripts/taskflow.py, TB-02: занят USAGE.md, TB-02: занят USAGE.ru.md |
| TB-07 | Проверять результат каждого шага и не маскировать отказ последней командой | TB-05 (готова), TB-02: занят USAGE.md, TB-02: занят USAGE.ru.md |
| TB-09 | Показывать карточку без подсказок только по явному запросу | TB-02: занят scripts/taskflow.py, TB-02: занят USAGE.md, TB-02: занят USAGE.ru.md |
| TB-10 | Выбирать язык новых шаблонов без перезаписи существующей очереди | TB-05 (готова), TB-02: занят scripts/taskflow.py, TB-02: занят USAGE.md, TB-02: занят USAGE.ru.md |

## Закрыта

| ID | Задача | Закрыта | PR |
|---|---|---|---|
| TB-01 | Загрузка правил по роли и режиму без потери ограничений | 2026-12-29 18:52:33 UTC | [#5](https://github.com/Muryginds/task-backlog/pull/5) |
| TB-11 | Один запуск на ОС с раздельными проверками Python 3.11–3.14 | 2026-12-29 15:35:39 UTC | [#4](https://github.com/Muryginds/task-backlog/pull/4) |
| TB-08 | Измерять выигрыш на одинаковых задачах до изменения профиля | 2026-12-29 12:28:33 UTC | [#3](https://github.com/Muryginds/task-backlog/pull/3) |

## Отменена

| ID | Задача | Причина |
|---|---|---|
| — | — | — |

## Черновик

—

## Принята

—
<!-- taskflow:board-end -->
