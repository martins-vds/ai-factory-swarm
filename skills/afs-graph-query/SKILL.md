---
name: afs-graph-query
description: Query the committed code graphs (knowledge and domain, source or target) with afs-graph-query, in a cloud or local session. Load it whenever a step says to query a graph, or before reading a graph JSON by hand.
---

# Query the committed graphs

The `afs-understand` workflow builds each side's graphs with Understand Anything and commits them under
`.migration/graphs/<side>/<scope>/`:
- `knowledge-graph.json`: files, classes, functions, config, endpoints and how they connect;
- `domain-graph.json`: domains, flows and steps;
- `SNAPSHOT.txt`: the commit the graphs were built at.

Never rebuild a committed graph in a session. Query it with the harness tool, which works the same way in every
session:

```bash
afs-graph-query info                                   # which graphs exist, built at which commit
afs-graph-query find BooksController                   # nodes whose id, name, path, summary or tags match
afs-graph-query find delete --graph domain --type flow
afs-graph-query node 'function:src/Web/Controllers/BooksController.cs:Edit'   # a node and all its edges
afs-graph-query file Controllers/BooksController.cs    # every node in a file, with its edges
afs-graph-query find Book --side target                # the target side, once it has a graph
```

`.migration/harness/tools/` is on a session's PATH. If it isn't, call
`python .migration/harness/tools/afs-graph-query`.

**Read the result critically.**
- Every command prints the commit the graph was built at. If the code you're reading is at a different commit,
  the graph can be stale (ADR-0103). Trust the code, and record the difference where your role records graph
  discrepancies.
- A graph is a model's summary of code. Confirm anything you rely on in the source, through the file-read gate
  (`afs-read PATH --lines A-B`, `afs-read --grep REGEX`; it reads the pinned `.source/` checkout), and record each
  discrepancy you find. Don't quietly work around it.
- No graph for your side or scope means the workflow hasn't run for it. Hand off asking for the workflow run.

`/understand-chat` and `/understand-explain` are Understand Anything's own query skills. Sessions don't have them,
and they look for graphs elsewhere. This skill replaces them for querying.
