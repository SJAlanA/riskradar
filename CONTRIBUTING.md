# Contributing

1. Branch from `main` as `<area>/<topic>` (see the team table in the README).
2. Only edit files your area owns (shared contract, section 2). Need someone else's function before it exists? Add a stub with the exact contract signature marked `# STUB: owned by <name>`.
3. Never rename anything in the shared contract. Add an optional field instead and flag it in your PR and the team chat.
4. Everything must run offline (no API key). All model calls go through `src/llm.py`.
5. Run `pytest` before pushing. Open a PR into `main`; don't merge other people's PRs. Integration merges in a fixed order.
6. Commit from your own GitHub account in small steps. End commits containing AI-written code with `AI-assisted: Claude`.
7. Never commit `.env`, API keys, or `data/state/*.sqlite`.
