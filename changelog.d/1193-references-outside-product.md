### Fixed
- **A Gold product can leave out a domain that a shared domain's calendar still names.** A
  calendar authored in a shared domain (`gold.shared_domains`) is read by every product
  that includes the domain, and `emit-gold` refused a product whose calendar had a
  `rolePlayingDate` on a table the product does not hold (`calendar.missing-role-column`).
  The only ways out were deleting the role, which cost the other products their date
  relationship, or keeping the unused domain, which under row-level security adds its facts
  to what must be covered. A product now skips a shared domain's reference to a table it
  does not hold, and lists it under `references_outside_product` in its product report.
  The same holds for `goldPrimaryRelationship`, `goldRelationshipCrossFilter`,
  `bpaIgnoreRule` and a field parameter's `parameterItem`. Nothing else changes: a
  reference from a domain only one product reads still fails, a wrong column on a table
  the product holds still fails, and `compile --all --check` fails a reference that no
  product including the domain applies, so a misspelled table is still caught (#1193).
