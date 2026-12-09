---
name: fse-search
description: Plan a Freqtrade indicator or parameter search. Use the strategy project's evidence and objectives to define valid parameter ranges, budget a grid or native Hyperopt run, and hand off candidates for retest.
---

# Indicator Rule Search

Use this skill from `$fse` or `$fse-loop` after a baseline review identifies a mechanism worth testing. Read the task with `fse status --task TASK` or MCP `task_get`. Freeze the plan and input hashes with `fse prepare`. Use `$fse-loop` to run fixed-parameter backtests or queue a native `hyperopt` job on the strategy project's approved executor.

## Explain the baseline

1. Recover the baseline, effective parameters, data identity and evidence relevant to the hypothesis. Use the strategy project's objective, eligibility criteria and evaluation method.
2. Form testable predictions before selecting indicators. Describe what each indicator adds, where it could fail and what would falsify the rule. Use features available at the decision timestamp.

## Freeze the effective search space and budget

1. List indicator options, periods, units, comparison directions, thresholds, and whether each condition can be disabled. State which options are mutually exclusive and which can combine. Enumerate the chosen AND/OR structures. Define crossing and persistence against closed candles. Enforce valid parameter domains, including ordered interval bounds.
2. Count distinct legal parameter points for the declared search scope. Record the selected coverage and budget. Use a complete grid where practical and native Hyperopt for larger spaces with adequate training evidence. Track folds and seeds where the project uses them.
3. For native Hyperopt, freeze the actual Freqtrade version, sampler, search spaces, loss, seed, startup trials, workers, epoch budget and stopping rules. When using TPE, check the number of completed feedback batches. Validate that indicator parameters affect the evaluated indicators and orders. Count grid evaluations and Hyperopt epochs separately.
4. Freeze the plan against the candidate, exact configuration and training input hashes. Check validated prior runs and in-flight jobs before allocating new budget. Use the executor's stable job key to resume. Record missing runtime capability, authorization or budget as an unexecuted item.

## Reconcile and hand off

Compare planned, admitted and executed work. Deduplicate retries by native job identity. Reconcile exit receipts, completed evaluations, distinct parameter points and coverage gaps.

Record the selected candidates and freeze their implementation and parameters. Compare them to the baseline under the same inputs and costs. Use the project's validation plan for robustness and reserve any final holdout for `$fse-release`.
