# Development workflow

Use `main` as the base for implementation and the target for pull requests (PRs). Write repository documentation, Issue and PR titles and bodies, reviews, and commit messages in English.

## Prepare the Issue

Use the [Issue template](../.github/ISSUE_TEMPLATE/change-request.md) to describe the goal, deliverables, and scope. Apply the `task` label to Issues intended for ProjectWeave.

Give each mandatory pre-merge criterion an ID, a command or procedure an agent can use to verify it, and an observable expected result. Require a person's input only when the Issue explains the dependency and specifies the decision, access, or confirmation needed before merge.

List any required checks that can run only after publication under post-merge verification. Include the steps and expected results. Write `None` if no such checks are needed.

## Implement and open a PR

Read the source Issue, start from `main`, and implement the agreed scope. Run the applicable pre-merge checks and capture their results. Use concise commit messages that describe the change and reference the source Issue by number.

Use the [PR template](../.github/pull_request_template.md) to record the source Issue, changes, and validation for each mandatory pre-merge criterion. Identify the validated head commit and give the method and observed result for each check. State any remaining scope, genuine blocker, or pending post-merge check in the corresponding section.

## Review, merge, and close the Issue

Review the current PR head against the Issue using the [review guidelines](review-guidelines.md). Resolve blocking findings and confirm that the required evidence applies to the current head before merging to `main`.

- **Complete PR.** Use `Closes #N` in the PR description once the change satisfies the Issue and all mandatory pre-merge checks pass. After merge, confirm that GitHub closed the Issue.
- **Intentionally partial PR.** Use `Related to #N` in the PR description and plain Issue references in commits. Record the remaining scope and its criteria, verify the required checks for the scope being merged, and leave the Issue open.

## Post-merge verification

When a required check can run only after publication, merge the otherwise complete PR and confirm that the original Issue is closed. Once the change is published, perform the check and record the actual result in the merged PR or closed Issue. If the check reveals a problem, open a separate Issue and link it to the original Issue or PR.
