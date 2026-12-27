<h1 align="center">✦&nbsp; WakeQuill</h1>

<p align="center"><strong>Deployment health checks for MCP clients</strong><br>
54 tools &nbsp;·&nbsp; 4 resources &nbsp;·&nbsp; 1 companion skill &nbsp;·&nbsp; Python 3.12</p>

<p align="center">
<a href="https://pypi.org/project/wakequill/">PyPI</a> &nbsp; / &nbsp;
<a href="#quick-start">Quick start</a> &nbsp; / &nbsp;
<a href="#connect-your-mcp-client">Client setup</a> &nbsp; / &nbsp;
<a href="#install-the-skill">Skill</a> &nbsp; / &nbsp;
<a href="docs/tools.md">Tool reference</a> &nbsp; / &nbsp;
<a href="docs/operations.md">Operations</a> &nbsp; / &nbsp;
<a href="LICENSE">MIT license</a>
</p>

---

> **“Is my demo ready?”** Check the site, verify that the page renders and tell me which step failed. Ask before waking a sleeping app.

WakeQuill lets your assistant check public deployments from your own computer. It records observations in SQLite, runs browser checks in Chromium and keeps a history of incidents and recovery attempts. Start with one public HTTPS link. No hosted server, cloud database or AI key is required.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Run these commands from any directory. `uvx` fetches [WakeQuill from PyPI](https://pypi.org/project/wakequill/) and manages the Python environment for you.

### Claude Code

With the Claude Code CLI on your PATH, run this once.

```sh
uvx --python 3.12 wakequill@0.3.0 setup --claude
```

Setup creates your local profile, downloads Chromium, installs the skill in `~/.claude/skills/wakequill` and registers a user-level MCP server. Restart Claude Code and check `/mcp`. A fresh profile has no projects. Replace the example below with a public URL you control.

> Add https://demo.example.org as demo. Show me the registration preview first. After I approve it, check the page once and verify that “Welcome” is visible. Skip recovery.

### Claude Desktop, Codex and other clients

```sh
uvx --python 3.12 wakequill@0.3.0 setup
```

This installs the skill in `~/.agents/skills/wakequill` and prints the MCP configuration. Merge it into your [client settings](#connect-your-mcp-client). Clients that do not load local skills can use the MCP tools directly. Use `--skip-browser` if Chromium is already installed for this Playwright version. Linux may require additional browser libraries.

### Upgrade from 0.2

Back up your profile and stop any running worker. For an existing unpinned uvx entry, run `uvx --refresh-package wakequill --python 3.12 wakequill status` and restart the client. Change pinned entries to `wakequill@0.3.0`. The profile upgrades on first use. Setup preserves existing skills. To refresh the Claude Code skill, move the old wakequill folder outside the skills directory, then run `uvx --python 3.12 wakequill@0.3.0 install-skill ~/.claude/skills`.

### Audit a portfolio

> Discover my GitHub deployments for USERNAME. Show README mentions separately from repository evidence. Preview the URLs and remaining slots. Wait for approval before registering or visiting anything. Check only my selected projects, skip recovery and export a Markdown report.

The same URL can appear in several repositories. Deployment and Pages records take precedence over hosting integrations and homepage fields. Ties stay unresolved. Frontend and backend suggestions are hints for review. Use `manage_registry` to inspect older records, repair Markdown suffixes, move links or retire obsolete deployments. Restoring a retired endpoint leaves it paused.

```sh
uvx --python 3.12 wakequill registry
uvx --python 3.12 wakequill report --format csv
```

Reports use saved observations and flag checks older than 12 hours. Keep exports private if they contain internal project names or links. A visit can wake a sleeping app even when recovery is off.

<details>
<summary><strong>Prefer a persistent installation?</strong></summary>

```sh
uv tool install --python 3.12 wakequill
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
args = ["--python", "3.12", "wakequill", "serve-mcp"]
startup_timeout_sec = 120
tool_timeout_sec = 900
```

**Claude Desktop, Cursor and Gemini CLI** · Merge this entry into your MCP configuration.

```json
{
  "mcpServers": {
    "wakequill": {
      "command": "uvx",
      "args": ["--python", "3.12", "wakequill", "serve-mcp"]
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
      "args": ["--python", "3.12", "wakequill", "serve-mcp"]
    }
  }
}
```

Restart your client. Ask it to list WakeQuill projects. Expect an empty list on first use. If a desktop client cannot find the executable, use the absolute path returned by `which uvx` on macOS or Linux, or `(Get-Command uvx).Source` in PowerShell.

## Install the skill

The [companion skill](https://github.com/Ankit-builds1/wakequill/blob/main/skills/wakequill/SKILL.md) guides your assistant through registration, evidence gathering and recovery approval. Connect the MCP server separately.

```sh
uvx --python 3.12 wakequill install-skill
```

With a persistent installation, use `wakequill install-skill`. The default destination is `~/.agents/skills/wakequill`. For another skills directory, pass its parent explicitly, for example `wakequill install-skill ~/.claude/skills`. The installer refuses to overwrite existing files.

Restart the client and try **$wakequill list my apps and explain the latest check**.

## Upgrading from DeployGuard AI

WakeQuill preserves the existing `~/.deployguard` profile, `DEPLOYGUARD_*` settings and legacy command aliases. Replace the previous client entry to avoid starting two copies. The package exposes 54 tools, four resources and one demo prompt.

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

## Discover your deployments

WakeQuill includes account discovery directly to the MCP server and CLI. No other MCP server is required. For an existing uvx setup, refresh the tool with `uvx --refresh-package wakequill --python 3.12 wakequill status` and restart the client. For a persistent installation, run `uv tool upgrade wakequill`.

> $wakequill Find my deployments on GitHub, Render and Vercel. Include private repositories I have granted access to. Group duplicates and show the source of each URL. Ask me which links to register, then check those projects once without recovery.

For public GitHub repositories, supply a username. To include private repositories or hosting accounts, put the relevant credentials in `~/.deployguard/.env` or your process environment. Restart the MCP client after changing settings. Never paste tokens into a prompt.

| Source | Settings | What WakeQuill reads |
| --- | --- | --- |
| GitHub | `GITHUB_USERNAME` or `GITHUB_TOKEN` | Repository homepages, Pages, known hosting links in READMEs and recent production deployments |
| Vercel | `VERCEL_TOKEN`, optional `VERCEL_TEAM_ID` | Production aliases in the selected scope |
| Render | `RENDER_TOKEN` | Public service URLs |
| Netlify | `NETLIFY_TOKEN` | Site HTTPS URLs |
| Cloudflare Pages | `CLOUDFLARE_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | Pages project domains |
| Hugging Face | `HUGGINGFACE_TOKEN` | Public Spaces under the authenticated user |

Use read-only access where available. GitHub needs access to the selected repositories and permission to read metadata, contents, Pages and deployments for the corresponding sources. With private discovery enabled, omit the username to include accessible organizations or supply a username to filter by owner.

### Command line

Run discovery in a private working directory. The optional output file contains new candidates only. WakeQuill will not overwrite an existing file.

```sh
uvx --python 3.12 wakequill discover --username YOUR_GITHUB_NAME --output public.json
```

For private GitHub and selected hosting accounts, choose the providers you configured.

```sh
uvx --python 3.12 wakequill discover --include-private --providers github,vercel,render,netlify,cloudflare,huggingface --output review.json
```

Review the JSON before import. Run `uvx --python 3.12 wakequill import-links review.json --preview` with your filename to check capacity. Remove third-party links, obsolete sites and previews. A README mention alone does not establish ownership. Registration accepts up to 50 endpoints per profile by default. Use the slug of a selected project for a single check, or omit `--slug` to check all enabled projects.

```sh
uvx --python 3.12 wakequill import-links review.json --confirm
uvx --python 3.12 wakequill monitor-once --slug YOUR_SLUG
```

**Coverage and privacy.** Discovery never contacts candidate sites. Results can include private repository names and public URLs from private repositories. MCP results are visible to your AI client. Use the CLI if you want to review them locally. Only public HTTPS deployments can be monitored. Provider credentials are never forwarded to apps.

Discovery follows account pagination with a limit of 500 requests and 180 seconds per provider. GitHub examines the first 250,000 README characters and the latest 30 deployment records per repository. It checks the latest status of the newest production deployment per environment. Missing permissions, rate limits or timeouts can yield partial results. Review the errors and provider counts. Undocumented URLs and other hosting accounts may require manual registration.

## Use your own links

Each person runs WakeQuill with their own local profile. Give the assistant a public link you control. For example, replace the URL below with your deployment and choose a short lowercase slug.

> $wakequill Register https://portfolio.example.org/ as Portfolio with slug portfolio. Check it once and show the time, status and browser evidence. Ask me before attempting recovery.

After registration, you can refer to the app by its slug. Try “Check portfolio again” or “Show the reliability report for portfolio over the last seven days.” For several sites, use the JSON import below.

### Import several deployments

Use HTTPS without credentials, query parameters or fragments. WakeQuill recognizes Render, Streamlit, Hugging Face Spaces, Vercel and GitHub Pages. Custom domains get generic web checks.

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
| Limits | 50 endpoints and 1,000 worker cycles per UTC month. |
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
