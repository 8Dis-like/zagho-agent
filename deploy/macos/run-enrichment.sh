#!/bin/sh
# Separate local worker for bounded public-link enrichment.
#
# It intentionally does NOT source habit-agent.env.  The monitor's Feishu and
# bot credentials must never be present in the process that requests a URL
# stored in an LPRM cell.
set -eu

workspace="${HABIT_AGENT_WORKSPACE:-/Users/zagho/Dots}"
config_path="${HABIT_AGENT_CONFIG:-$workspace/config/habit-agent.json}"
data_dir="$workspace/config/.data"

if [ ! -r "$config_path" ]; then
  echo "Habit-agent configuration is missing: $config_path" >&2
  exit 78
fi

mkdir -p "$data_dir"

exec /usr/bin/python3 -u -m habit_agent --config "$config_path" enrich run
