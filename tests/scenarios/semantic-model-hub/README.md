# `semantic-model-hub`: the semantic-model baseline (Refs #1211)

The hub that pins what every Gold product's semantic model contains. Its emitted output is
committed under `expected/`, and `tests/test_semantic_model_baseline.py` fails when an emit
differs from it. It exists for #1211, which moves semantic-model assets from the domain Gold
extension (`model/extensions/<domain>-gold-ext.ttl`) to a file per product: migrating this
hub by that issue's mechanical recipe must leave `expected/` untouched.

Synthetic and anonymised; no client names. Built on `v5-product-hub` (two domains, a DD-138
external reference, `catalog-v001.xml`). Unlike that hub, the Gold extensions are
**committed**: they are the subject of the before and after.

## Domains, products, tables

| Domain | Gold table | Role |
|---|---|---|
| `party` (shared: `gold.shared_domains`) | `dim_customer`, `dim_country` | dimensions; `dim_customer` reaches `dim_country` twice (residence, head office) |
| `billing` | `fact_invoice` | fact; billed-to and ship-to customer, invoice and due date |
| `billing` | `fact_payment` | fact; settles an invoice (fact to fact), paid by a customer, payment date |

| Product | Domains | What it shows |
|---|---|---|
| `invoicing` | `billing`, `party` | every asset below |
| `customers` | `party` | a dimension-only reader of the shared domain: party's reference to `fact_invoice` is skipped (`references_outside_product`, #1193) |

## What the extensions author, and what the baseline shows for it

| Asset | Authored in | Emitted (invoicing) |
|---|---|---|
| calendar, roles `InvoiceDate`, `DueDate`, `PaymentDate` | billing | `dim_date`; one date role active, two inactive; Time Intelligence calculation group |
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

One thing the hub cannot hold today: a measure whose DAX names another domain's table (for
example a distinct count of `dim_customer` filtered by `fact_invoice`). The domain compile
refuses it with `measure.unresolved-dax-table-reference`. #1211 makes it possible in a
product file; it is added here then, with its own expectation.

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

Change the extensions, then run

```bash
uv run python -m tests.semantic_baseline --update
```

and review the diff of `expected/`, starting with `digest/`. A changed baseline is a changed
semantic model: say why in the PR.
