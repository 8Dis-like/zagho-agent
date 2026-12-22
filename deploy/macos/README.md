# macOS always-on monitor

This is the immediate deployment path for this Mac. It keeps one local
LaunchAgent running and polls LPRM every 15 minutes by default. It needs
outbound HTTPS only, so it is private and does not require a VPS, domain, or
public callback.

It is intentionally polling-only: set `event_webhook_enabled` to `false` in
the private configuration. A public Feishu event webhook is an optional later
upgrade; it requires a continuously reachable HTTPS hostname.

## One-time setup

1. In `config/habit-agent.json`, add or update:

   ```json
   "monitor": {
     "enabled": true,
     "poll_interval_seconds": 900,
     "event_debounce_seconds": 20,
     "event_webhook_enabled": false,
     "event_verification_token_env": "FEISHU_EVENT_VERIFICATION_TOKEN"
   }
   ```

2. Create the private environment file and add the Feishu app credentials:

   ```bash
   cp deploy/macos/habit-agent.env.example config/habit-agent.env
   chmod 600 config/habit-agent.env
   ```

   Use `FEISHU_APP_ID` and `FEISHU_APP_SECRET` for the self-built Feishu app;
   do not put them in the JSON configuration or Git. Add the private custom
   bot webhook only if you want change counts pushed to your phone.

3. Check the first read-only pass before enabling the service:

   ```bash
   /usr/bin/python3 -m habit_agent --config /Users/zagho/Dots/config/habit-agent.json monitor
   ```

   It creates a silent baseline: current LPRM cells become observations, not
   guessed time-spent activities.

4. Install and start the user service:

   ```bash
   mkdir -p config/.data
   mkdir -p "$HOME/Library/LaunchAgents"
   cp deploy/macos/com.zagho.habit-agent.monitor.plist \
     "$HOME/Library/LaunchAgents/com.zagho.habit-agent.monitor.plist"
   launchctl bootout "gui/$(id -u)"/com.zagho.habit-agent.monitor 2>/dev/null || true
   launchctl bootstrap "gui/$(id -u)" \
     "$HOME/Library/LaunchAgents/com.zagho.habit-agent.monitor.plist"
   launchctl kickstart -k "gui/$(id -u)"/com.zagho.habit-agent.monitor
   ```

The committed plist is intentionally tailored to `/Users/zagho/Dots`. If the
repository moves, update every path in the plist before loading it.

## Verify and operate

```bash
launchctl print "gui/$(id -u)"/com.zagho.habit-agent.monitor
tail -f config/.data/monitor.out.log
tail -f config/.data/monitor.err.log
```

To stop it, run:

```bash
launchctl bootout "gui/$(id -u)"/com.zagho.habit-agent.monitor
```

### Weekly monitor-log housekeeping

`monitor.out.log` is a diagnostic window, not the habit ledger. The weekly
HLens check-in reads the durable SQLite-backed habit snapshot first, then may
run the following narrow maintenance command after its report is prepared:

```bash
/usr/bin/python3 -m habit_agent \
  --config /Users/zagho/Dots/config/habit-agent.json \
  maintenance clear-monitor-output --after-hlens-check-in
```

It truncates only `config/.data/monitor.out.log` **in place**, preserving the
open stdout file descriptor of the long-running LaunchAgent. It never removes
or rewrites the SQLite ledger, Feishu configuration, Git history, or
`monitor.err.log`. The command prints a small JSON receipt with the number of
diagnostic bytes cleared.

The Mac must be powered, online, awake, and normally logged in. While it
sleeps or is shut down, it cannot observe edits. The next successful poll
reconciles the durable SQLite ledger; edits that are created and then reverted
entirely between polls cannot be seen. For near-real-time event wakeups even
while this Mac is unavailable, use the VPS bundle in `deploy/README.md`.

## Optional link enrichment

The monitor never opens an LPRM hyperlink.  If you enable optional linked
resource classification, install its **separate** worker only after adding an
explicit public-host allowlist to the private configuration:

```json
"enrichment": {
  "enabled": true,
  "allowed_hosts": ["arxiv.org", "www.example.org"],
  "max_items_per_run": 6,
  "max_items_per_day": 20,
  "retention_days": 30
}
```

