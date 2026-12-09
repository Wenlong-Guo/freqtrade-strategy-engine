---
name: fse-loop
description: Register, run, inspect and resume Freqtrade research iterations with FSE when a strategy project requires durable job and evidence tracking.
---

# Strategy Research Loop

Use this skill for continuing strategy research across iterations. Use `fse doctor` to check execution and archive capabilities. Read the strategy project's execution policy before running.

## Work the iteration

1. Read the task via `fse status --task TASK` or MCP `task_get`. Match the goal, baseline and budget. Use `$fse-init` if the strategy project needs setup.
2. Form a testable hypothesis. Define one change and the comparison inputs to keep fixed. Prepare the candidate and freeze the iteration with `fse prepare --file -` or an existing specification file. Use the returned job ID and input hash to bind the run.
3. Use `fse run --job JOB` for an authorized local native job. For a configured worker use `fse submit --job JOB --profile PROFILE` followed by the project's worker. Reuse the job ID to reconcile a pending receipt. Read the frozen execution kind and stage before scheduling work.
4. Read `fse status --job JOB --result` or MCP `job_result`. Check each gate's source and unit. Use the stored callback analysis when configured. Use `fse analyze --job JOB --file -` for additional interpretation, binding both input and result digests. Use `fse archive verify --job JOB` to verify source evidence or restore it into a new directory.
5. Stop when the task meets its gate or exhausts its budget. A revised candidate or hypothesis gets a new iteration. Changes to the frozen task contract require a new task.

## Handoff

Report the task, iteration, job ID, native evidence, and outcome. Use `$fse-search` when the result calls for a bounded parameter comparison or `$fse-release` when the candidate has release evidence.
