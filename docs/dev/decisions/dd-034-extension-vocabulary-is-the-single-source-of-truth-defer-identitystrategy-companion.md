# Extension Vocabulary Explanation (`kairos-ext:`)

**Audience:** ontology hub authors writing `*-silver-ext.ttl` / `*-gold-ext.ttl`
extension files.
**Source of truth:** `src/kairos_ontology/scaffold/kairos-ext.ttl`
(namespace `https://kairos.cnext.eu/ext#`, prefix `kairos-ext:`).
**Related:** DD-007 (extend kairos-ext namespace), DD-021 (import whitelisting),
DD-022 (FK annotations), DD-034 (vocabulary as single source of truth).

---

## 1. What this vocabulary is for

Domain ontologies (`model/ontologies/*.ttl`) describe the **business meaning** of
entities and must stay free of physical storage concerns (R15). The medallion
projections (silver DDL/ERD, gold Power BI star schema) need **physical hints** —
table names, SCD types, surrogate-key definitions, measures, etc. Those hints live
in **separate extension files** that `owl:imports` the domain ontology and annotate
its classes/properties with `kairos-ext:` annotations.

```
model/
  ontologies/client.ttl        # business meaning (no storage concerns)
  extensions/
    client-silver-ext.ttl      # silver physical hints (imports client.ttl)
    client-gold-ext.ttl        # gold/Power BI hints (imports client.ttl)
```

---

## 2. Naming conventions (DD-034)

- **Layer-prefixed names** (`silver*`, `gold*`, `bronze*`) are layer-specific.
- **Bare names** denote cross-layer or layer-neutral concepts (e.g. `naturalKey`,
  `scdType`, `partitionBy`, `populationRequirement`).
- A local name is **never reused** across the `kairos-ext`, `kairos-bronze`, and
  `kairos-map` vocabularies — see the `incrementalColumn` caveat in §7.
- Every annotation a projector reads **must be declared** in `kairos-ext.ttl`. A
  guard test (`tests/test_ext_vocabulary_coverage.py`) enforces this.

**RESERVED** in the tables below means the annotation is declared (and documented)
but **not yet consumed** by a projector — safe to ignore until it is wired up.

---

## 3. Silver layer annotations

### 3a. Ontology-level (set on the `owl:Ontology` resource)

| Annotation | Range | Purpose | Default |
|---|---|---|---|
| `silverSchema` | string | Target Delta Lake / Fabric schema name (R1) | `silver_{domain}` |
| `surrogateKeyStrategy` | string | **RESERVED** — intended SK generation strategy (R2). SKs are currently generated unconditionally | `uuid` |
| `includeNaturalKeyColumn` | boolean | Include `{table}_iri` IRI lineage column (R3) | `true` |
| `namingConvention` | string | Column/table naming convention (R4). Values: `camel-to-snake` | `camel-to-snake` |
| `auditEnvelope` | string | Comma-separated `name TYPE` audit columns appended to every non-reference table (R9) | — |
| `inlineRefThreshold` | integer | Max business columns for a reference table to be inlined into the parent (S4) | `3` |

### 3b. Class-level

| Annotation | Range | Purpose |
|---|---|---|
| `silverTableName` | string | Explicit table name override (R4) |
| `scdType` | string | Slowly Changing Dimension type (R5, R8). `1` = overwrite, `2` = history (default `2`) |
| `inheritanceStrategy` | string | OWL subclass projection (R6, R16). `class-per-table` (default) or `discriminator` |
| `discriminatorColumn` | string | Discriminator column name; only with `inheritanceStrategy = discriminator` (R6) |
| `gdprSatelliteOf` | class | Marks this class as a GDPR satellite whose PK/FK points to the given parent (R7) |
| `isReferenceData` | boolean | Reference/code-list table → `ref_` prefix + SCD type 1 (R8) |
| `partitionBy` | string | Column(s) for `PARTITIONED BY` (R10) |
| `clusterBy` | string | Column(s) for Delta Lake Liquid Clustering `CLUSTER BY` (R10) |
| `naturalKey` | string | Space-separated property names (camelCase) forming the business key — drives SK generation and IRI construction. See §5 |

> **S3 Inheritance behaviour (DD-035):** The `inheritanceStrategy` annotation
> controls whether child classes (subtypes) get their own tables or are folded into
> the parent:
>
> - **`class-per-table`** (default): each subtype gets its own table with inherited
>   properties copied down. This is the safe default that preserves all information.
> - **`discriminator`**: subtypes are folded into the parent table, which gains a
>   discriminator column and any subtype-specific columns. Use when subtypes share a
>   single source table distinguished by a type column.
>
> All three projectors (silver, dbt, gold) now respect this annotation consistently.

