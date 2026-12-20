# ADR-0089: The source's runtime is checked, and put first on the PATH

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-19
- Source: the first complete local LI-01 session (synthetic #224), 2026-12-19; amends ADR-0018

## Context
The synthetic target's legacy app declares `java-17` in `source.stacks`. On the operator's machine the default
JDK is 25. The Characterizer couldn't compile the legacy app with `--release 17` until it found JDK 17 and set
`JAVA_HOME` itself.

`check_runtime` had reported `runtimes OK`, because it reads only `target.stacks`, where the target declares
Python. Cloud runners carry several JDKs too, so a cloud session could hit the same thing with nothing to
catch it.

## Decision
1. `check_runtime` also checks the runtimes in `source.stacks`, for each runtime the target doesn't declare
   itself, labelled `(source)`. Where both declare the same runtime, only the target's is checked: one version
   can be on the PATH.
2. `afs-session-setup` gains a `runtimes` step, run in `all` (local sessions) and in the cloud setup steps.
   - It takes the Java version `check_runtime` would check.
   - It finds a JDK whose `java -version` reports that major version: a GitHub runner's `JAVA_HOME_<v>_<arch>`
     first, then `/usr/lib/jvm`. A directory's name alone doesn't count.
   - It exports `JAVA_HOME` and puts its `bin` first on the PATH.
   - With no such JDK, the step fails and names the package to install.

3. CI's gates job runs the same `runtimes` step, in its own step before `check_runtime`, so the check sees the
   selected JDK. Found by the first re-pin with this check: the runner's default JDK, 25, failed it. The
   acceptance gates job does the same before its runtime gate (found by LI-ACCEPT2's run), and a test fails
   any workflow that checks runtimes without selecting them.

## Consequences
- Sessions run the legacy app on the JDK the profile declares, and `afs-setup-check` (check 7) fails when they
  don't.
- A machine running local sessions needs each declared JDK installed. The guide lists the target's stack among
  the prerequisites.
- Only Java is selected this way. Python comes from the session's venv; other runtimes are checked but not
  chosen.
