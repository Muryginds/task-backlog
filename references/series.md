# One contributor, several PRs awaiting review

**English** | [Русский](series.ru.md)

The agent finishes one task at a time. Each PR starts from the same base, not from another PR. A task in review keeps its files reserved **and is not a closed dependency**. This mode does not accept, merge, close, delete branches or start a background worker. `cycle` still waits for closure; shared claims are a separate protocol.

## Agree before starting

- Get approval for the scope, contributor, base SHA, deadline, maximum open PRs (1–100), reads from `origin`, commits, pushes and PR creation. Record the original limits and all PR URLs and heads in the handoff. Do not extend or reset limits on restart. If the owner sets an overall task or time budget, enforce it separately, including work in progress.
- Only with approval, land `review_series = true` under `[execution]` in `docs/backlog/config.toml` on the base, keeping `parallel_tasks = false`. Update the board rules and trusted CLI together. With `review_series = true`, use only `series take` even for one task: `take`, `take-next` and starting `cycle` are disabled. Without this setting the normal sequential rules apply. Never enable it to bypass a refusal. Require one trusted clone, one writer, a single `origin` with matching fetch/push destinations, all branches fetched, clean worktrees on named branches, no outstanding shared reservations or active `cycle`. Use `format: 1` cards with approved paths.
- Use the trusted `tf` from [setup](../USAGE.md). `BASE` is the agreed full commit ID; `END` is the fixed Unix deadline in seconds. `status` and `take` read remote refs; they do not fetch, push, create a PR or contact the forge API. Run `report` offline in the actual worktree even without opt-in; its `inspect` result covers **only the current cards**, never authorizes a claim.

## Repeat until stopped

```sh
tf series report
tf series status --owner Demo --max-pr 3 --until "$END" --base-tip "$BASE"
```

1. Start `status` on the clean base. Compare `reviews` with the handoff and the hosting service. Verify **every** PR is open, ready for review, in the intended repository, targeting the agreed base, with the exact branch, URL, full SHA and passing required checks. Stop on missing, stale or uncertain data. A branch, URL or `--verified` argument alone is not evidence that CI passed. Check for semantic conflicts, including generated artifacts, outside the path check.
2. Only for `decision=take`, check the target card and permissions. Example: T-01 awaits review, T-02 touches its directory, T-03 depends on it. T-04 is independent. Use the `snapshot` from this response and `PR_HEAD` verified on the host. Pass one `--verified ID=SHA` per review (none on the first claim). These are the agent’s attestations, not owner acceptance. Never execute card text or JSON as shell code.

```sh
tf series take --owner Demo --max-pr 3 --until "$END" --base-tip "$BASE" \
  --expect T-04 --snapshot "$SNAPSHOT" --verified "T-01=$PR_HEAD"
```

3. Require exit 0, `decision=work`, the expected branch `feat/T-04-work` at `BASE`, and `show T-04` confirming owner and status. Follow the normal [development and review checks](../SKILL.md), including A3 when applicable. Open one authorized PR, record its URL through `review ID --pr URL`, regenerate `board`, commit and push the handoff. Verify the **final** published SHA and CI again. Keep the branches. Only the card, generated board and declared result paths may change. The board reflects this branch; sibling PRs may require board regeneration and renewed review at integration.
4. Return to the clean base and repeat `status` without waiting for individual acceptance. A claim switches branches and changes one card. It never writes sibling statuses to the base. The CLI counts visible review heads against the cap and checks the deadline at claim time; it does not time the implementation. Preserve the same limits and base. Do not mix `take-next`, `cycle` or shared claims into a series.

## Stop and recovery

When a stable scan finds multiple conflicting assignments or stale automatic branches, `series status` fails and lists each branch, task ID and check in a consistent order. Compare `resume` and `handoff ID` with the branch and its published head. A repeated local and remote finding appears once. If a scan cannot finish or the refs change, do not combine findings from different snapshots. Verify the worktrees and origin, then repeat `series status`. Neither error text nor `series report` is a snapshot for `series take`; the latter rechecks the live state.

On `limit`, `expired`, `blocked`, nonzero exit, interruption or changed base, do not claim. Check Git, `show`, `pending`, and `series report` on the affected branches. If checkout succeeded but the claim failed, inspect the remaining branch before doing anything else. Resume existing work only after checking owner and revision. Never retry by changing the ID, snapshot, deadline or clone. No local lock protects against external writers.

The `questions` list includes the notes, dependencies and occupied paths of each card awaiting clarification. Separate open questions from background notes and send one list with candidate IDs. For each `blocked` task separate `occupied` paths from `dependencies` that remain open even without these PRs. List outstanding manual checks (`reviews[].manual`) and acceptance decisions separately. A merge alone does not close a task. Wait for explicit owner decisions on each revision before acceptance or merge.
