# `semantic-model-hub`: the semantic-model baseline (Refs #1211)

The hub that pins what every data product's semantic model contains. Its emitted output is
committed under `expected/`, and `tests/test_semantic_model_baseline.py` fails when an emit
differs from it. It exists for #1211 (DD-266), which moved semantic-model assets from the domain Gold
extension (`model/extensions/<domain>-gold-ext.ttl`) to a file per product
(`model/products/<product>.ttl`). The hub was migrated by the mechanical recipe and
`expected/` did not change.

Synthetic and anonymised; no client names. Built on `v5-product-hub` (two domains, a DD-138
external reference, `catalog-v001.xml`). Unlike that hub, the Gold extensions and product files
are **committed**.

## Domains, products, tables

| Domain | Gold table | Role |
|---|---|---|
| `party` (shared) | `dim_customer`, `dim_country` | dimensions; `dim_customer` reaches `dim_country` twice (residence, head office) |
| `billing` (shared) | `fact_invoice` | fact; billed-to and ship-to customer, invoice and due date |
| `billing` (shared) | `fact_payment` | fact; settles an invoice (fact to fact), paid by a customer, payment date |

| Product | Domains | What it shows |
|---|---|---|
| `invoicing` | `billing`, `party` | every asset below |
| `customers` | `party` | a dimension-only reader of the shared domain; its product file holds party's assets except the ship-to exception, which names `fact_invoice` |
| `invoicing-external` | `billing`, `party` | a selection (DD-266 §4): `fact_invoice` with `invoice_id`, `amount` and `invoice_date` only, two `dim_customer` columns, `dim_country`; no payments, cost or margin; its own `Invoice Count` measure. Kept keys come along hidden |

Both domains are declared shared (`gold.shared_domains`): two products may read one domain only
then (DD-228).

## What the files author, and what the baseline shows for it

The domain extensions hold data: tables, schema, profile, `goldExcludeColumn` and billing's
calendar profile. Everything else is in `model/products/invoicing.ttl` (all of it) and
`model/products/customers.ttl` (party's part). "Came from" is the domain it was authored on
before the migration.

| Asset | Came from | Emitted (invoicing) |
|---|---|---|
| calendar, roles `InvoiceDate`, `DueDate`, `PaymentDate` | billing | `dim_date`; one date role active, two inactive; Time Intelligence calculation group |
| `holidayTableSource "seed:country_holidays"` (BE and NL on the same dates) | billing | `dim_public_holiday` in every product with the calendar, no relationships |
| `goldPrimaryRelationship` `fact_invoice.invoice_date -> dim_date.full_date` | billing | the invoice date is the active role (without it, the due date wins) |
| `goldPrimaryRelationship` `fact_payment.invoice_sk -> fact_invoice.invoice_sk` | billing | the fact-to-fact edge stays active; `fact_payment.customer_sk` is the one deactivated |
| `goldExcludeRelationship` head-office country | party | the edge is absent |
| `goldRelationshipCrossFilter ... = both` on the country outrigger | party | `crossFilteringBehavior: bothDirections` |
| `goldHideColumn` `fact_invoice.cost`, `goldExcludeColumn` `fact_invoice.internal_note` | billing | `cost` hidden; `internal_note` absent from the model and the Gold table |
| measures, including two `USERELATIONSHIP` measures over inactive date roles and one depending on two others | billing (6), party (1) | homed on their fact or dimension |
| perspectives `Finance`, `Customers` | both | `perspectives.tmdl` |
| field parameter `finance_measure` (measures from both domains) | billing | `tables/finance_measure.tmdl` |
| calculation group `date_basis` | billing | `calculationGroups/date_basis.tmdl` |
| `practiceException` (fact-to-fact, ambiguous path, star schema, role-playing) | both | `BestPracticeAnalyzer_IgnoreRules`; the hub emits with no findings |

A measure whose DAX names another domain's table (a distinct count of `dim_customer` filtered by
`fact_invoice`) was refused before DD-266. It is now authorable; it is covered in
`tests/test_gold_product_model_files.py` on a copy of this hub, so `expected/` stays the
before-and-after proof.

No security policy: `rls-hub` covers roles.

## `expected/`

- `digest/<product>.json`: the semantic model as a reviewer reads it: relationships with
  activation, filter direction and cardinality; tables, columns (hidden, key) and measures
  (expression, format, folder); perspectives; calculation groups; parameter items.
- `powerbi/<product>/**`: everything `emit-gold` writes for the product, byte for byte,
  **except** `<product>-gold-product.json`, which #1211 changes on purpose (the test checks it
  by name).
- `dbt/**`: the Gold dbt models, byte for byte (`models/gold/` of `compile --all --emit`).

## Changing the hub

Change the extensions or product files, then run

```bash
uv run python -m tests.semantic_baseline --update
```

and review the diff of `expected/`, starting with `digest/`. A changed baseline is a changed
semantic model: say why in the PR.
