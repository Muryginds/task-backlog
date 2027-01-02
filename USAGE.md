# Using task-backlog

**English** | [Русский](USAGE.ru.md)

**Card format.** The CLI, generated board, and required card headings use Russian. Keep those headings and status values unchanged. You can write task details in English. See the [field guide](templates/card.md).

A short request is enough: **“Check the backlog, claim the first available task, and get it ready for acceptance. Show me what you checked and what you need from me.”** To continue in another chat, give the repository, task ID, and branch. Only changes you commit and push reach the shared Git repository.

## 1. Set up a project

Installing the skill in Hermes is optional. You need Python 3.11+, Git 2.35+, a POSIX system (Linux/macOS), and a standard local filesystem that supports `flock`, hard links, and atomic renames. Use a trusted copy of the kit and keep `templates/` alongside `scripts/`.

Start with a clean working tree and run these commands from the **target project’s root**:

```sh
KIT=/path/to/task-backlog
git status -sb
python3 "$KIT/scripts/taskflow.py" init --dry-run --vendor
python3 "$KIT/scripts/taskflow.py" init --vendor
tf() {
  cmp "$KIT/scripts/taskflow.py" docs/backlog/taskflow.py &&
    python3 -I docs/backlog/taskflow.py "$@"
}
tf doctor
tf validate
```

`cmp` must exit with code 0. If the files differ or can’t be read, stop and inspect the copies. Matching versions, a project checksum or a successful `upgrade --dry-run` do not establish trust. The preview can succeed even when an update is needed.

The `tf` function lasts for the current shell session. If you omit `--vendor`, run `python3 "$KIT/scripts/taskflow.py"` from the project root instead. Put `--root /path/to/project` before the subcommand. Use the full kit for `init` and `upgrade`. Never enable hooks from an unverified repository.

`init` adds missing files without updating existing ones. Get the initial files, including the configuration and template, committed to the base branch under the project’s rules **before** creating any work branches. Use a PR if needed. Don’t use `git add .` if there are unrelated changes.

**Optional hooks.** Get separate approval before running `init --vendor --hooks` from the kit. It creates `.githooks/pre-commit` and `.githooks/pre-merge-commit` and sets the local `core.hooksPath` (which also affects other working trees). It won’t replace an existing set of hooks. If you already have hooks, add `python3 -I docs/backlog/taskflow.py validate --index` to both hook chains manually. Repeat the setup in each new clone. Hooks check the index, not unstaged changes. Include the script and card template in the first commit: Git doesn’t track empty directories. If an automatic merge fails, it may leave a merge in progress. Check `git status` rather than committing blindly. Use a trusted copy in CI regardless of the hook. To undo the setting, run `git config --local --unset core.hooksPath` only if it was previously unset and taskflow alone manages it now. Otherwise, restore its previous value. Don’t delete the cards.

## 2. Configure the rules

Set only the options you need in `docs/backlog/config.toml`. Unknown keys and incorrect value types cause errors.

```toml
[project]
prefix = "T"
default_priority = "P2"
base_branch = "main"

[workflow]
require_pr = true
# require_checks = true  # after configuring your personal command list

[execution]
parallel_tasks = false
```

Set the base branch explicitly if it’s neither `main` nor `master`. With `require_pr = false`, you can run `review` without a link, but acceptance and integration are still required. If a PR is mandatory, supply an `http://` or `https://` URL. The CLI doesn’t check the PR or its CI results on the server. P1 takes priority over P2 and P3. The project still governs publishing, installation, manual acceptance, and merge permissions.

## 3. Define a task

```sh
tf new --title 'Export a report' --priority P1 --files 'src/export.py,tests/test_export.py'
tf new --title 'Document report export' --type docs --depends T-01 --files 'docs/export.md'
tf show T-01
```

The IDs here and below assume an initially empty backlog with the prefix `T`. A draft appears on the board without blocking other tasks. `new --title Report --strict` also saves the draft but exits with code 1 to signal that it needs more detail. If you have a question for the owner, add it under `Заметки` (Notes) and run `tf clarify T-01`.

