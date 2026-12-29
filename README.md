# LRPM Habit Agent

**LRPM** stands for **Listening Reading Picking Model**. Existing database tables, event keys, configuration variables and the staging branch keep their original identifiers for compatibility.

A local-first personal agent for the things you read, watch, and listen to. It keeps a durable private record of time spent, then optionally mirrors each item into the Feishu journal you already use—without redesigning that journal around the software.

The first version is deliberately small: explicit capture on your devices, a local SQLite ledger, a respectful Feishu sync, and concise mobile-friendly updates. Its seams are designed for future device collectors, Feishu chat, and AI assistance.

```text
MacBook / iPad / iPhone / Shortcuts / chat
                    │
                    ▼
              intake adapters
                    │
                    ▼
       local SQLite activity ledger
             │                 │
             ▼                 ▼
    LRPM Feishu journal   daily mobile digest
```

## The Feishu journal it respects

This project follows the observed structure of the **LRPM 2026** Feishu Sheet rather than inventing a separate event log:

| Range | Meaning | What the agent does |
| --- | --- | --- |
| `A` | Calendar date—one row per day | Finds the matching local-date row. |
| `B` | Daily material count | Leaves it alone. The existing formula is `=COUNTA($C1:$T1)` (with the row number adjusted for each day). |
| `C:T` | Up to 18 reading/watching/listening material slots for that day | Writes one new item to the first empty slot, preserving a hyperlink when a URL is available. |

The agent does not overwrite column `A`, column `B`, count formulas, or conditional formatting. Individual minutes, device, category, URL, and stable event ID remain in the local SQLite ledger; the Feishu grid stays the pleasant, lightweight daily journal you can scan at a glance.

### About the colours

