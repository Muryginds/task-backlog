# task-backlog

**English** | [Русский](README.ru.md)

`task-backlog` is a Hermes Agent skill that keeps your tasks in Git. Each task has a Markdown card in `docs/backlog/cards/` with the requirements, test results, and next step. The board shows what’s ready and what needs your input.

## Pick up a task in a new chat

> Add CSV export to the report. If the selected period has no data, export just the column headers.

Hermes records both cases on the card and tests them. If you also want to check Cyrillic text in Excel on your computer, that check stays open until you confirm it.

In a new chat, point Hermes to the repository and branch and ask:

> Continue T-01. What passed, and what do I still need to check?

With a [review series](references/series.md), the agent can pick up independent tasks while earlier PRs wait for your review. For example:

> Prepare up to three PRs in one hour. After each PR, move on to the next independent task. Don’t merge anything. If the queue is blocked, give me one list of questions.

## Try it in your repository

From the project root, set `KIT` to the full path of a trusted copy of this skill. Preview the files without creating them:

```sh
KIT=/path/to/task-backlog
python3 -I "$KIT/scripts/taskflow.py" init --dry-run --vendor
```

[Set up the backlog and create your first card](USAGE.md) · [Card template](templates/card.md) · [Instructions for Hermes](SKILL.md) · [Changelog](CHANGELOG.md)

## Requirements

- Linux or macOS, Python 3.11+, Git 2.35+. Native Windows isn’t supported. WSL hasn’t been tested.
- The CLI works without Hermes. Messages, board labels, card headings, and statuses are in Russian. Write the task itself in any language.
- For [signed reviews](references/quality.md), the CLI needs `/usr/bin/ssh-keygen` with `-Y verify`. The separate [invariant-check](https://github.com/Muryginds/invariant-check) skill is optional for everyday tracking.
