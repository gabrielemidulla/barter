"""What the server tells about itself: logs, numbers and traces.

Numbers and traces go to an OpenTelemetry collector, if the settings name one.

The rest of the code uses the OpenTelemetry API directly, which does nothing
until this has run. Logs are not sent: they go to standard output, where every
container platform collects them.
"""

from collections.abc import Callable
import socket

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
    OTLPMetricExporter,
)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    OTLPSpanExporter,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
import structlog
from structlog.tracebacks import ExceptionDictTransformer
from structlog.typing import EventDict

_EVERY_MILLISECONDS = 15_000


def send_telemetry(
    service: str, collector: str | None, *, most_waiting: int = 2048
) -> Callable[[], None]:
    """Send numbers and traces to the collector. Does nothing if it is None.

    Args:
        service: The name that this process reports.
        collector: Base address of an OpenTelemetry collector over HTTP.
        most_waiting: More spans than this are dropped instead of sent.

    Returns:
        A function that sends at once what is still waiting.
    """
    if collector is None:
        return lambda: None
    collector = collector.rstrip("/")
    resource = Resource.create(
        {"service.name": service, "service.instance.id": socket.gethostname()}
    )
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(f"{collector}/v1/metrics"),
        export_interval_millis=_EVERY_MILLISECONDS,
    )
    counting = MeterProvider([reader], resource)
    metrics.set_meter_provider(counting)
    tracing = TracerProvider(resource=resource)
    tracing.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(f"{collector}/v1/traces"),
            max_queue_size=most_waiting,
        )
    )
    trace.set_tracer_provider(tracing)

    def flush() -> None:
        tracing.force_flush()
        counting.force_flush()

    return flush


def _add_trace(_: object, __: str, event: EventDict) -> EventDict:
    """So that a line can be found from its trace, and the other way round."""
    span = trace.get_current_span().get_span_context()
    return (
        {**event, "trace": f"{span.trace_id:032x}"} if span.is_valid else event
    )


def write_logs_as_json() -> None:
    """Make every log line one JSON object."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_trace,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            # Without the local variables, which can hold keys, tokens and the
            # terms of a deal.
            structlog.processors.ExceptionRenderer(
                ExceptionDictTransformer(show_locals=False)
            ),
            structlog.processors.JSONRenderer(),
        ]
    )
