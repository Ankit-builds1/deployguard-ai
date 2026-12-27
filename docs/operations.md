# Running WakeQuill locally

From a source checkout, prefix CLI commands with `uv run --frozen`.

## Monitoring and recovery

`wakequill watch` runs in the foreground. It polls every minute until stopped. Keep it running for routine checks and one-time demo windows. A sleeping computer misses checks. Use `get_scheduler_status` to inspect the recent heartbeat and last run. Processes sharing a profile use a local worker lock. Use a local disk.

The default limit is 50 approved, non-retired endpoints (adjustable from 1 to 250 with set_endpoint_limit) and 1,000 worker cycles per UTC month. Platform minimum intervals and a 24-hour rate-limit backoff apply to routine checks. Manual health checks consume the same cycle budget. Separate TLS, link and browser diagnostics do not update stored health.

Add `--notify` to the watcher or one-time command to request alerts. Telegram is the initial channel. Set credentials locally and use `configure_notification_channel` to select email or a webhook and disable unwanted channels. Explicit test notifications can send a message independently. Inspect `get_alert_history` after configuring delivery.

Recovery starts in dry-run mode. A routine check still contacts the site, which can itself wake a sleeping host. Preview recovery with `plan_recovery`. Live intervention requires setting `DEPLOYGUARD_DRY_RUN=false`, restarting the process and confirming a recovery tool or opting into `--recover`. Starting a watcher with that flag authorizes repeated policy-controlled intervention. Only supported sleeping Streamlit apps and eligible public CPU-basic Spaces have wake actions. Verify the outcome before assuming an app recovered. After an uncertain or interrupted wake, the next eligible check records a verification-only observation without repeating the action. Start the watcher or request a manual check to collect it.

## Profile and privacy

The default profile is `~/.deployguard`. Set an absolute `DEPLOYGUARD_HOME` in the process environment for a separate profile. Store optional settings in the profile’s `.env` using [.env.example](../.env.example) as a guide. Environment variables take precedence. Restart clients and the watcher after changing settings. Stop the processes to halt work immediately. `DEPLOYGUARD_KILL_SWITCH=true` blocks new monitoring and recovery cycles on restart.

SQLite holds the project registry. Registration regenerates `configs/deployments.yaml` for recovery checks. To check a user flow add an entry to `configs/journeys.yaml` with the exact registered URL and slug.

```yaml
journeys:
  - name: site-home
    project: site
    url: https://app.example.org/
    steps:
      - open: /
      - see: Welcome
```

Use `configs/dependencies.yaml` for additional project and service relationships. Diagnosis defaults to local rules. Optional model providers, GitHub integration and alert delivery send data to their respective services. Review [security and privacy](../SECURITY.md) before enabling them.

## Backups and retention

1. Use `wakequill backup snapshot.db` for a checked SQLite snapshot. Save the matching configs separately. Protect credentials and backups. Stop writers before copying the full profile.
2. Restore into a new profile. Run `init-db` there, stop processes, replace `data/deployguard.db` with the snapshot and restore the matching configs. Run `status`, `list_projects` and `check_configuration_drift` before enabling the watcher. Keep the original profile until verification succeeds.
3. Run `wakequill prune --confirm` to remove expired checks, completed jobs, resolved incidents, notifications and audit history. The default retention is 90 days. The current UTC month and open incidents are preserved. Review screenshots and external backups separately.

## Optional local HTTP

Set a random `MCP_AUTH_TOKEN` of at least 16 characters and run `wakequill serve-mcp --transport http`. Connect to `http://127.0.0.1:8001/mcp` using the bearer token. Keep this single-user server on loopback. To inspect cycle traces set `DEPLOYGUARD_TRACE_STDERR=1`. Job summaries persist across restarts.
