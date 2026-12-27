# WakeQuill 0.4 verification

The baseline was tag v0.3.0. The review combined source inspection, focused baseline probes and the existing registry and inventory tests. The regression suite uses disposable databases, controlled Chromium pages and simulated provider responses. It does not replay private deployments.

| # | 0.3.0 finding | 0.4.0 behavior |
|---|---|---|
| 1 | Asset failures disappeared from blank-page evidence. | Retry same-host scripts and stylesheets twice. Persistent failures produce UNKNOWN and a path without query parameters. |
| 2 | API errors counted only on the page host. | Include cross-host fetch and XHR failures, identify dependency hosts and lower confidence. These can include optional third-party services. |
| 3 | Only the Streamlit hostname selected widget checks. | Detect Streamlit and Gradio elements on other hosts. |
| 4 | A running Space was assessed through its runtime stage. | Check the public hf.space host when available. Keep wrapper status, app response and redacted runtime errors distinct. |
| 5 | Markdown bold suffixes were already trimmed during discovery. | Also reject literal asterisks at registration. |
| 6 | Quota errors returned partial results without a resume position. | Read all homepage fields on each fetched page first. Return listing counts, quota headers and a resume offset. Save partial results before resuming. |
| 7 | Move and repair existed. Replacing an address and correcting an existing repository were incomplete. | Retain history on the retired address, allow repository corrections and report ignored registration fields. |
| 8 | README-only ownership was already removed. | Keep mentions separate from ranked evidence. Preserve ambiguous matches for review. |
| 9 | Distinct README paths produced multiple candidates. | Group subordinate paths while keeping registered links, provider records, Spaces and distinct Pages projects. |
| 10 | Transport failures could count as broken links. | Retry and mark unresolved transport failures unverified. |
| 11 | Only initial HTML contributed links. | Optionally collect rendered anchors and check navigation before assets. |
| 12 | Timing included local setup and redirect validation. The exact cause of the original latency spike remains unconfirmed. | Measure each HTTP exchange from header send to body read. A simulated four-second startup delay is excluded. Network and event-loop delays can still affect results. |
| 13 | Diagnosis did not retrieve local incident records. | Match provider messages, include relevant causes and actions, and lower confidence for uncertain states. |
| 14 | Retirement already excluded URLs from discovery and capacity. | Retain that behavior for address replacements. |
| 15 | Individual approval flags were absent from project lists. | Show enabled and approved on each endpoint. |
| 16 | Invalid project selections started a worker cycle. | Validate selected projects before acquiring a cycle. |
| 17 | Server identity used the framework version. | Verify package version over stdio and HTTP, in scheduler status and through the CLI. |
| 18 | Skill installation refused existing folders. | Explicit upgrade backs up the previous folder. |
| 19 | The introduction was fixed but relative links remained. | Absolute repository links with CI checks for local targets. |
| 20 | Fleet sample count ignored time span. | Require at least 20 conclusive samples over 24 hours for both fleet and endpoint targets. |

Run `uv run pytest` with Playwright Chromium installed. The focused cases are in `tests/integration/test_v04.py`, alongside the earlier inventory, registry, operations and transport tests.
