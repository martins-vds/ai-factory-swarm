# ADR-0108: Sessions query the committed graphs with a harness tool

- Status: Proposed (merging the harness PR that adds it accepts it)
- Date: 2026-12-24
- Source: M7 (#329), the .NET stand-in's write slice; amends ADR-0009 (Understand Anything through the Copilot SDK)
  and ADR-0025 (graph layers)

## Context
The Analyst and Auditor were told to query the graphs with `/understand-chat` and `/understand-explain`,
Understand Anything's own query skills. No session ever had them.
- Understand Anything is a plugin. The workflows drive it through the Copilot SDK to build graphs, and
  `afs-session-setup understand` clones it. Nothing registers it as a Copilot plugin, in the cloud or locally.
- Its query skills read `.ua/knowledge-graph.json` at the project root. The harness commits graphs under
  `.migration/graphs/<side>/<scope>/`.

On the stand-in, the read slice's Analyst read the JSON by hand. The write slice's Analyst stopped and asked for
the plugin. The same instructions gave two outcomes.

Installing the plugin would mean a marketplace on the operator's machine and in the cloud agent's settings. It
wouldn't carry the harness patch, and the query skills would still look in the wrong place.

## Decision
- **`afs-graph-query`**, a harness tool with only the standard library: `info`, `find TERM [--type]`, `node ID`
  and `file PATH`, over a side's knowledge or domain graph. Each command prints the commit the graph was built
  at, from `SNAPSHOT.txt`, so a stale graph is visible (ADR-0103). With no graph for a side, it says to hand off
  asking for the workflow run.
- **Skill `afs-graph-query`** (harness) says how to use it and to confirm what it reports in the code. The
  Analyst and Auditor list it in place of `understand-anything`.
- Understand Anything stays the builder. Its lock entry is `workflow_only`: no agent loads it, and `check_lock`
  allows a workflow-only plugin with no roles.

## Consequences
- Querying works the same way in every session, and needs no plugin, marketplace or network.
- The graph's build commit is always in front of the agent.
- The tool is a lookup, not a reasoning aid. The agent still reads the code for anything it relies on.
