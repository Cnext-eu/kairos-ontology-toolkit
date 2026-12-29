# DD-275: The currency of an amount is declared in Gold, and measures that mix currencies are reported

**Status:** Accepted
**Date:** 2026-12-29
**Affects:** `scaffold/kairos-ext.ttl` (`goldAmountCurrency`), `core/reference_lists.py`,
`core/compiler/adapter.py`, `core/compiler/kernel.py`, `core/projections/dbt/policy_bind.py`,
`policy_normalize.py`, `policy_specs.py`, `gold_specs.py`, `gold_shape.py`,
`gold_shape_checks.py`, `practices/semantic-model/rules.yaml`. Extends
[DD-240](dd-240-modelling-best-practices-live-in-one-catalogue-that-the-docs-the-skills-and-the-checks.md).
**Issue:** #1310

### Context

A measure can sum amounts held in different local currencies and show one total. The figure
looks plausible and is wrong. `measureDataType "currency"` only selects a decimal type, and
nothing recorded which currency an amount column is in, so nothing could warn.

Which reporting currency a hub uses, which currencies it offers and which rate it converts at
stay hub decisions.

### Decision

**1. The domain declares each amount column's currency.** `kairos-ext:goldAmountCurrency` is
`"Table.amount=column:Table.currency"` or `"Table.amount=code:USD"`. It is a fact about the
data, so it lives in the domain's Gold extension and a product file refuses it (DD-266). It
names columns, not ontology properties: a money value object yields one amount column per `via`.

**2. It fails closed**, as `goldExcludeColumn` does (DD-217): on a malformed value, a column the
domain does not emit, an amount declared twice, and a currency column on another table. It is
judged on the domain's tables, before a product selects columns.

**3. The currency must be on the amount's own table.** When it sits only on a parent, the hub
brings it onto the fact. This is intended: a guard on a parent's column holds only as long as
every route between the two tables filters, which the compiler would have to prove per measure.

**4. A `code:` is checked against ISO 4217 when the domain's closure carries the list**
(`iso4217:CurrencyCode`, DD-258). An unknown code fails. A withdrawn code warns with
`gold.withdrawn-currency-code`, because historic amounts can be in one. Without the list only
the form is checked. The compiler reads the list where it loads the closure and passes it on
as plain values.

**5. `gold.mixed-currency-sum` (advisory) judges a measure's own DAX.** It reports a measure that
names a `column:` amount inside an aggregation and reads neither the currency column nor a
column of the dimension it joins.

- Any aggregation counts: `SUM`, `AVERAGE`, `MIN`, `MAX`, `MEDIAN`, `PRODUCT`, `GEOMEAN`,
  percentiles, deviations and variances, their `X` forms, `TOTALYTD`/`QTD`/`MTD` and the
  opening and closing balances. Counts do not mix currencies.
- A measure that only reads other measures takes their status. Reporting every wrapper of a
  guarded base would bury the one measure to fix.
- `USERELATIONSHIP`, `CROSSFILTER` and `TREATAS` over a relationship name an edge, not a value,
  so they are no guard. A dimension on an inactive relationship counts when the measure
  applies that relationship.
- Whether a guard is correct is not judged.

**6. `gold.amount-currency-undeclared` (advisory) finds hubs that declared nothing.** It reports
a measure typed `currency` that aggregates decimal columns of which none is declared. One
declared amount is enough: in `SUMX(f, f[qty] * f[price])` or a sum divided by a sum, the other
column may be a quantity, and the compiler cannot tell.

**7. No generated file changes**, with or without a declaration. A hub without declarations can
get new advisories from point 6.

### Consequences

- Three designs need a `practiceException`: a row-by-row conversion with a rate column, an
  unguarded base that only guarded measures read, and a guard kept in another measure.
- A measure that subtracts an undeclared amount from a declared one is not reported by point 6.
- An amount carried through a virtual column (`ADDCOLUMNS`, then `SUMX` over it) is not seen.
- Calculation items are not judged.

### Rejected

- **Following measure references.** See point 5.
- **Accepting a currency column on a related table.** See point 3.
- **Deriving the declaration from a value object's currency property.** One property maps to
  several columns, and which currency column belongs to which amount is not in the ontology.
- **An error instead of an advisory.** The three exceptions above are ordinary designs.