Only `закрыта` goes to `cards/completed/YYYY-MM/<ID>.md`, using the `closed` date. Every other status, including accepted and cancelled, belongs in `cards/planned/<ID>.md`. `new`, `close` and `reopen` handle placement. Keep `_TEMPLATE.md` in `cards/`. For legacy flat queues, run `organize --dry-run` first. With permission, run `organize` on a clean base without concurrent changes. After any move, update direct links and custom tools, stage both sides of each move, and verify `validate --index` and the board. Do not copy cards or infer dates from commits.

On a clean, fully tracked flat queue with complete Git history, use `organize --links --dry-run` then `organize --links` for simple inline Markdown links in cards. This opt-in mode derives the new paths from the original targets without changing seals. Unsupported syntax can stop migration. `close` and `reopen` may also update incoming links in other cards. Inspect the complete diff, check external references separately, and stage all affected paths together. Never substitute a shallow checkout for the history check.

The Closed section shows the ten latest closures. `close` writes `closed` and `closed_at` from one UTC instant (e.g. `2026-12-28T15:42:17Z`). Within a day, timed entries come first, newest first; ties and date-only entries use ascending ID. Do not backfill old cards. `reopen` clears both fields. Calendar dates for creation and acceptance also use UTC.

Open `docs/backlog/cards/planned/T-01.md`. Keep the Russian `##` headings and fill in the goal, context, scope and constraints, plan, risks, and next step. Replace the placeholders under `Критерии приёмки` (Acceptance criteria), `Самопроверки` (Self-checks), and `Проверки оператором` (Manual checks). For example:

```md
## Критерии приёмки
- [ ] AC1 — The CSV contains a header and rows for the selected period
- [ ] AC2 — If there is no data, the CSV contains only the header

## Самопроверки
- [ ] ST1 — [AC1, AC2] python3 -m unittest tests.test_export → both cases pass

## Проверки оператором
- [ ] MT1 — [AC1] Open the CSV in the spreadsheet application you use for work → Cyrillic text displays correctly
```

If no manual checks are required, replace the **entire** MT list with `- Не требуются: only format tests in CI`. Keep the Russian prefix `Не требуются:` (Not required) and give the reason after it. The parser ignores hints in HTML comments. Use one item per line and unique IDs. Separate each action from its expected result with `→`. Every acceptance criterion needs a check. In `files`, list files or directories relative to the repository root. Don’t use `..`, globs, leading or trailing spaces, or commas within names. A comma and any spaces after it separate paths. Don’t put square brackets in `--files`. Quotes and apostrophes inside the argument are part of the name: `--files 'docs/Plan "Pro"'`. On the card this becomes `files: [docs/Plan "Pro"]`. For older cards with quotes, check the names against Git and active claims before upgrading. Lost characters can’t be recovered automatically. In shared mode, a claim with an empty list covers the entire project. Declare the actual scope of the work, no more and no less.

```sh
tf ready T-01
tf board
tf validate
git diff --check
```

Also inspect new, untracked files. Get the cards and board into the base branch under the project’s rules. Don’t create IDs concurrently in independent clones: shared claims apply to cards that have already been published. Allocate new IDs sequentially or use distinct prefixes.

`tf validate` checks the current state. Before promoting a draft, run `tf preview ready T-01`. Before handoff, run `tf preview review T-01 --pr https://example.org/team/project/pull/42`. An open AC blocks review; an unchecked operator test alone does not. The preview does not edit or sign cards, run ST commands or contact the claims ledger. Exit 1 means a blocker or an unverified condition (`не проверено`), including required check receipts or shared claims. Exit 0 means no local blocker found, not permission to write.

To reject a changed commit, pass the full HEAD printed by the preview to `tf review T-01 --pr URL --expect-head SHA`. The real transition checks the current inputs again. The SHA pins the commit, not uncommitted edits to the card.

### Correcting command arguments

