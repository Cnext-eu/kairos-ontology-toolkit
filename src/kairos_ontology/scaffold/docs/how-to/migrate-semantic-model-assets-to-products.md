# Migrate semantic-model assets to data products

**Skill:** `kairos-design-data-product`

From this release a data product's semantic model is authored in its own file,
`model/products/<product>.ttl`, and no longer in the domains' Gold extensions (DD-266). A
domain extension that still carries a measure, a date role or another semantic-model term
fails `compile` and `emit-gold` with `gold.model-asset-in-domain-extension`. There is no
transition mode. `kairos-ontology migrate-product-files` does the move for you (step 3); the
manual recipe below it says exactly what the command does.

Follow this once per hub. Done as written, every product emits the same semantic model as
before, byte for byte.

## What moves

| Stays in `model/extensions/<domain>-gold-ext.ttl` (data) | Moves to `model/products/<product>.ttl` (semantic model) |
|---|---|
| `goldSchema`, `goldProductProfile`, `namingConvention` | `measure` and every `kairos-ext:Measure` resource |
| table roles, names, sources, grain, fact type, exposure, version binding | `rolePlayingDate`, still on the domain's `CalendarProfile` IRI |
| bridge and incremental settings | `goldHideColumn` |
| `goldExcludeColumn` | `goldPrimaryRelationship`, `goldExcludeRelationship`, `goldRelationshipCrossFilter` |
| `calendarProfile` and the `CalendarProfile` resource, except its roles | `perspective`, still on the class IRI |
| | `parameter` and every `kairos-ext:Parameter` resource |
| | `calculationGroup`, its `CalculationGroup` and `CalculationItem` resources |
| | `practiceException` and `bpaIgnoreRule` |

Nothing is renamed or reshaped. Product-level values that sat on the domain's ontology
resource now sit on the product file's own `owl:Ontology` resource. Row-level security has
its own folder already, `model/security/` (DD-263), and does not move.

Before:

```turtle
# model/extensions/billing-gold-ext.ttl
<https://example.org/ontology/billing> kairos-ext:goldSchema "gold_billing" ;
  kairos-ext:measure billing:TotalInvoiceAmount ;
  kairos-ext:goldHideColumn "fact_invoice.cost" .

billing:BillingCalendar a kairos-ext:CalendarProfile ;
  kairos-ext:calendarStartDate "2020-01-01"^^xsd:date ;
  kairos-ext:rolePlayingDate "InvoiceDate=fact_invoice.invoice_date" .

billing:TotalInvoiceAmount a kairos-ext:Measure ;
  kairos-ext:measureId "billing.total-invoice-amount" ;
  kairos-ext:measureExpression "SUM(fact_invoice[amount])" .
```

After:

```turtle
# model/extensions/billing-gold-ext.ttl
<https://example.org/ontology/billing> kairos-ext:goldSchema "gold_billing" .

billing:BillingCalendar a kairos-ext:CalendarProfile ;
  kairos-ext:calendarStartDate "2020-01-01"^^xsd:date .

# model/products/invoicing.ttl
<https://example.org/products/invoicing> a owl:Ontology ;
  kairos-ext:measure billing:TotalInvoiceAmount ;
  kairos-ext:goldHideColumn "fact_invoice.cost" .

billing:BillingCalendar kairos-ext:rolePlayingDate "InvoiceDate=fact_invoice.invoice_date" .

billing:TotalInvoiceAmount a kairos-ext:Measure ;
  kairos-ext:measureId "billing.total-invoice-amount" ;
  kairos-ext:measureExpression "SUM(fact_invoice[amount])" .
```

## 1. Before upgrading: keep the current output

On the toolkit you run today, emit every product and put the semantic models aside. They are
what you compare against in step 6.

```bash
kairos-ontology emit-gold invoicing --confirm-emit
```

Copy each `ontology-hub-publish/powerbi/<product>/<Product>.SemanticModel` folder outside
the hub, for example to `../before/<product>/`.

Leave `ontology-hub-publish/powerbi/<product>/<product>-gold-product.json` where it is
until step 3: it records which values each product skipped because they name a table the
product does not hold, and the migration reads it. Do not emit with the new toolkit before
step 3, which overwrites it.

## 2. Upgrade

Follow [Upgrade the toolkit](upgrade-the-toolkit.md). Then:

```bash
kairos-ontology compile --all --check
```

Each domain extension that carries a moved term fails with
`gold.model-asset-in-domain-extension`, naming the terms.

## 3. Move the terms

```bash
kairos-ontology migrate-product-files          # dry run: what moves where, what is left out
kairos-ontology migrate-product-files --write
```

The command writes `model/products/<product>.ttl` for every product and removes the moved
terms from the domain extensions, steps 3 and 4 below. It leaves a value out of a product
when that product's report from step 1 shows the product never applied it, and lists each
one. A product with no report gets every value and is named in the output; step 5 then
reports any value that does not apply.

Comments move with the value they are written above. A value leaves its domain extension
together with its comments and lands with them in every product file that gets it; the rest
of the extension keeps its text, so `git diff` of an extension shows only deleted lines. Each
product file has a `# From model/extensions/<domain>-gold-ext.ttl` section per domain. Every
file is parsed again and must hold exactly the planned triples.

