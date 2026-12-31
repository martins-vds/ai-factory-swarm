# Operator setup: the target repository

Things a human with admin rights on the **target repo** must do. Bootstrap cannot do them (they are
repository settings or secrets), and the swarm does not work fully without them. Bootstrap prints this
list, and the setup PR repeats it as a checklist.

## Required

| # | Setting | Where | Why | Symptom if missing |
|---|---|---|---|---|
| 1 | **Actions enabled**, "Allow all actions and reusable workflows" | Settings → Actions → General | CI, Copilot setup steps and the graph workflow are GitHub Actions | No workflow runs at all |
| 2 | Workflow permissions: **"Allow GitHub Actions to create and approve pull requests"** | Settings → Actions → General → Workflow permissions | `afs-understand.yml` opens its graph PR with `GITHUB_TOKEN` | Graph branch pushed, but no PR (`::notice::` in the run) |
| 3 | **Copilot coding agent enabled** for the repository | Settings → Copilot → Coding agent (or org policy) | Remote workers are Copilot coding-agent sessions with the `afs-*` custom agents | Assigning an issue to Copilot does nothing |
| 4 | **Workflow runs on Copilot PRs wait for your approval** (ADR-0039, the default; keep it on). Turning it off is a per-repo choice, made only with ADR-0039's mitigations | Settings → Copilot → Cloud agent ("Coding agent" on some accounts) → Actions workflow approval → **Require approval for workflow runs** (on). To check one push: **Approve and run workflows** in the PR | With it on, a person sees what an agent push changes, workflows included, before that code runs with the repo's secrets | Checks show "action required" until you approve. Before approving, look at changes under `.github/` and `.migration/harness/` in the PR's diff against its base: there should be none (its commits may show them when the branch merged `main` after a re-pin). Approve or re-run only the runs for the PR's **current head** commit: a re-run of an older head joins the same concurrency group and cancels the current head's run, so every check shows as failing (M7, adopt#35) |
| 5 | **Public repo or Actions budget** | Settings → Billing (account or org) | Copilot sessions and CI consume Actions minutes on private repos | Jobs "not started because recent account payments have failed or your spending limit needs to be increased" |
| 6 | `SOURCE_READ_TOKEN` secret, **private sources only**: a fine-grained PAT with Contents: Read-only on the source repo only | Settings → Secrets and variables → Actions, **and** Settings → Environments → `copilot` | Remote sessions and workflows check out the pinned source | `.source/` missing; `afs-setup-check` stops |
| 7 | A user token for the **dispatcher** (L0 or you): `gh` logged in as a user with write access | Where the Program Orchestrator runs | Assigning issues to Copilot with a custom agent, opening quirk and gap issues, blocking edges, merges. Remote sessions cannot do these | Tickets are never dispatched; quirk drafts stay in PRs (CI fails on them) |
| 7a | **AFS GitHub App** on the repository (ADR-0084): repository variable `AFS_APP_CLIENT_ID` and secret `AFS_APP_PRIVATE_KEY`. One app serves every target. See [The AFS GitHub App](#the-afs-github-app-stack-refresh) | Settings → Secrets and variables → Actions (Variables tab and Secrets tab) | **AFS stack refresh** merges `main` into stacked PRs, and its pushes must start CI. A push with the workflow's own token starts none | **AFS stack refresh** fails with "No push credential", and stacked PRs go stale until someone merges `main` into them by hand |
| 8 | **Copilot firewall lets setup steps pull the compose images** (ADR-0016): if blocked, add the registry (e.g. `registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`) to the allowlist; for a profile that declares a .NET SDK the runner lacks (`dotnet-11`), also `dot.net` and `builds.dotnet.microsoft.com`, where `afs-session-setup` installs it (ADR-0100) | Settings → Copilot → Coding agent → Firewall | Setup steps start the target's test services with `afs-services up` | `afs-setup-check` reports `services DOWN`; agents stop instead of testing |
| 9 | **Graph first** (ADR-0020): after the setup PR merges, run **AFS understand (code graphs)** with `side=source` on `main`, review its PR (the graph gate and the list of entry points that reach data), and merge it | Actions → AFS understand → Run workflow | Analysis and planning query the graph; a graph that can't reach the data hides capabilities | Planner and Analyst stop at setup; CI fails on slice anchors that reach no data |
| 10 | *(Optional, cost tracking)* **`BILLING_READ_TOKEN` secret** for the account that **pays** for Copilot, named in profile `costs.billing` (see below) | Settings → Secrets and variables → Actions | The daily **AFS costs** workflow records billed AI credits and Actions minutes and attributes them to sessions (ADR-0021) | The workflow only warns; session records still hold tokens, but no billed credits |
| 11 | **Who signs off slices** (ADR-0031): profile `signoff.approvers`, the GitHub logins whose approving review on the acceptance PR is the human sign-off. Open that PR from the Copilot coding agent (or any login that isn't an approver): GitHub doesn't let a PR's author approve it | `.migration/profile.yaml` | `human_check: passed` is only a claim; the approver's review on the exact head commit is the sign-off | **AFS human sign-off** fails on the PR and on `main` |

**Merge the setup PR first.** Copilot's setup steps (`copilot-setup-steps.yml`) run only from the default
branch, while hooks in `.github/hooks/` are read from the branch a session works on. A session based on an
unmerged setup branch therefore gets the RTK pre-tool hook without RTK, and every tool call fails. On the
synthetic target two Bootstrapper sessions ended with nothing done this way. Fix a setup PR from your own
clone; dispatch sessions once it is on the default branch.

**Securing a target (ADR-0039).**
1. Install the AFS GitHub App on target repositories only, with only Contents, Pull requests and Workflows (ADR-0084).
2. Protect `main` with a ruleset that requires a pull request and the status check **Migrator work is verified before it merges** (ADR-0040). Without it as a required check, unverified migrator work shows red but can still merge.
3. Set default workflow permissions to read-only. Harness workflows declare what they need.
4. Add a CODEOWNERS entry for `.github/` and `.migration/harness/`.
5. Keep `SOURCE_READ_TOKEN` and `BILLING_READ_TOKEN` read-only, and only where needed.

The dispatcher never approves workflow runs for you.

## The AFS GitHub App (stack refresh)

**Why.** When `main` moves, **AFS stack refresh** (ADR-0038) merges it into every stacked PR, such as a Verifier
PR on a Migrator PR, so their checks test current code. GitHub starts no workflow run for a push made with the
workflow's own `GITHUB_TOKEN`, so a refreshed PR's checks would never re-run. The refresh therefore pushes with a
token from a GitHub App you own. The workflow mints it for each run: it lasts an hour, covers only the repository
the run is in, and has only the permissions below. Nothing expires on you, unlike a personal token (ADR-0084).
Stacks can come from cloud or local sessions alike, so this is needed either way.

**Create the app (once).**
1. On github.com: your profile picture → **Settings** → **Developer settings** → **GitHub Apps** → **New GitHub
   App**.
2. **GitHub App name:** for example `afs-stack-refresh-<your login>` (names are global). **Homepage URL:** this
   repository's URL.
3. **Webhook:** clear **Active**. The app receives no events; the workflow only borrows its identity.
4. **Repository permissions**, and nothing else:
   - **Contents: Read and write:** push the merge commits.
   - **Pull requests: Read and write:** read the stack, and comment on a PR when a merge conflicts.
   - **Workflows: Read and write:** merging `main` often brings workflow-file changes (harness rollouts), and
     GitHub refuses those from an app without this permission.
   - **Metadata: Read-only** is added automatically.
5. **Where can this GitHub App be installed?** **Only on this account.**
6. **Create GitHub App**. On its **General** page, note the **Client ID**. Under **Private keys**, choose
   **Generate a private key**; a `.pem` file downloads.

**Install it on the targets.** On the app's page, choose **Install App** → your account → **Only select
repositories**, and pick the target repositories, such as the pilot and synthetic targets. Don't choose **All
repositories**, and don't install it on the harness or eval repositories.

**Give each target the credentials.** In each target repository:

```bash
gh variable set AFS_APP_CLIENT_ID --repo OWNER/TARGET --body "<Client ID>"
gh secret set AFS_APP_PRIVATE_KEY --repo OWNER/TARGET < path/to/the-app.private-key.pem
```

Or use **Settings → Secrets and variables → Actions**: the **Variables** tab for `AFS_APP_CLIENT_ID`, and the
**Secrets** tab for `AFS_APP_PRIVATE_KEY`, pasting the whole `.pem` file including its BEGIN and END lines.
Then delete the downloaded `.pem`, or keep it in a password manager.

**On your own machine, for the Program Orchestrator (ADR-0107).** A PR opened under your own login can't be
approved by you, so a slice's sign-off could never be given on the PRs a local orchestrator opens. With the app
configured, `afs-orchestrate` opens them as the app instead. Keep the `.pem` somewhere private on the machine,
outside any repository, and set:

```bash
export AFS_APP_CLIENT_ID="<Client ID>"
export AFS_APP_PRIVATE_KEY_FILE="$HOME/.config/afs/the-app.private-key.pem"   # chmod 600
```

`afs-orchestrate` then says "`gh pr create` runs as the AFS GitHub App in this session". Without them it warns
that the PRs are opened under your login, which you then cannot approve.

When the session ends, `afs-orchestrate` commits its session record to each PR it opened, as an agent PR needs
(ADR-0082). For a PR opened before that, run `afs-orchestrate --commit-record <branch>`.

**Optional: Issues: Read and write.** With it, the orchestrator's issue actions (closing the epic, commenting,
filing a fix ticket) show the app in the issue's timeline, not you. Without it they run as you, and the session
says so. Add it on the app's **Permissions & events** page, then accept the new permission on the installation.
Assigning the Copilot coding agent always runs as you.

**Check it.** **Actions → AFS stack refresh → Run workflow.** The log says "Pushing with a token from the AFS
GitHub App". With no stacked PRs, it reports none and passes. When it's green, delete the old `AFS_STACK_TOKEN`
secret if the repository has one. The workflow still uses that secret, with a warning, when the app isn't set up.

**Reading a private source (ADR-0098).** The workflows that check out the pinned source (Copilot setup steps,
AFS understand, AFS snapshot) ask the app for a token first, limited to the source repository and Contents:
Read. Install the app on the source repository too (**Install App** → your account → add the source repository).
For Copilot setup steps, also add `AFS_APP_PRIVATE_KEY` to the target's `copilot` environment (Settings →
Environments → `copilot`), because that job's secrets come from there. If the app isn't set up or isn't
installed on the source, the workflows fall back to `SOURCE_READ_TOKEN`, with a warning, and then to their own
token, which reads only public sources. Once the app works, you can delete `SOURCE_READ_TOKEN`.