An empty allowlist means no external request.  The worker never writes to
Feishu and never changes the existing count-band colours.  Its own local
palette labels only inferred linked-resource types, never time spent or a
device.  It intentionally does **not** load `config/habit-agent.env`, so the
process that contacts a public URL has no Feishu app, bot, or inbox secret.

First inspect the local queue without opening a link:

```bash
/usr/bin/python3 -m habit_agent \
  --config /Users/zagho/Dots/config/habit-agent.json enrich status
/usr/bin/python3 -m habit_agent \
  --config /Users/zagho/Dots/config/habit-agent.json enrich run --dry-run
```

Then install the six-hour worker:

```bash
cp deploy/macos/com.zagho.habit-agent.enrichment.plist \
  "$HOME/Library/LaunchAgents/com.zagho.habit-agent.enrichment.plist"
launchctl bootout "gui/$(id -u)"/com.zagho.habit-agent.enrichment 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.zagho.habit-agent.enrichment.plist"
launchctl kickstart -k "gui/$(id -u)"/com.zagho.habit-agent.enrichment
```

Check it with:

```bash
launchctl print "gui/$(id -u)"/com.zagho.habit-agent.enrichment
tail -f config/.data/enrichment.out.log
tail -f config/.data/enrichment.err.log
/usr/bin/python3 -m habit_agent \
  --config /Users/zagho/Dots/config/habit-agent.json enrich summary
```

The worker visits only exact allowlisted public HTTPS hosts, rejects query URLs
and redirects to unapproved hosts, makes no browser/API request, and keeps no
page text, title, redirect target, or domain in its derived-label cache.  A
site operator can still observe requests to any host you approve, including
your IP address and the time of the request.  Remove expired labels with
`enrich purge`; remove all derived labels only with `enrich purge --all
--confirm`.  After adding a host to the allowlist, use `enrich purge --blocked`
to re-queue only the entries blocked under the prior policy.  None of these
commands touches LPRM cells, activities, or the private ledger's raw journal
observations.

## Export durable Cloud memory

The optional second LaunchAgent is the Mac's **only** aggregate publisher. It
uses `deploy/cloud/export-memory.py` every day at 00:00, 06:00, 12:00, and
18:00 `Asia/Shanghai`, even if the Mac's system timezone changes. It holds a
private lock, catches up after a wake or restart, and publishes from a fresh
temporary clone instead of staging the working checkout. After waking, a Mac
with older coverage than `main` keeps its export locally and retries every
five minutes. A newer full scan is required to replace published evidence.

It does **not** copy the SQLite ledger, material titles, URLs, or Feishu
credentials. The private runtime state lives in
`config/.data/memory-export/`; the only paths allowed into the private GitHub
repository are `memory/evidence/YYYY-MM.md` and `memory/COLLECTOR.md`. A Cloud
reflection can then read the compact Markdown after its own seven-day workspace
state expires. Install it with:

```bash
cp deploy/macos/com.zagho.habit-agent.memory.plist \
  "$HOME/Library/LaunchAgents/com.zagho.habit-agent.memory.plist"
launchctl bootout "gui/$(id -u)"/com.zagho.habit-agent.memory 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.zagho.habit-agent.memory.plist"
```

For a one-time export before the next slot, run the same locked publisher while
the LaunchAgent is stopped:

```bash
launchctl bootout "gui/$(id -u)"/com.zagho.habit-agent.memory 2>/dev/null || true
HABIT_AGENT_EVIDENCE_REMOTE=https://github.com/8Dis-like/zagho-agent.git \
  /bin/sh deploy/macos/export-memory.sh --once
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.zagho.habit-agent.memory.plist"
```

After each successful run, `memory/COLLECTOR.md` records the oldest successful
scan timestamp across every configured LPRM tab. Inspect the one worker with:

```bash
launchctl print "gui/$(id -u)"/com.zagho.habit-agent.memory
tail -f config/.data/memory.out.log
tail -f config/.data/memory.err.log
```

To stop it:

```bash
launchctl bootout "gui/$(id -u)"/com.zagho.habit-agent.memory
```
