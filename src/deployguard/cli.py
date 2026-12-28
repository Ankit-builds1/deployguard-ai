"""Local profile and monitoring commands."""

import asyncio
import json
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import typer
from filelock import FileLock, Timeout
from sqlalchemy import delete

from deployguard import __version__
from deployguard.config.settings import get_settings
from deployguard.database import models as db
from deployguard.database.session import get_session
from deployguard.registry import initialize, profile_lock, register

app = typer.Typer(no_args_is_help=True, help="Manage your local WakeQuill profile.")


@app.callback(invoke_without_command=True)
def version_info(version: bool = typer.Option(False, "--version", is_eager=True)):
    """Show the installed WakeQuill version."""
    if version:
        typer.echo(f"WakeQuill {__version__}")
        raise typer.Exit()


def emit(data):
    typer.echo(json.dumps(data, default=str, ensure_ascii=False))


def run(operation):
    async def ready():
        await initialize()
        return await operation()

    try:
        return asyncio.run(ready())
    except Timeout as exc:
        raise typer.BadParameter("Profile busy. Retry after the current operation.") from exc
    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def init_db():
    """Create the local profile without registering any projects."""
    asyncio.run(initialize())
    typer.echo(str(get_settings().project_root))


@app.command()
def serve_mcp(transport: str = "stdio"):
    """Run the MCP server on stdio or authenticated loopback HTTP."""
    from deployguard.mcp.server import run_server

    if transport not in {"stdio", "http"}:
        raise typer.BadParameter("Choose stdio or http")
    run_server(transport)


@app.command()
def status():
    """Report monthly usage, last worker result and watcher heartbeat."""
    from deployguard.scheduler.lease import usage

    emit({"version": __version__, **run(usage)})


@app.command()
def discover(
    username: str | None = None,
    providers: str = "github",
    include_private: bool = False,
    github_offset: int = 0,
    output: Path | None = None,
):
    """Preview comma-separated account sources. Optionally write a reviewable import file."""
    from deployguard.monitoring.inventory import discover as inventory

    sources = [p.strip().lower() for p in providers.split(",")]
    result = run(lambda: inventory(sources, username, include_private, github_offset))
    if output and result.get("items"):
        rows = [
            {"slug": item["slug"], "url": item["url"], "github_repo": item["repo"]}
            for item in result["items"]
            if not item["already_registered"]
        ]
        if rows:
            import os

            try:
                with os.fdopen(
                    os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                    "w",
                    encoding="utf8",
                ) as f:
                    json.dump(rows, f, indent=2)
            except OSError as exc:
                raise typer.BadParameter("Choose a new writable file") from exc
            result["exported"] = len(rows)
    emit(result)
    if result["status"] != "ok":
        raise typer.Exit(1)


@app.command()
def import_links(
    path: Path = typer.Argument(exists=True, dir_okay=False),
    confirm: bool = False,
    preview: bool = False,
):
    """Import a JSON array of {slug, url, name?, github_repo?} in one transaction."""
    if confirm == preview:
        raise typer.BadParameter("Choose --preview or --confirm")

    async def apply():
        items = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(items, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("url"), str)
            or not isinstance(item.get("slug"), str)
            for item in items
        ):
            raise ValueError("Expected a list of deployment objects with slug and url")
        return await register(items, preview=preview)

    emit(run(apply))


@app.command()
def monitor_once(slug: str | None = None, notify: bool = False, recover: bool = False):
    """Check the registry once. Opt in to configured alerts and policy-approved wakes."""
    from deployguard.monitoring.cloud import monitor_once as check

    result = run(lambda: check(projects={slug} if slug else None, notify=notify, recover=recover))
    emit(result)
    if (
        not result.get("checked")
        or result.get("failed_stages")
        or result.get("unverified")
        or result.get("alert_failed")
        or result.get("telegram") in {"failed", "skipped_unconfigured"}
        or any(not j["passed"] for j in result.get("journeys", []))
    ):
        raise typer.Exit(1)


