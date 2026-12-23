### Fixed
- **A measure with a dynamic format string can be deployed.** A measure that authors
  `kairos-ext:measureFormatStringExpression` was emitted with both a static `formatString`
  and a `formatStringDefinition`. Fabric refuses to import such a model ("has both
  FormatString property and FormatStringDefinition property defined"), so a dynamic format
  string could not be deployed at all. Such a measure now carries only
  `formatStringDefinition`. `measureFormatString` stays required (DD-113) as the documented
  fallback, so no hub needs to change. `emit-gold` now also fails a measure that carries
  both (`gold.measure-format-conflict`), because the TOM validation accepts it and only
  Fabric refused it (#1272).
