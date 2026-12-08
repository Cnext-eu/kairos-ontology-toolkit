### Documentation
- **Row-level security: who may have access to what.** The how-to told you that the filters
  apply to workspace Viewers. A run with a user without admin rights showed that a Viewer reads
  every row of the Gold tables and of the grant tables over the warehouse's SQL endpoint, and
  that under single sign-on, which is how a Direct Lake model is deployed, a filtered user
  cannot open the model at all without access to the warehouse. Step 5 of
  `secure-a-gold-product`, the dataplatform's `CICD.md` and the `kairos-design-gold` skill now
  say what is required: bind a secured model to a connection with a fixed identity, give
  filtered users the model, report or app and no workspace role, and test as such a user, not
  as an admin. DD-263 is amended, and the run is recorded in the Fabric harness README. The
  toolkit does not yet deploy that connection (#1200 P1).
