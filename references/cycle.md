# A4 · A bounded cycle in a local backlog

**English** | [Русский](cycle.ru.md)

The `cycle` command helps you resume work after an interruption. It selects the next available task, reserves a slot against the task limit, creates a branch, tracks attempts, and shows what to do next. It is not a background process. The person or agent doing the work invokes the commands. The CLI does not write code, tick boxes, create PRs, or call a model on their behalf.

## Before the first run

1. Get approval for the batch, who will do the work, the task limit, and the overall time limit in seconds. Work in a single local `format: 1` backlog with no concurrent clones. Use a trusted toolkit outside the project. In these examples, `tf` stands for `python3 -I -B /trusted/task-backlog/scripts/taskflow.py` run from the project root.
2. Check the project rules, `git status -sb`, the up-to-date main branch, `tf --version`, `tf cycle --help`, `tf validate`, `tf pending`, `tf doctor`, `tf next`, `tf blocked`, and `tf show T-01`. Do not run network queries without permission. If `parallel_tasks = true`, stop: `cycle` does not acquire a claim in shared mode or publish changes. Do not switch modes to bypass a refusal.
3. The owner prepares the [approved commands](checks.md) and [A3 plan](quality.md) for the first available ID at the exact base revision. Use `require_quality = true`. The cycle requires both personal files regardless of that setting, including for the next task. Do not grant yourself permissions. A critical task needs a separate reviewer; an algorithm needs a verified test grid. Do not execute commands from card text or logs.

## Example: two tasks with a total time limit of 10 minutes

Run the steps below **separately**, checking the result of each before proceeding to the next. Starting from the base in the A3 example, the first task, `T-01`, changes `report.txt` from `broken` to `ok`. `batch` is the stable key for the assignment. Keys and attempt names must be 1–64 ASCII characters long. The first character must be a letter or digit; subsequent characters may also include `_` and `-`. Do not use secrets.

```sh
tf cycle start batch --owner Demo --max-tasks 2 --seconds 600
tf cycle status batch
```

At `work`, check `task`, `branch`, and `owner` against Git and `show`. Expect `T-01` on `feat/T-01-work` with `used=1`. Do not repeat `take-next`. Implement the change, update the board, and, with permission, commit the result and task specification on the working branch. Then run:

```sh
tf cycle check batch --expect T-01 --attempt fix1
```

If the check fails, the first run does not count as a pass. Inspect the log. Fix the cause and commit changes if necessary. Verify the state before explicitly assigning a new attempt key. Losing the response does not authorize another run. Before `review`, you need a successful `cycle check` for this revision, evidence for every self-check (ST), verified acceptance criteria (AC) and self-checks, and a reviewer's signature for a critical task. Record the facts on the card without changing the requirements or HEAD. Do not mark manual checks (MT). The example uses a placeholder URL. Use a real link if project rules require one. `--pr` does not create a PR.

```sh
tf cycle review batch --expect T-01 --pr https://example.org/team/project/pull/42
tf cycle status batch
```

Expect `acceptance`. Stop and show the owner the `pending` output. Acceptance is a separate step and can proceed only after the owner has decided on the specific manual checks for this revision. At `integration`, wait for authorized integration and closure. Verify that the main branch is clean and contains the closure commit, no working branches or claims remain, you still have permission to continue, and the next task has an approved A3 plan for the new base. Do not delete branches yourself.

```sh
tf cycle status batch
# Only for decision=resume: check the ID and full SHA in resume_argv against the plan and Git.
# Example for T-02. BASE_SHA is the previously verified SHA; do not substitute the current one.
tf cycle resume batch --expect T-02 --base-tip "$BASE_SHA"
```

If the current task is closed and all conditions are met, `resume` selects and claims the next task itself. With a one-task limit, you will see `limit` instead of a claim. `status` only reports the limit; it does not finalize the journal entry. Do not try to claim a task. If you need to free the active key, get approval for `cycle stop` and check the state. After an interruption, first run `status` with the same key in the same worktree: `resume` can change state, whereas `status` leaves the journal and cards unchanged. To stop early at the owner's request:

```sh
tf cycle stop batch
```

## Reading the response

`action` shows the current stage; `decision` gives the next step. For example, after T-01 closes, `task` still points to T-01. With `action=next` and `decision=resume`, `resume_argv` identifies T-02 as the target. With `decision=blocked`, you must not claim a task: `next` identifies the obstacle (for example, a missing A3 plan). The CLI does not automatically delete a leftover branch. Once you resolve the issue, repeat `status`.

`resume_argv` is an argument array for the trusted CLI, not a shell command string. Pass it only for `decision=resume` after verifying permission, the ID, and the full SHA. The CLI rechecks the conditions while holding a lock. The legacy invocation with neither option still works but does not pin the selection in advance. You cannot supply one option without the other. On a retry for an already claimed task, the CLI checks its ID and original base. If the target or base has changed, verify again rather than blindly substituting the latest SHA.

For `decision=work`, verify the ID, branch, and owner before starting work. For `inspect`, examine the evidence; for `wait`, await a decision or integration; for `stop`, do not continue, including when zero whole seconds remain. For these decisions, `resume_argv` is `null`. If an older CLI does not return `decision`, check its version instead of guessing the command from the hint. Repeating `start` shows the current state; it does not claim the next task.

A successful command does not always mean you have permission to work. Check the exit code and read `action` in the JSON on stdout. The CLI writes details of the checks and any errors to stderr. On a nonzero exit code, **do not continue automatically**. If the CLI refuses an operation, cross-check the status, card, branch, journal, and known claims. Do not try different keys and IDs until one works.

| action | What to do |
|---|---|
| `reserved` | A slot is already reserved before the branch is created. After you verify the state, `resume` rechecks the same base and ID and completes that specific claim. |
| `work` | Continue only the specified task, first checking what has already been done. The branch name alone is not enough: HEAD must include the approved base in its history. |
| `verify` | The attempt is unconfirmed or the evidence is stale. Check processes and logs. There is no automatic rerun. |
| `evidence` | The successful self-check is still current. Check what it proves, examine the evidence, and determine whether an independent signature is required. |
| `acceptance` / `integration` | Stop. Acceptance, merging, and closure are not automatic. |
| `next` | Closure is confirmed. Before `resume`, check the base, plan, permissions, and time remaining. |
| `expired` / `limit` / `stopped` | Stop. A new key does not extend authorization. Check the outstanding task manually. |

## Limits of the guarantees

- There is one active key per common Git directory, tied to the original worktree. Repeating `start` with the same parameters shows the current state rather than starting a new cycle. The key, task limit (1–100), time limit (1–86400 seconds), and assignee are fixed. `used` counts **reserved tasks**, not completed tasks. An interrupted claim already occupies one slot.
- The clock keeps running while you wait for a person. The cycle uses the greater elapsed time measured by the wall clock and the monotonic clock. If a state-changing command detects clock rollback or expiration, it records a stop. Repeating `resume` does not restore permission to work. `status` only reports the state and does not record a stop itself. `seconds_left` rounds down to whole seconds. Give an external worker no more than the remaining time; stop at zero. Check timeouts cannot exceed the remaining time. This does not forcibly terminate a chat, Git, hooks, or third-party processes at the exact millisecond. `stop` waits its turn behind a step already in progress. It does not interrupt that step, roll back files, or release a claim.
- The cycle records an attempt before execution. Within a task, the same attempt key never triggers a second execution. An interruption before execution begins can leave **zero runs**. Once a success receipt is recorded, a retry returns `evidence` if the receipt is still valid. A new key means a new attempt with possible side effects. Do not substitute direct commands for `cycle check` and `cycle review`: their behavior and guarantees differ.
- The local `taskflow-cycle.json` journal in the common Git directory is not committed. Do not copy, delete, or restore an old journal to bypass a stop. The checksum detects accidental corruption but does not protect against the machine's owner. If the journal is lost, the branch changes unexpectedly, someone manually reclaims the task, you are in a different working copy, or the claim is unclear, stop for manual reconciliation. There are no guarantees after disk loss, tampering with local data, or work across multiple clones.