**Keep it safe.**
- **The private key is the credential.** Anyone holding it can mint tokens for every repository the app is
  installed on. So install it only on targets.
- **Protect `main`** with a ruleset that requires a pull request (ADR-0039). The refresh only pushes to PR
  branches, so even a leaked key can't change `main`.
- **Stricter isolation:** create one app per target repository, so a key leaked from one target can't touch
  another. A key can mint any permission the app has on every repository it's installed on, including the source.
  To keep the source strictly read-only, use a second app with only Contents: Read for sources.
- **Rotate the key:** generate a new private key, update `AFS_APP_PRIVATE_KEY` in each target, then delete the old
  key on the app's page. The client ID doesn't change.

## Slice completion and ticket reconciliation

Before the orchestrator completes a slice or closes its epic, require the committed
`.migration/evidence/ticket-reconciliation/<epic>.yaml` report (ADR-0030). It must cover the slice epic's
related work/fix/verifier/bootstrap descendants, with one evidence-backed disposition per issue:

- `completed`: closed as completed, with role return(s) and landing PR(s) whose merge commit or exact
  closed-unmerged head is in default-branch history. A return must identify the issue directly or through
  same-path, same-ticket/role history; its owning PR must be cited and contain the committed return.
  Existing unchanged pre-rule null-PR returns retain the validator's Git-history exemption, but still
  need an exact snapshot in a cited landed PR and a passing applicable role outcome. Never retrofit them.
