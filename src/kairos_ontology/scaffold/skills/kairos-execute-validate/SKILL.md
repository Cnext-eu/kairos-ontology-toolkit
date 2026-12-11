---
name: kairos-execute-validate
description: Validate ontology syntax, SHACL, bindings, and canonical compile diagnostics.
---

# Execute Validation

Validation is read-only unless the user explicitly requests an output file.

1. Resolve hub, ontology, catalog, and optional SHACL scope.
2. Set `KAIROS_SKILL_CONTEXT=1` and run `kairos-ontology validate` with the requested
   syntax, SHACL, or consistency options. Report exact findings.
3. Parse each closed `integration/bindings/*.binding.yaml` against the packaged EntityBinding
   schema by running `kairos-ontology compile <domain> --check --format json`.
4. Preserve ordered, source-located compiler diagnostics without changing their severity.
5. Distinguish ontology validity, binding compilation, and runtime dbt/platform testing.
6. Route fixes to the owning source, ontology, mapping, Gold, MDM, or architecture skill.
   A `security.*` finding (DD-263) is fixed by **kairos-design-data-product** in the file its
   location names, usually `model/security/<product>.ttl`; it always blocks `emit-gold`.
   Two of `validate`'s sections belong to **kairos-design-architecture**: the DDD overlay
   report (`validate --ddd` alone runs only that — the strategic file, each overlay merged
   with its domain, and the cross-file audit `ddd.context-redeclared` /
   `ddd.context-label-conflict` / `ddd.class-in-two-contexts`), and the class dispositions
   (`class-disposition.undecided-class` is a warning until the hub adopts the ledger, an
   error afterwards, degradable with `--degraded`).
7. Never read a raw ontology serialization (`.ttl`/`.rdf`/`.owl`) as text; treat
   `validate`/`compile` diagnostics, or `resolve-ontology`/`show-class-inventory`/
   `list-class-properties`/`explain-term` output, as authoritative — a `.ttl` carries only its own triples; the parents, inherited properties and inverse relations live in the modules it `owl:imports`, and only the CLI resolves that closure.

## Three distinct "dbt check" tiers — do not conflate them

"Run a dbt check" is ambiguous. There are three separate mechanisms; this skill's default hub
scope performs tier 1 always and tier 2 only on explicit opt-in. **Tier 3 is out of scope for
this skill** — it belongs to the dataplatform, not the hub.

| Tier | Command | What it validates | Runs in | Credentials? | In scope here? |
|---|---|---|---|---|---|
| **1. Canonical compile check** | `kairos-ontology compile <domain> --check --format json` | EntityBinding/OWL correctness → produces the CompilePlan. Not dbt. | The hub | No | ✅ Always (step 3 above) |
| **2. Offline dbt gate** | `kairos-ontology validate-dbt --platform <fabric\|databricks>` | The compiler-emitted dbt project actually parses/compiles (`dbt deps → parse → manifest → compile`) and satisfies DD-110 column parity. No models run, no data touched. | The hub, once for the whole `ontology-hub-publish/medallion/dbt`, after all domains emit | `dbt deps` needs package/network only; a synthetic offline profile is used, no real warehouse | ⚠️ Opt-in only — offer it, never run it silently |
| **3. Runtime dbt build/test** | Plain `dbt parse` / `dbt build` / `dbt test` | Whether real models build and real data passes tests against a live warehouse | The **dataplatform repo** (`kairos-setup-dataplatform` / `kairos-package-dataplatform`), never the hub | Yes — real connection/credentials required | ❌ Not performed by this skill; route the user there |

Passing tier 1 diagnostics do not parse the emitted dbt project — that's what tier 2 is for.
Passing tier 2 does not mean data is correct — that's tier 3, which requires a real warehouse
connection and lives entirely outside the hub.

### The platform comes from the hub, not from you

`validate-dbt` defaults `--platform` to the hub's own `adapter:` in `kairos.yaml`. Do **not**
ask the user which platform to target: the hub already declares it, and the emitted project you
are validating was compiled for exactly that adapter. Validating it against the other one tells
you nothing useful.

Supported values are `fabric-warehouse` and `databricks` (`fabric` still resolves to the former
with a deprecation warning; `fabric-lakehouse` is rejected — see DD-215).

Pass `--platform` only when the user explicitly asks to validate against something other than
the hub's declared adapter, and say plainly that you are overriding the hub's own configuration
when you do. If the hub declares no adapter at all, that is the thing to fix — point the user at
`kairos-setup-config` rather than guessing a platform for them.

### Prerequisites for tier 2 (`validate-dbt`)

`dbt` is **not** installed by default in the hub. It ships only as opt-in `uv` extras in the
hub's `pyproject.toml` (pinned `dbt-core>=1.10.1,<1.10.20` plus the matching adapter). Once the
platform is confirmed, check whether it is already synced; if `kairos-ontology validate-dbt`
fails preflight with "not installed", the fix is always one of:

```powershell
uv sync --extra dbt-validate-fabric      # dbt-core + dbt-fabric (fabric-warehouse)
uv sync --extra dbt-validate-databricks  # dbt-core + dbt-databricks
uv sync --extra dbt-validate             # dbt-core + dbt-fabric (generic/default)
```

Never suggest a global `pip install dbt-core` — the pinned extra keeps the dbt-core version
aligned with the adapter the hub actually emits for.

The canonical compiler is the authority for entity resolution, typed expressions, contracts,
relationships, adapters, and artifact planning. Do not edit Turtle without the ontology skill.
