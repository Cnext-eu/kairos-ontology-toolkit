### Security
- **The hidden `security_lookup_*` tables of a row-level security policy now have a row filter
  (#1200, DD-263).** A list that looks its values up in another table reads a hidden copy of
  that table, and the role did not filter the copy. A user with Build permission, or an XMLA
  client, could read its key, return and condition columns for every row. The copy now shows a
  user only the rows their own granted values look up; a user who holds the wildcard sees none
  of its rows and still everything the wildcard grants. What users see in the Gold tables does
  not change.

  **A hub with a lookup in a policy must run `emit-gold`, release and deploy to get the
  filter.** Only `roles/security.tmdl` and the product report (new key
  `security.filtered_lookups`) change. A policy without a lookup, or no policy, generates the
  same model.
