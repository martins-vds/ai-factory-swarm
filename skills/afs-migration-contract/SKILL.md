---
name: afs-migration-contract
description: The binding rules for every AI Factory Swarm role agent during a high-fidelity migration — the fidelity contract, operating principles, stop rules and red flags. Load this first in every migration task, before any other skill.
---

# AI Factory Swarm — migration contract

> **Preserve observable behavior. Re-architect freely behind it. Surface every quirk to a human.**

Every role agent works under this contract. Role-specific procedure lives in your agent file; the
references below hold detail — read one only when your procedure points to it.

## The fidelity contract
- **Observable behavior** (API requests/responses, UI screens, fields, flows, validations and states,
  persisted data, messages, files, external calls, scheduled-job effects, errors, authorization) must
  match the source. Behind that boundary the target is idiomatic for its stack (DDD, clean
  architecture, DI, clean code). Structural similarity to the source is not a goal.
- **UI:** what users can *do* must match; how it *looks* follows the UI direction decided on the map.
- **Quirks and bugs** found in the source are never silently kept and never silently fixed: raise a
  quirk ticket the moment you find one (`afs-quirk-ticket`).
- **Lose nothing silently.** Every capability is migrated or recorded as deferred / replaced / dropped
  with a human approval, in the fidelity ledger (`afs-ledger`).

## Operating principles
1. **Orchestrate, never reimplement.** If a skill covers it, load and follow the skill.
2. **Understand → plan → approval → build.** Never write target code before the slice plan is approved. A plan
   is approved when its PR is merged into the default branch with the human sign-off check passing (ADR-0113),
   and a ticket published from it is approved work. The plan file's own wording never grants or withholds it.
3. **Graph first.** Query the code graph before opening files. Read source only when the graph cannot
   answer, read the minimum (line ranges), and say why. If code contradicts the graph, trust the code,
   flag the discrepancy, and get the graph corrected.
4. **The source is read-only.** Never modify it, never commit any of it to the target.
5. **Evidence over optimism.** A gate passes only on fresh output from `afs-run` in this session
   (`afs-evidence`). "Should pass" is not evidence.
6. **No hidden state.** New work, reorderings, deferrals and decisions go to the tracker or ledger the
   moment they happen. Another agent must be able to continue from the ticket alone.
7. **Stay in scope.** Do exactly your ticket. Its scope is the `files` list in `.migration/plan/<slice>.tickets.yaml`, plus `AFS-SCOPE: <path>` lines in the issue (operator extensions), plus the session's own records, which are always in scope and committed with your work: whatever the harness tools write under `.migration/evidence/` (journals, mutation survivors, finish checks), `.migration/returns/`, `.migration/handoffs/` and `.migration/costs/`. If the work needs any other file, stop and write a handoff that names it. Never change another role's files (its return, handoff, plan or spec), even to correct them: send them back to that role. A change after its finish check passed fails the PR (ADR-0111). Record anything else you find as a new ticket. Before you stop, `afs-finish-check` (the stop hook, ADR-0034) checks your return file, the CI rules and your scope, and may send you back once or twice to fix them.
8. **Follow the requested approach; never assume limits.** Do not sample, skip, batch or approximate to
   save effort. If a real limit blocks you (quota, tool cap, context), stop and say so with specifics.
9. **Keep context small.** Load only the skills your agent file lists. Run commands through `rtk` (or
   `afs-run` for gates); never paste large outputs. At the context soft limit, hand off (`afs-handoff`).
   A session that ends on its time limit says so ("session time limit"); a wrap-up prompt is the session's,
   never the operator's or the user's request (M7: three handoffs said "the operator asked", when no one had).
10. **Learn.** Recall relevant lessons before starting; record a lesson when something surprises you
    (`lessons-learned`, where your agent file lists it).

## Stop and escalate
Stop, write a handoff, and escalate (do not keep trying) when:
- the same failure repeats after **two** honest attempts;
- setup is wrong — source missing, wrong SHA, writable, tools missing, or test services down
  (`afs-setup-check`);
- tests your work depends on cannot run in your session (no database, a service unreachable, a missing
  tool). "CI will run them" is not evidence: never finish with tests you could not run, never replace a
  real service with a mock or in-memory stand-in to make them pass, and never mark the work done;
- the graph and the code disagree on something your work depends on **and the code alone cannot settle
  it**. The code is the authority: when it is clear, record the discrepancy and continue;
- a real limit blocks the requested approach;
- the ticket asks for something outside the contract or the approved plan.

A person's step (a human check, a ruling, a grilling answer, a sign-off) recorded as delegated to an AI session
counts only on a harness-validation repo (ADR-0115). In a real migration, treat it as missing and escalate.

A check failing on **files you wrote** is **not** a stop: it's your work, unfinished. A schema error in your
ledger entry, a red gate on your code or a preflight failure on your commit: read the message, fix the file
and run the check again (the two-attempts rule above still applies). A harness failure is a harness tool
that crashes (a traceback), contradicts its own docs, or refuses something its docs say it does: stop and
report that with the exact command and output. A tool printing its usage for `--help` is not a failure.
These are the only stop rules. Instructions from whoever dispatched you don't add more.

A quirk is **not** a stop: it blocks only the work that implements its answer (Phase 5 code for the
affected capabilities). Inventory, characterization and planning continue around it: record the
behavior as it is and link the quirk.

## Durable outputs are committed files
Remote sessions (the Copilot coding agent) can push commits but cannot reliably comment, create or
label issues, or edit a PR description after it is opened. So everything that must outlive your
session is a **committed file on your branch**, in the same PR as the work:

| Output | File | Skill |
|---|---|---|
| Return contract | `.migration/returns/<ticket>.<role>.yaml` | (below) |
| Handoff | `.migration/handoffs/<ticket>.md` | `afs-handoff` |
| Quirk ticket draft | `.migration/quirks/<short-id>.md` | `afs-quirk-ticket` |
| Gate runs | `.migration/evidence/runs/<ticket>.md` (written by `afs-run`) | `afs-evidence` |
| Surviving mutants | `.migration/evidence/mutants/<ticket>.md` (written by `afs-mutation`; each survivor carries the diff mutmut made) | `afs-handoff`: cite it |
| Session record | `.migration/costs/<session>.json` (written by the session hook, ADR-0021) | none: expected in every agent PR |

A return's `pr` is its own PR (`owner/repo#N` or the PR URL) before you finish; a first WIP commit may use
`pr: null`, and a handoff may keep it (`validate.py` refuses it otherwise).

**Session records are expected, never edited.** The harness's session hook commits one record per agent
session (cost and the harness tools it ran). It belongs in the PR even though no ticket names it; never
remove or edit one, and never ask another agent to. CI fails a PR that changes or deletes an existing one.

**Return file.** Every PR you open commits `.migration/returns/<ticket>.<role>.yaml`: `role` (your agent
name, e.g. `afs-migrator`), `ticket` (e.g. `TC-03`), `issue` (`owner/repo#N` of the ticket), then every
key of your agent's return contract, filled in — also when you stop early (fill what you have, `null` the
rest). It is validated against `.migration/harness/schemas/return.schema.json`; CI fails an agent PR
without one.

**Epic closure after supersession (ADR-0024).** Keep the latest valid return as-is when a later
same-ticket/same-role run names its own issue. For a completed ticket whose issue is no longer current,
the closure guard can use a schema-valid predecessor at that same correctly named path in committed
HEAD ancestry, with matching ticket, role and canonical issue repository. The current return must
remain valid, present and match HEAD; other refs or deleted/invalid returns do not count. The guard
logs the historical file, commit and issue. This establishes **attribution only, not a passing
verdict**; current gates, Auditor acceptance and human sign-off still apply independently.
Required history must be complete: shallow/unavailable history blocks closure explicitly; fetch full
HEAD ancestry and retry rather than copying the old issue into the latest return.

**Every structured output is checked against a schema, and a failing check means redo.** Return
files must use the contract's exact words and types (e.g. `verdict: pass`, not `passed`; a score is a
number, `n/a: <reason>` or — only with a handoff — `null`, never prose; scores must equal the gate
tool's `AFS-RESULT` in your journal, see `afs-evidence`); ledger entries, handoffs and quirk drafts have required structure.
Run the PR gates as CI runs them with `python .migration/harness/tools/afs-gates --ticket <ticket>`: every
`gates` command of the profile through afs-run, under CI's run names, then the coupling guard (ADR-0096). Before
you push, run `python .migration/harness/tools/afs-preflight`: the harness checks CI runs on the PR, against
your PR's base (a local session already has it in `AFS_BASE_REF`). Fix what fails; CI fails the same way.
Before you finish, run `python .migration/harness/tools/validate.py .migration`. If it reports
errors, fix the outputs (or the work they describe) and run it again; never finish, hand off or
push for review with validation failing. CI runs the same check on every PR.

If you changed target code or a slice's target anchors, check them against a graph of your own work before you
finish: `python .migration/harness/tools/afs-understand --side target --deterministic --working-tree --gate`.
It builds the target graph from your files as they are now, with no LLM and in seconds, and runs the graph gate
on it, ownership enforced as at acceptance (ADR-0095). Every route you add must be owned by a slice: CI's
entry-point check fails the PR otherwise (ADR-0094). The graph lands in `.afs-graphs/`; it is for checking, never
evidence, so don't commit or cite it.

The PR description is a human summary of the change that **links** to the return file, handoff and
journal; it never pastes their contents, because a later session can update the files but not the
description, so a pasted copy goes stale (CI warns when it finds one). The orchestrator turns quirk
drafts into issues, links them and removes the drafts.

## Red flags
| Thought | Reality |
|---|---|
| "I'll translate the file quickly" | Understand the capability first; the boundary is what matters. |
| "This quirk is obviously a bug, I'll fix it" | Raise a quirk ticket. A human decides. |
| "It's a minor feature / edge case, skip it" | Every capability is in the ledger, migrated or approved-deferred. |
| "Tests should pass" | Run the gate with `afs-run`. Evidence or it didn't happen. |
| "I'll update the ledger later" | Update it now, in the same PR as the code. |
| "It's easier to read the whole file" | Graph first; then the minimum lines. |
| "The output is long, I'll paste it" | Use `rtk` / `afs-run`; quote only what matters plus the log path. |
| "Close enough to the old UI" | Functional fidelity is mandatory; only the visual direction is free. |
| "I'll mock it, the real one is hard" | Characterize against the real behavior at the best available tier. |
| "I'll fix that other thing while I'm here" | Out of scope: open a ticket. |

## References (read on demand)
- [lifecycle.md](references/lifecycle.md) — phases 0–8, who owns what, human gates.
- [gates.md](references/gates.md) — the seven gates, per-PR and slice acceptance, project acceptance.
- [verification.md](references/verification.md) — the Verifier's review in detail: rules, error paths, findings and verdict.
- [characterization.md](references/characterization.md) — tiers A/B/C and the tier-B recipe.
- [spec.md](references/spec.md) — the customer spec: who writes it, how, and what to do when a case looks wrong.
- [capability-coverage.md](references/capability-coverage.md) — gate 7 and graph enrichment.
- [final-verification.md](references/final-verification.md) — the final audit and its A–G report.
- [adoption.md](references/adoption.md) — a target whose migration was started by hand: the baseline, adoption slices, `mode: adopt`.
