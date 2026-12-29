### Added
- **`compile --check` reports a measure that adds up amounts in different currencies (#1310,
  DD-275).** Declare the currency of each amount column in the domain's Gold extension with
  `kairos-ext:goldAmountCurrency "fact_invoice.amount=column:fact_invoice.currency_code"`, or
  `"...=code:USD"` when every row is in one currency. A measure that aggregates a `column:`
  amount without reading its currency gets the advisory `gold.mixed-currency-sum` (practice
  `semantic-model.currency-safe-measure`). A measure that only reads other measures is not
  reported itself.
- **A declaration is checked and fails closed.** A currency column must be on the amount's own
  table, so a currency held only by a parent is first brought onto the fact. A code is checked
  against ISO 4217 when the domain imports the list: an unknown code fails, a withdrawn one
  warns with `gold.withdrawn-currency-code`.

### Notes
- **Hubs without declarations can see new advisories.** `gold.amount-currency-undeclared`
  (practice `semantic-model.amount-currency-declared`) names each measure typed `currency`
  whose amount has no declared currency. Generated files do not change.
