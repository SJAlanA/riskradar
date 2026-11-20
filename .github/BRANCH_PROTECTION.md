# Branch protection for `main`

Owner: Shruti (MLOps/DevOps). Applied by the repo admin (Alan). Contract section 17.

## Rules

| Rule | Setting | Why |
| --- | --- | --- |
| Pull request before merging | required | nobody pushes to `main` |
| Approving reviews | **2** | every PR gets two teammates from the reviewer rotation |
| Code owner review | required | a PR that touches another owner's file needs that owner (`.github/CODEOWNERS`) |
| Dismiss stale approvals | on | a new commit after approval needs fresh approvals |
| Conversation resolution | required | review comments are answered, not ignored |
| Required status checks | `lint`, `secrets`, `test`, `evals-quick`, `docker`, `stub-check` | the jobs in `.github/workflows/ci.yml` |
| Branch up to date before merging | on | the checks ran against what `main` will actually contain |
| Force pushes / deletion | blocked | the history graders read cannot be rewritten |
| Include administrators | on | the rules apply to the admin too |

Repository merge settings: **merge commits only** (squash and rebase merging off) so every individual commit stays visible in the history.

`stub-check` only runs on pull requests and only warns until the charter's Step 3 gate (Tue Nov 24); after that, set `STUB_CHECK_BLOCKING: "true"` in `ci.yml`. `nightly.yml` and `release.yml` are not required checks: nightly runs on a schedule and release runs after the merge.

GitHub enforces these rules only on public repositories or on a paid/education plan (GitHub Pro is free with the Student Developer Pack). Until one of those holds, they are a team agreement.

## Apply them

Requires admin rights on the repository and `gh auth login`.

```bash
gh api -X PUT repos/SJAlanA/riskradar/branches/main/protection --input - <<'EOF'
{
  "required_status_checks": {
    "strict": true,
    "contexts": ["lint", "secrets", "test", "evals-quick", "docker", "stub-check"]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": 2,
    "require_code_owner_reviews": true,
    "dismiss_stale_reviews": true
  },
  "required_conversation_resolution": true,
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
EOF

gh api -X PATCH repos/SJAlanA/riskradar \
  -F allow_merge_commit=true -F allow_squash_merge=false -F allow_rebase_merge=false
```

## Check them

```bash
gh api repos/SJAlanA/riskradar/branches/main/protection \
  --jq '{checks: .required_status_checks.contexts, reviews: .required_pull_request_reviews.required_approving_review_count,
         codeowners: .required_pull_request_reviews.require_code_owner_reviews, admins: .enforce_admins.enabled}'
```

A status check name must have run at least once on the repository before GitHub offers it as a required check, so apply the rules after the first CI run of this workflow on any branch.
