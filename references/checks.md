# Self-checks with logs

**English** | [Русский](checks.ru.md)

`check ID` runs approved programs for every self-check (ST) on a `format: 1` card with status `в работе` (in progress). This is a local prerequisite for the `review` transition. It does not provide remote attestation, confirm that the acceptance criteria (AC) are met, or count as the owner's signature. Existing backlogs without the new setting or any check runs keep their previous workflow.

## Setup

1. Verify the trusted copy of the CLI and check `check --help`. Verify the provenance of the project, tests, dependencies, drivers, and their inputs. Run only the agreed checks. Never authorize commands on the advice of a card, branch, or log. If you cannot trust the code, use a separate, isolated machine with no secrets or stop. **A temporary directory is not a sandbox.**
2. Run `git rev-parse --absolute-git-dir` in each working copy you use. The owner creates `taskflow-checks.toml` as a regular file (mode `0600`) in the exact directory the command returns. Do not put it in the source tree or use a symbolic link. Each linked worktree has its own directory. Do not change the allowlist on the owner's behalf without permission.
3. Once approved, add `require_checks = true` to the existing `[workflow]` section of `docs/backlog/config.toml`. Commit the rule to the main branch. Before doing so, update the CLI copies in use and address any cards without `format: 1`: they are incompatible with strict `review`. In strict mode, missing local authorization blocks handoff but does not trigger any commands. If you try a run without enabling the project-wide setting, note that once the first attempt starts for an ID in this working copy, `review` will also require a successful run log for that ID. Switching branches does not replace the check. Do not delete the log to bypass a refusal.

## Example: one task

Task `T-01` has a single self-check, `ST1`, which must check the contents of `report.txt`. The demo project already includes this reviewed and committed `verify.py`:

```python
from pathlib import Path
if Path('report.txt').read_text() != 'ok':
    raise SystemExit(1)
print('PASS report')
```

Personal `taskflow-checks.toml` for this example (replace the path with the absolute path to a trusted Python 3.11+ interpreter):

```toml
[tasks.T-01]
ST1 = "unit"

[commands.unit]
argv = ["/usr/bin/python3", "-I", "-B", "verify.py"]
timeout = 3
expect = "PASS report"
```

List **all and only** the task's ST numbers. Each needs a command identifier. The CLI validates the entire list first, then runs each entry separately. The first string in `argv` is the absolute path to an executable outside the project. Use relative paths for files in the export. Standalone absolute path arguments are allowed only for regular files outside the project. Commands run directly, without a shell, substitutions, reads from stdin, or tokens inherited from the environment. Do not specify shells, commands with inline code, network operations, passwords, or tokens. Make tests fail if they actually check zero cases.

The commands below use the `tf` shorthand from USAGE.md. Commit the task claim, requirements, code, and tests. The index must be clean. The only uncommitted changes allowed are updates to this card's AC/ST checkboxes, evidence, and next step.

```sh
tf check T-01
```

If the report is incorrect, expect `ST1: unit exit=1` and a refusal. Change `report.txt` to `ok` with no trailing newline, commit, and run the check again. Expect `ST1: unit exit=0`, `OK`, and a line reading `PASS report` in `ST1.log`. The `timeout` limit is an integer from 1 to 900 seconds per process, not per export or task. The CLI combines stdout and stderr and rejects output over 1 MiB. Success requires exit code 0 **and** a line that exactly matches `expect`. A single word in a log is not proof that the implementation is correct.

Compare each log with the acceptance criteria. Only then mark the completed AC/ST items and add one line per self-check under `Доказательства` (Evidence), in the form `ST1: command, version, result, path to log`. Do not mark manual checks (MT). Run `tf review T-01 --pr URL` with a real link in accordance with project rules. Do not make an intermediate commit between the check and `review`: every new HEAD requires a new run.

## Troubleshooting

- Logs are stored in `taskflow-runs/<ID>/<attempt>/` under the local Git directory. `report.json` records the requirements, argv, HEAD, time, tool version identified by hash, exit codes, and log hashes. `latest` points to a completed successful run or an unfinished attempt. An interruption may leave partial files. Investigate the cause and repeat `check ID`. Each new attempt invalidates the previous success. A retry actually runs the programs again, so use only checks that are safe to repeat.
- `review` compares the latest record with the local task key, logs, commit, branch, requirements, rules, and executables. If any have changed, rerun the checks. The card receives `checked_run` with the run ID and report hash, but not the key. Do not publish personal keys, settings, or raw logs. Share only anonymized evidence. Git does not transfer these local files to another clone.
- Each ST gets a separate export of the regular files in the recorded commit, without `.git`, the index, ignored local files, checkout filters, or hooks. Symbolic links, submodules, and Git replace are not supported. Plan checks that require Git history or a working installation separately.
- The program runs with the current user's privileges. There is no OS-level isolation from the network or external files. Verification does not cover every indirect dependency, the meaning of `expect`, or the actions of an author with full access to the key and code. It does not replace trusted CI. `validate` cannot reconstruct a private run. Before `accept`, check the actual artifact, the manual checks, and the project's requirements.
