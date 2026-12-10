# Avoid duplicate Windows acceptance runs on feature branches

## Scope and approach
Keep the current pull-request trigger, including drafts and updates, without a base-branch, path, or draft filter. Limit the push trigger to the main branch and all tags. Leave the Windows environment, job name, permissions, checkout behavior, tests, and full `npm run check` command unchanged. No concurrency, deployment, or repository-rule changes.

## Verification and trade-off
Compare the workflow against its base, checking that the jobs remain byte-for-byte identical. Verify that a mergeable draft runs full acceptance on open and on a new head, a feature push by itself no longer starts a second run, and main pushes and tags (including tags with a slash) still run. A feature branch without an open PR will not get a standalone raw-head run; the PR check continues to test GitHub's merged result, and main is checked again after merge.
