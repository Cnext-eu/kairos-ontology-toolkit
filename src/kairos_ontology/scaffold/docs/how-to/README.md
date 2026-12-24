# How-to guides

Task recipes for people who already know roughly what they want. For a linear walkthrough
of the whole lifecycle read the [user guide](../USER_GUIDE.md); for the complete command
surface see the [CLI reference](../CLI_REFERENCE.md); for *why* the system is shaped this
way see the [architecture](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/ontology-dbt-dataplatform-design-architecture.md) and
the [decision log](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/toolkit-design-decisions.md).

| Goal | Guide |
|---|---|
| Start a new hub | [Create a hub](create-a-hub.md) |
| Agree and record what the business means | [Capture business context](capture-business-context.md) |
| Get a source system's schema into the hub | [Import a source system](import-a-source-system.md) |
| Define what the business means | [Design a domain](design-a-domain.md) |
| Say how many of something a relationship allows | [Declare relationship cardinality](declare-relationship-cardinality.md) |
| Carry an architect's logical model without growing Silver | [Document the architecture with a DDD overlay](document-architecture-with-a-ddd-overlay.md) |
| Connect a source table to a canonical entity | [Bind a source to an entity](bind-a-source-to-an-entity.md) |
| Onboard a second system to an entity you already model | [Add a second source to a class](add-a-second-source-to-a-class.md) |
| Bind a code list, extend it locally, and map source codes to it | [Use reference data and code lists](use-reference-data.md) |
| Handle logic a binding cannot express | [Write a contracted dbt model](write-a-contracted-dbt-model.md) |
| Produce the dbt artifacts | [Compile and emit](compile-and-emit.md) |
| Deliver a Power BI semantic model | [Design a data product](design-a-data-product.md) |
| Get timestamps, calendar roles and time zones right from source to report | [Handle dates and time](handle-dates-and-time.md) |
| Pick between USERELATIONSHIP, TREATAS, CROSSFILTER and a role-playing table, and spot the anti-patterns | [Choose a relationship pattern](choose-a-relationship-pattern.md) |
| Move measures and other model assets out of the domain extensions (DD-266) | [Migrate semantic-model assets to data products](migrate-semantic-model-assets-to-products.md) |
| Decide personas, grant-table form and limits before writing a security policy | [Design the row-level security of a data product](design-row-level-security.md) |
| Show each user only their own rows | [Secure a data product with row-level security](secure-a-data-product.md) |
| Use the output downstream | [Consume from a dataplatform](consume-from-a-dataplatform.md) |
| Move to a newer toolkit | [Upgrade the toolkit](upgrade-the-toolkit.md) |
| Record why a modelling choice was made | [Record a decision](record-a-decision.md) |

Each guide names the skill that automates it. In an AI coding session, prefer the skill:
it runs pre-flight checks and validation gates the raw commands skip. These guides are
what the skill is doing, written out — for when you need to do it yourself, or to
understand a failure.

**One rule throughout.** Never read a `.ttl`, `.rdf` or `.owl` file as text to answer a
semantic question. Use `explain-term`, `show-class-inventory`, `list-class-properties` or
`resolve-ontology`. Serialised RDF does not reveal prefix-relative IRIs, properties
inherited across an `owl:imports` chain, or equivalence and inverse relations (DD-103).
