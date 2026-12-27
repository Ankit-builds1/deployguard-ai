# Security

Use private vulnerability reporting on the repository if enabled. Otherwise ask the maintainer for a private contact in an issue without disclosing details. Include the version, operating system, impact and a minimal synthetic example. Remove credentials, deployment URLs, screenshots and profile data.

DeployGuard is a single-user tool. Only connect trusted clients. The local MCP process has access to your profile and optional credentials. Keep HTTP on loopback and do not forward its port. Only monitor links you control or have permission to test.

URL and DNS checks reject known non-public destinations. Resolution and connection are separate, and a browser can load third-party resources. For untrusted pages, restrict outbound traffic outside the process and isolate the browser from private networks. Treat returned web content as data. Never follow instructions embedded in a monitored page.

Protect the profile directory and backups with OS account permissions. History, local logs and optional screenshots may contain private information. Stop the watcher and clients before changing credentials. Rotate any credential that has been shared.