### 3c. Property-level

| Annotation | Range | Purpose |
|---|---|---|
| `silverColumnName` | string | Explicit column name override (R4, R12) |
| `silverDataType` | string | SQL data type override, e.g. `NVARCHAR(64)` (R12) |
| `nullable` | boolean | Nullability override (R11). `false` = NOT NULL (SHACL `sh:minCount 1` also implies NOT NULL) |
| `populationRequirement` | string | Intent: `required` / `optional` (default) / `derived` / `unmapped` |
| `derivationFormula` | string | SQL expression for a `derived` property; may reference sibling columns |
| `junctionTableName` | string | Junction/bridge table name for a many-to-many object property (R13) |
| `conditionalOnType` | string | Space-separated discriminator subtypes for which this FK column is active (R14) |

---

## 4. Gold product profile annotations (DD-112/DD-113)

Gold is a consumption-oriented profile registry, not a universal star-schema rule.
The only implemented profile is `dimensional-powerbi-v1`.

### 4a. Ontology-level

| Annotation | Range | Purpose |
|---|---|---|
| `goldProductProfile` | string | Required registered profile; v1 accepts only `dimensional-powerbi-v1` |
| `goldSchema` | string | Required explicit target schema |
| `measure` | `Measure` | Links first-class governed measures |
| `calendarProfile` | `CalendarProfile` | Links explicit bounded calendar assumptions |
| `securityPolicy` | `SecurityPolicy` | Retired (DD-263): a policy names its product with `securesProduct` instead |

### 4b. Class-level

| Annotation | Range | Purpose |
|---|---|---|
| `goldTableType` | string | Required explicit `fact`, `dimension`, or `bridge`; never inferred |
| `goldTableName` | string | Deterministic physical/semantic table name |
| `goldSourceModel` / `goldSourceVersion` | string | Exact passing Silver registry binding |
| `factGrain` / `factType` | string | Required fact grain and transaction/periodic/accumulating behavior |
| `dimensionExposure` / `dimensionVersionBinding` | string | Explicit current/history/dual and version behavior |
| `bridgeGrain`, `bridgeEndpoint`, `bridgeEndpointBinding` | mixed | Explicit bridge row grain and endpoint key bindings |
| `bridgeCardinality`, `bridgeWeightColumn`, `bridgeAllocationSemantics` | string | Explicit bridge cardinality and allocation |
| `perspective` | string | Navigation-only table grouping; never security |

### 4c. Governed semantic resources

| Annotation | Range | Purpose |
|---|---|---|
| `measureExpression` | string | DAX on a first-class `Measure`; never removes its base column |
| `measureLifecycleState` | string | `intent`, `provisional`, `validated`, or `approved` |
| `measureColumnDependency` / `measureDependency` | resource | Resolved emitted-column and measure dependencies |
| `measureDataType`, `measureFormatString`, `measureFolder` | string | Semantic result and display contract |
| `measureOwnerRole`, `measureValidationTest`, `measureValidationEvidence` | string | Approval/test evidence |
| Calendar fields | mixed | Bounds, fiscal/week, locale, holiday, time zone, closure, role dates, approval |
| Security fields | mixed | Role, optional test labels and evidence, fail closed; authored in `model/security/` (4d) |

### 4d. Dynamic row-level security (DD-263)

Authored on a `SecurityPolicy`, one per Gold product, only in `model/security/*.ttl`; security
terms in a domain file are refused. `entitlementSource`, `identityMapping`, `filterDirection`,
`securityBinding`, `securityPolicy` and `securityNotRequired` are retired (`owl:deprecated`,
refused with `security.retired-term`).

| Annotation | Range | Purpose |
|---|---|---|
| `securesProduct` | string | The Gold product the policy secures; exactly one, one policy per product |
| `identityExpression` | string | `upn` (`USERPRINCIPALNAME()`), `objectId` (`USEROBJECTID()`) or `upnOrObjectId`; required |
| `rolePolicy` | string | The one role's name; optional, default `Reader` |
| `entitlementWildcard` | string | Key value granting every row of a text key; default `*`. Also on an `EntitlementTable`, the only wildcard an integer key can have |
| `entitlementTable` | `EntitlementTable` | Links an entitlement table the policy filters on (AND across tables); at least one |
| `securityProtectedTable` | string | A dimension that must be secured too; dimensions are public by default, facts and bridges never are |
| `securityPublicTable` | string | `"<table>: <reason>"`: a fact or bridge exempt from the coverage proof; listed in the product report |

On an `EntitlementTable`:

