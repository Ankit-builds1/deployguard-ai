# DeployGuard AI

[![CI](https://github.com/Ankit-builds1/deployguard-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/Ankit-builds1/deployguard-ai/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB)
[![MIT license](https://img.shields.io/badge/License-MIT-276749)](LICENSE)

**Check whether a deployed app actually loads, investigate failures and verify recovery from your MCP client.**

DeployGuard runs on your machine. It gives your assistant [47 MCP tools](docs/tools.md), four resources and a [companion skill](skills/deployguard/SKILL.md). Each profile starts empty. SQLite stores your links and check history locally. No hosted DeployGuard service or AI API key is required.

[Quick start](#quick-start) · [Client setup](#connect-your-client) · [Tool catalog](docs/tools.md) · [Operations](docs/operations.md) · [Security](SECURITY.md)

## What does a health check tell you?

> Check my demo site. If it fails, show me what you observed before attempting recovery.

A server can return HTTP 200 while the browser displays a loading screen. DeployGuard checks the rendered page or the provider’s runtime state before marking a deployment healthy.

| Example observation | What to do next |
| --- | --- |
| The page rendered and the expected text appeared | Report which journey passed and when. |
| Chromium could not verify the page | Treat the result as inconclusive. Check the browser installation and retry. |
| A supported app is asleep | Preview the recovery plan and review the proposed action. |
| The provider rate limit was reached | Wait for the scheduled backoff. Avoid repeated checks. |

## Quick start

Install [uv](https://docs.astral.sh/uv/) and Git. The locked environment uses Python 3.12.

```sh
git clone https://github.com/Ankit-builds1/deployguard-ai.git
cd deployguard-ai
uv sync --frozen
uv run --frozen deployguard init-db
uv run --frozen deployguard install-browser
uv run --frozen deployguard status
```

The browser command downloads Chromium. On Linux you may also need `uv run playwright install --with-deps chromium` for system libraries.

To build a wheel, run `uv build`. From the resulting `dist` directory, run `uv tool install --python 3.12 ./deployguard_ai-0.1.0-py3-none-any.whl`, then `deployguard init-db` and `deployguard install-browser`. For temporary use, run `uvx --python 3.12 --from /absolute/path/to/deployguard_ai-0.1.0-py3-none-any.whl deployguard-mcp`. No public package release is required.

## Connect your client

Use the absolute path to `.venv/bin/deployguard-mcp` on Linux or macOS, or `.venv/Scripts/deployguard-mcp.exe` on Windows. For a tool installation, find the executable under `uv tool dir --bin`. Replace the sample paths below. Forward slashes work on Windows.

For Claude Desktop, Cursor or Gemini CLI, merge this entry into the client’s MCP configuration.

```json
{
  "mcpServers": {
    "deployguard": {
      "command": "/absolute/path/to/deployguard-mcp",
      "args": []
    }
  }
}
```

For VS Code, use this MCP configuration.

```json
{
  "servers": {
    "deployguard": {
      "type": "stdio",
      "command": "/absolute/path/to/deployguard-mcp"
    }
  }
}
```

For Codex, add this entry to your TOML configuration.

```toml
[mcp_servers.deployguard]
command = "/absolute/path/to/deployguard-mcp"
tool_timeout_sec = 900
```

Restart the client and ask it to list DeployGuard projects. Expect an empty list. The server also provides four resources and a demo preparation prompt.

For clients that support skills, copy [skills/deployguard](skills/deployguard/SKILL.md) into your skills directory or run `uv run --frozen deployguard install-skill ~/.agents/skills` with the directory of your choice. The skill guides tool selection and approval. Connect the MCP server separately.

## How a check works

```mermaid
flowchart LR
    A[MCP client and skill] --> B[Local MCP server]
    B --> C[Monitoring worker]
    D[Optional watcher] --> C
    C --> E[HTTP and TLS]
    E --> F[Chromium or provider runtime]
    F --> G[(Local SQLite)]
    G --> H[Incident history and reports]
    H --> B
    C -. Opt in .-> I[Alert channels]
```

| Task | Start with | Follow up with |
| --- | --- | --- |
| Manage deployments | `list_projects` | `register_project`, `update_project` |
| Check availability | `check_project_health` | `run_user_journey`, `check_ssl_certificate` |
| Investigate an incident | `get_incident_history` | `diagnose_incident`, `get_deployment_changes` |
| Recover a sleeping app | `plan_recovery` | `recover_project`, `verify_recovery` |
| Prepare for a demo | `schedule_demo_readiness` | `get_scheduler_status` |
| Review reliability | `get_reliability_report` | `get_performance_report`, `get_failure_risk` |

## Check an app

> Register my site at https://app.example.org/ as “Example” with slug example. Check it once and show the evidence. Do not attempt recovery.

Replace the sample URL with a link you control. Use HTTPS without credentials, query parameters or fragments. DeployGuard recognizes Render, Streamlit, Hugging Face Spaces, Vercel and GitHub Pages. Custom domains get generic web checks.

To import multiple links, save a JSON array in a private file named `links.json`.

```json
[
  {"slug":"site","name":"Website","url":"https://app.example.org/"},
  {"slug":"docs","url":"https://docs.example.org/","github_repo":"owner/repository"}
]
```

Review the file first. From a source checkout, prefix these commands with `uv run --frozen`.

```sh
deployguard import-links links.json --confirm
deployguard monitor-once --slug site
deployguard status
```

Use `update_project` to change a name, priority or enabled state. Register another link with the same slug to add an endpoint. Removing a project with `remove=true` and `confirm=true` deletes its endpoint history. Job summaries, notifications, backups and audit records have separate retention. Discovered GitHub candidates require explicit registration.

## Run scheduled checks

Run `deployguard watch` in a separate terminal to execute saved schedules. Keep the process running through any demo window. Run `deployguard status` to inspect its heartbeat, monthly usage and latest result.

| Default | Behavior |
| --- | --- |
| Transport | Local stdio. Optional HTTP requires a loopback address and bearer token. |
| Profile | `~/.deployguard`. Set an absolute `DEPLOYGUARD_HOME` for a separate profile. |
| Limits | 20 endpoints and 1,000 worker cycles per UTC month. |
| Recovery | Dry run. A normal page visit can still wake some services. |
| Notifications | Opt in with `--notify` after configuring a channel. |
| Diagnosis | Local rules. External AI providers are optional. |

Only check public deployments you own or have permission to test. Enabling alerts or external model providers can send data outside your machine. Keep credentials in the private profile and review the [operations guide](docs/operations.md) before enabling live recovery.

## Understand the results

- Checks verify rendered pages with Chromium or check the provider runtime for Spaces. HTTP success alone can leave a result UNKNOWN. A page load does not prove that a user workflow works.
- Stored project status becomes STALE after 12 hours. Availability measures the healthy share of conclusive observations. Unknown observations are reported separately. This measures samples, not elapsed uptime.
- Reliability and performance use nearest-rank latency percentiles. Open incidents count even if they started before the report window. Risk scores use rules. Provider bills are unavailable.
- A completed check can find a down app. Inspect the returned states. A nonzero CLI exit can indicate an incomplete check, skipped cycle or failed alert.

Read the [operations guide](docs/operations.md) before enabling alerts or live recovery. See also [security](SECURITY.md), [contributing](CONTRIBUTING.md), [changes](CHANGELOG.md) and the [MIT license](LICENSE).