- `superseded`: closed as not planned, with a replacement issue and the original failed role's PR/return
  preserved (for example, retain a blocked Bootstrapper return as Bootstrapper evidence);
- `withdrawn`: closed as not planned by a person's ruling, with no replacement and no failed PR (an acceptance
  gap ruled out, say); `ruling:` is the URL of that person's comment on the issue. Only a person writes it.
- `human-check`: the deferred human side-by-side check issue (ADR-0036), closed as completed when a person's
  comparison passed; `comparison:` is the URL of that comment on the issue.
- `retained-open`: still open, with specific outstanding work and its actual blocker.

```yaml
epic: 99
scope: slice-epic-descendants
issues:
  - number: 123
    disposition: completed
    pull_requests: [124]
    returns: [.migration/returns/T-123.afs-verifier.yaml]
  - number: 125
    disposition: superseded
    replacement: 123
    failure: {pull_request: 126, return: .migration/returns/T-125.afs-verifier.yaml}
  - number: 127
    disposition: retained-open
    outstanding: "Finish the data import."
    blocker: "Waiting for the operator-owned production snapshot."
```

The generated AFS map-fog workflow checks this report before the existing return-file check. If it is
missing or evidence cannot be verified, the workflow reopens the epic and does not create the fog re-walk
task. The checker never closes work issues or merges PRs: review the evidence and keep those actions under
human authority. Decision-map/research work and unrelated slices are outside the reconciliation scope.
Retained-open descendants remain open and still prevent epic closure under ADR-0024.