The output names two exceptions. A file the command cannot write from its text (a statement
whose subject is a blank node, a `@base` directive) is written by rdflib, without comments;
so is a product file that reads such an extension. And a comment above a value that no
product gets is listed, because no written file keeps it. Restore either from `git diff` if
you want it. The command never overwrites an existing product file.

To do it by hand instead: a product is each entry under `gold.products` in `kairos.yaml`, and each domain that stands
alone as its own product. For each one, create `model/products/<product>.ttl`
(`model/products/<domain>.ttl` for a standalone domain):

1. Declare the prefixes the copied triples use, and one `owl:Ontology` resource with an IRI
   you choose, such as `<https://example.org/products/invoicing>`.
2. For every domain the product lists, copy that domain's moved terms **verbatim**:
   - the product-level values on the domain's ontology resource (`measure`, `parameter`,
     `calculationGroup`, `goldHideColumn`, the three relationship terms,
     `practiceException`, `bpaIgnoreRule`) go onto the product file's `owl:Ontology`
     resource;
   - every `Measure`, `Parameter`, `CalculationGroup` and `CalculationItem` resource is copied
     whole, under its own IRI;
   - `rolePlayingDate` values stay on the calendar profile's IRI, and `perspective` values on
     the class IRI.
3. A shared domain is read by several products, so **its terms are copied into the file of
   each product that reads it**. Each file is read on its own: two copies of one measure are
   two governed measures that happen to share a name.
4. The exception is a value a product skipped because it names a table the product does not
   hold. It is copied **only into the files of the products that hold its table**; in the
   product that skipped it, it now fails. The product report from step 1 shows which: a
   value listed under `references_outside_product`, and a `goldExcludeRelationship` value
   that is **not** in `excluded_relationships`. Toolkits before DD-266 skipped such an
   exclusion without listing it under `references_outside_product`.

A product file imports nothing and is never imported. Do not create shared files.

## 4. Empty the domain extensions

By hand only. Delete every moved term from each `<domain>-gold-ext.ttl`, including `rolePlayingDate` on the
calendar profile. Keep the calendar profile itself: it defines `dim_date`, and its IRI is
what the product file's date roles are written on.

## 5. Check

```bash
kairos-ontology compile --all --check
```

The table at the end of this guide says what each refusal means.

## 6. Compare

Emit every product again, and compare each new `.SemanticModel` folder with the copy from
step 1:

```bash
kairos-ontology emit-gold invoicing --confirm-emit
```

```bash
git diff --no-index ../before/invoicing ontology-hub-publish/powerbi/invoicing/Invoicing.SemanticModel
```

They must be identical. A difference means a term was missed, copied into the wrong product,
or copied with a change. The only expected differences are those the release notes announce
for the emitted model itself. `<product>-gold-product.json` is not part of the comparison: it
no longer carries `references_outside_product` or `deferred_references`.

## Afterwards: narrow a product

Products on the same domains can now differ. In one product's file only:

- `kairos-ext:goldSelectTable "dim_customer"` and
  `kairos-ext:goldSelectColumn "fact_invoice.amount"` turn the model into an allow-list. The
  table's key and the keys of the relationships it keeps come along, hidden.
- Remove a measure, or author one the other products do not have. A measure may read any
  table the product holds, whichever domain owns it.

Selection is discoverability, not security. The Gold table still holds every column, and a
workspace Viewer can read it over the SQL endpoint. Two products may read one domain only
when it is listed in `gold.shared_domains`, so the fact domain of such a pair is declared
shared too.

## Refusals

| Code | Meaning | Action |
|---|---|---|
| `gold.model-asset-in-domain-extension` | A domain Gold extension still carries a moved term. | Move it, steps 3 and 4. |
| `gold.unknown-product-file` | A file in `model/products/` names no product. | Rename it to a product in `kairos.yaml`, or to a standalone domain. |
| `measure.duplicate-id` | Two measures in one product file share a `measureId`. | A shared domain's measure was copied twice into one file; keep one. |
| `gold.unknown-primary-relationship`, `gold.unknown-excluded-relationship`, `gold.unknown-relationship-cross-filter` | The value names a relationship the product does not hold. | A skipped reference was copied into the wrong product (step 3.4), or the value is stale. Remove it from this product's file. |
| `calendar.missing-role-column` | A date role names a column the product does not hold. | As above. |
| `gold.unknown-hidden-column` | `goldHideColumn` names a column the product does not hold. | As above. |
| `gold.bpa-ignore-unknown-target` | A practice exception names an object the product does not hold. | As above. |
| `gold.perspective-unknown-table` | A perspective is on a class with no table in this product. | Remove it from this product's file. |
| `gold.unknown-selected-table`, `gold.unknown-selected-column` | A selection names a table or column the product's domains do not have. | Correct the name. |
| `security.coverage-unchecked` | The product requires security and does not shape, so its grant coverage is unproven. | Fix the product error reported beside it; this one then goes too. |
| `gold.product-domain-unused` | A domain the product lists contributes no selected table. | Select one of its tables, or drop the domain from the product in `kairos.yaml`. |

## Related

- [Design a data product](design-a-data-product.md)
- [Secure a data product](secure-a-data-product.md)
- [Upgrade the toolkit](upgrade-the-toolkit.md)
