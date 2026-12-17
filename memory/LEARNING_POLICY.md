# Learning policy

## Privacy and evidence

- SQLite remains the private source of truth. Do not upload it to Codex Cloud.
- Commit only aggregate evidence. Never add material titles, hyperlinks, notes,
  raw timestamps, Feishu identifiers, credentials, or access tokens here.
- `COLLECTOR.md` can report the collector's scan coverage timestamp for
  operational freshness. Keep individual activity and edit timestamps private.
- Treat LPRM observations as material-count evidence only. Do not invent time,
  category, device, or consumption from them.
- The local color guide learns from explicit material fills and confirmed
  topic choices. Keep its examples and suggestions in the private ledger.
  A Cloud reflection can use the preference in `feedback.md`, but monthly
  counts cannot reveal a topic's shade or the meaning of brightness.
- Linked-resource enrichment is a separate, local-only cache. Its inferred
  resource types and palette colours never enter Git, Cloud hand-off memory,
  notifications, or an LPRM cell; they are not evidence of time spent.
- State uncertainty plainly. A pattern needs repeated evidence across at least
  two weeks before it is called stable; otherwise label it emerging.

## Efficient cadence

- Run the local aggregate exporter every six hours. It uses no model tokens.
- Run a Cloud reflection weekly, or sooner only when there is new explicit
  feedback or at least five new explicit timed activities since the prior
  reflection.
- Read `HLENS.md`, `feedback.md`, and at most the three newest evidence files.
  Do not load the full Git history or the SQLite ledger.
- Keep `HLENS.md` under roughly 1,200 tokens. Prefer a short list of evidence
  backed conclusions over a diary-style recap.
- Use the least expensive/fastest available Cloud model for routine reflection;
  reserve higher reasoning for a weekly synthesis or a genuine contradiction in
  the evidence. Respect the current plan's displayed Codex usage limit.
- Link enrichment uses deterministic local rules and bounded public HTML only;
  it does not call a model or consume Codex tokens.

## Feedback loop

Feedback is durable only when it appears in `feedback.md`. The reflection must
distinguish:

1. factual corrections (for example, a device label was wrong),
2. preferences (for example, fewer nudges), and
3. outcome feedback (useful, irrelevant, or too frequent).

When feedback conflicts with an older conclusion, replace or downgrade the
conclusion rather than preserving both as facts.
