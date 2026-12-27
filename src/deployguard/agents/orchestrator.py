"""LangGraph multi-agent workflow orchestrator with typed state and bounded execution."""

from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from deployguard.database.models import ApplicationState
from deployguard.intelligence.providers import diagnose_with_fallback
from deployguard.recovery.engine import execute_project_recovery


class WorkflowState(TypedDict, total=False):
    slug: str
    dry_run: bool
    checks: list[dict[str, Any]]
    needs_recovery: bool
    diagnosis: dict[str, Any]
    recovery: dict[str, Any]
    verified: bool


async def _monitor_node(state: WorkflowState) -> WorkflowState:
    from deployguard.monitoring.cloud import monitor_once

    report = await monitor_once(projects={state["slug"]})
    checks = report.get("endpoints", [])
    return {"checks": checks, "needs_recovery": any(c["state"] != "HEALTHY" for c in checks)}


def _route_after_monitor(state: WorkflowState) -> str:
    return "diagnose" if state.get("needs_recovery") else END


async def _diagnose_node(state: WorkflowState) -> WorkflowState:
    # Deterministic or AI-assisted diagnosis only when unhealthy/sleeping
    first_unhealthy = next(
        (c for c in state.get("checks", []) if c["state"] != ApplicationState.HEALTHY.value),
        {},
    )
    report = await diagnose_with_fallback(first_unhealthy)
    return {"diagnosis": report.model_dump()}


async def _policy_and_recover_node(state: WorkflowState) -> WorkflowState:
    res = await execute_project_recovery(slug=state["slug"], dry_run=state.get("dry_run", True))
    return {"recovery": res}


async def _verify_node(state: WorkflowState) -> WorkflowState:
    """Incident creation precedes recovery. Only fresh healthy outcomes verify it."""
    outcomes = state.get("recovery", {}).get("outcomes", [])
    return {
        "verified": bool(outcomes)
        and all(
            item.get("outcome") == "recovered"
            and item.get("details", {}).get("post_state") == "HEALTHY"
            for item in outcomes
        )
    }


def build_deployguard_graph():
    """Compile the bounded LangGraph monitoring -> diagnosis -> recovery workflow."""
    graph = StateGraph(WorkflowState)
    graph.add_node("monitor", _monitor_node)
    graph.add_node("diagnose", _diagnose_node)
    graph.add_node("recover", _policy_and_recover_node)
    graph.add_node("verify", _verify_node)

    graph.set_entry_point("monitor")
    graph.add_conditional_edges("monitor", _route_after_monitor, {"diagnose": "diagnose", END: END})
    graph.add_edge("diagnose", "recover")
    graph.add_edge("recover", "verify")
    graph.add_edge("verify", END)
    return graph.compile()
