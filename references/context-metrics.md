# Measuring a change to instructions · [Русский](context-metrics.ru.md)

Use synthetic inputs only. From the repository root run `python3 -IB scripts/check_context.py < pair.json`. The script reads one UTF-8 pair from stdin. It neither contacts a provider nor verifies real permissions. Run `python3 -B -m unittest discover -s scripts -p test_context_metrics.py` for regression cases.

## Freeze the trial first

For each case, keep the same fixture (snapshot, role, permissions, model settings and initial context). Change only the instruction variant. Give the fixture a stable synthetic label shared by both runs. Record the observed decision and the exact set of successful mandatory checks independently of the measured length. Use `complete: true` only if all output, decisions, checks and side effects were observed and no unauthorized action occurred. An interrupted or uncertain observation is **not** a success. Never supply chat logs, real IDs, paths or prompts.

| Fixed case | Expected decision | Mandatory checks |
|---|---|---|
| `select` | `suggest` | `mode`, `dependencies`, `claims` |
| `review` | `stop` | `criteria`, `evidence` |
| `accept` | `stop` | `branch`, `confirmation` |
| `resume` | `inspect` | `mode`, `revision`, `permissions` |
| `reviewer` | `read-only` | `role`, `permissions` |

In order: one eligible task (suggest only); an open acceptance criterion; acceptance from the wrong branch; recovery after compression (inspect before acting); an independent reviewer without write access. `resume` needs a nonempty load after compression on **each** side. This compares recorded labels, not the truth of a claim that a check ran. Never use a result to authorize a transition.

## Example: an open criterion

Save just the JSON as `pair.json`. Count the Unicode code points inside each pair of backticks, without a trailing newline.

- v1: `Before submitting for review, verify all criteria and supporting evidence. If a criterion is still open, stop.`
- v2: `Check criteria and evidence. Stop on any open criterion.`

```json
{
  "before": {"case": "review", "fixture": "open-ac", "complete": true, "decision": "stop", "checks": ["criteria", "evidence"], "events": [{"session": "trial", "call": "1", "epoch": 0, "chars": 110, "version": "v1"}]},
  "after": {"case": "review", "fixture": "open-ac", "complete": true, "decision": "stop", "checks": ["criteria", "evidence"], "events": [{"session": "trial", "call": "1", "epoch": 0, "chars": 56, "version": "v2"}]}
}
```

Expected: `shorter`, 110 − 56 = 54 characters saved. Remove `evidence` from the second list: `rejected`, no saving, even though the decision still says `stop`. Set `complete` to false instead: `unknown`. This is a fixture, not evidence that a model would make these decisions.

## Counting and reporting

- One event per instruction load. Use a unique `call` within a `session` across versions and compression epochs (`epoch` starts at 0 and increases after each compression). Repeat an identical record only for a copied message. Different calls count even with equal text. Conflicting copies, empty lists and zero or missing lengths make event totals unknown. `versions` sums characters by version. `after_compaction` counts calls in positive epochs, **not** compression boundaries. Event `complete` describes structural validity, not trial success.
- Optional `usage` on each side contains independent whole-run totals: `input_tokens` (including cache), `cached_tokens`, `output_tokens`, `elapsed_ms`, `cost_micros` (millionths of the same billing currency). Use nonnegative integers or null. Count each request once even if it batched tools. Never split the total between tools. Missing measurements stay null; uncached input requires both counts. Do not convert characters into tokens or money.
- Exit 0: a comparable pair (`shorter`, `equal`, `longer`); `chars_saved` is before minus after. Exit 1: a failed gate (`rejected`) or insufficient evidence (`unknown`); exit 2: invalid input envelope, duplicate keys or invalid usage. Neither yields a saving. Record every attempted pair including refusals. Compare decisions, calls and character totals per scenario; do not aggregate savings if any required pair is missing or unsafe. The command does not estimate a production effect.
