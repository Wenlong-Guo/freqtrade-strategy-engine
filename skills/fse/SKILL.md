---
name: fse
description: Use Freqtrade Strategy Engine to set up research, freeze and run native iterations, and recover stored results.
---

# Freqtrade Strategy Engine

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