## Cost tracking: which billing account and token

Copilot usage is billed to whoever provides the seat, which isn't necessarily you. Set `costs.billing` in
the profile to that account:

| Copilot is billed to | `costs.billing` | `BILLING_READ_TOKEN` must be |
|---|---|---|
| Your personal plan | `{scope: user, account: <login>}` | a fine-grained PAT for your user with **Plan: read** |
| An organization (seat from the org) | `{scope: organization, account: <org>}` | a fine-grained PAT whose **resource owner is the org**, with organization **Administration: read**, created by an **org owner or billing manager**, in an org that allows fine-grained PATs |
| An enterprise | `{scope: enterprise, account: <enterprise-slug>}` | a token of an **enterprise owner or billing manager** with **Enterprise billing: read**, or a GitHub App installed on the enterprise with that permission |

Usage of a seat billed through an organization or enterprise does **not** appear in the user endpoint, so
the scope must match the payer. If you're unsure, look at Settings → Copilot ("Usage billed to"). The
organization and enterprise reports cover everyone on that account; `afs-costs` attributes only the days
with harness sessions, and says it's an estimate.

## What the code graph contains

Understand Anything (UA) builds the graph with an LLM. For data and routing it only uses explicit artifacts:

| Graph content | UA alone | Added by the harness enricher (ADR-0020) |
|---|---|---|
| `table` nodes | SQL DDL / migration files only | `java-ee`: JPA `@Entity`/`@Table` · `django`: `models.Model` (`db_table`) |
| `reads_from` / `writes_to` | never | `java-ee`: EntityManager queries, `find`, `persist`/`merge`/`remove` · `django`: `Model.objects.*`, `.save()`/`.delete()` |
| `endpoint` nodes | OpenAPI / Swagger specs only | `java-ee`: JAX-RS `@Path` + verbs · `django`: `urls.py` `path()`/`include()` |
| `page` nodes and `routes` | infrastructure routing config only | `java-ee`: JSF `*.xhtml`, EL `#{bean…}` → `@Named` bean, `ui:include`/templates · `django`: views → `render(template)` |
| `calls` between types and functions | sparse (LLM-chosen) | **Graphify** (ADR-0025, any language it parses): calls, instantiation and typed parameters · `java-ee`: CDI `@Inject`/`@EJB` wiring |
| interface → implementation | partial | **Graphify**: `implements`, and `inherits` from a `Protocol`/`ABC` base |
| asynchronous hops | never | `java-ee`: JMS producers → queue → `@MessageDriven` consumers; CDI `Event<T>.fire` → `cdi-event` → `@Observes` · `django`: `f.defer()`/`.delay()` → `task` → the task function |
| scheduled and batch entry points | never | `java-ee`: `@Schedule` → `timer`; `JobOperator.start("J")` → `batch-job J` → its XML `ref=""` beans · `django`: `management/commands/<name>.py` → `command` |
| push and script calls from pages | never | `java-ee`: `@ServerEndpoint` → `WS /path` · both: page scripts' `fetch(url)`, `new WebSocket(…"/path")` and htmx `hx-get`/`hx-post`… (`{% url 'ns:name' %}` or a literal path) → `routes` to the matching endpoint; `{% include %}`/`{% extends %}` → `contains` |

