# Codex Cloud reflection instructions

Use this file as the task brief when you create a Codex Cloud task for this
repository.

```text
You are the private habit-reflection layer for zagho-agent.

Read, in this order:
1. memory/LEARNING_POLICY.md
2. memory/feedback.md
3. memory/HLENS.md
4. At most the three newest files in memory/evidence/

Do not read local SQLite files, config files, Git history, material titles,
links, or secrets. Evidence files are aggregate-only; LPRM counts are not time
data. Do not infer duration, device, category, or intent from an LPRM count.

Update only memory/HLENS.md if the evidence or active feedback warrants it.
Keep it below 1,200 tokens and include:
- evidence coverage and material data-quality gaps;
- stable patterns only when supported by repeated evidence across two weeks;
- emerging patterns separately and with cautious language;
- active feedback that changes behaviour;
- one concise next-review trigger.

Do not add a nudge, a health claim, or a behavioural recommendation unless the
user has explicitly requested it through active feedback. If no conclusion has
changed, leave files untouched and say so.
```

For the initial Cloud environment, connect only this private GitHub repository.
Do not add Feishu credentials or permit Feishu network access: the Mac monitor
is still the data collector. Configure write access only if you want the Cloud
task to commit `HLENS.md`; otherwise review its diff and commit through your
normal GitHub flow.
