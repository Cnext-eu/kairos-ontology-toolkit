# `rls-hub`: row-level security end to end (DD-263, #1178)

The one hub that row-level security is proven on end to end: CI interprets its generated
DAX, and the dev Fabric run deploys it and queries it as each persona. Anonymised and
synthetic; no client names.

One domain, `sales`, one source system, `erp`:

| Gold table | Role | Security |
|---|---|---|
| `dim_country` | dimension | filtered: `CountryPermissions` on `country_code`; one country no client has |
| `dim_client` | dimension, many-to-one to `dim_country` (a deliberate outrigger) | filtered: `CityPermissions` through a lookup on `city`, limited to `CORPORATE` and `SME` clients; and reached by `CountryPermissions` through `dim_country` |
| `fact_invoice` | fact, many-to-one to `dim_client` | no filter of its own; reached through the relationship, so `CountryPermissions` reaches it two hops away. Four orphan invoices name no client: they hang off the blank row, which only `global` (every row of every table) sees |
| `fact_exchange_rate` | fact, unrelated | `securityPublicTable`: every persona sees every row |

Identity expression `upnOrObjectId`, so personas stored by UPN and by object ID both match.

Unlike the other scenario hubs, the Gold extension (`model/extensions/`) and the product's
security policy (`model/security/sales.ttl`) are **committed**, because the Fabric run
deploys this hub as it is.

## The data and the expectations

All in `tests/rls_synthetic/`:

- `generate.py`: seeded rows and personas, adversarial on purpose (wildcard-like and empty
  keys, keys differing only by case, grants for keys no row has).
- `oracle.py`: the DD-263 semantics, independent of the renderer.
- `rls_hub.py`: this hub's policy as the oracle reads it, plus
  - `--expected`: rewrite `expected/<persona>.json`, what each persona must see;
  - `--seeds DIR`: write `erp/*.csv` and `permissions/*.csv` for the dataplatform to load.

`tests/test_gold_security_rls_hub.py` keeps all of it honest: the hub compiles and emits with
no findings, the emitted filters match the expectations, the emitted relationships are the
ones the oracle follows, and the committed expectations have not drifted.

## Changing the hub

Change the policy in `model/security/sales.ttl` **and** its transcription in
`rls_hub.POLICY_TARGETS`, then run
`uv run python -m tests.rls_synthetic.rls_hub --expected` and review the diff of
`expected/`. A changed expectation is a changed promise about who sees what.
