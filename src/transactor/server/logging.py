"""How the API and the worker write their logs."""

import structlog
from opentelemetry import trace
from structlog.tracebacks import ExceptionDictTransformer
from structlog.typing import EventDict


def _add_trace(_: object, __: str, event: EventDict) -> EventDict:
    """So that a line can be found from its trace, and the other way round."""
    span = trace.get_current_span().get_span_context()
    return {**event, "trace": f"{span.trace_id:032x}"} if span.is_valid else event


def write_logs_as_json() -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_trace,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            # Without the local variables, which can hold keys, tokens and the terms of a deal.
            structlog.processors.ExceptionRenderer(ExceptionDictTransformer(show_locals=False)),
            structlog.processors.JSONRenderer(),
        ]
    )
