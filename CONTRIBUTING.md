# Contributing

1. Branch from `main` as `<area>/<topic>` (see the team table in the README).
2. Only edit files your area owns (shared contract, section 2). Need someone else's function before it exists? Add a stub with the exact contract signature marked `# STUB: owned by <name>`.
3. Never rename anything in the shared contract. Add an optional field instead and flag it in your PR and the team chat.
4. Everything must run offline (no API key). All model calls go through `src/llm.py`.
5. **Never push to `main`.** Open a PR; it needs green CI and **2 teammate approvals** before merging. CI runs on every push to every branch.
6. **Changing someone else's file** (stubs included): describe it under "Changes outside my area" in the PR and add that owner as a reviewer (`gh pr create --reviewer <username>`). CODEOWNERS also requests them automatically.
7. Run `pytest` before pushing. Don't merge other people's PRs. Integration merges in a fixed order.
8. Commit from your own GitHub account in small steps. End commits containing AI-written code with `AI-assisted: Claude` (no Co-Authored-By trailer).
9. Never commit `.env`, API keys, or `data/state/*.sqlite`.
