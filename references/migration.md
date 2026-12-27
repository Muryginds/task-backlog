# Migrating without losing requirements

**English** | [Русский](migration.ru.md)

Use the trusted toolkit in `$KIT`, `python3 -I`, and an independent clone for the migration candidate. Do not connect it to the shared claim mechanism. Do not use the active working copy as a test environment. Read [source reconciliation](source-reconciliation.md) before migrating. `$D` is a private directory **outside all worktrees**. Approval to migrate does not authorize deleting the original lists or publishing the project.

## Snapshot the sources

From the root of the original Git repository:

```sh
python3 -I "$KIT/scripts/migration.py" snapshot "$D/worktrees.json"
# Before deleting the old lists and again before integration:
python3 -I "$KIT/scripts/migration.py" check "$D/worktrees.json"
```

The comparison covers local refs and the stash, the set of working copies, their indexes, and the permissions and bytes of tracked files and new, non-ignored files. Do not treat inaccessible worktrees or submodules as empty. Investigate them separately. For symbolic links, the snapshot records the link target, not the contents of an external file. Check ignored operational exports, external systems, and sources outside Git independently. Explicitly include material from ignored files in the inventory. If the sources have changed, investigate the differences first, then capture a new approved baseline under a new name. A snapshot does not prevent others from writing.

## Record requirements before creating cards

Build a register from the requirements, not from the migration result. Use a stable key for each outcome, not its title. Once IDs have been assigned, map them to the keys, store the register outside the candidate, and pin its checksum independently. Do not generate expectations from the cards being checked.

```json
{
  "sources": {"box:a": ["task", ["T-01"]], "note:b": ["context", []]},
  "cards": {"T-01": {"key": "report:daily:csv", "status": "готова", "depends_on": [], "mt": ["MT1 — [AC1] Открыть файл → заголовок виден"]}}
}
```

Include every source item in `sources`, including direct dependency edges, manual checks, and exclusions. `task`, `covered`, `parked`, and `question` require a nonempty list of target cards. The last two require a draft or a card awaiting clarification. `done`, `superseded`, and `context` require an empty list. For each ID, specify the exact status, key, direct dependencies, and complete manual check (MT) lines without checkboxes, in the agreed order. In the example, `готова` means ready and MT1 reads “Open the file → the heading is visible.” If no manual checks are needed, use `[]`. With `require_label: true`, the card body must also contain exactly one line reading `Ключ результата: report:daily:csv` (result key). Older cards without `result_key` always require this line. Manually verify the provenance and the grounds for each decision.

In the candidate, maintain a UTF-8 TSV table. Here are the header and sample rows, separated by tabs. The reasons in the examples are “a check remains” and “context only.”

```text
key	decision	ids	source	evidence	reason
box:a	task	T-01	old.md:4	commit/tag	осталась проверка
note:b	context	-	old.md:8	commit/tag	только контекст
```

Separate IDs in a single cell with commas and no spaces. Do not silently skip gaps. The coverage map, the register, the cards being checked, and the external source inventory are separate documents. The example command creates a card titled “Report export.”

```sh
python3 -I "$KIT/scripts/taskflow.py" new --key report:daily:csv --title 'Экспорт отчёта' --files 'out/report.csv'
# Once the cards are filled in, before cleanup, and again from the final export:
python3 -I "$KIT/scripts/migration.py" verify "$D/approved.json" "$D/coverage.tsv"
```

`verify` compares the actual decisions and IDs, not aggregate counts. It checks the source, evidence, and reason text in the TSV for nonempty values, not for accuracy. If a requirement changes, get the register approved again before proceeding.

## Verify after cutover

In a clean export set up with `init --vendor` and a local backlog, run the following after `board`:

```sh
python3 -I "$KIT/scripts/migration.py" ci --index README.md --index STATUS.md --retired docs/plan --retired docs/ideas
```

You can repeat the options. Specify only existing index pages. They must not contain task lists with checkboxes and must include a regular Markdown link to the board outside code. In addition to checking retired paths, the tool checks the structure of old and new Markdown cards, whether the board matches the version generated without external claims, the local paths of ordinary links, and whether the CLI copy matches the trusted script. Review symlinked directories separately. Do not assume the tool has verified anchors, reference-style links, HTML, arbitrary prose, versions of the format in other languages, or the meaning of every list. Review suspicious documents separately. Include a valid control and cases with a missing dependency edge, a missing manual check, swapped targets, a copy of a list under a new name, and a stale board. Do not replace the old backlog until the checks pass.
