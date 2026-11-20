# Iterations: <area>

Owner: <name>. One entry per test-driven change (contract section 19.8). Keep the old behaviour runnable (a `v1` prompt file, a version argument or a config flag) so the eval can show both versions side by side.

## <n>. <short title>

- **What failed.** Test or eval name and its output (numbers, ids of the failing cases).
- **What changed.** The change and its commit hash.
- **Effect.** Metric before → after, from `evals/results/<short>_<name>.json`, and the test that keeps it from regressing.
