### Performance
- **Ontology closures are built faster.** Each domain's merged import closure is now held in
  rdflib's lightweight `SimpleMemory` store instead of the default context-aware one. The
  closure graph is only filled by copying triples and then read, so the per-triple context
  bookkeeping was pure overhead. On a 17-domain hub, `compile --all` copies about 1.1M
  triples into closures, and the time spent building them dropped by about a quarter. Output
  is unchanged. Per-file parse graphs keep the default store, which JSON-LD imports require.
