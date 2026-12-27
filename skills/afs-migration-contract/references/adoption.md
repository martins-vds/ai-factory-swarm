# Adoption: a migration the harness did not start (ADR-0112)

A target that already holds ported code (a migration begun by hand) is adopted. The harness verifies that code and then
accepts it. It is never trusted as migrated without checks, and never rebuilt.

## The baseline
`bootstrap.py --adopt` (or `afs-adopt inventory`, once) writes `.migration/adoption.yaml` in the setup PR, at a
committed target. It holds:
- **entry points:** the endpoints the target's graph rule packs read from the code, keyed by verb, route and file.
  A model's endpoints never enter it;
- **files:** the tracked target files, with their blobs;
- **data:** schema files and tables;
- **tests:** the test files.

Nobody edits it after that: installed.json lists it, so check_installed fails an edit. What's still to do is derived
from it: `afs-adopt status` lists the unowned adopted entry points, the unmeasured files and the `adopted` capabilities.

## Roles
- **Analyst:** maps the inventoried entry points to capabilities, as for any source. Each capability already ported
  gets a ledger entry with `status: adopted` (see afs-ledger), with `target.components` naming the code that's there.
- **Planner:** plans `adopted` capabilities as **adoption slices**, which verify and never build. Each slice has:
  - a Characterizer ticket: record the legacy behaviour and write the customer spec. The target already exists, so
    run the spec against it (`afs-spec run`) before finishing, as the PR check will. Each case starts from the
    profile's `spec.serve.reset` state, which may seed rows (adopt#16: list cases that assumed an empty database
    failed on CI). A case that fails against the adopted code is a finding, not a spec to bend: list it in the
    capability's ledger `divergences: [{case: <file>.yaml#<n>, reason, ruling}]`. `afs-spec run` then reports it as
    diverged, not failed, while the capability is `adopted`; the Migrator ticket fixes it and removes the entry in
    the same PR (a listed case that passes fails the run), and `migrated` with divergences is refused (adopt#35);
  - one Migrator ticket per capability group, in `mode: adopt`: run the spec, the tests and the gates against the
    existing code, and fix only what fails;
  - the Verifier, then acceptance.

  Scope each ticket to whole files where possible: a file a slice touches loses its full-mutation exemption.
- **Migrator, `mode: adopt`:** write `mode: adopt` in the return.
  - Keep changes inside the ticket's files.
  - Existing tests count as they are. A test that only passes against the old behaviour is a finding: fix the test or
    the code, and say which in the return.
  - Data: check the ported schema against the schema as the adopted code defined it: `afs-adopt schema --against
    HEAD` prints each inventoried table's defining files and columns at the adoption commit, and what changed since
    (a fluent configuration shows only as its file's blob). A change the legacy data doesn't support is a
    finding. Data reconciliation (`data_reconcile.py`, `afs-data-pipeline`) runs only when the slice migrates data, as
    in a migration slice: the profile names a snapshot and the plan has a data-migration ticket. Reading or writing
    data through the app doesn't trigger it, and a missing snapshot alone never blocks a slice.
- **Acceptance:** the slice's capabilities go from `adopted` to `migrated` in the acceptance PR, which adds the
  passed acceptance record (`check_return_contract.py` refuses the move in any other agent PR), its slice file owns their entry points,
  and its tickets' files are measured by full mutation.

## What the gates do meanwhile
- **Ownership (graph_gate):** an inventoried entry point that no slice owns is reported as "adopted, unverified". It's
  a warning, never a failure. An entry point that isn't in the inventory is held to ADR-0094 as usual.
- **Full mutation (`afs-mutation --all`):** an inventoried file still exactly as adopted (same blob), and in no plan
  ticket's `files`, is left out and listed as "adopted, not measured". Any change to it, or a ticket that names it,
  brings it in.
- **Spec:** the cases of an `adopted` capability run (the code exists). They aren't pending.
- **Mutation on changed code, CRAP and idiom:** unchanged. They cover what a PR touches.

Adoption is done when `afs-adopt status` prints `done=yes`. That needs three things:
- no unowned inventoried entry point (one an adoption slice removed on purpose, because the legacy app never had it,
  is ruled out in the same file under `entry_points: [{verb, route, file, ruling, reason}]`);
- no `adopted` capability (one the operator rules out is `deferred` or `dropped`, as usual);
- every inventoried file claimed by a ticket (a file, folder or glob in its `files`) or ruled out by the operator in
  `.migration/adoption-rulings.yaml` (`files: [{path, ruling: owner/repo#N, reason}]`: generated code, or startup
  glue no capability owns).

A file nobody claims stays out of full mutation until one of those happens.
