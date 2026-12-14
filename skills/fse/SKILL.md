---
name: fse
description: Use Freqtrade Strategy Engine to set up research, freeze and run native iterations, and recover stored results.
---

# Freqtrade Strategy Engine

Read the host instructions first. Resolve the active task, authoritative policy, comparison baseline and current phase. A parent provides attribution and provenance. Require a matching frozen reference for economic decisions. If the requested task exists, inspect it before considering initialization. Respect the project's designated supervisor and delivery channel.

## Dispatch contract

Return the task, phase, status, evidence references, missing prerequisites and next owner. Use completed, failed, insufficient evidence or waiting as the handoff status. Read only the next skill and the references required for that phase. Status and archive reads use MCP or CLI. Mutating CLI operations require the project's authorization and a verified worker identity.

On restart compare the loaded skills with the project deployment using `fse doctor --verify-skills`. Recover existing jobs before proposing a new one. A policy conflict blocks a new submission. Emit a bounded diagnostic with the conflicting fields.


Use the strategy project's research policy to define each task. Use FSE CLI for workspace setup, freezing, job execution, archival and analysis writes. Use MCP to read existing state and evidence.

## Route the request

- Use `$fse-init` for a new workspace or research task.
- Use `$fse-loop` for strategy iteration and recovery.
- Use `$fse-search` for indicator-rule search from baseline trades, effective parameter-space calculation and parameter optimization.
- Use `$fse-release` to assess a candidate for a specific release or operating mode.
- Use the CLI and MCP below for setup and status.

Check the applicable project policy before starting a phase that needs new execution or data access.

## Supported interface

```text
fse [--project DIR] init [--backend NAME] [--name NAME]
fse [--project DIR] doctor
fse [--project DIR] prepare --file FILE
fse [--project DIR] prepare --file -
fse [--project DIR] status [--task TASK]
fse [--project DIR] run --job JOB
fse [--project DIR] submit --job JOB --profile PROFILE
fse [--project DIR] worker [--native-only | --analysis-only]
fse [--project DIR] loop preflight --file FILE
fse [--project DIR] loop status --task TASK
fse [--project DIR] search --help
fse [--project DIR] status --job JOB --result
fse [--project DIR] archive verify --job JOB
fse [--project DIR] analyze --job JOB --file -
fse [--project DIR] release --job JOB --file -
fse [--project DIR] mcp
```

Initialization stores project settings in `.fse/fse.json`. SQLite writes `.fse/state.sqlite3`. Remote and installed backends use the connection source recorded at setup. Use `$fse-init` for first-time setup and `fse doctor` to verify the saved connection.

Use `health`, `task_list`, `task_get`, `job_get`, and `events` for MCP status and recovery. When the store supports execution, use `job_result` for archived results and analysis and `archive_list` for artifact identities. A `prepared` job confirms registration. Use the terminal receipt and archive for evidence of execution.

## Phase handoff

At each phase boundary, state the FSE task identity when available, the baseline and candidate identities, the artifacts and evidence actually produced, the current conclusion and open gaps, and the recommended next skill. Separate completed work from proposed or unrun work. Keep the handoff factual and do not embed a canned prompt.

### Optional Discovery Interface

Use `fse discovery --task TASK` for read-only discovery inspection. The corresponding MCP operation is `discovery_status(task)`. Producers publish through `fse.discovery.publish(root, task, value)`, updating `.fse/discovery/<task>.json` atomically. Discovery remains outside frozen inputs and must not change task execution semantics. Automatic status management and human-triggered inspection do not consume scheduled discovery batch quotas. Actual search queries and model calls must still be accounted for. Treat discovery as advisory research metadata. Preserve backward compatibility when records or individual fields are missing. Reject unsafe task paths, protect sensitive information, bound displayed content, and never follow externally supplied URLs automatically.
