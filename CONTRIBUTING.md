# Contributing

Use Python 3.12 and uv. Run these commands from the checkout.

```sh
uv sync --frozen
uv run playwright install chromium
uv run ruff format --check src tests
uv run ruff check src tests
uv run mypy src
uv run bandit -q -r src
uv run pytest
uv build
```

Use temporary profiles and mocked providers for tests. Avoid real credentials, public deployments and personal fixtures. Add a regression test for every behavior change. Keep the MCP tool names stable and update the tool catalog, skill and examples if behavior changes. Include the platform, commands run and any checks you skipped in your pull request.
