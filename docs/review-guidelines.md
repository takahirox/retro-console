# Review guidelines

## Review the current PR head

Read the source Issue, the PR description, and the diff at the current head commit. Compare the change with the agreed scope and the [mandatory pre-merge criteria](development-flow.md#prepare-the-issue). Check the recorded method, evidence, and result for each applicable criterion against that head. When the head changes, rerun affected checks and confirm that the remaining evidence still applies.

Agents should verify criteria directly by default. When the Issue establishes a genuine dependency on a person's input, check for the specified decision, access, or confirmation.

## Report blocking findings

For each blocking finding, identify the affected Issue requirement or criterion and the PR head commit. Include a file and line, failing command output, or other concrete evidence. Give a way to verify the correction and the expected result. Track improvements outside the Issue's scope separately.

## Wait for blockers to clear

Record what is blocked, the specific reason, and what result or change will let work resume. For a pending check, identify the check and await its result. For a blocking finding or dependency, wait for a concrete change, such as a revised head or the requested input. Retry review, PR publication, or merge once the condition for resuming that action is met.

## Verify merge readiness

Verify all mandatory pre-merge checks for a complete PR and the applicable checks for an intentionally partial PR. Follow the [merge and Issue closure rules](development-flow.md#review-merge-and-close-the-issue) for the intended scope. Record required publication-only checks as pending and follow the [post-merge verification steps](development-flow.md#post-merge-verification) after merge and publication.
