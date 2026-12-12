# DD-266 pre-migration fixture

The two Gold extensions of `tests/scenarios/semantic-model-hub` as they were before DD-266
(commit e8de63ea), and the two fields `migrate-product-files` reads from each product report
toolkit 5.37.1 emitted for that hub: `references_outside_product` and `excluded_relationships`.
`tests/test_product_migration.py` migrates them and compares the result with the hub's
committed product files.
