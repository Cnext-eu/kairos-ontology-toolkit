### Changed
- **`migrate-product-files` keeps comments: they move with the value they are written above.**
  The command rewrote every domain extension with rdflib and wrote the product files the same
  way, so a hub lost every comment in its Gold extensions: the rationale behind its measures,
  relationship choices and practice exceptions. It now writes from the authored text. A value
  leaves its extension with the comments above it and lands with them in each product file that
  gets it, under a `# From model/extensions/<domain>-gold-ext.ttl` section; the rest of the
  extension keeps its bytes, so its `git diff` shows only deleted lines. Every file is parsed
  again and must hold exactly the planned triples. A file it cannot write from its text (a
  blank-node subject, `@base`) is written by rdflib as before and named in the output, and so
  is every comment no written file keeps (one above a value no product gets). On a 17-domain
  hub it kept all 533 distinct comment lines, and the files held the same triples as before.