Column B uses conditional formatting for the daily count. The material fills
in C–T express your personal judgment of each topic. The [color guide](#personal-color-guide)
learns from these choices and leaves the final decision to you.

## What works in the first release

- Fast text capture such as `25m The future of agents https://example.com #reading on iPad`.
- Structured capture when you want precise title, URL, minutes, category, device, notes, or source event ID.
- A local SQLite ledger with delivery receipts, so normal retries do not duplicate an activity.
- Daily time-spent summaries by category and device.
- A daily-grid Feishu writer that targets `C:T` and preserves the existing date/count formula layout.
- An authenticated HTTP inbox for Shortcuts, a Mac automation, or a future Feishu chat adapter.
- A Feishu custom-bot webhook path for elegant outbound daily updates.
- An LRPM observer that baselines the daily grid, detects later direct edits,
  and keeps manual sheet observations separate from timed activities.
- A deterministic, aggregate-only Markdown exporter that gives a Cloud agent
  durable evidence without committing the private SQLite ledger.
- Tests, Docker scaffolding, and CI to keep the small core dependable as the system grows.

## Start locally

The runtime has no package dependencies beyond Python 3.9+.

```bash
python3 -m habit_agent init
python3 -m habit_agent log "25m The future of agents https://example.com #reading on MacBook"
python3 -m habit_agent log "1h YouTube lecture https://youtube.com/watch?v=example #watching on iPad"
python3 -m habit_agent digest
python3 -m habit_agent sync --dry-run
```

`init` creates `config/habit-agent.json`, which is ignored by Git. Start from the committed [example configuration](config/habit-agent.example.json), then keep your real document identifiers and credentials only in that local copy or in your deployment secret store.

For a structured entry:

```bash
python3 -m habit_agent log --minutes 40 --title "Paper: Reliable Agents" \
  --url "https://example.com/paper" --category reading --device MacBook
```

Run the checks with:

```bash
make test
```

## Configure the LRPM daily grid

The live configuration uses `sheet.layout: "daily_grid"`. Never commit a real Feishu document token, tab ID, access token, webhook URL, or inbox secret. Use clear placeholders in committed examples and store actual values in the ignored local config or deployment secrets.

The important layout section looks like this:

```json
{
  "sheet": {
    "enabled": false,
    "layout": "daily_grid",
    "spreadsheet_token": "REPLACE_WITH_YOUR_SPREADSHEET_TOKEN",
    "sheet_id": "REPLACE_WITH_A_DEFAULT_TAB_ID",
    "daily_grid": {
      "monthly_sheet_ids": {
        "2026-11": "REPLACE_WITH_NOVEMBER_TAB_ID"
      },
      "date_column": "A",
      "count_column": "B",
      "material_start_column": "C",
      "material_end_column": "T",
      "first_data_row": 1,
      "last_data_row": 31,
      "include_duration": false
    }
  }
}
```

Use `monthly_sheet_ids` whenever months live on different Feishu tabs. That makes routing deliberate: an activity dated 2026-11-18 goes to the November tab, rather than whichever tab happens to be open. Add the next month's tab ID before enabling sync for that month.

`include_duration` controls only the Feishu label. With the default `false`, a cell remains a clean title or title hyperlink, matching the existing journal. Set it to `true` if you prefer a label such as `Reliable Agents · 40m`. Either way, the individual duration is retained locally for summaries and future analysis.

For a live sync:

1. Create a Feishu **self-built app**. In its credentials page, copy the App ID and App Secret.
2. In **Permissions & Scopes**, grant the app the spreadsheet/cloud-document edit permission required for the Sheets API, publish the app version, then share this specific LRPM spreadsheet with the app as an editor. The application identity is deliberately limited to the document you share.
3. Set `FEISHU_APP_ID` and `FEISHU_APP_SECRET` outside Git. The agent exchanges those for Feishu's current OAuth client-credentials tenant token at runtime; it does not write a token to disk. `FEISHU_ACCESS_TOKEN` remains available for a short-lived manual test.
4. Set `sheet.enabled` to `true` only after checking `python3 -m habit_agent sync --dry-run`.
5. Run `python3 -m habit_agent sync`.

The local ledger is the source of truth for delivery state. A remote write can still be ambiguous if a network connection dies exactly after Feishu accepts it; use dry runs first and avoid manually moving a just-synced material cell while diagnosing a retry.

## Capture and mobile updates

The quick-message grammar is designed to be natural enough for a phone:

```text
25m an article https://example.com #reading on iPhone
45m a lecture #watching on iPad
```

To receive captures from iOS Shortcuts, macOS automation, or a future bot, start the authenticated inbox:

```bash
export HABIT_AGENT_INBOX_SECRET='choose-a-long-random-secret'
python3 -m habit_agent serve
```

Send `POST /v1/log` with the `X-Habit-Agent-Token` header and either a message:

```json
{"message":"25m an article https://example.com #reading on iPhone"}
```

or structured JSON:

```json
{"title":"An article","duration_minutes":25,"category":"reading","device":"iPhone"}
```

Keep that endpoint private. If it leaves your home network, put it behind HTTPS and an authenticated tunnel or reverse proxy.

For a daily recap in Feishu, configure a personal-group custom bot and set `FEISHU_BOT_WEBHOOK_URL`, then run:

```bash
python3 -m habit_agent digest --send
```

Schedule that command with launchd, cron, or your deployment platform. A custom webhook bot can push a recap to its group, but it cannot receive a message from you. Two-way Feishu chat capture requires a Feishu application bot with a receive-message event subscription.

## Monitor direct LRPM changes

The original LRPM grid contains titles and hyperlinks, but not reliably the
duration, device, or category required for a time-spent activity. The monitor
therefore treats direct sheet edits as **observations**, never silently turns
them into guessed activities.

Enable the private configuration block below only after the Feishu app can read
the LRPM workbook:

```json
{
  "monitor": {
    "enabled": true,
    "poll_interval_seconds": 900,
    "event_debounce_seconds": 20,
    "event_webhook_enabled": true,
    "event_verification_token_env": "FEISHU_EVENT_VERIFICATION_TOKEN"
  }
}
```

`python3 -m habit_agent monitor` performs a full, read-only reconciliation of
the configured daily-grid tabs. The first successful pass creates a silent
baseline; later passes report aggregate counts of new, edited, removed, and
agent-cell-conflict observations. `--send` puts those privacy-preserving
counts in a durable local outbox before delivery through the Feishu custom bot,
so a transient bot failure is retried rather than silently losing an update.

For fast detection, expose `POST /v1/feishu/events` over public HTTPS, configure
the Feishu `drive.file.edit_v1` event, and subscribe the workbook with:

```bash
python3 -m habit_agent monitor --subscribe-events
```

The event is an at-least-once wake-up signal, not a cell diff: the HTTPS
receiver only queues and de-duplicates its event ID; one continuous monitor
worker reads the configured grid after a short debounce. A low-rate periodic
poll remains the safety net and the worker retries transient Feishu/SQLite
errors with backoff. The app identity needs owner/administrator authority to
create the document subscription; see the [Feishu event reference](https://open.feishu.cn/document/server-docs/docs/drive-v1/event/list/file-edited)
and [subscription API](https://open.feishu.cn/document/server-docs/docs/drive-v1/event/subscribe).

The monitor's stdout log is an operational diagnostic, not habit evidence. A
weekly HLens check-in can clear its completed window only after preparing the
report, while retaining the SQLite ledger and aggregate-memory export. See the
[macOS monitor guide](deploy/macos/README.md#weekly-monitor-log-housekeeping)
for the guarded command.

## Personal color guide

From the checkout with your usual local configuration, run:

```bash
python3 -m habit_agent colors guide
```

On a new checkout run `python3 -m habit_agent init` once first. The guide
opens on this computer at a temporary loopback address. Use Ctrl-C to close
it. Each private ledger holds one personal palette.

1. Enter a title and optionally a few words about what stood out to you.
   Choose a shade and **Save my choice**, or start with a month of examples.
2. **Learn from an LRPM workbook** reads a complete monthly tab from a
   Feishu XLSX export. With an enabled daily grid and export permission you
   can also fetch the configured workbook directly. Select the month and
   supply the tab name for day-only dates or duplicate months.
3. **Suggest a color** shows related examples and perceptual lightness.
   Choose a swatch, blend the top two in sRGB, or adjust the picker.
   Save to confirm or correct that title and topic. **Forget choice**
   removes your override. Apply any desired fill in Feishu yourself.

The guide compares English words and adjacent Chinese characters, giving
extra weight to your topic hints. It favors your confirmed choices, counts
duplicate titles with the same fill once, and separates competing shades.
It reports a weak match, a close call, or no match when evidence is thin.
Lightness uses the OKLab L channel. The guide assigns no fixed meaning to
brightness or hue. Only saving a choice or importing a workbook teaches it.

The same operations work from scripts. Examples below use fictional material.

```bash
python3 -m habit_agent colors import --month 2026-11 --file ~/Downloads/journal.xlsx
python3 -m habit_agent colors import --month 2026-12 --feishu
python3 -m habit_agent colors suggest 'Coastal forests' --topics 'ecology'
python3 -m habit_agent colors learn 'Coastal forests' '#265F59' --topics 'ecology'
python3 -m habit_agent colors status
```

Each import replaces that month's imported examples in one transaction.
Use a complete, current workbook. The importer reads explicit solid RGB
fills on populated material cells within C–T. It skips conditional formatting,
theme and indexed colors, tinted styles and blank cells. An import with zero
usable fills keeps the previous snapshot. Reimport after recoloring.
The ordinary values-only monitor cannot observe changes in formatting.
The optional Feishu fetch requests an XLSX export and reads it in memory
with the configured app credentials. It needs permission to export this
workbook. Local XLSX import works offline.

Titles, hints, swatches and corrections stay in the private SQLite ledger.
The guide displays examples locally and excludes them from monthly reports,
notifications and the shared HTTP inbox. Keep workbook files outside Git.

## Optional linked-resource enrichment

Column B's existing green / amber / red cells are **daily-count bands**.
The optional enrichment worker never changes a
cell, formula, colour, hyperlink, or Feishu formatting.  It keeps a separate,
local-only palette for a cautious inferred **linked resource type** such as
`article`, `paper`, `video`, `audio`, `book`, `repository`, `reference`, or
`social`.  A linked resource type is not a claim that you read, watched, or
spent any amount of time with it.

The feature starts disabled.  With an empty `allowed_hosts` list it makes **no
network requests**; it can only apply a small local host/title rule to the
private LRPM cell.  To permit page metadata inspection, explicitly enable it
and name exact public HTTPS hostnames that you are comfortable contacting:

```json
{
  "enrichment": {
    "enabled": true,
    "allowed_hosts": ["arxiv.org", "www.example.org"],
    "max_items_per_run": 6,
    "max_items_per_day": 20,
    "retention_days": 30
  }
}
```

Enabling a host means its operator can see that this computer requested a
specific public URL, together with its IP address and time.  The worker sends
no browser cookies, Feishu credentials, authorization, referrer, or personal
headers.  It accepts only uncompressed HTML/XHTML from an exact allowlisted
HTTPS hostname on port 443, blocks URL queries, private/internal addresses,
cloud-document hosts, shorteners, and unsafe redirects, then reads at most
256 KiB.  It stores no HTML, page title, page description, redirect target, or
source domain—only the derived local label, confidence, method, and expiry.

Use the local controls to inspect the feature without revealing private
material names or URLs:

```bash
python3 -m habit_agent enrich status
python3 -m habit_agent enrich run --dry-run
python3 -m habit_agent enrich run
python3 -m habit_agent enrich summary
python3 -m habit_agent enrich purge
```

`enrich summary` reports aggregate linked-resource types with the local palette
colour.  These derived labels never enter Feishu change alerts, the aggregate
Markdown exported to GitHub, or Cloud hand-off memory.  The separate macOS
worker in [the deployment guide](deploy/macos/README.md#optional-link-enrichment)
does not load the monitor's secret environment file.  After adding a host to
the allowlist, use `python3 -m habit_agent enrich purge --blocked` once to
re-queue entries that were previously held back by the old policy.

## Device boundaries and the roadmap

“Any device signed into my Feishu account” is a good product goal, but a Feishu login does not expose device-wide browser history, screen time, or app activity to an app. The agent therefore begins with transparent, opted-in capture and uses the device label you supply (`MacBook`, `iPad`, or `iPhone`).

The sensible progression is:

1. **Now:** CLI, Shortcuts, share-sheet, and chat-style captures with per-item duration.
2. **MacBook:** an opt-in local collector that sends only the browser/app sessions you choose. It must run locally; a cloud host cannot observe your Mac.
3. **iPhone and iPad:** Shortcuts/share-sheet capture first, then a companion app only if you want authorised device-usage summaries.
4. **Feishu chat:** an application-bot adapter that turns messages such as `log 30m …` into the same activity objects.
5. **AI assistance:** smarter classification, extraction, reflection, and nudges without changing the ledger or daily-grid contract.

## Codex Cloud: durable reflection, not the collector

Codex Cloud makes reflection available from web, desktop, and mobile even while
this Mac sleeps. It is not the always-on collector: a Cloud workspace is
short-lived, cannot observe device activity, and should not hold the only copy
of your habit history. This project therefore treats Git-backed Markdown as
the Cloud hand-off and keeps the raw SQLite ledger on the collector.

Export aggregate-only evidence locally with:

```bash
python3 -m habit_agent --config config/habit-agent.json memory export
```

Use `memory export --all` in a scheduler to refresh prior months too when a
late entry or a historical LRPM edit changes their aggregate evidence.

The result is `memory/evidence/YYYY-MM.md`. It includes totals by local day,
week, category, device, and hour, plus LRPM material-count observations. It
never includes titles, URLs, notes, IDs, Feishu cell locations, or credentials;
and it never turns an LRPM observation into a guessed duration.

To create the initial private Cloud environment:

1. Start a new Codex task, choose **Work in → Cloud → Create environment**,
   select the private `8Dis-like/zagho-agent` repository, and publish it.
2. Do not add Feishu credentials or broad network access yet. The local monitor
   remains the sole Feishu reader.
3. In the Cloud task, use the brief in
   [`memory/CLOUD_REFLECTION.md`](memory/CLOUD_REFLECTION.md). It instructs the
   task to read a bounded set of aggregate evidence and update only
   `memory/HLENS.md`.
4. If your plan offers scheduled Cloud tasks, schedule a weekly reflection.
   The task can start fresh because `memory/` and Git preserve its useful
   learning between runs.

The policy in [`memory/LEARNING_POLICY.md`](memory/LEARNING_POLICY.md) keeps
routine exports model-free, limits each reflection's input and output, and
makes explicit feedback the only source of durable behavioural preferences.
For a six-hour local exporter that commits only aggregate evidence, see
[deploy/macos/README.md](deploy/macos/README.md).

## Deploy thoughtfully

The included `Dockerfile` starts the authenticated inbox on port 8787. A GitHub repository alone does not run a persistent agent: choose a host that supports a durable volume, scheduled commands, environment secrets, and HTTPS.

For a local or single-host deployment, persist the whole configuration directory so the SQLite ledger survives container restarts:

```bash
docker build -t habit-agent .
docker run --rm -p 8787:8787 \
  -v "$PWD/config:/app/config" \
  -e HABIT_AGENT_INBOX_SECRET \
  -e FEISHU_APP_ID -e FEISHU_APP_SECRET \
  habit-agent
```

The build context deliberately excludes `config/habit-agent.json` and `config/.data`, so the bind mount above is required; your private sheet routing and ledger never become image layers. Use your host's secret manager for credentials and a durable disk or volume for `config/.data`.

The inbox records captures; it does not synchronize them by itself. Run exactly one non-overlapping scheduled sync worker, for example:

```bash
docker run --rm \
  -v "$PWD/config:/app/config" \
  -e FEISHU_APP_ID -e FEISHU_APP_SECRET \
  habit-agent habit-agent sync
```

Schedule that command every few minutes after first verifying a deliberate one-item sync. Do not expose the inbox without authentication, and do not expect a cloud deployment to collect passive activity from personal devices—it can accept explicit captures, run scheduled digests, and synchronize the Feishu journal.

For an immediate private, always-on monitor on this Mac, see
[deploy/macos/README.md](deploy/macos/README.md). It polls while the Mac is
awake and online, so it needs neither a VPS nor public ingress. For a
production single-host deployment with a durable SQLite volume, HTTPS event
receiver, continuous monitor worker, non-overlapping sync timer, and setup
commands, see [deploy/README.md](deploy/README.md). A GitHub repository by
itself is not a runtime.

## Project map

- [habit_agent/domain.py](habit_agent/domain.py) — stable activity and summary data model.
- [habit_agent/store.py](habit_agent/store.py) — local SQLite ledger, delivery receipts, and LRPM observations.
- [habit_agent/memory.py](habit_agent/memory.py) — deterministic aggregate-only
  evidence for durable Cloud reflection.
- [habit_agent/maintenance.py](habit_agent/maintenance.py) — narrow diagnostic
  upkeep that never alters the habit ledger.
- [habit_agent/feishu.py](habit_agent/feishu.py) — Feishu Sheet reader/writer and document-event subscription client.
- [habit_agent/web.py](habit_agent/web.py) — authenticated intake and Feishu event endpoints.
- [habit_agent/service.py](habit_agent/service.py) — orchestration shared by every adapter.
- [config/habit-agent.example.json](config/habit-agent.example.json) — safe configuration shape and category defaults.

## References

- [Feishu Sheet/document token guidance](https://open.feishu.cn/document/ukTMukTMukTM/uUDN04SN0QjL1QDN/docs-faq)
- [Feishu custom bot guide](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot?lang=en-US)
- [Feishu bot overview](https://open.feishu.cn/document/client-docs/bot-v3/bot-overview)
- [Apple developer programme terms for Family Controls](https://developer.apple.com/support/downloads/terms/apple-developer-program/Apple-Developer-Program-License-Agreement-English.pdf)