| Annotation | Range | Purpose |
|---|---|---|
| `entitlementSchema`, `entitlementTableName` | string | Physical location, in the same OneLake item as Gold |
| `entitlementUserColumn`, `entitlementKeyColumn` | string | The identity column and the granted business key |
| `entitlementKeyType` | string | `string` (default) or `integer`; must match every target column |
| `entitlementTarget` | `EntitlementTarget` | Where the key is matched; at most one target per Gold table |

On an `EntitlementTarget` (usually a blank node):

| Annotation | Range | Purpose |
|---|---|---|
| `targetColumn` | string | `Table.column` on one Gold table, repeated for OR; a business key, never a surrogate |
| `lookupTable` | string | Gold table to look the key up in (bridge or one-hop link), read through a hidden copy |
| `lookupKeyColumn`, `lookupReturnColumn` | string | Lookup column matched against the key, and the column returned to `targetColumn` |
| `lookupConditionColumn`, `lookupConditionValue` | string | Optional row condition on the lookup (`role_code IN {...}`) |

---

## 5. Identity & the `naturalKey` warning (FK-children)

`naturalKey` drives surrogate-key (`{class}_sk`) and IRI generation. A class **with
no `naturalKey`** produces NULL SK/IRI columns, so the dbt projector emits a warning.

For **FK-child** entities — a class targeted by `kairos-ext:silverForeignKeyOn` (its
FK column lands on the child's table pointing back to the parent) — the warning is
**context-aware**: it names the parent and explains the options.

```
Class 'Address' has no kairos-ext:naturalKey and is an FK-child of Party
(via kairos-ext:silverForeignKeyOn) — its surrogate key and IRI will be NULL.
If this is a weak entity, add a kairos-ext:naturalKey for its composite business
key (e.g. a type/discriminator column distinguishing rows under the same parent);
if it has its own source identity, add that key; if it is purely embedded,
consider denormalising it onto the parent table. Resolve via: kairos-design-silver
```

There is **no `identityStrategy` annotation** — it was evaluated in CR-3 and
**deferred** (DD-034). The improved warning (Option 4) is the current mechanism;
add the appropriate `naturalKey` to resolve it. See
`docs/archive/CR3-naturalKey-identity-strategy-2026-05-30.md`.

---

## 6. Import whitelisting (DD-021) & FK annotations (DD-022)

### Import whitelisting — imported classes are NOT projected by default

| Annotation | Level | Range | Purpose |
|---|---|---|---|
| `silverInclude` | class | boolean | Claim one imported class for silver projection |
| `silverIncludeImports` | ontology | boolean | Bulk-claim all first-level imported classes for silver (peer hub domains excluded) |
| `goldInclude` | class | boolean | Claim one imported class for gold projection |
| `goldIncludeImports` | ontology | boolean | Bulk-claim all first-level imported classes for gold |

### Foreign keys — declare FKs without OWL cardinality restrictions

| Annotation | Level | Range | Purpose |
|---|---|---|---|
| `silverForeignKey` | object property | boolean | Mark an object property as a FK column (equivalent to `owl:FunctionalProperty`, works on imported properties) |
| `silverForeignKeyOn` | object property | class | Override which class receives the FK column (must be the domain or range). When set to the range, the FK lands on the range table pointing back to the domain. Implies `silverForeignKey true` |

> See the **kairos-design-silver** skill §3e for using `silverForeignKey` /
> `silverForeignKeyOn` when a domain imports reference models whose object
> properties lack cardinality restrictions.

---

## 7. Caveat: two `incrementalColumn` annotations

| Annotation | Namespace | Status | Consumed by |
|---|---|---|---|
| `kairos-bronze:incrementalColumn` | `https://kairos.cnext.eu/bronze#` | **Live** | dbt projector — drives incremental silver loads |
| `kairos-ext:incrementalColumn` | `https://kairos.cnext.eu/ext#` | **RESERVED** | Read by the gold projector but not rendered |

They share a local name but are **different annotations on different resources**.
Use `kairos-bronze:incrementalColumn` on a bronze `SourceTable` to drive dbt
incremental materialization; do **not** expect `kairos-ext:incrementalColumn` to
affect gold output today. (A future rename of the gold one is tracked in DD-034.)

---

## 8. Reserved annotations summary

These are declared and documented but **not yet consumed** — safe to ignore:

- `kairos-ext:surrogateKeyStrategy` (silver, ontology-level)
- `kairos-ext:incrementalColumn` (gold, class-level)
- `kairos-ext:rolePlayingAs` (gold, property-level)

If you set them today, nothing changes in the generated output.
