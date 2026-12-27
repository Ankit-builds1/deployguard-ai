<h1 align="center">✦&nbsp; WakeQuill</h1>

<p align="center"><strong>Deployment health checks for MCP clients</strong><br>
47 tools &nbsp;·&nbsp; 4 resources &nbsp;·&nbsp; 1 companion skill &nbsp;·&nbsp; Python 3.12</p>

<p align="center">
<a href="#quick-start">Quick start</a> &nbsp; / &nbsp;
<a href="#connect-your-mcp-client">Client setup</a> &nbsp; / &nbsp;
<a href="#install-the-skill">Skill</a> &nbsp; / &nbsp;
<a href="docs/tools.md">Tool reference</a> &nbsp; / &nbsp;
<a href="docs/operations.md">Operations</a> &nbsp; / &nbsp;
<a href="LICENSE">MIT license</a>
</p>

---

> **“Is my demo ready?”** Check the site, verify that the page renders and tell me which step failed. Ask before waking a sleeping app.

WakeQuill lets your assistant check public deployments from your own computer. It records observations in SQLite, runs browser checks in Chromium and keeps a history of incidents and recovery attempts. You can start with one https://github.com/Ankit-builds1/wakequill. No hosted server, cloud database or AI key is required.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). These commands use the [GitHub release](https://github.com/Ankit-builds1/wakequill/releases/tag/v0.1.0) directly. You can run them from any directory.

**1. Prepare the browser and check your profile**

```sh
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill install-browser
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill status
```

A new profile shows zero cycles. On Linux, Chromium may also require system libraries.

**2. Start the MCP server**

```sh
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill serve-mcp
```

The server waits for an MCP client over standard input and output. For everyday use, let your client start it with the [configuration below](#connect-your-mcp-client). You can close the manually started process with Ctrl+C.

**3. Add the optional skill**

```sh
uvx --python 3.12 --from https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl wakequill install-skill
```

Restart your assistant, then ask it to list WakeQuill projects. An empty list confirms the client can talk to a fresh profile. The skill helps the assistant choose tools, interpret evidence and ask before taking a live recovery action.

<details>
<summary><strong>Prefer a persistent installation?</strong></summary>

```sh
uv tool install --python 3.12 https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl
wakequill install-browser
wakequill status
```

If the command is missing, run `uv tool update-shell` and restart your terminal. Use `wakequill` as the client command with `["serve-mcp"]` as its arguments.

</details>

## Connect your MCP client

These examples launch the server through `uvx`. Choose the format for your client. The first launch may take longer while uv downloads dependencies.

**Codex** · Add this entry to your TOML configuration.

```toml
[mcp_servers.wakequill]
command = "uvx"
args = ["--python", "3.12", "--from", "https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl", "wakequill", "serve-mcp"]
startup_timeout_sec = 120
tool_timeout_sec = 900
```

**Claude Desktop, Cursor and Gemini CLI** · Merge this entry into your MCP configuration.

```json
{
  "mcpServers": {
    "wakequill": {
      "command": "uvx",
      "args": ["--python", "3.12", "--from", "https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl", "wakequill", "serve-mcp"]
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
      "command": "uvx",
      "args": ["--python", "3.12", "--from", "https://github.com/Ankit-builds1/wakequill/releases/download/v0.1.0/wakequill-0.1.0-py3-none-any.whl", "wakequill", "serve-mcp"]
    }
  }
}
```

Restart your client. Ask it to list WakeQuill projects. Expect an empty list on first use. If a desktop client cannot find the executable, use the absolute path returned by `which uvx` on macOS or Linux, or `(Get-Command uvx).Source` in PowerShell.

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

| Evidence | Interpretation | Next step |
| --- | --- | --- |
| HTTP 200, browser check inconclusive | The server responded. Rendering is still unverified. | Check Chromium and run a browser smoke test. |
| Page rendered, journey failed | The home page loaded, but a configured interaction failed. | Inspect the failing step before a demo. |
| Last observation is stale | The previous result no longer represents current health. | Request a fresh check or inspect the watcher heartbeat. |
| Wake requested, recovery unverified | The app may still be starting. | Check recovery history before repeating any action. |

### Reporting rules

- Checks verify rendered pages with Chromium or check the provider runtime for Spaces. HTTP success alone can leave a result UNKNOWN. A page load does not prove that a user workflow works.
- Stored project status becomes STALE after 12 hours. Availability measures the healthy share of conclusive observations. Unknown observations are reported separately. This measures samples, not elapsed uptime.
- Reliability and performance use nearest-rank latency percentiles. Open incidents count even if they started before the report window. Risk scores use rules. Provider bills are unavailable.
- A completed check can find a down app. Inspect the returned states. A nonzero CLI exit can indicate an incomplete check, skipped cycle or failed alert.

Read the [operations guide](https://github.com/Ankit-builds1/wakequill/blob/main/docs/operations.md) before enabling alerts or live recovery. See also [security](https://github.com/Ankit-builds1/wakequill/blob/main/SECURITY.md), [contributing](https://github.com/Ankit-builds1/wakequill/blob/main/CONTRIBUTING.md), [changes](https://github.com/Ankit-builds1/wakequill/blob/main/CHANGELOG.md) and the [MIT license](https://github.com/Ankit-builds1/wakequill/blob/main/LICENSE).
