from __future__ import annotations

import logging
import os
import re
import secrets
from contextlib import contextmanager
from typing import Any, Iterator

logger = logging.getLogger("agent_graph.observability")

try:
    from opentelemetry import trace as otel_trace
except ImportError:  # Optional dependency
    otel_trace = None  # type: ignore[assignment]

_TRACER: Any = None
_INITIALIZED = False
_RUNTIME_SECRETS: set[str] = set()

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+ PRIVATE KEY-----"), "[REDACTED:PRIVATE_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]{12,}\b", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:sk|pk|rk)-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{16,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{25,}\b"), "[REDACTED:GOOGLE_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:AWS_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED:SLACK_TOKEN]"),
    (
        re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token|authorization)\s*([:=])\s*['\"]?([^\s'\",;}{]{6,})['\"]?"),
        r"\1\2[REDACTED]",
    ),
)


def register_runtime_secret(value: str | None) -> None:
    """Registers a live secret (e.g. API_KEY, GEMINI_API_KEY, ANTHROPIC_API_KEY) so it is always redacted."""
    if value and len(value) >= 8:
        _RUNTIME_SECRETS.add(value)


def redact_secrets(text: str) -> str:
    if not text:
        return text
    out = text
    for sec in _RUNTIME_SECRETS:
        if sec in out:
            out = out.replace(sec, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_secrets(obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact_obj(v) for v in obj)
    return obj


def init_observability(service_name: str | None = None) -> bool:
    """Initializes OTel TracerProvider + OTLP/Console exporter if configured."""
    global _TRACER, _INITIALIZED
    if _INITIALIZED:
        return _TRACER is not None
    _INITIALIZED = True

    if otel_trace is None:
        return False

    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    console_export = os.getenv("OTEL_CONSOLE_EXPORT", "false").lower() in ("1", "true", "yes")
    if not endpoint and not console_export:
        _TRACER = otel_trace.get_tracer("agent_graph", "0.6.0")
        return False

    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

        svc = service_name or os.getenv("OTEL_SERVICE_NAME", "agent-graph")
        provider = TracerProvider(resource=Resource.create({"service.name": svc}))
        if endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        if console_export:
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
        otel_trace.set_tracer_provider(provider)
        _TRACER = otel_trace.get_tracer("agent_graph", "0.6.0")
        logger.info("OpenTelemetry initialized (service=%s, endpoint=%s)", svc, endpoint or "console")
        return True
    except Exception as exc:
        logger.warning("OpenTelemetry SDK initialization skipped: %s", exc)
        _TRACER = otel_trace.get_tracer("agent_graph", "0.6.0")
        return False


def new_trace_id() -> str:
    return secrets.token_hex(16)


def capture_content_enabled() -> bool:
    return os.getenv("OTEL_CAPTURE_CONTENT", "false").lower() in ("1", "true", "yes")


class _NoopSpan:
    def set_attribute(self, key: str, value: Any) -> None:
        return None


@contextmanager
def start_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    if _TRACER is None:
        yield _NoopSpan()
        return
    with _TRACER.start_as_current_span(name) as span:
        for k, v in (attributes or {}).items():
            if v is not None:
                span.set_attribute(k, redact_secrets(v) if isinstance(v, str) else v)
        yield span


@contextmanager
def genai_chat_span(
    *,
    provider: str,
    model: str,
    tier: str,
    role: str,
    tenant_id: str,
    trace_id: str | None,
    root_goal_id: int,
    task_id: int,
    prompt: str | None = None,
) -> Iterator[Any]:
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": model,
        "agent_graph.model_tier": tier,
        "agent_graph.role": role,
        "agent_graph.tenant_id": tenant_id,
        "agent_graph.trace_id": trace_id or "",
        "agent_graph.root_goal_id": root_goal_id,
        "agent_graph.task_id": task_id,
    }
    if capture_content_enabled() and prompt is not None:
        attrs["gen_ai.input.messages"] = redact_secrets(prompt[:4000])
    with start_span("gen_ai.chat", attrs) as span:
        yield span


@contextmanager
def genai_tool_span(
    *,
    tool_name: str,
    risk_tier: str,
    tenant_id: str,
    trace_id: str | None,
    root_goal_id: int,
    task_id: int,
) -> Iterator[Any]:
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": tool_name,
        "agent_graph.tool.risk_tier": risk_tier,
        "agent_graph.tenant_id": tenant_id,
        "agent_graph.trace_id": trace_id or "",
        "agent_graph.root_goal_id": root_goal_id,
        "agent_graph.task_id": task_id,
    }
    with start_span(f"gen_ai.tool.{tool_name}", attrs) as span:
        yield span
