"""Prometheus metrics (per-app isolated CollectorRegistry so tests never collide)."""

from __future__ import annotations

from dataclasses import dataclass

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest


@dataclass
class MetricsBundle:
    registry: CollectorRegistry
    tasks_enqueued_total: Counter
    tasks_total: Counter
    queue_depth: Gauge
    task_duration_seconds: Histogram
    llm_tokens_total: Counter
    llm_circuit_state: Gauge
    llm_circuit_transitions_total: Counter
    cache_events_total: Counter
    tool_errors_total: Counter

    def render(self) -> bytes:
        return generate_latest(self.registry)


def create_metrics_bundle() -> MetricsBundle:
    reg = CollectorRegistry()
    return MetricsBundle(
        registry=reg,
        tasks_enqueued_total=Counter(
            "paper_agent_tasks_enqueued_total",
            "Total survey tasks accepted into the persistent queue",
            registry=reg,
        ),
        tasks_total=Counter(
            "paper_agent_tasks_total",
            "Survey tasks reaching a terminal state, by terminal status",
            ["status"],
            registry=reg,
        ),
        queue_depth=Gauge(
            "paper_agent_queue_depth",
            "Current number of tasks waiting in queued status",
            registry=reg,
        ),
        task_duration_seconds=Histogram(
            "paper_agent_task_duration_seconds",
            "Execution duration of claimed tasks in seconds, by terminal status",
            ["status"],
            buckets=(5, 15, 30, 60, 120, 300, 600, 900),
            registry=reg,
        ),
        llm_tokens_total=Counter(
            "paper_agent_llm_tokens_total",
            "Real LLM tokens consumed (cache hits contribute zero)",
            ["stage"],
            registry=reg,
        ),
        llm_circuit_state=Gauge(
            "paper_agent_llm_circuit_state",
            "Shared LLM circuit breaker state: 0=closed, 1=half_open, 2=open",
            registry=reg,
        ),
        llm_circuit_transitions_total=Counter(
            "paper_agent_llm_circuit_transitions_total",
            "Circuit breaker state transitions by target state",
            ["to_state"],
            registry=reg,
        ),
        cache_events_total=Counter(
            "paper_agent_cache_events_total",
            "Cache events by kind (pdf/llm) and outcome (hit/miss/revalidated)",
            ["kind", "outcome"],
            registry=reg,
        ),
        tool_errors_total=Counter(
            "paper_agent_tool_errors_total",
            "Structured tool errors observed in pipeline trace",
            ["tool", "error_type"],
            registry=reg,
        ),
    )
