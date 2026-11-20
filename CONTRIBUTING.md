# Contributing

The shared contract is binding: file names, signatures, state fields, node names and HITL conditions. Ownership of every path is in contract section 2 and in `.github/CODEOWNERS`.

## Branches and commits

1. Branch from `main` as `<area>/<topic>` (see the team table in the README).
2. Only edit files your area owns. Need someone else's function before it exists? Add a stub with the exact contract signature marked `# STUB: owned by <name>` and keep it trivially simple. The `stub-check` CI job lists every stub left in `src/`; from the Step 3 gate (Tue Nov 24) it blocks merging.
3. Never rename anything in the shared contract. Add an optional field instead and flag it in your PR and in the team chat.
4. Everything must run offline (no API key). All model calls go through `src.llm.invoke`, and every prompt is a versioned file in `src/prompts/`.
5. Commit from your own GitHub account in small, meaningful steps. End commits that contain AI-written code with the single line `AI-assisted: Claude`. Nothing else about AI: no `Co-Authored-By` trailer and no "Generated with Claude Code" line in commit messages or PR descriptions (CI rejects both).
6. Never commit `.env`, API keys, `data/state/*.sqlite` or the team's prompt and contract files.

## Pull requests

- **Never push to `main`.** Every change reaches `main` through a PR with green CI and **2 teammate approvals**. The author never approves their own PR.
- Run `pytest` (offline) and `ruff check . && ruff format --check .` before pushing. Push often: CI runs on every push to every branch. Ask for review only when CI is green.
- Fill in the PR template, including **Changes outside my area**: any file another owner owns (stubs included), what changed and why. Add that owner as a reviewer (`gh pr create --reviewer <username>`); their approval counts as one of the two. CODEOWNERS requests them automatically too.
- **Merge as you go.** A PR merges as soon as it is green and approved; there is no big integration merge at the end. If your PR depends on one that hasn't merged, branch from it, open yours as a draft and rebase when it lands. Split a large PR into reviewable parts.
- The author merges, with a merge commit (squash is off so every commit stays visible). Don't merge other people's PRs.

### Reviewer rotation

Request these two on every PR. A PR that changes `src/state.py`, `src/provenance.py`, `src/messages.py` or `data/company/config.json` also needs Juee's and Ishitha's approval.

| Author | Reviewers |
| --- | --- |
| Juee | Ishitha (`@IshVemula`) + Parth (`@Parth6353653232`) |
| Parth | Alan (`@SJAlanA`) + Shruti (`@shrutigoel1703`) |
| Shruti | Iris (`@irisli0926`) + Juee (`@jueepatil0905-source`) |
| Alan | Parth (`@Parth6353653232`) + Iris (`@irisli0926`) |
| Iris | Shruti (`@shrutigoel1703`) + Ishitha (`@IshVemula`) |
| Ishitha | Juee (`@jueepatil0905-source`) + Alan (`@SJAlanA`) |

## Shared documents with marked sections

`docs/PRD.md`, `docs/IDEATION.md` and `docs/TEST_PLAN.md` have one section per owner between `<!-- <name>:start -->` and `<!-- <name>:end -->` (`<name>` = juee, parth, shruti, alan, iris, ishitha). Write only inside your own section; that does not count as a change outside your area. Never edit someone else's section.

## Evidence the report relies on

Each owner keeps `docs/notes/<area>.md`, `docs/metrics/<area>.md` and `docs/iterations/<area>.md` up to date (copy `docs/iterations/_TEMPLATE.md`), writes eval results to `evals/results/<short>_*.json` and failures to `evals/results/<short>_failures.json`. `python -m evals.run_all` regenerates every result and the tables in `docs/metrics.md`.
