# ADR-0032: Data moves from a snapshot through one mapping, and reconciliation is computed

- Status: Accepted (martins-vds, 2026-11-06: "write a harness skill for moving relational data from a snapshot")
- Date: 2026-11-06
- Refines: ADR-0010

## Context
ADR-0010 makes data migration a workstream with a repeatable pipeline and reconciliation checks, but
the harness gave it no tool or skill. On the pilot, the `data-migration` capability was a gap: no
pinned skill covered Derby → PostgreSQL. The only data skills in the stack pack were Oracle-specific.
A skill per engine pair would multiply. And reconciliation counted by an agent would break ADR-0017:
gate results come from tools.

## Decision
1. **One engine-agnostic contract**, in the harness skill `afs-data-pipeline`:
   - **Snapshot:** one CSV per table with a header row, NULL as a marker (`\N`), and a manifest with
     row counts and sha256. The operator exports it (`profile.data.snapshot_owner`).
   - **Mapping file**, committed: target table ← source table, columns, declared transforms, keys and
     references. Tables are listed in load order.
   - **Stack-specific loader and export**, named in the profile (`data.load`, `data.export`). The loader
     reads the mapping, so conversions live in one place.
2. **Reconciliation is a tool.** `tools/data_reconcile.py`:
   - `snapshot` checks the snapshot's integrity;
   - `reconcile` compares the snapshot with the target's own export, through the mapping: row counts,
     a checksum of the mapped rows, the first differing keys, and referential integrity.

   It exits 1 on any mismatch and prints `AFS-RESULT gate=data-reconcile`. A value that a `map`
   transform doesn't list is an error, never a guess.
3. **Production data is never committed.** Bootstrap gitignores `.migration/data/snapshot/` and
   `.migration/data/target-export/`. The manifest's counts and the reconciliation report are the
   committed evidence.
4. **Roles.**
   - The Data Specialist Migrator builds the mapping, loader and export.
   - The Planner plans data slices with the skill.
   - The Verifier re-runs reconciliation itself.
   - The Auditor treats the reports and invariant tests as evidence.

## Consequences
- A new source engine needs an export that meets the snapshot format (the skill's export recipes), not
  a new skill. A new target stack needs a loader and an export command.
- The `data-migration` capability can be met by `afs-data-pipeline` (skill) and `data_reconcile.py`
  (tool) for any engine pair whose source can export the snapshot format.
- Business invariants and characterized legacy procedures or reports stay as tests in the target. The
  tool proves the data moved intact; the tests prove it still means the same.
- One table's rows are held in memory during comparison. A very large table is split by key range into
  several mapped parts.

## Amendment (2026-11-06): the snapshot is made by a workflow
On the pilot, the "legacy environment" is a script in the target repo that builds and runs the app. It
doesn't run on anyone's machine, so "the operator exports a snapshot" had no one to do it.
- The generated **AFS data snapshot** workflow (`afs-snapshot.yml`, dispatched by hand, with a reason)
  runs the profile's `data.snapshot` commands, which write into `{out}`, then checks the result and keeps
  it as an artifact for 30 days. It never goes in git.
- **Dispatching the workflow is the snapshot owner's act.** Agents never make a snapshot. Copilot setup
  steps fetch the newest one into `data.snapshot_dir` (`data_snapshot.py fetch`).
- `data_snapshot.py export` with `java/JdbcSnapshot.java` exports any JDBC-reachable database in the
  snapshot format, with the driver pinned as a Maven coordinate and sha256. `data.snapshot_java` names
  the Java the workflow installs.
- **Visibility:** the artifact is as visible as the repo's Actions artifacts. For real production data,
  use a private repo and masking (`data.masking`).


## Amendment (M7, 2026-12-28): a database only the legacy app creates, on the runner that can open it

The stand-in's legacy BookCatalog has no database to export until it runs: `Application_Start` creates
`App_Data\BookCatalog.mdf` in LocalDB and seeds it, and LocalDB opens only on Windows. The operator chose that seeded
database as the snapshot source (stand-in #245). So:
- `data.snapshot_runner` (default `ubuntu-latest`) names the runner the snapshot workflow runs on. A plan job reads it,
  and the snapshot job's steps run in bash there, Git Bash on Windows.
- `data_snapshot.py seed` runs the legacy app once through the source pack's recorder: build, start, the first
  answer, stop. It's the same recipe afs-record uses (ADR-0104).
- `data_snapshot.py export-odbc` exports every base table of a SQL Server database over ODBC: LocalDB with an
  attached `.mdf` found by `--attach-glob`, through the newest installed `ODBC Driver N for SQL Server`. It writes
  the same CSV format (`\N` for NULL), then the manifest, then the same check.

A Windows runner installs pyodbc for it. JDBC export stays as it was for every other engine.


## Amendment (M7, 2026-12-29): `differential` is checked against the report and the pinned snapshot

Planning the stand-in's data slice showed nothing checked a `verification: differential` claim. CI never has the
production snapshot (ADR-0073), so the only check was the Verifier's own re-run, and the ledger accepted the word.
Re-running the reconciliation in PR CI would bring production data into every data PR's job, so instead:
- **The report carries the proof.** `data_reconcile.py reconcile --report` ends the report with its result line,
  `AFS-RESULT gate=data-reconcile … mismatched_tables=N snapshot=<fingerprint>`. The fingerprint is sha256 over
  the snapshot's sorted `table:sha256` lines, so it names the data and not the export time.
  `data_reconcile.py snapshot` prints the same fingerprint.
- **The snapshot owner pins it.** `data.snapshot_pin` in the profile holds the fingerprint the owner approved.
- **Validation checks the claim.** A ledger entry with `verification: differential` must cite a committed report
  whose result line shows `mismatched_tables=0`, and, with a pin, `snapshot=` equal to it. Otherwise
  `validate.py` fails the PR. This checks consistency, not proof: a hand-written result line with the public pin
  would pass. So **the Verifier's independent re-run stays mandatory for `differential`** (WSL on #495). What the
  check adds is that a stale, failed or wrong-snapshot report can't be merged as evidence.
