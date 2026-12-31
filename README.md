# AI Factory Swarm

A fleet of AI agents that rewrites applications from one stack to another — language A → language B,
or A → a newer A — with **high fidelity**, on codebases of any size. Each stack pair needs a stack pack:
see [Supported stack pairs](#supported-stack-pairs), then [Start a new migration](#start-a-new-migration), or
[Adopt a migration already in progress](#adopt-a-migration-already-in-progress) if the target already holds ported code.

> **Preserve observable behavior. Re-architect freely behind it. Surface every quirk to a human.**

## How it works, in one screen

1. **Bootstrap** — detect the source and target stacks, check that every required capability
   (tests, coverage, CRAP, mutation testing, …) has a skill or tool, and have the operator fill any
   gaps. Install pinned agents and skills into the target repo.
2. **Understand** — build a graph of the source in three layers: Understand Anything (an LLM: domains,
   flows, summaries), Graphify (deterministic parsing: calls, inheritance, interfaces) and the harness's
   framework enrichers (routes, tables, queues, schedules). A gate checks that every slice's entry points
   reach data. Then inventory every capability in a *fidelity ledger*, and rank risky code with a
   best-effort CRAP *risk map*.
3. **Characterize** — record what the source actually does as characterization tests, before any
   migration.
4. **Plan** — chart open decisions on a Wayfinder map; break the work, including data migration, into
   vertical slices with dependency edges. A human approves the slice plan.
5. **Execute** — the program orchestrator dispatches migrator agents, which verify their own work (local, or the Copilot
   coding agent), one ticket and one PR at a time. Gates include CRAP and mutation testing. Humans
   merge every PR and answer every quirk.
6. **Accept each slice** — automated differential checks, then a human side-by-side check.
7. **Final verification, UAT and cutover** — full audit, then test users verify the whole target next
   to the legacy app on a copy of production data; a human approves cutover.

## Start a new migration

You need: the **source** repo (read-only), an empty **target** repo you admin, `gh` signed in as a user with
write access to both, Copilot CLI signed in, `uv`, and Docker for the test services.

**Check your stacks first.** Bootstrap selects *stack packs* from the stacks your profile declares (ADR-0100), and
each stack that needs graph rules, a runtime or skills must have one. See
[Supported stack pairs](#supported-stack-pairs): today the packs cover Java EE → Python/Django and ASP.NET MVC 5 →
Azure Functions on .NET.

**1. Get the harness at a release, and clone the target.**

```bash
git clone https://github.com/martins-vds/ai-factory-swarm.git harness
git -C harness checkout <commit>        # the release you install; the target records it in installed.json
gh repo clone my-org/billing-target target
```

**2. Write the profile and the capability checklist** in `target/.migration/`. Start from the examples:
[`examples/cargotracker/profile.yaml`](examples/cargotracker/profile.yaml) and
[`capabilities.yaml`](examples/cargotracker/capabilities.yaml) (schemas: [`schemas/`](schemas/)). Either
write them yourself, or let the Program Orchestrator do it: the intake steps of its
[`afs-bootstrap`](skills/afs-bootstrap/SKILL.md) skill detect the stacks, try the characterization tiers and
write both files. The parts you always fill in:

```yaml
# target/.migration/profile.yaml
source:
  repo: my-org/billing-legacy            # read-only
  sha: 0123456789abcdef0123456789abcdef01234567   # pinned: the migration never sees a later commit
  path: .
  stacks: [java-8, jpa-hibernate, oracle-db]
target:
  repo: my-org/billing-target
  stacks:
    backend: [python-3.13, django-5]
    frontend: [django-templates]
    data: [postgresql-17]
graph:                                   # copy the stack pack's "graph" block: bootstrap checks it
  enrich: {source: [java-ee], target: [django]}
signoff:
  approvers: [your-login]                # whose approving review signs off a slice
services:                                # required with target.stacks.data: the compose file the tests use
  compose: compose.yaml
  test: [db]
```

**3. Install the harness** into the target clone. Bootstrap validates the profile and checklist, selects the
stack packs that match the profile's stacks, installs the pinned agents, skills, tools and workflows, and opens an
operator issue for each capability `gap`:

```bash
python harness/tools/bootstrap.py --target target \
  --profile target/.migration/profile.yaml --capabilities target/.migration/capabilities.yaml --create-gap-issues
```

**4. Open the setup PR and merge it.** Bootstrap prints the operator checklist
([docs/operator-setup.md](docs/operator-setup.md)): Actions settings, the Copilot coding agent, the AFS GitHub
App, secrets. Do it while the PR is open. Merge the setup PR before any agent session runs: Copilot's setup
steps only run from the default branch.

```bash
cd target && git switch -c afs-setup && git add .migration .github .agents .claude && git commit -m "Install the AI Factory Swarm"
git push -u origin afs-setup && gh pr create --fill
```

**5. Build the source graph** and merge its PR. Analysis and planning need it (ADR-0020):

```bash
gh workflow run afs-understand.yml -f side=source
gh run watch "$(gh run list --workflow afs-understand.yml --limit 1 --json databaseId -q '.[0].id')"
```

**6. Run the Program Orchestrator.** Start it from the target clone, with your own `gh` sign-in: it dispatches
tickets, opens issues and merges, which agent sessions can't do. `afs-orchestrate` first checks out the pinned
source read-only into `.source`, and installs RTK, the pinned Python and any missing declared SDK into the clone's
`.afs-local` (git-excluded), as a worker session would (ADR-0106):

```bash
python3 .migration/harness/tools/afs-orchestrate
# > Start the migration: plan the first slice.
```

**7. Choose where tickets run.** The orchestrator opens one issue per ticket. Who works it depends on what
you do with the issue:

| Where | How |
|---|---|
| Copilot coding agent (cloud) | Assign the issue to Copilot and pick the ticket's agent (`afs-migrator`, …) |
| Your machine ([local workers](docs/local-workers.md)) | Label it `afs:worker:local`, with an `afs-worker` running (install below) |
| Your self-hosted runner ([ADR-0099](docs/adr/0099-self-hosted-runners-work-labelled-tickets.md)) | Label it `afs:worker:self-hosted`, or run the **AFS self-hosted session** workflow with the issue number |

```bash
curl -LsSf https://raw.githubusercontent.com/martins-vds/ai-factory-swarm/main/tools/install-afs-worker.sh \
  | bash -s -- --target my-org/billing-target
afs-worker start
gh issue edit 42 --add-label afs:worker:local
```

Every agent PR waits for you: review it and merge it. Quirks come to you as issues, and each slice ends with
your sign-off review.

## Adopt a migration already in progress

If you started porting by hand and the target already holds migrated code, **adopt** it rather than starting over
([ADR-0112](docs/adr/0112-adopting-a-migration-the-harness-did-not-start.md)). The harness then **verifies** that code
and accepts it. It never rebuilds working code, and it never trusts it as migrated without checks. A worked example
from M7 is [ai-factory-dotnet-adopt](https://github.com/martins-vds/ai-factory-dotnet-adopt), now fully adopted.

Steps 1, 2 and 7 are the same as for a new migration. What changes:

**Before you install: commit the ported code.** Bootstrap refuses a target with uncommitted changes, because the
baseline it records is a commit. Check that the profile's `graph.enrich.target` names the target stack pack's rule
packs: the baseline's entry points come only from them, never from a model.

**3. Install with `--adopt`.** As well as the usual install, bootstrap writes `.migration/adoption.yaml`: the
baseline of what is already there (entry points by verb, route and file; tracked files with their blobs; schema
files and tables; test files). It is written once. **Never edit it**: `check_installed` fails any change, and re-pins
keep it.

```bash
python harness/tools/bootstrap.py --target target --adopt \
  --profile target/.migration/profile.yaml --capabilities target/.migration/capabilities.yaml --create-gap-issues
```

**4. Open the setup PR and merge it.** Same as step 4 above. `adoption.yaml` goes in the same PR.

**5. Build both graphs**, the target's as well as the source's, and merge both PRs. The Analyst maps the adopted
entry points to capabilities from the target graph:

```bash
gh workflow run afs-understand.yml -f side=target
gh workflow run afs-understand.yml -f side=source
```

**6. Run the Program Orchestrator** as in step 6, and ask it to adopt the existing code. The Analyst gives each
capability already ported the ledger status `adopted`. The Planner groups those capabilities into **adoption
slices**, which verify rather than build: the Characterizer records the legacy behaviour and writes the spec, a
Migrator in `mode: adopt` runs the spec, tests and gates against the existing code and fixes only what fails, then
the Verifier, acceptance and your sign-off. Accepting a slice moves its capabilities to `migrated`.

**While adoption is under way**, expect two warnings that are not failures:
- **"adopted, unverified"**: an adopted entry point that no slice owns yet;
- **"adopted, not measured"**: an adopted file, unchanged and in no ticket, left out of full mutation. Any change
  to the file brings it back in.

A spec case that fails against the adopted code is a finding: it is recorded in the ledger entry's `divergences`
and fixed by the slice's Migrator, never bent to match.

**Rule out what no capability owns.** Solution and project files, host startup glue, docs, local service setup:
list them in `.migration/adoption-rulings.yaml`, which is **your** file
([operator setup](docs/operator-setup.md#adoption-rulings)). Otherwise they stay unmeasured and adoption never
finishes.

**Adoption is done** when `afs-adopt status` prints `done=yes`: every adopted entry point is owned by a slice or
ruled out, no capability is still `adopted`, and every adopted file is claimed by a ticket or ruled out.

```bash
python3 .migration/harness/tools/afs-adopt status
```

## Supported stack pairs

Stack packs in [`stacks/`](stacks/) compose by side (ADR-0100): a **language** pack (`java`, `python`), a
**framework** pack per side (`java-ee`, `django`, `postgresql`), and a **bridge** pack for knowledge that only holds
for a pair (`oracle-to-postgres`). Bootstrap selects them from the profile's `source.stacks` and `target.stacks`.
Several harness gates also run per language, not just per profile command.

| Source → target | Stack pack | Status |
|---|---|---|
| Java EE (JSF, EJB, JPA; Oracle) → Python 3.13 / Django 5 (PostgreSQL) | [`java`](stacks/java.json), [`java-ee`](stacks/java-ee.json), [`python`](stacks/python.json), [`django`](stacks/django.json), [`postgresql`](stacks/postgresql.json), [`oracle-to-postgres`](stacks/oracle-to-postgres.json) | Supported: the Cargo Tracker pilot and the synthetic target |
| ASP.NET MVC 5 (.NET Framework 4.8; EF6, LocalDB) → Azure Functions on .NET 11 (isolated worker; EF Core, SQL Server) | [`dotnet`](stacks/dotnet.json), [`aspnet-mvc5`](stacks/aspnet-mvc5.json), [`azure-functions`](stacks/azure-functions.json), [`efcore`](stacks/efcore.json), [`mvc5-to-functions`](stacks/mvc5-to-functions.json) | Supported (M7, [#329](https://github.com/martins-vds/ai-factory-swarm/issues/329)): the [stand-in](https://github.com/martins-vds/ai-factory-dotnet-target)'s read slice accepted with no role-agent changes (stand-in #64), then its write and data slices; and a [hand-started migration adopted](https://github.com/martins-vds/ai-factory-dotnet-adopt) to `done=yes` |

**What a new stack pair needs.** Each of these is harness work for a stack the packs don't cover yet. Bootstrap
records each missing one as a capability `gap`, and a gap stops the migration until it's met or waived. A missing
pack can be drafted by the onboarding agent ([`afs-stack-onboarding`](skills/afs-stack-onboarding/SKILL.md),
ADR-0101); so far every pack was written by hand, and onboarding from scratch is still to be proven (#329).

| Capability | Covered today | A new pair adds |
|---|---|---|
| Stack packs ([`stacks/`](stacks/), ADR-0100) | Languages `java`, `python`, `dotnet`; frameworks Java EE, Django, PostgreSQL, ASP.NET MVC 5, Azure Functions, EF Core; bridges Oracle → PostgreSQL, MVC 5 → Functions | A language pack (build outputs, the file that shows a target has code, its CRAP and mutation tools), a framework pack per side, and a bridge where knowledge holds only for the pair |
| Graph data links ([`enrich_graph.py`](tools/enrich_graph.py), ADR-0020) | Enrichers `java-ee` and `django`; tree-sitter rule packs ([`tools/rules/`](tools/rules/)) `aspnet-mvc5`, `azure-functions`, `efcore` | A rule pack for the framework's routes, pages, tables, reads and writes, with golden fixtures. Without one the graph gate can't pass |
| Mutation testing ([`afs-mutation`](tools/afs-mutation)) | mutmut (Python), Stryker.NET (C#); spec mutation for Python and C# ([`cs_spec_mutation.py`](tools/cs_spec_mutation.py)) | A driver that writes the standard mutation report |
| Runtimes ([`check_runtime.py`](tools/check_runtime.py), [`afs-session-setup`](tools/afs-session-setup)) | Python, Node, Java, .NET SDK | A row in the runtime table, and setup that installs it in sessions |
| Layering ([`check_layers.py`](tools/check_layers.py)) | Python imports; C# `using` directives and qualified types (tree-sitter) | The language's import form |
| CRAP | lizard plus [`crap.py`](tools/crap.py) (lcov, JaCoCo); crap4csharp for C# (Coverlet Cobertura) | A complexity and coverage pair the pack names |
| UI checks ([`check_ui.py`](tools/check_ui.py)) | Django templates with htmx | The target's view technology; optional (Razor isn't covered) |
| Customer spec adapter ([`afs-spec`](tools/afs-spec)) | Django (`afs_spec_django.py`); any HTTP app (`afs_spec_http.py`, ADR-0105), which runs the Functions target | Nothing for an HTTP target |
| Recording the legacy app ([`afs-record`](tools/afs-record), ADR-0104) | Linux, and Windows for a Windows-only source (replayed on Linux) | The pack's `recorder` block |
| Data snapshots ([`data_snapshot.py`](tools/data_snapshot.py)) | JDBC; SQL Server and LocalDB over ODBC (`export-odbc`) | Nothing for a JDBC or ODBC database |
| Build, tests, lint, coverage | profile `gates` commands | Commands only |

## Three repositories

| Repo | Role |
|------|------|
| **This repo (harness)** | Role agents, skills and the built-in skill menu, templates, bootstrap |
| **Source** | Legacy code — read-only, frozen, pinned to a commit |
| **Target** | New code plus all migration state and the pinned agents |

## Documentation

- [Architecture](docs/architecture.md) — the full design
- [Roadmap](docs/roadmap.md) — milestones M0–M7
- [Operator setup](docs/operator-setup.md) — repo settings, what the code graph contains, costs
- [Architecture decision records](docs/adr/)
- [Glossary](GLOSSARY.md)
- [Operator dashboard](docs/operator-dashboard.md)

## Repository layout

| Path | What |
|------|------|
| [`docs/`](docs/) | Architecture, ADRs, roadmap, operator setup, spike findings |
| [`schemas/`](schemas/) | JSON Schemas for a target's `.migration/` state: `profile`, `capabilities`, ledger entries, slice specs, return files |
| [`templates/migration/`](templates/migration/) | Sample state from the pilot (validated in CI); also the pilot's bootstrap input |
| [`templates/target/`](templates/target/), [`templates/rtk/`](templates/rtk/) | What bootstrap writes into a target: instruction block, generated workflows, RTK 1.1.0 block and hook |
| [`examples/`](examples/) | Bootstrap inputs for real pilots (`cargotracker/`: the public M5 pilot) |
| [`stacks/`](stacks/) | Stack packs by layer and side (ADR-0100): pinned stack skills, graph settings, build outputs |
| [`skills.lock.json`](skills.lock.json) | The pinned built-in skill menu: source, commit, path, license, roles |
| [`skills/`](skills/) | Harness skills (`afs-migration-contract`, `afs-ledger`, `afs-evidence`, `afs-quirk-ticket`, `afs-handoff`, `afs-setup-check`, `afs-data-pipeline`) and vendored `afs-` copies (`afs-implement`, `afs-to-tickets`, `afs-wayfinder`) |
| [`patches/`](patches/) | Patches applied to pinned third-party skills and plugins |
| [`agents/`](agents/) | The ten role agents (`afs-*.agent.md`) |
| [`tools/`](tools/) | Bootstrap, gate wrappers and checks: see [Tools](#tools) |
| [`tests/`](tests/) | Tests for the schemas and tools |

```bash
tools/afs-run --ticket T-12 --name tests -- pytest -q    # gate run: full log kept, summary shown
python tools/validate.py path/to/.migration              # validate a target's migration state
python tools/check_lock.py [--remote]                    # check the pinned skill menu
python tools/vendor_skills.py [--check]                  # refresh / drift-check the afs- copies

# install the harness into a target clone (writes files; review, then open the setup PR).
# Then do the operator checklist in docs/operator-setup.md: repo settings bootstrap can't make.
python tools/bootstrap.py --target ../target-repo --profile profile.yaml --capabilities capabilities.yaml \
  --create-gap-issues          # stack packs come from the profile's stacks; --stack-pack adds one
```

Bootstrap serializes writes to a target with `.afs-bootstrap.lock` at the target root; a competing run
exits with status 2 and reports the owning PID. If a process is killed, first confirm that PID is no longer
running, then use the exact `rm -f -- .../.afs-bootstrap.lock` command printed by bootstrap and rerun it.
Bootstrap stages and validates the install before publishing. Publication swaps several managed paths
individually, not as one filesystem-atomic transaction: failures during publication roll back, and a later
run recovers an interrupted publication from its journal. Treat the target as unavailable until that
recovery run completes.
Nested symlinks in preserved team-owned directory trees are copied as symlinks, including dangling
links; their referents are not traversed. Staging requires the target filesystem and process permissions
to support creating symlinks. If that is unavailable, bootstrap fails before publishing and leaves live
managed paths intact.

## Tools

Every file in [`tools/`](tools/) is listed here (`tests/test_docs.py` checks it).

**Install and drift**

- `bootstrap.py`: install the harness into a target; writes the generated workflows
- `check_installed.py`: installed harness files are unchanged
- `check_lock.py`: the pinned skill menu
- `afs_fetch.py`: shallow-fetches one pinned commit from GitHub with a time limit and retries; bootstrap, `check_lock.py` and `vendor_skills.py` use it, since a single fetch failed CI at random
- `vendor_skills.py`: refresh or drift-check the `afs-` skill copies
- `gen_return_schema.py`: build `return.schema.json` from the agents' return contracts

**Gates (results come from the tools, ADR-0017)**

- `afs-run`: run a gate once, keep the full log, show a summary
- `afs-mutation`: mutation testing on changed code
- `afs-crap`: the C# CRAP gate: crap4csharp on the C# files this branch changed, one run per project (ADR-0011 amendment; `crap4csharp --changed` sees only uncommitted files)
- `afs-test-health`: how much the tests lean on mocks and internals, and how often production changes edit existing tests (report-only; test-trust plan)
- `afs-refactor-ticket`: plans a periodic behaviour-preserving refactor of the slice that has gone longest without one (the module with the most private helpers); the monthly AFS refactor workflow proposes it as a PR, and the tests it had to change show on the dashboard (ADR-0072)
- `afs-worker`: a local worker, a controller loop that reconciles `afs:worker:local` tickets (desired state, lease labels) with its session records and processes (actual state), running each session in Copilot CLI's local sandbox (ADR-0081); ships as a release archive run in its own uv venv, never installed in targets (ADR-0080, docs/local-workers.md)
- `afs-worktree`: a dedicated worktree of an exact commit for an in-session agent (the Auditor), with the pinned `.source` linked in after checking it against `source.lock` (ADR-0107 amendment)
- `afs-adopt`: adopt a migration the harness did not start: `inventory` writes the immutable baseline `.migration/adoption.yaml` (rule-pack entry points, files, data, tests), `status` lists what is still unverified, `schema` prints each inventoried table's files and columns at the adoption commit and what changed since (ADR-0112; `bootstrap.py --adopt` runs `inventory`); `adoption.py` is its library, read by graph_gate and afs-mutation
  - `afs-worker.sh` installs, sets up (uv venv, pinned Python, every setting as an option or a prompt), runs, stops and updates it; `afs-worker.requirements.txt` ships with it
- `package_worker.py`: builds the reproducible afs-worker release archive and its SHA-256; the afs-worker release workflow runs it on an `afs-worker-v*` tag
- `install-afs-worker.sh`: the one-line worker install (`curl -LsSf …/tools/install-afs-worker.sh | bash -s -- --tag … --dir …`): downloads a release, checks its SHA-256, installs it into the folder and puts it on the PATH in `~/.bashrc`; also attached to each release
- `afs-flaky`: turns flaky runs (failed, then passed on the same code: `afs-run`'s records and CI re-runs) into one `afs-flaky` issue per test, from the AFS flaky tests workflow (ADR-0070)
- `afs-spec`: the customer spec as data (`.migration/spec/`): check it, run it through the stack adapter (`afs_spec_django.py`), render a slice's living spec (ADR-0061); replay recorded legacy exchanges (ADR-0067); stub gateways with real local HTTP servers (`afs_spec_stub.py`); capture generated values for later in a case (`afs_spec_capture.py`, ADR-0105) and check contracts at the boundary (ADR-0068)
- `afs-orchestrate`: starts the Program Orchestrator on the operator's machine like any other session, with RTK and the pinned Python set up in the clone's `.afs-local` first, so the target's hooks can run (ADR-0106)
- `afs-gh`: the `gh` a local orchestrator session runs (installed by `afs-orchestrate`): `gh pr create` runs as the AFS GitHub App, everything else as the operator, so the operator can approve the PRs it opens (ADR-0107)
- `afs-graph-query`: queries the committed code graphs (`find`, `node`, `file`, `info`) the same way in every session, printing the commit each graph was built at; replaces Understand Anything's query skills, which no session has (M7)
- `afs-read`: the file-read gate (ADR-0015, ADR-0109): reads the pinned, read-only `.source/` checkout by line range or `--grep`, refuses anything outside it, and warns if the checkout isn't at `.migration/source.lock`'s sha
- `afs-where`: where an agent of a role runs in a local orchestrator session, `local` or `cloud` (the Copilot coding agent), from what the machine can run (ADR-0110)
- `afs-dispatch-cloud`: dispatches an agent to the Copilot coding agent the documented way, an issue assigned with `agent_assignment.custom_agent` (opening the ticket as a sub-issue first with `--parent`), so its PR is connected to the issue (ADR-0110)
- `owned_files.py`: a role's own files as its passing finish check saw them; the return-contract check fails a PR that changed one afterwards without a later check by that role (ADR-0111)
- `role_tickets.py`: which ticket a role PR's merge closes (the added return's `issue:`, a sub-issue with no open sub-issues): one rule for `afs-merge work`, which closes it, and `ticket_guard --as-if-merged`, which counts it
- `quirk_draft.py`: reads a quirk draft's *Impact* `Ledger capabilities:` (backticked or bare ids), for afs-quirk-open and the return-contract check that a deleted draft was opened
- `cs_spec_mutation.py`: C# mutants killed by the customer spec alone, for `afs-mutation --spec`: source mutants from the syntax tree, each run through `afs-spec run`, sampled (`--max-mutants`) (ADR-0063 amendment)
- `afs_app_token.py`: mints an AFS GitHub App installation token for one repository from the operator's own private key file, signing the JWT with `openssl` (ADR-0107)
- `afs-quirk-open`: empties the quirk outbox: opens each `.migration/quirks/*.md` draft as an issue (or reuses an open one with its title), links it in `quirks` of every ledger entry its Impact names, and removes the draft
- `csharp_di.py`: the `csharp-di` graph enricher: C# constructor and primary-constructor injection become method `calls` edges (an interface reaches its implementations), so an endpoint reaches the data its injected services touch
- `afs_python.py`: each harness tool calls it before its third-party imports; when the Python that started the tool lacks them, the tool re-runs itself under the pinned venv found on disk ($AFS_PYTHON, $VIRTUAL_ENV, `.afs-local/venv`, `~/.afs/venv`), since a dispatched sub-agent doesn't inherit the session's environment
- `align_domain.py`: after the graph build, rewrites each domain flow's route-like entry point (the LLM's label, e.g. `GET /books`) to the knowledge graph's matching endpoint name (`GET /api/books/{id}`), ignoring constraints and left-out prefixes; unique matches only, the label kept
- `afs-record`: records the legacy app's HTTP exchanges from the Characterizer's request files on the runner the source pack names (Windows for ASP.NET MVC 5), appending new exchanges only and reporting drift; the AFS record workflow runs it and proposes the recordings (ADR-0104)
- `afs_spec_http.py`: afs-spec's HTTP adapter: runs spec cases against the target as a running app started from `spec.serve` or its stack pack's `serve`, with a reset per case; `when.replay.as` replays a recorded exchange on the target's own route (ADR-0105). `afs_serve.py` starts, waits for and stops an app for it and for afs-record
- `crap.py`: CRAP from complexity and coverage
- `check_layers.py`: imports follow the profile's layer contracts (`layering`); runs in the idiom gate
- `check_ui.py`: changed templates render htmx error responses and use only utilities the built CSS holds (`ui_checks`); runs in the idiom gate
- `afs-services`: start and check the test services from the compose file
- `afs_sockets.py`: the socket relay (outside the sandbox) and the per-command listener `afs-run` holds (inside it) that carry a local session's test services (ADR-0087)
- `afs-source-copy`: a writable copy of the pinned legacy source, without version control or build outputs, to build and run it (ADR-0090)
- `check_entry_points.py`: a PR's new target endpoints must be owned by a slice; deterministic enrichers at base and head, the graph gate's ownership rule (ADR-0094)
- `afs-understand`: builds a code graph, the same steps in the afs-understand workflow and in a session; `--deterministic --working-tree --gate` is an agent's quick self-check (ADR-0095)
- `afs-gates`: the PR gates as CI runs them, through afs-run under CI's run names, then the coupling guard (ADR-0096)
- `afs-preflight`: the harness checks CI runs on a PR, run before you push (ADR-0096)
- `check_pr_hygiene.py`: session records append-only, no quirk drafts, the RTK block (ADR-0096)
- `afs-session-setup`: prepares a clone for an agent session, cloud or local: pinned source, RTK, a uv venv, test services (isolated per local session, reached through socket files, ADR-0087), data snapshot, Understand Anything; pins from `session-setup.json` (ADR-0085)
- `check_runtime.py`: runtimes match the profile
- `afs-acceptance`: run the acceptance gates outside an agent session
- `afs_trace.py`: every tool prints `AFS-TOOL <tool> exit=<code>` when it ends
- `gh_logs.py`: reads a job's log through `gh api`, with `--allow-escape-sequences` when gh 2.108 refuses a coloured log; a log GitHub no longer has is None, any other failed read raises (harness_coverage, afs-drill, afs-flaky, afs-eval)

**Code graph**

- `understand.py`: Understand Anything through the Copilot SDK
- `enrich_graph.py`: merge Graphify's language layer, then add framework meaning
- `graph_rules.py`: rule packs (ADR-0101): framework links written as tree-sitter queries plus what each match adds; `enrich_graph.py --enricher <pack>` or `--rules <file>` runs one
- `stack_packs.py`: which stack packs a profile selects, by side, and the declared stacks no pack matches or covers (ADR-0100)
- `stack_gaps.py`: the stack gap report from the profile and the built graph: unmatched stacks, per-language harness support, entry points that reach no data, provisional links (ADR-0101)
- `stack_onboard.py`: draft a new stack pack in a harness clone (pack, rule pack, golden fixtures), and check every pack's rules against its fixtures (ADR-0101)
- `graph_gate.py`: required node/edge types; every slice anchor reaches data; every entry point owned
- `check_graph.py`: what a graph contains, for review
- `check_graph_fresh.py`: graphs describe the code they claim to
- `check_recordings.py`: recorded legacy exchanges are append-only (ADR-0077)
- `preserve_graph.py`: the source graph only grows; a regeneration keeps earlier flows, and CI fails a PR that loses one
- `check_domain_coverage.py`: requested entry points have a connected domain flow
- `extract_slice.py`: cut a slice of the source for a targeted graph run

**Contracts and tracking**

- `validate.py`: validate a target's `.migration/` state
- `check_plan.py`: plan tickets are dispatch-ready: new ids, complete file lists, no shared file without a blocking edge (run by `validate.py`)
- `check_inputs.py`: every path a ticket names exists
- `check_return_contract.py`: an agent PR commits its return file
- `afs-finish-check`: Copilot stop hook: an agent fixes what CI would reject before it stops, within a budget, then escalates (ADR-0034)
- `check_slice_returns.py`: a slice epic closes only with every return file
- `check_signoff.py`: a slice's human sign-off is an approver's review on the exact head commit
- `ticket_guard.py`: reopen a ticket closed before its work reached the default branch
- `reconcile_epic.py`: write a slice epic's ticket-reconciliation file from the evidence the check computes; what it can't prove is marked `needs_review` (ADR-0049)
- `check_stack_base.py`: a stacked PR's base contains the default branch
- `stack_refresh.py`: merge the default branch into open stacked PRs bottom-up when it moves (ADR-0038)
- `close_gap_issues.py`: on main, close capability-gap issues whose checklist entry is met, waived or not applicable
- `check_verified_merge.py`: a PR into the default branch that changes a migrator return is verified: self-verified for `afs-migrator` (an audit of the current work must pass), a later passing Verifier return for the retired specialist role (ADR-0040, ADR-0045)
- `afs-merge`: `work` merges a work PR into the default branch only when it is not stacked, nothing is stacked on it and every check (verified-merge included) is green, never with `merge-async`; `verifier` merges an audit Verifier PR into its work branch with `--no-ff` (ADR-0047)
- `check_dispatch_paths.py`: concurrent work (tickets dispatched together, open PRs) owns distinct files, and no new module shadows a package or back (ADR-0047); CI runs it on every PR
- `fog_rewalk.py`: re-walk the decision map's fog after a slice

**Costs and coverage**

- `afs-cost-hook`: Copilot hook: one cost record per agent session
- `afs-costs`: billed credits and Actions minutes per session
- `harness_coverage.py`: which harness paths a target has exercised
- `data_snapshot.py`: make a snapshot over JDBC (`java/JdbcSnapshot.java`), describe one, or fetch the newest (ADR-0032)
- `data_reconcile.py`: check a data snapshot, and reconcile it with the target's loaded data (ADR-0032)
- `afs-eval`: the end-to-end eval: prepare, dispatch and grade real tickets in the eval repo; report flips against a baseline (ADR-0041)
- `afs-dashboard`: data for the operator dashboard (ADR-0083): what waits on the operator, and cloud and local sessions with their events, activity and cost (GitHub API); `trend` and `health` still generate the eval-trend and test-health tables
- `afs-drill`: break one thing on a throwaway branch and confirm the right check catches it
- `drills.json`: the drills `afs-drill` runs (data: operations, trigger, expected check)

## Status

M0–M5 are done: design, spikes, harness skeleton, role agents, bootstrap, and the first pilot slices of
[Cargo Tracker](https://github.com/martins-vds/ai-factory-pilot-target) (track cargo, handling-event
registration) through acceptance. The pilot is now used to **validate the harness itself**: what it has
exercised is computed by `harness_coverage.py` (ADR-0027), and the open paths are listed on the
[roadmap](docs/roadmap.md#harness-validation). M6 (scale test) is next.

Planning and execution build on [Matt Pocock's skills](https://github.com/mattpocock/skills). The code
graph comes from [Understand Anything](https://github.com/Egonex-AI/Understand-Anything) and
[Graphify](https://github.com/Graphify-Labs/graphify), with the harness's own framework enrichers on top.
The baseline was the Java → Django migration skill and role agents in
[code-migration-hackathon PR #6](https://github.com/martins-vds/code-migration-hackathon/pull/6).
