### Added
- **Warnings for row-level security that silently hides rows (#1200).**
  - `kairos_not_padded`: a grant value or user with a space before or after it.
  - `kairos_user_identity_format`: a user value that is not the kind `identityExpression`
    compares, such as a display name under `objectId`.
  - `security.inactive-role-unfiltered`: a fact with an active and an inactive relationship to
    one filtered dimension, so grants follow only one of its roles. `compile --check` and
    `emit-gold` print it.

  The first two are warn-level dbt tests on a product's grant tables. None of the three blocks a
  build.

### Notes
- `macros/kairos_security_tests.sql` ships with every hub, so **every hub sees that file change**
  on its next `compile --emit`; commit it. The grant source files change only in hubs with a
  security policy.
