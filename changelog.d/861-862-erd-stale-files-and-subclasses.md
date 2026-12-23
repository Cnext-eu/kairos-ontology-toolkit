### Fixed
- **`project --target erd` removes the diagram of a renamed or deleted domain (#861).** The old
  `<domain>-erd.mmd` stayed in `ontology-hub-publish/architecture/erd/`, and the drift gate could
  not see it. The run now records what it wrote in `.kairos-projection-manifest.json` and removes
  recorded files it no longer writes. **Commit that new file.** A diagram from before this release
  is never deleted: the run names it, so you can remove it yourself.
- **`project --ontology <file>` no longer deletes other domains' `ddd` files**, and no longer
  redraws the hub-wide master class diagram from one domain. A run in which a domain fails is
  treated the same way.
- **An imported subclass of a domain class shows its own members in the class diagram (#862).**
  It was drawn as an empty box, although nothing else in the diagram listed them.

### Notes
- The class diagram's header explains the new rule, so every `*-erd.mmd` changes once. Run
  `project --target erd --target ddd` and commit the result; the drift gate fails until then.
