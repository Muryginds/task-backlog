# Changelog

**English** | [Русский](CHANGELOG.ru.md)

## 1.5.0 — 2026-12-28

- `organize --links` updates simple inline links in a flat Git queue without replacing review seals. Use a full clone and preview with `--dry-run`.
- Closing or reopening a linked card adjusts incoming links in other cards. Verify external links separately.

## 1.4.0 — 2026-12-28

- The Closed section shows the ten latest closures. `close` writes `closed` and `closed_at` from one UTC instant (e.g. `2026-12-28T15:42:17Z`). Within a day, timed entries come first, newest first; ties and date-only entries use ascending ID. Do not backfill old cards. `reopen` clears both fields. Calendar dates for creation and acceptance also use UTC.

## 1.3.0 — 2026-12-28

- Only `закрыта` goes to `cards/completed/YYYY-MM/<ID>.md`, using the `closed` date. Every other status, including accepted and cancelled, belongs in `cards/planned/<ID>.md`. `new`, `close` and `reopen` handle placement. Keep `_TEMPLATE.md` in `cards/`.
- For legacy flat queues, run `organize --dry-run` first. With permission, run `organize` on a clean base without concurrent changes. After any move, update direct links and custom tools, stage both sides of each move, and verify `validate --index` and the board. Do not copy cards or infer dates from commits.

## 1.2.0 — 2026-12-28

- [Review series](references/series.md): one contributor can move from a published PR to independent work on the same base. Off by default. Acceptance, merging and closure remain separate actions.
- `series report` separates occupied paths from dependencies and collects questions offline. `series status` checks branches against `origin`. `series take` verifies the snapshot, cap, deadline and contributor attestations.

## 1.1.1 — 2026-12-27

- The English and Russian guides now show how to preview setup and resume a task in a new chat. The skill separates single tasks, bounded batches and recovery.
- The guides use `cmp` to check a project copy against a trusted CLI and explain the OpenSSH requirement for signed reviews.
- GitHub Actions covers Ubuntu and macOS with Python 3.11–3.14. Tests now check version consistency, the vendored CLI workflow and date boundaries. The command timeout test no longer counts Git setup time.
- No changes to the card format or CLI behavior. The version bump changes the CLI checksum. If you upgrade a pinned copy, review the new checksum and rerun checks tied to the old executable.

## 1.1.0 — 2026-12-27

Changes since 1.0.1:

- `take-next --expect ID` claims the first available task only if its ID matches. `new --key` helps prevent duplicate cards when rerunning a migration.
- For `format: 1` cards, `review` requires separate evidence for each self-check. You can also enable [approved commands](references/checks.md) and [change and regression checks](references/quality.md).
- A [local batch](references/cycle.md) has both a time limit and a task limit. Checking its status does not claim a task. You can pin resumption to a task ID and base commit. The owner still handles manual acceptance.
- [Migration checks](references/migration.md) distinguish a board link in a list item from a sample link in a separate indented code block.

