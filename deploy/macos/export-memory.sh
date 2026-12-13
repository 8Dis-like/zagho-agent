#!/bin/sh
# Start the single macOS production publisher.  The scheduler invokes
# deploy/cloud/export-memory.py, which uses a clean temporary clone for the
# publication itself and never stages the developer checkout.
set -eu

workspace="${HABIT_AGENT_WORKSPACE:-/Users/zagho/Dots}"
config_path="${HABIT_AGENT_CONFIG:-$workspace/config/habit-agent.json}"
state_dir="${HABIT_AGENT_MEMORY_STATE_DIR:-$workspace/config/.data/memory-export}"
log_prefix="habit-agent memory publisher"

if [ ! -r "$config_path" ]; then
  echo "$log_prefix: configuration is missing: $config_path" >&2
  exit 78
fi

umask 077
mkdir -p "$state_dir"
chmod 700 "$state_dir"

exec /usr/bin/python3 -u "$workspace/deploy/macos/memory-publisher.py" \
  --config "$config_path" \
  --state-dir "$state_dir" \
  "$@"
