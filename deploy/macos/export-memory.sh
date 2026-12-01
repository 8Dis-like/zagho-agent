#!/bin/sh
# Periodically export private-ledger aggregates and push only that evidence.
#
# This job intentionally refuses a non-clean or non-current checkout. It must
# never stage a developer's work, merge a remote branch, or push unrelated
# commits merely because a scheduled export happened.
set -eu

workspace="${HABIT_AGENT_WORKSPACE:-/Users/zagho/Dots}"
config_path="${HABIT_AGENT_CONFIG:-$workspace/config/habit-agent.json}"
log_prefix="habit-agent memory export"

if [ ! -r "$config_path" ]; then
  echo "$log_prefix: configuration is missing: $config_path" >&2
  exit 78
fi

cd "$workspace"

# Ignore untracked local scratch files, but never run in the middle of a
# tracked code/content change or an already-staged commit.
if ! /usr/bin/git diff --quiet || ! /usr/bin/git diff --cached --quiet; then
  echo "$log_prefix: checkout has tracked changes; leaving it untouched" >&2
  exit 75
fi

/usr/bin/git fetch origin main
local_head=$(/usr/bin/git rev-parse HEAD)
remote_head=$(/usr/bin/git rev-parse origin/main)
if [ "$local_head" != "$remote_head" ]; then
  echo "$log_prefix: checkout is not exactly origin/main; leaving it untouched" >&2
  exit 75
fi

/usr/bin/python3 -m habit_agent --config "$config_path" memory export --all --output-dir memory

# ``git diff`` deliberately ignores untracked files, while the first export of
# a month necessarily creates one.  The directory is exporter-owned; still
# refuse anything that is not the expected YYYY-MM Markdown shape before
# staging it.
if /usr/bin/git ls-files --others --exclude-standard -- memory/evidence \
  | /usr/bin/grep -E -v '^memory/evidence/[0-9][0-9][0-9][0-9]-[0-9][0-9]\.md$' \
  | /usr/bin/grep -q .; then
  echo "$log_prefix: unexpected untracked file in memory/evidence; leaving it untouched" >&2
  exit 75
fi

/usr/bin/git add -- memory/evidence
if /usr/bin/git diff --cached --quiet -- memory/evidence; then
  echo "$log_prefix: aggregate evidence is already current"
  exit 0
fi

/usr/bin/git commit -m "chore(memory): export aggregate evidence"
/usr/bin/git push origin main
