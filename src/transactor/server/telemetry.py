"""Sends numbers and traces to an OpenTelemetry collector, if the settings name one.

The rest of the code uses the OpenTelemetry API directly, which does nothing until this has run.
Logs are not sent: they go to standard output, where every container platform collects them.
"""

import socket

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

_EVERY_MILLISECONDS = 15_000


def send_telemetry(service: str, collector: str | None) -> None:
    if collector is None:
        return
    collector = collector.rstrip("/")
    resource = Resource.create(
        {"service.name": service, "service.instance.id": socket.gethostname()}
    )
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(f"{collector}/v1/metrics"), export_interval_millis=_EVERY_MILLISECONDS
    )
    metrics.set_meter_provider(MeterProvider([reader], resource))
    tracing = TracerProvider(resource=resource)
    tracing.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(f"{collector}/v1/traces")))
    trace.set_tracer_provider(tracing)
