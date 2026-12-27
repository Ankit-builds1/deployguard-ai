"""Dependency chains and shared-outage hints, built from configuration files."""

from collections import defaultdict, deque
from typing import Any

import yaml

from deployguard.config.settings import get_settings

FAILING = {"DOWN", "RATE_LIMITED", "QUOTA_EXHAUSTED", "UNKNOWN"}
PRIORITY = {"high": 0, "medium": 1, "low": 2}


def load_graph() -> tuple[dict[str, set[str]], dict[str, dict[str, Any]]]:
    """Return what each node depends on, plus registry details for projects."""
    root = get_settings().project_root / "configs"
    registry = yaml.safe_load((root / "deployments.yaml").read_text(encoding="utf8"))
    extra = yaml.safe_load((root / "dependencies.yaml").read_text(encoding="utf8")) or {}
    needs: dict[str, set[str]] = defaultdict(set)
    projects = {}
    for item in registry["projects"]:
        projects[item["slug"]] = item
        needs[item["slug"]] |= {f"platform:{e['platform']}" for e in item["endpoints"]}
    for section in ("services", "projects"):
        for name, targets in (extra.get(section) or {}).items():
            if section == "projects" and name not in projects:
                raise ValueError(f"Unknown project in dependencies.yaml: {name}")
            needs[name] |= set(targets)
    return dict(needs), projects


def impact_of(target: str) -> dict[str, Any]:
    """List everything that depends on a service, platform or project, with the chain."""
    needs, projects = load_graph()
    nodes = set(needs) | {t for targets in needs.values() for t in targets}
    if target not in nodes and f"platform:{target}" in nodes:
        target = f"platform:{target}"
    if target not in nodes:
        return {"error": f"Unknown dependency '{target}'", "known": sorted(nodes)}
    used_by: dict[str, set[str]] = defaultdict(set)
    for name, targets in needs.items():
        for item in targets:
            used_by[item].add(name)
    chains = {target: [target]}
    queue = deque([target])
    while queue:
        node = queue.popleft()
        for parent in sorted(used_by[node]):
            if parent not in chains:
                chains[parent] = [*chains[node], parent]
                queue.append(parent)
    del chains[target]
    affected = []
    for name, chain in chains.items():
        info = projects.get(name)
        links = info["endpoints"] if info else []
        exposed = [
            e["url"]
            for e in links
            if not target.startswith("platform:") or target == f"platform:{e['platform']}"
        ]
        affected.append(
            {
                "name": name,
                "kind": "project" if info else "service",
                "priority": info.get("priority", "medium") if info else "medium",
                "partial": bool(links) and len(exposed) < len(links),
                "links": exposed,
                "chain": " -> ".join(chain),
            }
        )
    affected.sort(key=lambda a: (PRIORITY.get(str(a["priority"]), 1), str(a["name"])))
    return {
        "target": target,
        "affected_count": len(affected),
        "affected": affected,
        "note": "Projects list only their hosting platform unless dependencies.yaml says more.",
    }


def shared_outages(states: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Point out platforms where most apps fail together. This is a hint, not a diagnosis."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for platform, state in states:
        grouped[platform].append(state)
    found = []
    for platform, seen in sorted(grouped.items()):
        bad = sum(state in FAILING for state in seen)
        if len(seen) >= 2 and bad >= 2 and bad / len(seen) > 0.5:
            found.append({"platform": platform, "affected": bad, "total": len(seen)})
    return found
