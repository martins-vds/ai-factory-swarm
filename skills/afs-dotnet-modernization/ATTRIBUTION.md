# Attribution: afs-dotnet-modernization

This skill adapts guidance from Microsoft's .NET modernization workshop:

- Source: [microsoft/dotnet-modernization-for-beginners](https://github.com/microsoft/dotnet-modernization-for-beginners)
- Commit: `b5a660551c75405a0a1e5ac7e7cdc06379b429c8`
- License: MIT, Copyright (c) Microsoft Corporation (copied to `LICENSE`)
- Used: `docs/modernization-reference.md`, `docs/validation.md`, `04-assessment`, `05-planning`,
  `06-upgrade-execution`, `07-cloud`, `examples/modernized`, and `examples/assessments/bookcatalog`.
- Changes: rewritten and reorganized for the AI Factory Swarm harness. Sample-specific choices are marked as the
  workshop's. The Azure Functions column of the API map, the Linux notes, and the ties to ledger rules, recordings
  (ADR-0104) and replay (ADR-0105) are the harness's own, as is the 500 seen for a token-less POST when recording
  BookCatalog on windows-latest (M7).

The workshop is not a general modernization methodology. Its own reference page asks readers to separate reusable
guidance from BookCatalog's choices, and this skill keeps that separation.
