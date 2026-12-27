from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from deployguard import cli
from deployguard.mcp import server
from deployguard.monitoring.http_checker import ApplicationState, _browser_verdict
from deployguard.monitoring.inventory import Inventory


def test_sources():
    items = {}
    inv = Inventory("github", "", items, [])
    inv.add("https://demo.vercel.app/**", "readme", "owner/portfolio")
    item = items["https://demo.vercel.app/"]
    assert item["repo"] is None
    inv.add(item["url"], "deployment", "owner/app")
    assert item["repo"] == "owner/app"
    inv.add(item["url"], "deployment", "owner/other")
    assert item["repo"] is None
    assert (
        _browser_verdict(ApplicationState.HEALTHY, "ready", {"api_errors": 1}, {}).state
        == ApplicationState.DEGRADED
    )


async def test_registry():
    url = "https://demo.example.org/"
    batch = [dict(slug="demo", url=url)] * 2
    assert (await server.bulk_register_projects(batch))["total_after"] == 1
    assert not (await server.manage_registry())["items"]
    assert (await server.bulk_register_projects(batch, True))["skipped"]
    await server.set_endpoint_limit(1, True)
    await server.manage_registry("retire", [url], True)
    assert (await server.bulk_register_projects(batch))["skipped"][0]["reason"] == "retired"
    await server.manage_registry("restore", [url], True)
    assert not (await server.manage_registry())["items"][0]["enabled"]
    await server.manage_registry("resume", [url], True)
    await server.manage_registry("move", [url], True, "new", "owner/new")
    with pytest.raises(ValueError):
        await server.bulk_register_projects(
            [dict(slug="another", url="https://another.example.org")], True
        )
    for kind in ("json", "csv", "markdown"):
        out = await server.export_audit(kind)
        assert out["counts"] == {"UNCHECKED": 1}
        assert url in Path(out["path"]).read_text(encoding="utf8")
    assert (await server.check_selected_projects(["new"]))["status"] == "preview"
    assert "error" in await server.verify_page_content("wrong", url, "Hello", True)


def test_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: cmd)
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(cli.subprocess, "run", run)
    result = CliRunner().invoke(cli.app, ["setup", "--claude", "--skip-browser"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".claude/skills/wakequill/SKILL.md").exists()
    assert run.call_args.args[0][-1] == "serve-mcp"


async def test_upgrade():
    from deployguard.database.session import get_engine, init_db

    await server.bulk_register_projects([dict(slug="keep", url="https://keep.example.org")], True)
    async with get_engine().begin() as conn:
        await conn.exec_driver_sql("DROP TABLE profile_options")
        await conn.exec_driver_sql("UPDATE alembic_version SET version_num='eeff289561f1'")
    await init_db()
    assert (await server.manage_registry())["items"][0]["slug"] == "keep"