- `tf pending` and `tf resume` take no ID. Use `tf handoff ID` for the next step or `tf show ID` for the card.
- `new --title Report --files 'a.py,b.py'` lists two paths. Shell quotes keep the argument together; a comma still separates paths, even inside quotes. A literal comma in a path cannot be represented.
- For `accept`, compare `git branch --show-current` with `tf handoff ID`. Use the task worktree. Check `tf pending` and list only explicitly confirmed, outstanding MTs once each. Example: `tf accept T-01 MT1 --by 'QA-1'`. Replace the example with the actual operator. Use one printable line with a letter or digit, no comma or em dash. The CLI adds the date. Omit MT numbers when none are required.
- For `validate --base`, first set `BASE_REF` to the agreed reference. Run `git rev-parse --verify --end-of-options "${BASE_REF}^{commit}"`. If successful, verify the full output against the intended base and assign it to `SHA`. Run `git merge-base --is-ancestor "$SHA" HEAD`. Only after exit 0 and with clean cards and configuration, run `tf validate --base "$SHA"`. Neither a branch name nor an abbreviated hash is a substitute.

## 4. Do the work and hand it off

Choose one route from the current base configuration. Never switch routes after a refusal.

- **Stop:** If the copy is stale, the mode is unknown or both flags are true, verify the base before claiming.
- **Series:** With `review_series = true`, even for one task, run `series status`. Only on `decision=take` use `series take` with the verified target, snapshot and PR heads; otherwise stop. No manual selection or batch start.
- **Shared claim:** With `parallel_tasks = true`, get permission to write the claim and append `--owner NAME --publish` to either ordinary selection command. No local batches.
- **Local:** With both flags `false`, use `take-next --expect ID` on a clean current base or `take ID` on a separate branch for an agreed manual choice. Only for an approved batch with time and task limits use `cycle start` instead.
- **Separate approval for each action:** `push`, `accept`, `close`, `unreserve`, `merge`. None implies another.

**Stop at PRs, not merges:** Opt into a [review series](references/series.md) by agreement for one contributor. After verifying each PR, the agent repeats the status check before starting the next independent task from the same base. `tf series report` works offline even when the mode is disabled. If no task is available, the agent groups the questions and lists dependencies that would remain after PR closure.

For an approved local batch **through closure** with both a task limit and a time limit, use a [resumable cycle](references/cycle.md) instead of separate commands to claim, check, and hand off tasks. Run `tf cycle resume --help` first. Use `start` only once to begin the batch. After closing a task or recovering from an interruption, run `tf cycle status batch` with the original key. If `decision=resume`, verify permissions, the goal, and the base branch, then follow `resume_argv` rather than running `start` again. The cycle doesn’t run in the background, sign off on checks, or publish the result.

If `workflow.require_quality` is enabled or your Git directory contains a personal `taskflow-quality.toml`, follow the [A3 instructions](references/quality.md). This mode includes A2, a check of the diff against the agreed task definition, mandatory regression tests with control failures, a separate test grid for algorithms, and independent sign-off for P1 and critical tasks.

**Manual example: ordinary local mode only.** For shared claims see §6.

```sh
tf resume
tf blocked
tf next
git switch -c feat/T-01-export main
tf take T-01 --owner 'Developer A'
tf handoff T-01
```

This example assumes your local `main` is up to date. Don’t switch branches with someone else’s changes in the working tree. In local mode, work on **one task at a time**: other branches don’t provide a shared lock. If you’re unsure whether a task is taken, check with the owner. `--branch` is no substitute for being on the right branch. For shared mode, see §6.

After `take`, run `tf board` and commit the claim and board together. Reproduce the problem, check edge cases, implement the change, and run the checks. If `require_checks = true` or checks for this ID have already started in this working tree, commit the result and run `tf check T-01` as described in the [instructions and example](references/checks.md). Read the latest logs. Check off the acceptance criteria you’ve met and the self-checks that passed. Under `Доказательства` (Evidence), record verifiable facts for each ST: the command, version, expected and actual behavior, and a link to the log or artifact. Keep secrets out of the card. Commit the implementation changes **before** `review`. Check the diff against `files`. Specify a concrete action under `Следующий шаг` (Next step).

```sh
tf review T-01 --pr https://example.org/team/project/pull/42
tf pending
```

Replace the example URL with the actual PR link. Don’t edit the card manually after `review`. The command ties the requirements and evidence to the Git contents of the declared paths, not to a build name. It excludes `docs/backlog/cards/` and `docs/backlog/README.md`; don’t list them as deliverables. Check external dependencies, whether the tests actually ran, and the installed version separately. If the result changes, run `tf reopen T-01 --reason 'Build changed'` and repeat the checks. Previous confirmations stay in the history, not in the current checkboxes.