@app.command()
def watch(notify: bool = False, recover: bool = False):
    """Run the local scheduler in the foreground until stopped."""
    from deployguard.scheduler.service import tick

    root = get_settings().project_root

    async def loop():
        with FileLock(str(root / "watch.lock"), timeout=0):
            try:
                while True:
                    try:
                        from deployguard.monitoring.changes import track

                        result = await tick(notify, recover)
                        if result.get("status") != "idle":
                            emit(result)
                        discovery = await track(poll=True, notify=notify)
                        if discovery:
                            emit({"discovery": discovery})
                    except Exception as exc:
                        typer.echo(
                            f"Cycle failed ({type(exc).__name__}). Retrying in 60s.", err=True
                        )
                    await asyncio.sleep(60)
            finally:
                (root / "watch.heartbeat").unlink(missing_ok=True)

    run(loop)


@app.command()
def install_browser():
    """Download Chromium for this Playwright version."""
    from playwright.__main__ import main

    sys.argv = ["playwright", "install", "chromium"]
    main()


@app.command()
def install_skill(
    directory: Path = typer.Argument(Path.home() / ".agents/skills"), upgrade: bool = False
):
    """Install the skill. Use --upgrade to back up and replace an existing copy."""
    src = Path(__file__).resolve().parent / "skill"
    if not src.exists():
        src = Path(__file__).resolve().parents[2] / "skills/wakequill"
    target = directory.expanduser() / "wakequill"
    if target.exists():
        if not upgrade or target.is_symlink() or not (target / "SKILL.md").is_file():
            raise typer.BadParameter(
                f"Already installed at {target}. Use --upgrade to back up and replace."
            )
        backup_path = target.parent.parent / (
            "wakequill-backup-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
        )
        target.rename(backup_path)
        typer.echo(f"Previous skill saved at {backup_path}")
    shutil.copytree(src, target)
    typer.echo(f"WakeQuill {__version__} installed at {target}")


@app.command()
def setup(claude: bool = False, skip_browser: bool = False):
    """Initialize a profile, Chromium and skill. Use --claude for Claude Code."""
    init_db()
    if not skip_browser:
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)  # nosec B603
    directory = Path.home() / (".claude" if claude else ".agents") / "skills"
    target = directory / "wakequill"
    if target.exists():
        typer.echo(f"Existing skill preserved at {target}. Use install-skill --upgrade.")
    else:
        install_skill(directory)
    uvx = shutil.which("uvx") or "uvx"
    args = ["--python", "3.12", f"wakequill@{__version__}", "serve-mcp"]
    if claude and (client := shutil.which("claude")):
        result = subprocess.run(  # nosec B603
            [
                client,
                "mcp",
                "add",
                "--scope",
                "user",
                "--transport",
                "stdio",
                "wakequill",
                "--",
                uvx,
                *args,
            ],
            check=False,
        )
        if result.returncode == 0:
            typer.echo("Restart Claude Code and open /mcp to verify WakeQuill.")
            return
        typer.echo(
            "Could not add WakeQuill. Check the existing entry with claude mcp get wakequill."
        )
    elif claude:
        typer.echo("Claude Code CLI unavailable. Configure the MCP client manually.")
    emit({"mcpServers": {"wakequill": {"command": uvx, "args": args}}})
    if claude:
        raise typer.Exit(1)


@app.command()
def doctor():
    """Check local database, browser, skills, worker and provider settings."""
    from deployguard.insights import doctor as inspect

    emit(run(inspect))


@app.command()
def upgrade(claude: bool = False, sync_installed: bool = False):
    """Back up SQLite and refresh the skill from the currently running package."""
    init_db()
    root = get_settings().project_root
    backup(root / datetime.now(UTC).strftime("pre-upgrade-%Y%m%d-%H%M%S-%f.db"))
    selected = ".claude" if claude else ".agents"
    install_skill(Path.home() / selected / "skills", upgrade=True)
    if sync_installed:
        other = Path.home() / (".agents" if claude else ".claude") / "skills"
        if (other / "wakequill" / "SKILL.md").is_file():
            install_skill(other, upgrade=True)
    typer.echo("Restart the client. Update any pinned MCP package version separately.")


