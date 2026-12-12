### Changed
- **Dataplatforms move to Semantic Link Labs 0.19.0 and fabric-cicd 1.5.0.** The advisory
  Best Practice Analyzer notebook installs `semantic-link-labs==0.19.0` (was 0.18.1), and
  `deploy-powerbi-semantic-model.yml` installs `fabric-cicd==1.5.0` (was 1.4.0). Every Semantic
  Link Labs function the notebook calls has the same source in 0.19.0, and its bundled BPA rules
  are byte-identical. fabric-cicd's `FabricWorkspace` and `publish_all_items` signatures, its
  `find_replace` handling and its environment-key lookup are unchanged. Its new
  connection-binding failure reporting applies only to a `semantic_model_binding`, which the
  hub's `parameter.yml` does not declare. A dataplatform picks both up with
  `update --refresh-workflows`.