To hand off the task to someone else, commit the up-to-date card and board. Share the branch name and the output of `git rev-parse HEAD`, and say whether others can access that commit. In the correct working tree and branch, the next person starts with `git status -sb`, `tf resume`, `tf handoff T-01`, and `tf history T-01`. `resume` shows active work in the current working tree; it doesn’t gather cards from all branches. To reassign the task, get approval for `release` followed by another `take`. Don’t edit `owner` manually.

### Start one task automatically (outside a series or batch)

In a trusted repository, start on the up-to-date base branch with a clean working tree. Instead of running `git switch` and `take` manually, use:

```sh
tf next
tf show T-01
tf take-next --expect T-01 --owner 'Developer A'
```

In this example, T-01 is the first available task. If another task moves ahead of it, `--expect T-01` stops the command before it switches branches. Without `--expect`, the command picks the first available task at startup, ordered by priority, then date, then ID. The card must specify `files`. If the first task is incomplete, clarify it rather than skipping to the next one. If your project uses a different branch naming convention, follow the manual procedure in §4 instead of renaming the branch after claiming the task.

On success, the exit code is 0, `git status -sb` shows the new branch `feat/T-01-work` and the modified card, and `tf show T-01` confirms the owner. Run `tf handoff T-01`, then continue with the steps in §4. The command doesn’t commit code, run application tests, confirm acceptance, or merge branches.

In local mode the command doesn’t contact the server. It checks the local `origin/<base>` reference if present but doesn’t update it. Verify separately that it’s current. The cards and configuration must match HEAD byte for byte, including line endings. Shared mode (§6) requires a configured Git author identity, permission to publish the claim, and an explicit `--publish`. Use a separate working tree for each person. As with a regular Git branch switch, the command may trigger local project hooks.

A nonzero exit code doesn’t mean nothing happened. A branch may remain after a switch, or a claim may remain after a write to `origin`. **Don’t start another claim.** Check `git status -sb`, `tf blocked`, `tf show T-01`, the original branch, the owner, and the claim cycle. Once you’ve confirmed an interruption, recover that exact ID with `take` from the original working tree (§6). Don’t automatically delete the branch or remove the claim. If the card is still available on `main`, check the work branch too.

The [board header](templates/README-header.md) sets out the rules for batches. The command automates only the start of a task. The person doing the work is responsible for the remaining checks. Updating the CLI copy doesn’t replace the rules on an existing board.

## 5. Accept and close a task

Once the owner explicitly confirms MT1 for the version that was checked, run:

```sh
tf accept T-01 MT1 --by 'Operator'
tf pending
tf board
```

You can list several confirmed MT IDs. If there are no manual checks, run `tf accept T-01 --by 'Operator'` after the owner’s decision. The command records the response; it doesn’t verify anyone’s identity. Partial confirmation leaves the status at `на проверке` (under review). An accepted task isn’t closed yet.

1. Review the diff, stage only the intended files, run `tf validate --index`, and commit the card and board. After an authorized push, check that the PR head SHA matches the **latest** commit. Check CI. Merging requires separate permission.
2. Update the local base branch. Verify the accepted card and the files you checked on that branch. If anything differs, don’t overwrite `revision` or `seal`. Find the cause and send the task back for review if needed.
3. Run `tf close T-01` on the up-to-date base branch or on a separate closure branch created from it. Run `tf board`, commit the closure, and get it into the base branch under the project’s rules. A protected branch requires a separate PR. Others can’t see a closure that exists only locally.
4. On the updated base branch, run `tf show T-01`, `tf validate`, and `tf next`. In shared mode, remove the claim separately. Delete the branch only with permission and in accordance with the project’s rules.

