### Security
- **Dependency minimums raised past 63 published advisories.** `pypdf` (a core dependency,
  used to read business-discovery PDFs) now requires `>=6.21.4,<7`, which clears 18
  advisories. The `documents` extra now requires `pillow>=13.0.0`: python-pptx pulls pillow
  in with no useful minimum, and earlier versions carry 42 advisories. The `otel` extra now
  requires OpenTelemetry `>=1.45.2`, which clears two `opentelemetry-api` CVEs. The lock also
  moves certifi to 2026.11.20. Run `kairos-ontology update --upgrade` in a hub to pick up the
  new minimums.

### Fixed
- **OpenTelemetry export is no longer switched off silently by OpenTelemetry 1.46.**
  OpenTelemetry 1.46 moved `LoggingHandler` out of the module the toolkit imports it from. A
  fresh install of the `otel` extra resolved 1.46, the import failed, and export turned
  itself off with no message. The `otel` extra is now held below 1.46 until the toolkit
  moves to the new import paths.