**The target graph analyses only `graph.target_paths`** (default `src`). Templates in a top-level
`templates/` folder are pages too: list that folder, or the graph can't see them. `check_graph_fresh.py`
reports every tracked Django template outside the analysed paths, and fails on it at acceptance. A
folder with templates that aren't application pages goes in `graph.target_exclude`.

A stack without an enricher has only the UA column. That is a **capability gap** ("graph data links") at
bootstrap, not something to discover at acceptance. Enricher-added nodes and edges are tagged
`afs-enriched:<rule>`. `graph-check.md` in each graph PR shows the gate and the entry points without a path
to data. Review them: templates and static pages are expected there; a screen that loads data is not.

## Adoption rulings

Only for an adopted target (`bootstrap.py --adopt`, [ADR-0112](adr/0112-adopting-a-migration-the-harness-did-not-start.md)).
`.migration/adoption-rulings.yaml` is the operator's file: no agent writes it. It lists what adoption will never
verify, so that `afs-adopt status` can reach `done=yes`.

- **`files`**: an adopted file no capability owns, such as a solution or project file, host startup glue, docs or
  local service setup. Without a ruling it stays out of full mutation for ever.
- **`entry_points`**: an adopted endpoint an adoption slice removed on purpose, because the legacy app never had
  it. No slice will ever own it.

Each entry cites the issue where you made the ruling, as `owner/repo#N`, and gives a reason. An entry missing either is
ignored, so the file stays unclaimed:

```yaml
files:
  - {path: src/App/Program.cs, ruling: my-org/billing-target#11, reason: Host startup glue}
entry_points:
  - {verb: GET, route: /api/debug, file: src/App/DebugFunctions.cs, ruling: my-org/billing-target#12, reason: Not in the legacy app}
```

Rule a file out only when no capability owns it. Code that implements behaviour belongs to an adoption slice.
`afs-adopt status` lists what is still unclaimed.

## Recommended
- Branch protection on `main`: require the **AFS harness check** jobs (stack base, harness, return file,
  gates). The stack-base job blocks the other jobs when a stacked PR's base lacks the current default
  branch or its head lacks the current base. Merge the default branch into the work branch, then the
  updated work branch into its stacked heads and push; rerunning old checks does not refresh their
  merge commit.
- After the first push of the generated workflows, check that `Actions` lists them. A brand-new repo
  only picks up workflows once they are on the default branch.

## Self-hosted runners (ADR-0099)

Label an issue `afs:worker:self-hosted` and the **AFS self-hosted session** workflow works it on a self-hosted
runner, the way the Copilot coding agent works an assigned issue. To work a ticket again, remove `afs:handoff`
and add the label again, or run the workflow by hand with the issue number.

1. **Runner.** Register a self-hosted runner on the target repository (Settings → Actions → Runners → New
   self-hosted runner) and give it the label `afs-self-hosted`. Its machine needs `git`, `gh`, `bash` and Python 3,
   plus `docker` if the profile declares test services. The job installs Python, Node, uv and the pinned Copilot
   CLI for itself.
2. **Copilot.** A fine-grained personal token with the Copilot Requests permission, either as the repository
   secret `COPILOT_GITHUB_TOKEN`, or as `COPILOT_GITHUB_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN` in the runner's own
   environment (its `.env` file). Without one, sign the runner's user in once with `copilot login`. Copilot CLI
   doesn't accept a classic token (`ghp_`). Turn off Copilot's saved sandbox for that user (`/sandbox disable`):
   the job runs unsandboxed, and the worker refuses while the saved setting would sandbox it anyway.
3. **GitHub.** The AFS GitHub App, already set up for stack refresh: `AFS_APP_CLIENT_ID` and `AFS_APP_PRIVATE_KEY`.
   The job also needs **Issues: Read and write** (claims and labels), on top of the Contents, Pull requests and
   Workflows permissions stack refresh uses: add it on the app's **Permissions & events** page, then accept the
   change on the installation (**Settings → Applications → Configure**). Without it, the app gives no token.
   Without it, a fine-grained personal token as the secret `AFS_WORKER_TOKEN`, with Contents, Issues and Pull
   requests write on the target. The workflow's own token works too, but pushes made with it start no CI on the
   session's PR.

The runner works one ticket per job, unsandboxed (`sandbox: none`): give it a machine of its own.

