### Fixed
- **OpenTelemetry export works on OpenTelemetry 1.46 and later.** 1.46 moved `LoggingHandler`
  into the `opentelemetry-instrumentation-logging` package and made the logs SDK and the OTLP
  log exporters public under new module names. The toolkit now imports each name from its
  new location first and falls back to the old one, so installs from before 1.46 keep
  working. The `otel` extra now requires OpenTelemetry `>=1.46.1` together with
  `opentelemetry-instrumentation-logging`, which lifts the temporary `<1.46` cap.
- **An incomplete OpenTelemetry install is reported, not silently ignored.** When
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set and the installed OpenTelemetry packages do not
  provide what export needs, the run now logs one warning that names the missing import.
  Before, export turned itself off without a word. An absent `otel` extra still stays silent.
