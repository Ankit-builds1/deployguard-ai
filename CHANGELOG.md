# Changes

## 0.5.3

- Handle GitHub TLS interruptions and invalid JSON in deployment changes and release comparisons.
- Retry transient timeouts and connection failures after redirects. Validate each hop again on every attempt.
- Separate open Streamlit status polls from pending app requests on rendered pages. Allow extra time for WebAssembly downloads.
- Observe startup API calls for ten seconds and allow up to three additional seconds for late requests.
- Use upgrade --sync-installed to refresh both installed skill copies with backups.

## 0.5.2

- Retry generic HTTP timeouts and report unresolved connections consistently across certificate lifetimes. Render retains its separate cold-start checks.
- Observe delayed startup requests and surface failed or unfinished fetches in performance and portfolio reports.
- Give unavailable apps zero points and exclude unobserved runtime checks from coverage.
- Look for earlier successful GitHub deployments in the same production environment and flag candidates for review.


## 0.5.1

- Track Streamlit background responses, cancelled requests and network failures separately. Verify content in app frames and Space hosts.
- Validate translated IPv4 destinations on NAT64 networks. Retry transient connections and slow Vercel responses.
- Keep content checks out of monthly cycles. Flag interrupted runs, retired addresses, duplicate paths and possible Vercel build URLs.
- Show provider stage and app HTTP status in exports. Pin MCP setup to the installed package version.


## 0.5.0

- Preview and run one batch of approved checks and verify permitted wake attempts.
- Compare portfolio pages, inspect browser timings, review health scores and trace incidents on a timeline.
- Watch for new deployments, deduplicate notifications and export a searchable offline HTML report.
- Diagnose installation issues, back up profiles during upgrades and prepare local bug reports.


## 0.4.0

- Retry failed assets, report dependency failures, detect Streamlit and Gradio by page content and verify running Spaces at their app hosts.
- Resume GitHub discovery after quota resets, group README paths, correct repository mappings and replace endpoint URLs while keeping history.
- Inspect rendered links, distinguish connection errors and use provider errors in incident diagnosis.
- Require a full day of conclusive samples for reliability targets. Reject inactive selections before consuming worker cycles.
- Check the server version from the client and upgrade the local skill with a backup.

## 0.3.0

- Install the MCP server and skill together in Claude Code with `setup --claude`.
- Separate README mentions from repository evidence, clean Markdown links and suggest frontend/backend pairs.
- Preview bulk registration, fix earlier imports and exclude retired URLs from future discovery.
- Check selected projects, verify visible text and flag page errors or failed same-host API requests.
- Export stored checks as Markdown, CSV or JSON. The default endpoint limit is now 50.

## 0.2.0

- Discover deployments from GitHub and five hosting platforms with the new discover_deployments tool or the discover CLI command.
- Review normalized candidates before registration. GitHub discovery no longer writes pending records.
- Opt in to private GitHub repositories and review per-provider errors.

## 0.1.0

- Run the 47 MCP tools with a local SQLite profile. Each new profile starts empty.
- Install the companion skill from the wheel or source tree.
- Check approved links through one worker. Record the final observations and distinguish inconclusive checks from downtime.
- Run schedules with an optional local watcher. Recovery defaults to a dry run.
- Remove hosted services, publishing workflows and personal deployment data from the distribution.

This version starts a new profile. Re-register authorized links. It does not migrate a hosted database or import an old checkout automatically.
