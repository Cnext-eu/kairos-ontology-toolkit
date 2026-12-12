# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Which OpenTelemetry import paths the export uses, and what happens when they fail.

OpenTelemetry 1.46 moved ``LoggingHandler`` out of ``opentelemetry.sdk._logs`` into the
``opentelemetry-instrumentation-logging`` package. The old import then failed, was
swallowed, and OTel export turned itself off without a word. These tests pin the new
paths, the fallback to the old ones, and the warning for an install that has neither.
"""

from __future__ import annotations

import logging
import sys
import types

import pytest

pytest.importorskip("opentelemetry.sdk")

from kairos_ontology.core.observability import otel  # noqa: E402

_NEW_LOGS = "opentelemetry.sdk.logs"
_NEW_LOGS_EXPORT = "opentelemetry.sdk.logs.export"
_NEW_HANDLER = "opentelemetry.instrumentation.logging.handler"


@pytest.fixture(autouse=True)
def _fresh_warning(monkeypatch):
    monkeypatch.setattr(otel, "_warned_incomplete", False)


def _block(monkeypatch, *modules: str) -> None:
    """Make ``import <module>`` raise ImportError for each of *modules*."""
    for name in modules:
        monkeypatch.setitem(sys.modules, name, None)


def test_the_installed_extra_provides_everything_export_needs():
    mods = otel._import_opentelemetry()
    assert mods is not None
    assert set(mods) == {
        "LoggerProvider",
        "LoggingHandler",
        "BatchLogRecordProcessor",
        "Resource",
        "TracerProvider",
        "BatchSpanProcessor",
        "RandomIdGenerator",
    }


def test_new_import_paths_are_preferred():
    pytest.importorskip(_NEW_HANDLER)
    pytest.importorskip(_NEW_LOGS)
    provider, processor, handler = otel._import_logs_api()
    assert provider.__module__.startswith(_NEW_LOGS)
    assert processor.__module__.startswith(_NEW_LOGS)
    assert handler.__module__ == _NEW_HANDLER


def test_falls_back_to_the_pre_146_paths(monkeypatch):
    """An install from before 1.46 has only ``opentelemetry.sdk._logs``; export still works.

    In 1.46+ the old module is a shim over the new one, so blocking the new paths would
    break it too; stand-in modules play a pre-1.46 install instead.
    """
    old_logs = types.ModuleType("opentelemetry.sdk._logs")
    old_export = types.ModuleType("opentelemetry.sdk._logs.export")
    old_logs.LoggerProvider = type("LoggerProvider", (), {})
    old_logs.LoggingHandler = type("LoggingHandler", (logging.Handler,), {})
    old_export.BatchLogRecordProcessor = type("BatchLogRecordProcessor", (), {})
    old_logs.export = old_export
    monkeypatch.setitem(sys.modules, "opentelemetry.sdk._logs", old_logs)
    monkeypatch.setitem(sys.modules, "opentelemetry.sdk._logs.export", old_export)
    _block(monkeypatch, _NEW_LOGS, _NEW_LOGS_EXPORT, _NEW_HANDLER)

    provider, processor, handler = otel._import_logs_api()

    assert provider is old_logs.LoggerProvider
    assert processor is old_export.BatchLogRecordProcessor
    assert handler is old_logs.LoggingHandler


def test_an_incomplete_install_warns_once_instead_of_failing_silently(monkeypatch, caplog):
    """1.46 without the instrumentation package: neither handler path exists."""
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import opentelemetry.sdk._logs as old_logs
    monkeypatch.delattr(old_logs, "LoggingHandler", raising=False)
    _block(monkeypatch, _NEW_HANDLER)
    caplog.set_level(logging.WARNING, logger="kairos_ontology.observability.otel")

    assert otel._import_opentelemetry() is None
    assert otel._import_opentelemetry() is None

    warnings_logged = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings_logged) == 1
    assert "OpenTelemetry export is disabled" in warnings_logged[0].getMessage()
    assert "[otel] extra" in warnings_logged[0].getMessage()


def test_an_incomplete_install_disables_export_without_raising(monkeypatch):
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import opentelemetry.sdk._logs as old_logs
    monkeypatch.delattr(old_logs, "LoggingHandler", raising=False)
    _block(monkeypatch, _NEW_HANDLER)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid:4318")

    assert otel.is_otel_enabled() is False
    assert otel.configure_otel(operation_id="0" * 31 + "1") is None


def test_an_absent_extra_stays_silent(monkeypatch, caplog):
    _block(monkeypatch, "opentelemetry.sdk")
    caplog.set_level(logging.DEBUG, logger="kairos_ontology.observability.otel")

    assert otel._import_opentelemetry() is None
    assert not caplog.records


@pytest.mark.parametrize("protocol", ["http/protobuf", "grpc"])
def test_processors_use_the_public_exporter_modules(monkeypatch, protocol):
    """1.46 deprecated the exporters' ``_log_exporter`` modules for ``log_exporter``."""
    import warnings

    package = "opentelemetry.exporter.otlp.proto." + ("grpc" if protocol == "grpc" else "http")
    pytest.importorskip(f"{package}.log_exporter")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", protocol)

    imported: list[str] = []
    real_import = otel.importlib.import_module

    def recording_import(name, *args, **kwargs):
        imported.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(otel.importlib, "import_module", recording_import)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        span_processor, log_processor = otel._processors()
    try:
        ours = [name for name in imported if name.startswith(package)]
        assert ours == [f"{package}.trace_exporter", f"{package}.log_exporter"]
    finally:
        span_processor.shutdown()
        log_processor.shutdown()
