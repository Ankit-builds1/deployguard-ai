"""Prometheus metrics and OpenTelemetry tracing setup for DeployGuard AI."""

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

HEALTH_CHECKS_TOTAL = Counter(
    "deployguard_health_checks_total",
    "Total number of health checks executed",
    ["platform", "state"],
)

HEALTH_CHECK_LATENCY_MS = Histogram(
    "deployguard_health_check_latency_ms",
    "Health check response latency in milliseconds",
    ["platform"],
    buckets=(50, 100, 250, 500, 1000, 2500, 5000, 10000, 20000),
)

RECOVERY_ATTEMPTS_TOTAL = Counter(
    "deployguard_recovery_attempts_total",
    "Total recovery attempts by action and outcome",
    ["action", "outcome"],
)

_tracer_initialized = False


def init_tracing(service_name: str = "deployguard-ai") -> trace.Tracer:
    """Initialize OpenTelemetry TracerProvider once."""
    global _tracer_initialized
    if not _tracer_initialized:
        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        import os

        if os.getenv("DEPLOYGUARD_TRACE_STDERR") == "1":
            import sys

            from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stderr)))
        trace.set_tracer_provider(provider)
        _tracer_initialized = True
    return trace.get_tracer(service_name)


def render_prometheus_metrics() -> tuple[bytes, str]:
    """Return Prometheus exposition payload and content type."""
    return generate_latest(), CONTENT_TYPE_LATEST
