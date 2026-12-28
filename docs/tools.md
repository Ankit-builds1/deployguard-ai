# MCP tools

Each tool is available over stdio and authenticated loopback HTTP.

| Tool | Purpose |
| --- | --- |
| `bulk_register_projects` | Preview a batch of slug and URL pairs. Confirm to apply it atomically. |
| `manage_registry` | Inspect, repair, move, pause, resume, retire, restore or discard pending URLs. |
| `set_endpoint_limit` | Preview and confirm the profile limit. Paused approvals count toward it. |
| `check_selected_projects` | Visit all active links in selected projects once after confirmation. |
| `verify_page_content` | Check for visible text at an approved URL in Chromium. |
| `export_audit` | Write markdown, csv or json in the profile reports folder without network requests. |
| `list_projects` | List all registered projects and their deployment endpoints. |
| `get_project` | Get detailed status, endpoints, and recent checks for a project by slug. |
| `register_project` | Register a new deployment URL (requires confirm=True). |
| `update_project` | Edit a project. Removing a project and its check history requires explicit confirmation. |
| `disable_project` | Disable monitoring for a project (requires confirm=True). |
| `discover_github_deployments` | Preview public or explicitly authorized private GitHub deployment links. |
| `discover_deployments` | Preview selected hosting accounts and GitHub, including sources, duplicates and provider errors. |
| `check_project_health` | Run live HTTP and browser checks on a project's endpoints and store the results. |
| `check_all_projects` | Check approved, enabled links under the shared lock and budget. |
| `detect_sleep` | Return all deployments currently classified as SLEEPING or WAKING. |
| `get_deployment_status` | Get the latest stored status for a specific deployment URL. |
| `get_response_time_history` | Return recent response time measurements for a deployment URL. |
| `check_ssl_certificate` | Validate TLS certificate and remaining validity days for a public HTTPS URL. |
| `check_broken_links` | Load a public page and check up to `limit` (max 50) of its links and assets. |
| `run_browser_smoke_test` | Run a Playwright browser readiness smoke test on a public URL. |
| `plan_recovery` | Create a policy-checked recovery plan for a project without executing changes. |
| `get_health_scores` | Rank active endpoints and explain which criteria have evidence. |
| `portfolio_doctor` | Inspect desktop and mobile viewports, links, images and contact indicators. Supply up to two more sites in comparison_urls to flag differing CGPA or social profiles for review. Set check_links=false to skip the outgoing link scan. Multiple profiles can be intentional. |
| `test_website_performance` | Collect Chromium lab metrics for a public URL. |
| `get_deployment_timeline` | Merge up to 200 check, incident and recovery events for a project. |
| `deployment_watch` | Preview or configure provider scans. Call without arguments for pending candidates. |
| `wakequill_doctor` | Check the database, Chromium launch, installed skill copies, worker heartbeat and presence of provider tokens. |
| `generate_bug_report` | Preview and save a local comparison between one check and the expected state. |
| `wake_my_apps` | Omit slugs for all active projects. Confirm once for a live check and permitted wakes. Requires live recovery enabled. |
| `wake_project` | Wake a sleeping project where policy permits (requires confirm=True or dry_run=True). |
| `recover_project` | Execute full policy-validated recovery workflow for a project. |
| `verify_recovery` | Re-probe project endpoints to verify whether recovery succeeded. |
| `get_recovery_history` | Return recent recovery attempts and their outcomes. |
| `get_monitoring_schedule` | Get current monitoring schedule mode, timezone, and kill-switch status. |
| `set_monitoring_schedule` | Configure the routine interval. Cost saving doubles the requested interval. |
| `schedule_demo_readiness` | Schedule one check during the demo window. Requires wakequill watch. |
| `pause_monitoring` | Pause scheduled monitoring for a project. |
| `resume_monitoring` | Resume scheduled monitoring for a project. |
| `diagnose_incident` | Run evidence-grounded diagnosis for a project using AI fallback or deterministic rules. |
| `get_incident_history` | List recorded incidents, optionally filtered by status ('open', 'resolved'). |
| `search_incident_knowledge` | Search the incident knowledge base for matching error signatures or root causes. |
| `detect_anomalies` | Run statistical latency/failure anomaly detection on a project. |
| `get_failure_risk` | Score a project's failure risk from stored checks and list the evidence for each point. |
| `get_reliability_report` | Report health share, SLO, latency percentiles, MTTR and wake success. Read-only. |
| `get_dependency_impact` | Show what is affected if a platform, service or project fails, such as neon or render. |
| `check_configuration_drift` | Compare profile files and database settings. Never returns secret values. |
| `get_deployment_changes` | List recent commits and failed runs, with the commits that came before each incident. |
| `assess_release_risk` | Rate the risk of releasing `head` over `base`. Reads GitHub only and deploys nothing. |
| `list_user_journeys` | List the read-only user journeys defined for registered projects. |
| `run_user_journey` | Run one read-only journey in Chromium now and store its result. |
| `run_failure_drill` | Test classification and wake policy with invented failures. Contacts no app. |
| `get_uptime_report` | Generate an observed availability report over the specified window. |
| `get_performance_report` | Generate a response-time and cold-start performance report. |
| `get_quota_status` | Return this profile's cycle usage and configured limits. |
| `get_cost_estimate` | Report measured AI calls. External bills are unavailable. |
| `generate_infrastructure_report` | Generate a combined infrastructure availability, performance, and cost report. |
| `get_scheduler_status` | Return scheduler health, mode, and kill-switch status. |
| `get_ai_provider_status` | Check configured AI providers and deterministic fallback availability. |
| `get_alert_history` | Return recent alert notifications. |
| `configure_notification_channel` | Select a local alert channel for --notify. Enabling requires configured credentials. |
| `send_test_notification` | Send a test notification through the configured channel. |

