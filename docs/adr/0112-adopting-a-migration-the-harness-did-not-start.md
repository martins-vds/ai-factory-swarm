# ADR-0112: Adopting a migration the harness did not start

Status: accepted (M7, 2026-12-27)

## Context
Bootstrap assumes it starts the migration: the target repo has no migrated code, the ledger starts `pending`, and every
target entry point and every line of target code arrives through a ticket the harness planned, built, verified and
accepted. An operator who began a migration by hand (in parallel with the harness's own development) and wants the
harness from now on has a target that already holds ported code. Installed as it is today, the harness fails on it:

- **Ownership (ADR-0026, ADR-0094).** Acceptance runs the target graph gate with `--enforce-ownership`; every endpoint the
  manual work added is "owned by no slice", so the first acceptance fails on code no ticket touched.
- **Full mutation (ADR-0035).** `mutation_full` at acceptance scores the whole target against `mutation_score_min`;
  untested ported code drags it under.
- **The ledger.** Nothing records which capabilities are already ported, so the Analyst and Planner would plan them again
  as `pending`, and a Migrator would rebuild working code.
- **Evidence.** Ported code has no characterization, spec, return file or acceptance run behind it, so nothing tells a
  reviewer whether it behaves as the legacy app did.

The operator ruled (M7): adopted code is **verified, then accepted**. It is neither trusted as migrated nor rebuilt.
The legacy source and the target are already the usual pair: one pinned legacy repo, one target repo.

## Decision
1. **Adoption is a bootstrap mode with a recorded baseline.** `bootstrap.py --adopt` installs the harness as usual and
   writes `.migration/adoption.yaml`:
   - `adopted_at`: the target commit;
   - the harness commit and date;
   - an **inventory**, built only from what reads the code, never from a model:
     - **entry points:** the endpoints the stack's rule packs add to the target graph at that commit (nodes tagged
       `afs-enriched`), each keyed by verb, route and file, not by node id. A model's endpoints vary from build to
       build of the same tree (#412, #417, #418), so they never enter the inventory, and later graphs are matched on
       the same key;
     - **files:** the target source files that existed then, by path and blob hash;
     - **data:** the schema the target already defines (EF Core migrations or model snapshot, SQL scripts), by path and
       blob hash, and the database objects the graph's data rules found;
     - **tests:** the test projects and files that existed then.

   `adoption.yaml` is **immutable** after the setup PR, and `check_installed` refuses any edit to it. What is still
   unverified is *derived*: the inventory minus what accepted adoption slices have claimed. A capability counts as
   claimed when the ledger says `migrated`, `deferred` or `dropped`. The file never changes; the ledger moves.
2. **The ledger says what is ported but unverified.** Each inventoried capability gets a ledger entry with the new
   status `adopted`: ported outside the harness, not yet verified. The Analyst maps entry points to capabilities, as for
   a fresh source. Nobody plans an `adopted` capability as a build. It is planned as **verification**.
3. **Gates treat the unverified baseline as adopted, not as failed.**
   - **Ownership:** an inventoried entry point (matched by verb, route and file) whose capability is still `adopted`
     is reported as "adopted, unverified" (a warning), never as unowned. An entry point not in the inventory is held
     to ADR-0094 as before.
   - **Full mutation:** an inventoried file that is unchanged since `adopted_at` (same blob) and not yet claimed is left
     out of `mutation_full`, and listed in the report as "adopted, not measured". **Any change to the file brings it
     in**, including one by a slice outside the file's own capability, or a reformat or rename. That is intended: once
     touched, the harness measures it. So the Migrator in `mode: adopt` keeps its changes inside its slice's files,
     and the Planner scopes each adoption slice to whole files where it can.
   - **Mutation on changed code, CRAP and idiom** work as today: they cover what a PR touches, and the first PR that
     touches adopted code is held to them for what it touched.
4. **Adoption slices verify instead of building.** The Planner groups `adopted` capabilities into adoption slices. Each
   slice runs the normal roles against existing code:
   - the Characterizer records the legacy behaviour and writes the customer spec;
   - a Migrator ticket runs the spec, tests and gates against the ported code and fixes only what fails. Its return
     says `mode: adopt`;
   - the Verifier audits;
   - acceptance runs the slice's full gates, with the slice's files no longer exempt.

   Accepting the slice moves its capabilities from `adopted` to `migrated`.
   - **Existing tests** count toward the slice's gates as they are, and the Migrator doesn't re-own them. Like code,
     a test file is the Migrator's to change once its slice claims it, and finish-check ownership (ADR-0111) applies
     from that change on. A test that only passes against the old behaviour is a finding for the slice: fix the test
     or the code, and record which.
   - **Data:** the inventoried schema is the starting point (`afs-adopt schema`: each table's defining files,
     with blobs, and the entity's columns at the adoption commit; `data.files` lists those files, not only
     migrations and SQL, since an app may create its schema at runtime: adopt#25): a ported schema change that the legacy data doesn't
     support is a finding, not an assumption. Data reconciliation (`data_reconcile.py`, with the snapshot baseline)
     runs only when the adoption slice migrates data, the same rule as a migration slice (`afs-data-pipeline`): the
     profile names a snapshot and the plan has a data-migration ticket. A capability that merely reads or writes data
     through the app doesn't trigger it (amended after the adopt repo's plan, adopt#10).
5. **Done means nothing is left `adopted` or unmeasured.** Every inventoried entry point is owned by a slice, no
   capability is `adopted` (each is `migrated`, `deferred` or `dropped`), and every inventoried file is either claimed
   by a ticket (as a file, a folder or a glob in its `files`) or ruled out by the operator in
   `.migration/adoption-rulings.yaml` (`files: [{path, ruling: owner/repo#N, reason}]`): generated code, or startup
   glue no capability owns. A file nobody claims would otherwise stay out of full mutation for ever (review of
   #421). An inventoried entry point an adoption slice removed on
   purpose (the legacy app never had it) is ruled out the same way, under `entry_points: [{verb, route, file, ruling,
   reason}]`, since no slice will ever own it. `afs-adopt status` prints `done=yes` only then. Ownership there is graph_gate's own rule, applied to the
   committed target graph, or else an exact verb-and-route match. It never matches by substring.

## Consequences
- Adoption needs no rewrite of ported code. Code that passes its spec is accepted as it is.
- Until its slice is verified, adopted code is visible as such in every gate report, never silently trusted.
- Bootstrap gains a mode, the ledger a status, and three gates (ownership, full mutation, the Planner's ledger reading)
  a baseline lookup. A fresh migration has no `adoption.yaml`, so nothing changes for it.
- First exercise: a simulated adoption from the .NET stand-in. A copy of its target at an earlier commit, with the
  harness files stripped, is adopted with `--adopt`. Pick a commit where at least one endpoint has no spec case yet,
  so the run takes both paths: an adoption slice that claims a capability, and the "adopted, unverified" warning for
  one not claimed yet.
- Review (WSL, delegated): the inventory is keyed on rule-pack endpoints, the file is immutable with the shrinking
  derived from the ledger, a touched file loses its exemption, and existing tests and data are covered.

## Implementation
- **`afs-adopt` and `adoption.py`:**
  - `inventory` runs the profile's target rule packs over the tree, with no model, and records the tracked files and
    blobs, the schema files and tables, and the tests.
  - `status` derives what is left.
- **Bootstrap:** `bootstrap.py --adopt` runs the inventory before installing, so installed.json lists
  `.migration/adoption.yaml`, and check_installed then fails any edit. Re-pins keep the file.
- **Gates:**
  - **graph_gate:** an inventoried, unowned entry point is a warning ("adopted, unverified").
  - **`afs-mutation --all`:** leaves out inventoried files with an unchanged blob that no plan ticket names.
  - **afs-spec:** runs the cases of `adopted` capabilities.
- **Ledger:** the schema gains `adopted`.
- **The Migrator's return:** carries `mode: adopt`. Returns accept extra keys, so the schema doesn't change.
- **Guidance:** afs-migration-contract → references/adoption.md, afs-ledger and afs-bootstrap.
