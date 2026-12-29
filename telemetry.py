"""OpenTelemetry tracer setup with optional console and OTLP/Jaeger exporters."""

from __future__ import annotations

import logging
import os

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor

logger = logging.getLogger(__name__)


def _configure_tracing() -> None:
    trace_console = os.getenv("TRACE_CONSOLE") == "1"
    otlp_endpoint = os.getenv("OTEL_EXPORTER_ENDPOINT", "").strip()
    if not trace_console and not otlp_endpoint:
        return

    service_name = os.getenv("OTEL_SERVICE_NAME", "ops-copilot").strip() or "ops-copilot"
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))

    if trace_console:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    if otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except ImportError:
            logger.warning(
                "OTEL_EXPORTER_ENDPOINT is set, but opentelemetry-exporter-otlp-proto-grpc is not installed."
            )

    trace.set_tracer_provider(provider)


_configure_tracing()
tracer = trace.get_tracer("ops_copilot")