**Check the merge in CI.** From a clean working tree at the resulting merge commit with full history, run `python3 -I "$KIT/scripts/taskflow.py" validate --base "$BASE_SHA"`. `KIT` must point to a trusted kit outside the branch under test. `BASE_SHA` is the full SHA supplied by CI for the current tip of the target branch before the merge. The base must be an ancestor of the candidate. If the base changes, rebuild and recheck the merge result. Don’t substitute `HEAD` for the base. The command checks new and substantively changed closures against the candidate tree. Changes to HTML comments alone don’t count as a new closure if the requirements and checkboxes are unchanged. It also rejects a candidate that changes the declared files of a card in review or accepted without `reopen`. Drift already present in the base does not block an unrelated PR. For earlier closures, the check uses the result at the time of integration, not subsequent code changes. Plain `validate` checks a closure when it first appears in first-parent history. It doesn’t replace validation with an explicit base. Local hooks don’t run on the server or during a fast-forward.

## 6. Work with multiple contributors

Use shared mode only with trusted clones. You need one `origin` with the same fetch and push URL, a common base branch, and permission to use the dedicated `taskflow-reservations` branch. Protect that branch against deletion, force-pushes, and unrelated changes. Exclude it from deployments. Set `parallel_tasks = true` on the base branch and update **all** clones. Don’t mix modes. Claim metadata (name, branch, paths, and random IDs for the working tree and claim cycle) stays in Git history. `cycle` ties the card to a specific claim. Never transfer it manually. A branch with an active claim can’t take a second task, even if the paths don’t overlap. Pick the next task from the up-to-date base branch in a separate working tree.

- `next`, `blocked`, `doctor`, `resume`, `handoff`, and `board` may read from `origin`. An unreachable server doesn’t mean the task is available. You can run `validate` locally.
- Create a unique branch from the up-to-date base branch. Run `tf take T-01 --publish` only with permission to write the claim. This pushes a bookkeeping commit, not project code. The claim checks the ID, branch, and nested paths. Concurrent writes may require you to rerun `blocked` and `take`. Don’t start work until the claim succeeds. Don’t change the scope after claiming a task. Release it and revise the task definition first.
- After a timeout or an interruption following a write, check `blocked` and `show`. If the shared claim was recorded but the card is still available, repeat the same `take` (for example, `tf take T-01 --owner Demo --publish`) only if the original working tree, marker, branch, owner, UUID, base, and scope all match and permission still holds. Even if `take-next` was interrupted, don’t repeat it: it starts selection from the base branch. `cycle resume` is for local batches only. Verify the status `в работе` (in progress), the owner, the branch, and the original UUID. If only the priority changed, update the branch and retry the claim. The UUID will stay the same. If the scope changed, don’t extend the old claim. Verify that work hasn’t started and the card is available both on the original branch and on `origin`. Only with separate permission, abort the interrupted claim with `tf unreserve T-01 --publish --abort-cycle "$CYCLE"`, where `CYCLE` is the UUID from `blocked`. Check `blocked` again. Aborting requires the original local record of intent in this working tree’s Git directory. If that record is lost or the failure occurred on an older version, stop and agree on a recovery procedure with the administrator. Don’t copy the internal ID between clones. After `release`, remove the claim on the original branch or, if the release is already on the base branch, with the updated card in the same working tree. After closure or cancellation, first verify that state on `origin`, then remove the claim from the original working tree: `tf unreserve T-01 --publish`.
- Claims don’t expire automatically. If the working tree is lost, pause new claims and verify the owner, branch, and actual result. With separate approval, an administrator may remove only the orphaned entry from `claims` in `reservations.json`. Review the diff and make a normal commit on top of the current tip of the dedicated branch. Don’t reset the branch. After any error, check the actual state before retrying.

## 7. Troubleshoot and upgrade

**Upgrading to 1.1.** Save the original version and local changes. Check all working trees. If CI compares the script against the base branch or verifies its hash, get separate approval to replace the trusted version. Don’t disable the check. After `upgrade`, check `--version`, `doctor`, `validate`, and the board under the project’s rules. To roll back, restore the previous `taskflow.py` and `.taskflow.sha256` together from the same copy without rolling back the cards.

For tasks with [checks from your personal command list](references/checks.md), a change to the CLI hash invalidates the previous report. Rerun the approved checks before `review`. Don’t reuse results from an earlier run even if only the version number changed. For [algorithm checks](references/quality.md), use the full kit with `check_grid.py`, not just the vendored script.

