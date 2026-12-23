### Fixed
- **`validate`'s GDPR scan no longer treats a satellite class as protection for its parent
  (#1112).** Declaring one class `kairos-ext:gdprSatelliteOf` a parent silenced every personal
  data warning on that parent, although nothing reads the annotation and the properties kept
  flowing to the parent's Silver and Gold tables. Those properties are now reported. **A hub
  that uses `gdprSatelliteOf` may see more warnings**; the scan still never fails a build.
- **The scan recommends controls that work.** It told authors to add `gdprSatelliteOf`, a
  retired term with no effect. It now names what does change the output: leave a property
  unbound, keep its column out of Gold with `goldExcludeColumn`, or limit rows with a policy in
  `model/security/`.