@app.command()
def restore(
    source: Path = typer.Argument(exists=True, dir_okay=False), destination: Path = typer.Argument()
):
    """Restore a trusted SQLite backup into a NEW profile. Never overwrite live data."""
    import os

    if destination.exists():
        raise typer.BadParameter("Choose a new profile directory")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        if original.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise typer.BadParameter("Invalid SQLite backup")
        tables = {
            r[0] for r in original.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not {"projects", "deployment_endpoints", "health_checks", "alembic_version"} <= tables:
            raise typer.BadParameter("Expected a WakeQuill database")
        destination.mkdir(mode=0o700, parents=True)
        data = destination / "data"
        data.mkdir()
        with closing(sqlite3.connect(data / "deployguard.db")) as target:
            original.backup(target)
            if "profile_options" in tables:
                target.execute("DELETE FROM profile_options WHERE key='discovery'")
                target.commit()
    from deployguard.database.session import get_engine, init_db
    from deployguard.registry import snapshot

    async def prepare():
        engine = get_engine(get_settings().active_database_url)
        try:
            await init_db(engine)
            async with get_session(engine) as session:
                await snapshot(session)
        finally:
            await engine.dispose()

    previous = os.environ.get("DEPLOYGUARD_HOME")
    try:
        os.environ["DEPLOYGUARD_HOME"] = str(destination.resolve())
        get_settings.cache_clear()
        asyncio.run(prepare())
    finally:
        if previous is None:
            os.environ.pop("DEPLOYGUARD_HOME", None)
        else:
            os.environ["DEPLOYGUARD_HOME"] = previous
        get_settings.cache_clear()
    typer.echo(f"Restored database in {destination}. Review schedules and restore credentials.")


@app.command()
def uninstall(claude: bool = False, confirm: bool = False):
    """Move only the WakeQuill skill out of the client. Keep registry and MCP settings."""
    parent = Path.home() / (".claude" if claude else ".agents")
    skill = parent / "skills/wakequill"
    if skill.is_symlink() or not (skill / "SKILL.md").is_file():
        raise typer.BadParameter("No regular WakeQuill skill found")
    if not confirm:
        typer.echo(f"Would archive {skill}. Add --confirm to proceed.")
        return
    archive = parent / datetime.now(UTC).strftime("wakequill-uninstalled-%Y%m%d-%H%M%S-%f")
    skill.rename(archive)
    typer.echo(str(archive))


@app.command()
def report(format: str = "markdown"):
    """Export saved evidence as markdown, html, json or csv."""
    from deployguard.audit import export

    emit(run(lambda: export(format)))


@app.command()
def registry():
    """Inspect registry, suggested URL repairs and capacity."""
    from deployguard.management import manage

    emit(run(lambda: manage("inspect")))


@app.command()
def backup(destination: Path):
    """Write a consistent SQLite snapshot. Back up configs separately."""
    root = get_settings().project_root
    source = root / "data/deployguard.db"
    if not source.is_file() or destination.exists():
        raise typer.BadParameter("Initialize the database and choose a new destination")
    destination.touch(mode=0o600, exist_ok=False)
    try:
        with closing(sqlite3.connect(source)) as live, closing(sqlite3.connect(destination)) as out:
            live.backup(out)
            if out.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("Backup integrity check failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    typer.echo(str(destination))


async def prune_history():
    now = datetime.now(UTC)
    cutoff = min(
        now - timedelta(days=get_settings().retention_days),
        now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
    )
    fields = [
        db.HealthCheck.checked_at,
        db.BrowserCheck.checked_at,
        db.Notification.sent_at,
        db.MCPToolExecution.executed_at,
        db.AuditLog.created_at,
        db.JobExecution.finished_at,
        db.AnomalyRecord.detected_at,
        db.AIProviderUsage.recorded_at,
        db.QuotaSnapshot.recorded_at,
    ]
    with profile_lock():
        async with get_session() as session:
            for field in fields:
                await session.execute(delete(field.class_).where(field < cutoff))
            await session.execute(
                delete(db.Incident).where(
                    db.Incident.resolved_at < cutoff, db.Incident.status != "open"
                )
            )
            await session.execute(
                delete(db.RecoveryAttempt).where(
                    db.RecoveryAttempt.executed_at < cutoff,
                    db.RecoveryAttempt.incident_id.is_(None),
                    db.RecoveryAttempt.outcome != "reserved",
                )
            )
            await session.commit()
    return {"removed_before": cutoff.isoformat()}


@app.command()
def prune(confirm: bool = False):
    """Delete expired history while preserving open incidents and the current UTC month."""
    if not confirm:
        raise typer.BadParameter("Back up your profile first and pass --confirm")
    emit(run(prune_history))


if __name__ == "__main__":
    app()
