# WakeQuill

**Deployment monitoring for AI assistants**  ·  Python 3.12  ·  [MIT license](https://github.com/Ankit-builds1/wakequill/blob/main/LICENSE)  ·  [CI results](https://github.com/Ankit-builds1/wakequill/actions/workflows/ci.yml)

Ask your assistant whether your apps actually load. WakeQuill checks rendered pages, records incidents and verifies recovery. It runs locally with SQLite and Chromium. Each installation starts with an empty registry. No hosting account or AI key is required.

[Install](#install-without-cloning) · [MCP setup](#connect-your-mcp-client) · [Install the skill](#install-the-skill) · [47 tools](https://github.com/Ankit-builds1/wakequill/blob/main/docs/tools.md) · [Operations](https://github.com/Ankit-builds1/wakequill/blob/main/docs/operations.md)

> Check my demo site. Tell me which page loaded, what failed and when you checked it. Ask before waking a sleeping app.

## Install without cloning

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) once. Choose either the temporary or persistent installation. Both use the same [versioned wheel](https://github.com/Ankit-builds1/wakequill/releases/tag/v0.1.0).

### Run with uvx

```sh
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill install-browser
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill status
```

The first command downloads Chromium. The second creates your profile and reports the last run. A new profile shows zero cycles.

### Install once for shorter commands

```sh
uv tool install --python 3.12 https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl
wakequill install-browser
wakequill status
```

If the command is missing, run `uv tool update-shell` and restart the terminal. On Linux you may also need Playwright’s Chromium system libraries.

## Connect your MCP client

For a persistent installation, use `wakequill` as the command and `serve-mcp` as its argument. For temporary use, replace the command with `uvx` and use these arguments in order.

```json
["--python", "3.12", "--from", "https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl", "wakequill", "serve-mcp"]
```

**Codex** · Add this entry to your TOML configuration.

```toml
[mcp_servers.wakequill]
command = "wakequill"
args = ["serve-mcp"]
tool_timeout_sec = 900
```

**Claude Desktop, Cursor and Gemini CLI** · Merge this entry into your MCP configuration.

```json
{
  "mcpServers": {
    "wakequill": {
      "command": "wakequill",
      "args": ["serve-mcp"]
    }
  }
}
```

**VS Code** · Use a `servers` entry in your MCP configuration.

```json
{
  "servers": {
    "wakequill": {
      "type": "stdio",
      "command": "wakequill",
      "args": ["serve-mcp"]
    }
  }
}
```

Restart your client. Ask it to list WakeQuill projects. Expect an empty list on first use. If a desktop client cannot find the executable, supply its absolute path from `uv tool dir --bin`.

## Install the skill

The [companion skill](https://github.com/Ankit-builds1/wakequill/blob/main/skills/wakequill/SKILL.md) guides your assistant through registration, evidence gathering and recovery approval. Connect the MCP server separately.

```sh
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill install-skill
```

With a persistent installation, use `wakequill install-skill`. The default destination is `~/.agents/skills/wakequill`. For another skills directory, pass its parent explicitly, for example `wakequill install-skill ~/.claude/skills`. The installer refuses to overwrite existing files.

Restart the client and try **$wakequill list my apps and explain the latest check**.

## Upgrading from DeployGuard AI

WakeQuill preserves the existing `~/.deployguard` profile, `DEPLOYGUARD_*` settings and legacy command aliases. Replace the previous client entry to avoid starting two copies. The package exposes 47 tools, four resources and one demo prompt.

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

Review the file first. These commands assume a persistent installation. For a source checkout, prefix each command with `uv run --frozen`.

```sh
wakequill import-links links.json --confirm
wakequill monitor-once --slug site
wakequill status
```

Use `update_project` to change a name, priority or enabled state. Register another link with the same slug to add an endpoint. Removing a project with `remove=true` and `confirm=true` deletes its endpoint history. Job summaries, notifications, backups and audit records have separate retention. Discovered GitHub candidates require explicit registration.

## Run scheduled checks

Run `wakequill watch` in a separate terminal to execute saved schedules. Keep the process running through any demo window. Run `wakequill status` to inspect its heartbeat, monthly usage and latest result.

| Default | Behavior |
| --- | --- |
| Transport | Local stdio. Optional HTTP requires a loopback address and bearer token. |
| Profile | `~/.deployguard`. Set an absolute `DEPLOYGUARD_HOME` for a separate profile. |
| Limits | 20 endpoints and 1,000 worker cycles per UTC month. |
| Recovery | Dry run. A normal page visit can still wake some services. |
| Notifications | Opt in with `--notify` after configuring a channel. |
| Diagnosis | Local rules. External AI providers are optional. |

Only check public deployments you own or have permission to test. Enabling alerts or external model providers can send data outside your machine. Keep credentials in the private profile and review the [operations guide](https://github.com/Ankit-builds1/wakequill/blob/main/docs/operations.md) before enabling live recovery.

## Understand the results

- Checks verify rendered pages with Chromium or check the provider runtime for Spaces. HTTP success alone can leave a result UNKNOWN. A page load does not prove that a user workflow works.
- Stored project status becomes STALE after 12 hours. Availability measures the healthy share of conclusive observations. Unknown observations are reported separately. This measures samples, not elapsed uptime.
- Reliability and performance use nearest-rank latency percentiles. Open incidents count even if they started before the report window. Risk scores use rules. Provider bills are unavailable.
- A completed check can find a down app. Inspect the returned states. A nonzero CLI exit can indicate an incomplete check, skipped cycle or failed alert.

Read the [operations guide](https://github.com/Ankit-builds1/wakequill/blob/main/docs/operations.md) before enabling alerts or live recovery. See also [security](https://github.com/Ankit-builds1/wakequill/blob/main/SECURITY.md), [contributing](https://github.com/Ankit-builds1/wakequill/blob/main/CONTRIBUTING.md), [changes](https://github.com/Ankit-builds1/wakequill/blob/main/CHANGELOG.md) and the [MIT license](https://github.com/Ankit-builds1/wakequill/blob/main/LICENSE).