CLI behavior is unchanged from `1.1.0-dev.6`, but the tool’s hash has changed. Read the [upgrade instructions](USAGE.md#7-troubleshoot-and-upgrade) before replacing it.

## 1.1.0-dev.6

- `cycle status` and repeated calls to `start` check whether the batch can continue without claiming a task. `decision` and `resume_argv` distinguish the next action from a blocker or stop. `resume --expect ID --base-tip SHA` won’t claim a different task or proceed from a changed base. See the [example](references/cycle.md).
- Separate procedures for recovering a shared claim and resuming a local batch. Clarified acceptance parameters.

## 1.1.0-dev.5

- [A4 local cycles](references/cycle.md) enforce task and time limits, recover incomplete claims, count attempts, and stop before manual acceptance. Personal A2 and A3 plans are required.

## 1.1.0-dev.4

- Optional local mode `workflow.require_quality` checks diff scope, control failures for required regression tests, algorithm checks with `check_grid.py`, and independent sign-off for critical work. See [A3 setup and limits](references/quality.md).

## 1.1.0-dev.3

- `check ID` runs a personal list of commands for the whole task, with a clean export per self-check, time and output limits, logs, and retries after a failure.
- With `workflow.require_checks`, local `review` checks the latest run, inputs, and logs. It neither replaces manual acceptance nor executes card text. See [setup and limits](references/checks.md).

## 1.1.0-dev.2

- Startup verifies the template, base, branches, and index flags before writing. Releasing a claim clears the completed cycle’s marker.
- Added `new --key` and consistent `files` restrictions for new cards. Review requires separate evidence for each ST and result files or confirmed deletion.
- `scripts/migration.py` compares the result with an approved map, snapshots every working tree, and verifies that there is a single board. See `references/migration.md`.

## 1.1.0-dev.1

- For algorithms, including read-only reviews, the workflow requires checking whether `invariant-check` is available and using it alongside the regular tests when installed.
- `take-next [--expect ID]` selects from a clean base, creates a separate branch, rechecks, and claims one task. Shared mode requires explicit publication of the claim. A failure after switching branches calls for inspection, not automatic rollback.
- Defined the workflow, stop conditions, and handoff for a single task or bounded batch.

## 1.0.1 — 2026-12-26

- Added merge-time closure checks: `pre-merge-commit`, integration history, and `validate --base SHA` for CI. Dependencies are checked against the local base and, in shared mode, the remote base.
- `release` and `reopen` preserve wording that contains dates. Dependency checks no longer recurse. TOML parsing handles the UTF-8 BOM consistently.
- Shared claims record intent locally before publication, support recovery after a priority change, and let you abort a specific interrupted claim by UUID. The board and task selection account for branches behind the base.
- Preserved spaces in Git root paths and literal quotes in file names. Index checks use the prospective commit tree: `git add -N` cannot hide a missing cards directory. Read sections 1, 3, and 5–7 of USAGE.md before upgrading.

## 1.0.0 — 2026-12-26

- Python 3.11+, Git 2.35+. No dependencies beyond the standard library. See USAGE.md for migration from 0.2.
- Added drafts, linked AC/ST/MT items, partial confirmation, separate acceptance, and base branch verification. Reopening retains the previous cycle’s history.
- Atomic card replacement, duplicate prevention, Git index checks, and safe repeated setup.
- Project settings, diagnostics, handoff, and optional shared claims through Git.

## 0.2.0 — 2026-12-26

Commands enforce the rules when changing status.

- `take`, `review`, `reopen`, `close`, `release`, and `cancel` validate the card before and after each transition, set fields (`owner`, `branch`, `pr`, `closed`), record reasons in `Заметки` (Notes), and restore the file on failure. `reopen` also works from `закрыта` (closed).
- `next` and `board` warn about branches for available cards (`feat/<ID>-*` might indicate work started without `take`).
- `new` reports a clear error instead of a traceback for a broken template or `{{…}}` in a title. It rejects unknown `--depends` values and globs in `--files` before writing. An incomplete skeleton returns exit code 0 with a warning; use `--strict` in CI.
- `closed` must be a valid date, no earlier than `created` and no later than today.
- Paths in `files` normalize `./`, `//`, and trailing `/`. Neither `*` nor `?` is allowed.
- Any of `— – -` can represent an empty value.
- The board shows the last 10 closed tasks and a count of the rest, reads the cancellation reason from `Отменена:` (Cancelled), and shortens PR links to `[#N]`. The summary and `next` use consistent terminology.
- Added `init --vendor` (copies the script into `docs/backlog/`), `init --hooks` (a pre-commit hook running `validate`), and `--version`.
- Template hints are HTML comments. They count as neither evidence nor cancellation reasons.
- Piping to `head` or `less` no longer prints a `BrokenPipeError` traceback.

## 0.1.0 — 2026-12-25

Initial release: `init`, `new`, `validate`, `next`, `board`; cards with acceptance criteria, self-checks, and manual checks; workflow rules in the backlog README.
