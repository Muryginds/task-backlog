---
id: {{id}}
title: {{title}}
status: черновик
format: 1
type: {{type}}
priority: {{priority}}
created: {{created}}
depends_on: [{{depends}}]
files: [{{files}}]
owner: —
branch: —
pr: —
closed: —
---

# {{id}} · {{title}}

Template: **English** | [Русский](https://github.com/Muryginds/task-backlog/blob/main/templates/card.ru.md)

<details>
<summary>Card fields in English</summary>

The CLI reads the Russian headings and status values literally. Keep them unchanged and write your answers in any language. New cards start as `черновик` (draft).

| Field | What to write |
| --- | --- |
| Цель · Goal | What should change and why? |
| Контекст · Context | What exists already? Which decisions matter? |
| Границы · Scope | What can change, and what must stay untouched? |
| Критерии приёмки · Acceptance criteria | How will someone know the result is correct? |
| Самопроверки · Self-checks | How will you test each criterion? |
| Проверки оператором · Manual checks | What does the owner need to verify? |
| План · Plan | What are the steps? |
| Риски и откат · Risks and rollback | What could go wrong, and how can you recover? |
| Следующий шаг · Next step | Who should do what next? |
| Доказательства · Evidence | What actually ran, and where are the results? |
| Заметки · Notes | Which questions or decisions are still relevant? |

</details>

## Цель

<!-- Goal: describe one observable change for the user, player, or project and why it matters. If it won't fit in one PR, split it into cards with dependencies. -->

—

## Контекст

<!-- Context: existing behavior, constraints, links to code and documents, and the owner's decisions. -->

—

## Границы

<!-- Scope: what's included, excluded, or off limits. Paths in files are relative to the repository root. -->

—

## Критерии приёмки

<!-- Acceptance criteria: each must allow an outside observer to answer yes or no. Derive criteria from the requirement, not the planned implementation. Mark [x] only after verification. -->

- [ ] AC1 —
- [ ] AC2 —

## Самопроверки

<!-- Self-checks: ST1 — [AC1, AC2] command → expected output (exit code, string, number). Use TDD for code (RED → GREEN). State the property and boundaries for each algorithm. Check for invariant-check. If installed, use it alongside regular tests; otherwise use project tools. Record the method, version, coverage, and outcome in the evidence. Never check off a failing test. -->

- [ ] ST1 —
- [ ] ST2 —

## Проверки оператором

<!-- Manual checks: MT1 — [AC1] action → observable outcome. Only checks the implementer cannot do: live acceptance, installation, device, in-game appearance, publication. If none are needed, use only `- Не требуются: reason` with a real reason. After explicit confirmation of each item, run accept with its number and the operator's name. -->

- [ ] MT1 —

## План

<!-- Plan: list the steps. Use TDD for code. -->

1.

## Риски и откат

<!-- Risks and rollback: for risky changes, explain what could break, how to roll back, and how to verify recovery. -->

—

## Следующий шаг

<!-- Next step: a specific command or question, who acts, and what is pending. Update before review. -->

—

## Доказательства

<!-- Evidence: one line per ST, `ST1: command, version, exit code, observation, log`. Never invent results. -->

—

## Заметки

<!-- Notes: open questions and decisions. Use cancel to record why a task was cancelled (отменена). -->

—
