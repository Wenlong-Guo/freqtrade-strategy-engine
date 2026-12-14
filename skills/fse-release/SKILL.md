---
name: fse-release
description: Assess whether a Freqtrade strategy candidate has the evidence required for a requested release or operating mode, using the host project's executor and validation tools.
---

# Candidate Release Assessment

## Independent decision

Require a fixed candidate, immutable costs, data identity, matching baseline controls and the host's acceptance policy. Compare with the nominated benchmark at each fee and window. Keep lineage deltas diagnostic. A missing control means insufficient evidence. A pending gate means waiting. A failed required check prevents promotion.

Keep training selection, validation and sealed release decisions separate. Record check coverage, causal timing, untested paths, robustness evidence and missing prerequisites. Return the verdict and next owner to the loop. A successful evaluation does not authorize deployment.


Use this skill to assess a specific candidate against an explicit release target and its applicable project requirements. Use FSE to retrieve and verify existing backtest evidence. Run mode-specific validation through the strategy project's approved workflow.

## Assess the candidate

1. Identify the candidate, baseline, target, acceptance criteria and evidence history. Use `fse status --job JOB --result` or MCP `job_result` to read stored results. Use `fse archive verify --job JOB` to check the original bytes when available.
2. Verify the frozen candidate, effective parameters, target Freqtrade version and data identity. Use available lookahead and recursive analysis. Check whether those tools covered the relevant strategy branches and runtime timing.
3. Review overfitting with cost pressure, parameter neighbors and an independently reserved holdout. Verify from data use history that the holdout was sealed through candidate selection. Compare both candidates under the same window, costs and account rules. Record economic gates and operating-mode evidence against their own criteria.
4. Use the project's frozen baseline job and comparison gates to measure base and stress deltas. Bind the independent project review and its artifact references with `fse analyze`. Run `fse release --job JOB --file -` with the baseline, stressed comparisons, native analysis jobs, and project audit ID. Read the stored assessment and each check result. A `ready_for_review` assessment goes to the project reviewer for a release decision.

## Handoff

Summarize the candidate identity, target, criteria, check outcomes, evidence and decision. Use `$fse-loop` for a new hypothesis or `$fse-search` for parameter research.

### Discovery Acceptance and Release Boundaries

The optional acceptance object contains Boolean online, novel_search, reserves, and passed. Record passed only when the required supporting evidence has been verified. Discovery readiness does not independently authorize candidate promotion, release, deployment, or execution. Preserve existing release checks and frozen research identities. Verify that historical results and previously inspected evidence are not counted again as novel discoveries. Respect configured budgets and unresolved evidence gaps. Missing discovery fields must not break legacy release workflows. Published status must contain bounded, sanitized public information. Release artifacts must not expose credentials, private paths, or proprietary research rules. Discovery publishing remains independent of release versioning.
