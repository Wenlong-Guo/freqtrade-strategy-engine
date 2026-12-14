---
name: fse-search
description: Plan and reconcile a bounded indicator or parameter search using training evidence and immutable input identities.
---

# Indicator Search

## Evidence and authority

Read the host's training window, reference identity, authorized budget and sampling constraints. Count legal points, triggered combinations, distinct execution paths and timing separately. A change in filled quantity or capital usage may matter even when timing is identical. Verify behavior in the native engine. Separate technical checks from formal epochs and preserve both receipts.

Before sizing a formal run, verify the pilot result, log sizes and saved count. Apply the host's headroom, deadline and remaining authorization. Each input or result group is limited to 512 MiB. A direct native result at `result/<name>.fthypt` can occupy 384 MiB. Other files remain limited to 256 MiB. Preserve the capacity assumptions of a frozen budget.

For a meaningful large space, use programmatic sampling. Avoid manual one-point loops. Freeze exact epoch counts and capacity reasons. A missing authorization leaves the design waiting. Invalid evidence blocks search. Reconcile all native outcomes, including duplicate and skipped work, before handing off a single fixed candidate or a documented rejection. Never use a sealed evaluation window for selection.


Use this skill after a baseline review identifies a testable mechanism. The installed `fse search` interface plans and freezes bounded searches, emits legal grid points, and reconciles stored jobs or normalized native receipts. Execution, Store authorization, and project input access stay with the trusted FSE host.

## Work sequence

1. Explain the baseline mechanism, entry/exit behavior, effective parameters, costs, capacity, and training window. Form a falsifiable hypothesis from both positive and negative training examples. Net outcomes are labels, never decision-time features. If either class or source identity is missing, report insufficient evidence and do not freeze.
2. Register indicator alternatives in slots. A slot is mutually exclusive by construction; mark it optional to include the disabled alternative. Add `requires` or `excludes` constraints for conditional combinations. Register only supported AND/OR structures, finite parameter domains or explicit valid points, units, timeframe, comparison form, and interval endpoint convention. Periods are positive integers and interval bounds require lower < upper.
3. Count legal, deduplicated parameter points per structure and budget each structure × training fold × seed. Use ordinary grid budgets for pointwise native backtests. Use positive Hyperopt epochs only when evidence supports feedback search; freeze the actual engine version, sampler, loss, seed, startup trials, worker count, stopping rule and optional native `spaces`. Record fold timeranges where known. Aggregate budget caps, prior coverage and in-flight work determine remaining capacity.
4. Freeze the full plan against SHA-256 input identities. The host retains the manifest digest outside model-controlled workspace. A changed strategy, configuration, parameters, data, fold, or seed requires a new freeze. `all` coverage must budget every valid structure/fold/seed; `selected` coverage makes omitted scope explicit.
5. Use `fse search grid` to emit normalized, deterministic legal points and route one point per ordinary native backtest. Reconcile native receipts against the frozen run keys. Count retries with the same native job identity once; reject conflicting receipt identities, changed inputs, unverified evidence and any holdout-scoped search evidence. Record not-admitted and `not_run` work with reasons. Reconciliation does not select or adopt a candidate.
6. Hand off the search accounting and proposed candidate to the parent research loop for ordinary baseline comparison, ablation, neighborhood checks and time validation. Keep final holdout sealed for release review.

## Callable API

Before a native submission, classify the frozen design with
`fse.admission.training_method`. The project supplies its own thresholds and an
audit of legal parameter digests mapped to normalized order path digests.
Mark observed inactive points with `None`. Leave unobserved points out.
Count timing and amount changes separately. Apply quantity rounding, account
limits, conditional exclusions and execution constraints before counting paths.
Use deterministic enumeration or a documented screen for smaller spaces.
Reserve ordinary comparisons for fixed hypotheses and frozen retests.
For `pending_budget`, `pending_evidence` or `inactive`, save the reason and
do not submit individual guesses. A planning callback cannot change its own budget.

Freeze different seeds for capability checks, training and any extension. Retain the
parameter, structure, fee, data and scoring identities across batches. Exclude pilot
results from selection. Compare realized coverage, repeated points, saved trials and
native skips. Rebuild each eligible account before making a decision and document
unexplored regions and the evidence for extending or ending this design.

```python
from fse.search import plan_search, freeze_search_budget, reconcile_search

draft = plan_search(spec)                       # enumerated catalog and budget counts
frozen = freeze_search_budget(spec, input_hashes)  # {manifest, manifest_sha256}
report = reconcile_search(frozen, receipts)     # per-run accounting and handoff
```

The Python planning, freezing, grid and reconciliation functions use only the Python 3.11 standard library. Installed CLI commands are:

```text
fse search plan --file SPEC
fse search freeze --file FREEZE_REQUEST
fse search grid --file FROZEN --run KEY
fse search reconcile --file RECONCILE_REQUEST
```

See [the spec, CLI and native bridge contract](references/spec-and-accounting.md) for request JSON, normalized grid points, native receipts and role bindings. See [evidence and handoff](references/evidence-and-handoff.md) for evidence boundaries.

### Discovery, Evidence, and Duplicate Prevention

Public research discovery should identify unexplored topics, formulate testable hypotheses, and index supporting evidence. Each topics entry contains name, integer attempts, status, and reason. Each sources entry contains title, public HTTPS url, topic, and ISO 8601 at. Compare normalized source identities, existing hypotheses, and historical results before accepting searches. Record duplicate, blocked, and unresolved evidence separately. Historical replay must remain idempotent. Automatic housekeeping and human-triggered inspection do not consume scheduled batch quotas. Record actual queries and model calls. Never fetch submitted URLs automatically. Redact secrets and bound source counts, topic counts, and text lengths.

Send tunable spaces to native Hyperopt after a behavior-changing pilot. Reserve ordinary backtests for predeclared small controls and independent checks of a fixed choice. Record the frozen baseline and reconcile every saved epoch.
