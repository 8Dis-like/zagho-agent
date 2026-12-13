#!/bin/sh
# LaunchAgent entry point. It intentionally contains no secrets.
set -eu

workspace="${HABIT_AGENT_WORKSPACE:-/Users/zagho/Dots}"
config_path="${HABIT_AGENT_CONFIG:-$workspace/config/habit-agent.json}"
env_file="${HABIT_AGENT_ENV_FILE:-$workspace/config/habit-agent.env}"
data_dir="$workspace/config/.data"

if [ ! -r "$config_path" ]; then
  echo "Habit-agent configuration is missing: $config_path" >&2
  exit 78
fi
if [ ! -r "$env_file" ]; then
  echo "Habit-agent environment file is missing: $env_file" >&2
  exit 78
fi

mkdir -p "$data_dir"
set -a
. "$env_file"
set +a

# ``-u`` keeps health and retry messages visible in the LaunchAgent log while
# the long-lived worker is running.  Notifications are intentionally not
# flushed here: this Mac's private configuration has notifications disabled,
# and passing ``--send`` would repeatedly retry its durable queue without a
# configured bot webhook.  Collection and reconciliation remain unaffected.
exec /usr/bin/python3 -u -m habit_agent --config "$config_path" monitor --loop
