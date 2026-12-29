# Durable habit memory

This directory is the long-lived hand-off between the private local ledger and
short-lived Codex Cloud workspaces. It contains intentionally small Markdown,
so the agent can resume after a Cloud workspace expires without treating an
ephemeral VM as memory.

## Ownership and boundaries

| Path | Writer | Purpose |
| --- | --- | --- |
| `evidence/YYYY-MM.md` | Local exporter only | Deterministic aggregate evidence from SQLite. |
| `HLENS.md` | Codex reflection task | Compact current understanding and cautious hypotheses. |
| `feedback.md` | You or a chat-facing agent | Explicit corrections, preferences, and feedback. |
| `LEARNING_POLICY.md` | You and the project | Cadence, privacy, and token budget guardrails. |
| `CLOUD_REFLECTION.md` | Project | Exact instructions for a Cloud reflection task. |

`evidence/` is deliberately aggregate-only. It never exports material titles,
URLs, notes, event IDs, metadata, Feishu cell references, or credentials. An
LPRM cell is an observation of a journal entry, not evidence of duration,
device, category, or time spent.

The repository is private today, but the same restraint remains important:
Git history is durable and habit patterns are personal data.

## Local export

From the repository root, export the current local month:

```bash
python3 -m habit_agent --config config/habit-agent.json memory export
```

Backfill or refresh a prior month explicitly:

```bash
python3 -m habit_agent --config config/habit-agent.json \
  memory export --month 2026-11
```

Check whether an export would change without writing it:

```bash
python3 -m habit_agent --config config/habit-agent.json memory export --check
```

Refresh every retained month (useful for late logs and historical sheet edits):

```bash
python3 -m habit_agent --config config/habit-agent.json memory export --all
```

The command prints machine-readable counts and rewrites only when the rendered
aggregate facts change. It does not call an AI model or Feishu, so routine
exports cost no Cloud tokens.

## Reflection lifecycle

1. The Mac collector records raw activity and LPRM observations in its local
   SQLite ledger.
2. The local exporter commits only the aggregate `evidence/` file.
3. A Cloud task reads `HLENS.md`, `feedback.md`, the policy, and a small number
   of recent evidence files.
4. The Cloud task updates only `HLENS.md` when its conclusion actually changes.
5. Your explicit feedback becomes a structured item in `feedback.md`; it does
   not silently alter the agent's behavioural rules.

Read [CLOUD_REFLECTION.md](CLOUD_REFLECTION.md) before creating the Cloud task.

## Lessons from the December 2026 Cloud trial

A full scan can succeed while the published snapshot stays stale. Check the
ledger, staging marker and main marker separately. Use the coverage on main
as the cutoff for shared reflections. A missed export leaves a gap in the
published record. It tells us nothing about activity during that gap.

The trial exporter defaults to a private repository. With HLENS_PUBLIC_MONTHLY=1,
the scheduled trial targets the designated public repository and rebuilds
only the scan marker and monthly material totals. Older Git history remains visible. If publication stops,
check visibility before retrying. If someone edited evidence on main after
the last Cloud-source commit, reconcile that change before promoting staging.

For the annual LPRM rollover, build each monthly tab from the new calendar.
Use one row per date, starting at row 1. Put the date in A and count occupied
cells in C through T with COUNTA in B. Leave those 18 entry cells empty,
including links, comments and personal color choices. Verify February and
the last row of each month. Reading the previous workbook does not establish
permission to create a spreadsheet in the destination folder.
