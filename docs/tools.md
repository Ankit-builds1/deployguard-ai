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
