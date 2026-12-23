### Changed
- **The dataplatform deploy workflow pins fabric-cicd 1.6.0** (was 1.5.0). The calls the
  workflow makes are unchanged. One new check can reach a deploy: fabric-cicd now stops when
  two items in scope share a type and a name, which Fabric would have refused anyway.
  `update --upgrade` refreshes `deploy-powerbi-semantic-model.yml` in a dataplatform that has
  not edited it.