- `tf release T-01 --reason 'Handoff'` releases an active task. `tf cancel T-01 --reason 'Duplicate'` cancels a task. Agree on replacement dependencies first. If other work already relies on a closed task, open a new regression task. Don’t rewrite history.
- Use `tf doctor` for diagnostics and `tf validate T-01` to check a single task. Validate the entire backlog before handoff. `board` updates only the block between the markers in `docs/backlog/README.md`. To resolve a conflict, compare the cards rather than the two versions of the generated table. Empty `pending` output means there are no pending items on this branch.
- From the kit, run `python3 "$KIT/scripts/taskflow.py" upgrade --dry-run`, then `upgrade` without the flag. Only an unmodified project copy with a checksum can be upgraded. After an interruption, compare the script and `.taskflow.sha256` against a trusted source. Update the template, rules, and hooks separately after reviewing the diff. To enable the merge check after upgrading the script, rerun the approved `init --vendor --hooks` from the kit, then run `doctor`.
- **Upgrading from 0.2:** Save a clean rollback point and work on a separate branch. The upgrade won’t automatically replace an old script without a checksum. Compare and preserve your custom changes. In a clean temporary working tree, generate the 1.0 project files with `init --vendor`. Transfer the approved script and matching checksum along with `config.toml`, then update the board header, template, and hook manually. Don’t overwrite cards. The old status `свободна` (available) is still recognized. The new `format: 1` requires cross-references between checks and acceptance criteria. Explicitly set old empty stubs to `черновик` (draft). Use `reopen` to return unfinished reviews to active work, fill in the missing references, and repeat the checks. Run `doctor`, `validate`, `board`, and a test cycle before accepting the changes.

## 8. Resume and migrate safely

For repeatable imports, use `tf new --key report:daily:csv --title 'Daily report' --files 'out/daily.csv'`. The key is saved with the card. Repeating the command with the same prefix, type, priority, title, files, and dependencies returns the existing ID. If anything differs, inspect the card rather than inventing a new key. The lock protects one working tree, not independent clones. For older entries without a key, first compare the intended outcomes. See [migration checks](references/migration.md) for details.

On `format: 1` cards, an empty `files` list is valid for a draft but not for `ready`, starting work, or `review`. In Bash, if a variable must be set but may contain an empty string, use `${FILES?}` rather than `${FILES:?}`. Omitting `--files` also saves a draft. Don’t substitute a dummy path for an empty one. Compatibility rules differ for the older format.

Before `review`, add a separate line under `Доказательства` (Evidence) for each self-check, for example `ST1: checked build abc, command …, exit code 0, log …`. The link must point to the actual result. The CLI checks the IDs and the presence of evidence, not whether the text is true. It doesn’t run commands from the card. Each declared path must point to a file or a directory with contents in HEAD. For an intentional deletion, include the path in both `files` and `deleted: [old/report.csv]`. It must exist on the base branch and be absent from HEAD. This doesn’t prove the result meets the task requirements.

Before claiming a task, update the work branch from the agreed base branch. If you find `assume-unchanged` or `skip-worktree` flags, inspect the index rather than clearing the flags automatically. After a failure, check `show`, `blocked`, the work branch, and the claim cycle. If the card already records the claim, don’t claim it again. When a completed claim is removed normally, `unreserve` deletes only the matching marker for that cycle. It leaves any other marker in place.

## 9. Test the skill itself

The full suite needs `/usr/bin/ssh-keygen` with `-Y sign` and `-Y verify`. It checks version consistency in both languages and exercises `init`, `new`, `ready`, `validate` and `board` in a temporary Git repository.

From the kit root, run:

```sh
python3 scripts/taskflow.py --version
python3 -m unittest discover -s scripts
python3 scripts/check_invariants.py
```

The tests create temporary Git repositories, including a local bare repository that acts as a server. They don’t require GitHub access.

In project CI, check the **proposed merge result** in a clean clone with full history: `python3 -I "$KIT/scripts/taskflow.py" validate --base "$BASE_SHA"`. Use a trusted kit and the full SHA of the current target branch tip, not the candidate SHA. If the base changes, rebuild the merge result and repeat the check. The command doesn’t run application tests or verify the reviewer’s identity.

[Backlog workflow rules](templates/README-header.md)