## Changes in 0.4

Use `get_scheduler_status` to check the connected server version. Both discovery tools accept `github_offset` to continue a partial scan. Check `stats.github.resume_offset` and retain the first result for comparison.

In `manage_registry`, preview `repository` with a slug and repo or `edit` with one current URL in urls and its replacement in new_url. Use `confirm=true` only after reviewing the change. The old address is retired and its history stays accessible.

For a client-rendered site pass `rendered=true` to `check_broken_links`. Review the unverified list separately from confirmed HTTP failures.

## 0.5.1 audit notes

- `verify_page_content` checks the public Space host or Streamlit app container. It counts separately in `content_checks`. A text match cannot establish prediction quality or login behavior.
- `get_project` labels retired and disabled addresses. Review trailing slash variants before changing a URL. Limit previews show usage and both limits. A retirement request for an unknown URL skips it.
- `get_dependency_impact` includes matching failed hosts from the last 500 checks. A failed request alone cannot prove a dependency caused an outage.
- DNS and transport problems may yield UNKNOWN. Inspect browser request counts and asset failures before diagnosing a deployment. A confirmed missing script or stylesheet can degrade a page. Missing Hugging Face organization avatars on Space pages, optional analytics failures and cancelled requests have separate counters.
- Reports retain the landing page HTTP status and show provider stage and application HTTP status where available. A Space can return a successful landing page while the runtime is down.

## 0.5 behavior

- `wake_my_apps` accepts slugs or project filters (priority and tag). It visits every active endpoint of each matching project once per cycle, with retries when needed. A tag on a project can cover several platforms. Dry run and the kill switch block this command. Only supported Streamlit apps and eligible free CPU Spaces get explicit wake attempts. Report ordinary startup separately from verified wake actions.
- SLEEPING, DOWN, AUTH_REQUIRED and QUOTA_EXHAUSTED override the score to zero. Stale, UNKNOWN, WAKING and RATE_LIMITED observations have no score. Other results use six equally weighted checks covering availability, HTTP, TLS, transfer within three seconds, rendering and runtime. An unrendered page cannot earn a clean runtime point. Coverage measures how many criteria have evidence.
- Generic transport timeouts get up to three attempts. After exhaustion the state is UNKNOWN. Render uses its cold-start policy. Browser observations include ten seconds of startup and up to three extra seconds for pending fetches and XHR. A first passive load can wait up to 15 additional seconds for WebAssembly. Open same-host Streamlit GET status polls are listed separately after successful rendering. Lab results include network error counts, pending requests and observed failing hosts.
- Discovery examines the latest 30 deployment records per repository within the request budget. An earlier successful URL from the same environment gets a `previous_success` field for review. Check the timestamp and current routing before approving it.
- Browser measurements are snapshots. FCP, LCP, observed transfer bytes, resource count and cumulative layout movement can be incomplete. CLS covers only the observed lab window. Portfolio indicators cannot prove ownership, resume accuracy or contact deliverability. Compare observed profiles against user-supplied references. Browser and link visits may wake apps.
- Start `wakequill watch` after confirming `deployment_watch` with providers and an interval of 1–720 hours. Private GitHub access requires explicit opt-in. Pass an empty provider list and confirm to disable. Reconfiguration resets candidate history. New URLs remain unverified. Provider removals are never inferred from incomplete scans.
- `watch --notify` uses the configured Telegram, email or webhook channels. The worker adds warnings about certificates expiring within 14 days, HTTP transfers above five seconds, and new candidate counts. Existing cooldowns and quiet hours apply.
- Use `export_audit(format="html")` to filter saved observations offline. Keep this file private. Bug reports omit the deployment address, page content and raw logs.
