# Characterization (ADR-0005)

Characterization records what the **source actually does** at the equivalence boundary, before any
migration, so the target can be held to it. It never judges whether the behavior is right — anything
that looks wrong becomes a quirk ticket.

## Tiers — use the best available (recorded in `capabilities.yaml` and per ledger entry)
| Tier | When | How | Ledger `verification` |
|---|---|---|---|
| **A** | A running legacy environment exists | Drive the source through its external interfaces (HTTP, UI, batch input, DB state); record inputs → outputs; replay against the target; enables automated differential checks | `characterized` (tier A) |
| **B** | Source only, but code runs in isolation | Compile and run legacy units in a scratch harness (recipe below) and characterize at seams | `characterized` (tier B) |
| **C** | Source only, cannot run | Derive specs from reading the code: worked input → output examples citing file:line, plus the rule they encode. Every ambiguity → quirk ticket | `spec-derived` (needs human review) |

Cases to cover for every capability: normal, empty / null / zero, boundary, and error paths. Put most
effort where the source risk map is hottest. Inventory legacy tests first: their asserted behavior must
reappear as target tests.

**Try tier B before settling on C.** A full build (`mvn package`, `mvn test`) failing on a private or
missing dependency doesn't make a source tier C: it is the situation tier B is for. Run the recipe below
on the source's own tests (or the units you would characterize) and record the command and result. Tier C
is for when that attempt fails too, or there is no code at all. A tier-C `capabilities.yaml` carries
`characterization.tier_b_attempt` (`ran: …` or `no code: …`); `validate.py` rejects one without it
(ADR-0046; a retired Bootstrapper's return is checked the same way).

**Use tier A when the migration has it.** When `capabilities.yaml` says `characterization.tier: A`, record the
legacy app (the request files below) and replay it. A Characterizer return with `tier_used.A: 0` then needs
`tier_a_skipped: "<why>"` (e.g. the capability has no HTTP boundary to record); `validate.py` rejects one without it
(ADR-0005: the deepest tier available).

## Tier A on another runner: request files (ADR-0104)
When `.migration/harness/recorder.json` exists, the legacy app runs on the runner it names (for ASP.NET MVC 5,
`windows-latest`), not in your session. You still characterize at tier A: write what to send, and the AFS record
workflow sends it there and proposes the recordings as a PR.

- One file per scenario: `.migration/characterization/requests/<name>.yaml`. Its recording is
  `.migration/characterization/<name>.json`.
- `exchanges:` are named and sent in order against a freshly seeded app, so the order is the scenario. List the
  normal, empty, boundary and error cases as you would by hand, and read the source for every status each
  endpoint can return.
- Each exchange is a `request` (`method`, `path`, and `form`, `json` or `headers`). A POST to a form protected by
  an anti-forgery token names `form_from: <the form's page>`: the recorder sends that page's hidden inputs and
  cookies with your form.
- Never edit a recording. A new exchange gets a new name; a drift warning on an old one is a finding for the
  ledger or a quirk.
- Until the recordings PR merges, the capability's spec ticket waits for it, citing the request file. Then write
  replay cases against the recorded exchanges (ADR-0067).

```yaml
exchanges:
  list-active:
    request: {method: GET, path: /Books}
  create-active:
    request: {method: POST, path: /Books/Create, form: {Title: Dune, Author: Frank Herbert, IsActive: "true"}}
    form_from: /Books/Create
```

## Tier-B recipe (proven on the pilot, spike M1-5)
- **Never modify the source.** The harness lives in the target repo (or a scratch folder) and reads the
  source checkout read-only.
- **Compile only what tests reach:** e.g. Java `javac -sourcepath <source trees> -implicit:class` with the
  test classes as roots, so code with proprietary imports elsewhere is never compiled.
- **Public artifacts** for platform APIs (e.g. JSF, JPA, EJB from Maven Central); **compile-only
  stand-ins** for the few proprietary classes on the path. Record each stand-in in `capabilities.yaml`.
- **Seams, not containers:** replace framework lookups with test doubles (e.g. a mock `FacesContext` whose
  session is a map). See `working-effectively-with-legacy-code`.
- **Use the source's own resources** (bundles, config) read-only, and its **real encoding** (the pilot is
  Windows-1252; `profile.source.encoding`).
- Watch for: one missing library cascading into many errors; legacy generics that block naive test
  types; test launchers that silently find no tests.

## Record observed vs predicted
Each characterization test records what the code did next to what reading the code predicted. Matches
confirm understanding; differences are the most valuable findings (and often quirks). Keep the recorded
outputs as the golden master the target is tested against.
