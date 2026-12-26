# ADR-0112: Adopting a migration the harness did not start

Status: proposed (M7, 2026-12-26)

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
   - an **inventory**: every target entry point in the target graph built at that commit (`afs-understand side=target`,
     run as the setup PR's first step), and the target files that existed then (path and blob hash).

   The file is append-only after the setup PR. Check_installed treats it like `legacy-returns.json`: a later PR can't
   widen the baseline.
2. **The ledger says what is ported but unverified.** Each inventoried capability gets a ledger entry with the new
   status `adopted`: ported outside the harness, not yet verified. The Analyst maps entry points to capabilities, as for
   a fresh source. Nobody plans an `adopted` capability as a build. It is planned as **verification**.
3. **Gates treat the baseline as adopted, not as failed.**
   - **Ownership:** an entry point in the adoption inventory is owned by the pseudo-slice `adopted` until a slice claims
     it. Unclaimed, it is reported as "adopted, unverified" (a warning), never as unowned. A new entry point after
     `adopted_at` is held to ADR-0094 as before.
   - **Full mutation:** files in the baseline, unchanged since `adopted_at` (same blob) and not yet claimed by a verified
     slice, are left out of `mutation_full` and listed in the report as "adopted, not measured". Once a file changes or a
     slice verifies it, it counts. Mutation on changed code is unaffected: it covers only what a PR touches.
   - **CRAP, idiom and build** already run on changed code or the whole build, as today.
4. **Adoption slices verify instead of building.** The Planner groups `adopted` capabilities into adoption slices. Each
   slice runs the normal roles against existing code:
   - the Characterizer records the legacy behaviour and writes the customer spec;
   - a Migrator ticket runs the spec, tests and gates against the ported code and fixes only what fails. Its return says
     `mode: adopt`;
   - the Verifier audits;
   - acceptance runs the slice's full gates, with the slice's files no longer exempt.

   Accepting the slice moves its capabilities from `adopted` to `migrated` and its entry points to the slice.
5. **Done means no `adopted` entries left.** The adoption baseline only shrinks. Every adopted entry point and file is
   either verified by a slice or ruled out by the operator (`deferred` / `dropped`, as for any capability).

## Consequences
- Adoption needs no rewrite of ported code. Code that passes its spec is accepted as it is.
- Until its slice is verified, adopted code is visible as such in every gate report, never silently trusted.
- Bootstrap gains a mode, the ledger a status, and three gates (ownership, full mutation, the Planner's ledger reading)
  a baseline lookup. A fresh migration has no `adoption.yaml`, so nothing changes for it.
- First exercise: a simulated adoption from the .NET stand-in. A copy of its target at an earlier commit, with the
  harness files stripped, is adopted with `--adopt`, and the BookCatalog read slice is then verified as an adoption
  slice.
