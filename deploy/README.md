# Always-on deployment

For the three-job Mac migration, see the [polling collector and evidence export](cloud/README.md).
That setup needs outbound HTTPS and keeps its private SQLite ledger on a
durable Linux host.

This bundle targets one small Linux VPS with Docker Compose, a durable local
disk, and systemd. It intentionally keeps SQLite on one host: do not run
multiple replicas, mount the ledger over network storage, or put the inbox and
timers on separate hosts.

The runtime has three responsibilities. The inbox only queues Feishu edit
events; the continuous monitor is the single process that reads and
reconciles LPRM. That avoids two workers comparing overlapping stale sheet
snapshots. Sync and monitor operations also share a short SQLite-backed lease,
so a new agent-written cell is recorded before a later scan can classify it.

```text
Feishu edit event ─┐
                   ├─> HTTPS inbox ─> durable SQLite ─> reconciled LPRM observations
Phone Shortcut ────┘                         │
                                               └─> one monitor worker wakes after edit events,
                                                   polls every 15m as a fallback, and retries alerts
```

An LPRM cell is only an observation. The monitor never invents a duration,
category, device, or time-spent activity from a title or hyperlink.

## Host prerequisites

Use a single Ubuntu/Debian VPS with at least 1 GB RAM, a persistent disk, a
public HTTPS hostname, and firewall access to ports 80/443. Install Docker
Engine with the Compose plugin and Caddy (or another TLS reverse proxy).

Clone the private repository at `/srv/zagho-agent`. Create the persistent
configuration directory separately; it must not be part of the container image:

```bash
sudo install -d -m 700 /srv/zagho-agent/config/.data /etc/zagho-agent
sudo install -m 600 deploy/zagho-agent.env.example /etc/zagho-agent/zagho-agent.env
sudoedit /etc/zagho-agent/zagho-agent.env
```

Copy the private `habit-agent.json` to
`/srv/zagho-agent/config/habit-agent.json` with mode `600`. In that private
file, enable the monitor and event receiver:

```json
"monitor": {
  "enabled": true,
  "poll_interval_seconds": 900,
  "event_debounce_seconds": 20,
  "event_webhook_enabled": true,
  "event_verification_token_env": "FEISHU_EVENT_VERIFICATION_TOKEN"
}
```

Keep the existing LPRM sheet token and explicit monthly tab mappings in that
same private configuration. Add the next month's tab before its first day.

## Start the protected inbox and monitor

Install the inbox unit and start it. It keeps both the authenticated inbox and
the monitor worker running; the worker uses `monitor.poll_interval_seconds`.

```bash
sudo cp deploy/systemd/zagho-agent-inbox.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now zagho-agent-inbox.service
sudo docker compose -f /srv/zagho-agent/deploy/compose.yml ps
```

The container listens only on `127.0.0.1:8787`. Configure a real public HTTPS
hostname in the Caddyfile, install it as `/etc/caddy/Caddyfile`, then reload
Caddy. Verify `https://YOUR_HOST/health` returns `{"ok": true}`.

The authenticated capture endpoint is `POST /v1/log`; the Feishu-only event
endpoint is `POST /v1/feishu/events`.

## Connect Feishu edit events

1. In the self-built app, enable event delivery to
   `https://YOUR_HOST/v1/feishu/events`, using the same verification token
   stored in `FEISHU_EVENT_VERIFICATION_TOKEN`. The current release supports
   Feishu's plaintext verification-token mode only; Feishu describes that mode
   as lower security than encrypted callbacks. Use a long random token, the
   dedicated Caddy route in `Caddyfile.example`, and do not expose `/v1/log`
   on this public hostname. The receiver accepts only the configured workbook's
   edit events and stores only their IDs. Do not enable event-payload encryption
   until encrypted callback support is added.
2. Add the `drive.file.edit_v1` event. It is a wake-up signal—not a cell
   diff—so the agent reads and reconciles the configured LPRM ranges after a
   short debounce. See Feishu's [file-edited event reference](https://open.feishu.cn/document/server-docs/docs/drive-v1/event/list/file-edited).
3. Make the app identity a document owner/administrator (not merely an editor)
   for LPRM, then subscribe the workbook from the host:

   ```bash
   cd /srv/zagho-agent/deploy
   sudo HABIT_AGENT_CONFIG_DIR=/srv/zagho-agent/config \
     HABIT_AGENT_ENV_FILE=/etc/zagho-agent/zagho-agent.env \
     docker compose run --rm --no-deps monitor habit-agent monitor --subscribe-events
   ```

   Feishu's [per-file subscription API](https://open.feishu.cn/document/server-docs/docs/drive-v1/event/subscribe)
   requires that authority. If the command returns 403, fix the document role
   rather than weakening the monitor.
4. The monitor worker creates the first baseline when it starts. It records
   current cells as observations without generating a flood of notifications
   or claiming they are timed habits. Check its logs after the first pass.

Feishu deliveries are at least once, so duplicate events are stored by event ID
and reconciled once. Event IDs and completed alert records are retained for a
bounded replay window. The worker polling interval remains the safety net for
missed or delayed webhooks. Aggregate change alerts enter a durable SQLite
outbox before any webhook call and retry after transient bot failures.

## Enable the durable timers

```bash
sudo cp deploy/systemd/zagho-agent-sync.service /etc/systemd/system/
sudo cp deploy/systemd/zagho-agent-sync.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now zagho-agent-sync.timer
systemctl list-timers 'zagho-agent-*'
```

The monitor emits only aggregate counts (new, edited, removed, or
agent-cell-conflict) to the private Feishu custom-bot webhook. It does not put
titles or links in those alerts. Leave `FEISHU_BOT_WEBHOOK_URL` unset until the
bot is ready; monitoring will continue locally without alerts. After setting
the webhook, restart `zagho-agent-inbox.service` so both containers receive the
new environment.

## Operations

- Check the inbox: `sudo docker compose -f /srv/zagho-agent/deploy/compose.yml logs --tail=100 inbox`
- Check the monitor: `sudo docker compose -f /srv/zagho-agent/deploy/compose.yml logs --tail=100 monitor`
- Run an on-demand reconciliation: `docker compose run --rm --no-deps monitor habit-agent monitor`
- Check the event subscription: `docker compose run --rm --no-deps monitor habit-agent monitor --subscription-status` (this fails if Feishu reports `is_subscribe: false`)
- Back up `/srv/zagho-agent/config/.data/habit-agent.sqlite3` nightly using a
  SQLite-safe `.backup` operation, and take periodic VPS snapshots.
- Update deliberately: pull the reviewed commit, run tests, then restart
  `zagho-agent-inbox.service`. The worker and timers reuse the same durable
  ledger.
