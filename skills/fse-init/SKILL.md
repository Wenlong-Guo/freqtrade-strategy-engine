---
name: fse-init
description: Initialize a Freqtrade Strategy Engine workspace and prepare its first research task with the supported FSE CLI.
---

# Initialize an FSE Workspace

## Preconditions

Use only for a genuinely new workspace or task. Resolve the target project and storage identity, then check for an existing task. An existing or interrupted task belongs to `$fse-loop`. Preserve its backend and worker identity. Never create a second supervisor to recover work. Use `fse doctor --verify-skills` after installing matching project skills.

Return readiness, evidence and next owner. Missing setup evidence is insufficient. An existing live job is waiting. On failure retain the original project and report the failed check.


Use this skill when a strategy project needs its FSE workspace initialized or its first research task prepared. Use the strategy project's rules to define the task and its reproducible inputs.

## Initialize

1. Identify the intended project root and reuse its existing FSE workspace if present.
2. Reuse the backend in `.fse/fse.json` when present. For new workspaces, use SQLite for local storage or choose the project's PostgreSQL, MySQL, or installed backend. Supply a remote connection through the configured environment variable, which defaults to `FSE_DATABASE_URL`.
3. Run the initializer and name the project if needed.

   ```text
   fse [--project DIR] init [--backend NAME] [--name NAME]
   ```

   FSE saves the backend and the connection variable name in `.fse/fse.json`. Use `--postgres-schema NAME` to select a PostgreSQL namespace and `--database-env NAME` to select a connection variable. Use `--remember-connection` with the remote connection already available to save it privately in `.fse/database.url` for future sessions. SQLite uses `.fse/state.sqlite3`. Keep credentials in the private connection source.
4. Run `fse [--project DIR] doctor` and report its actual result. Resolve setup errors before preparing a task.
5. For queued execution, configure the approved profile and analysis command in private `.fse/worker.json`. Confirm the worker has the same project ID and database.

## Prepare the first task

Capture the user's goal, baseline version and hash, included and excluded work, constraints, acceptance gates, and iteration budget. For the first iteration, add its hypothesis, candidate, parameters, execution options, and file references. Use the project's approved thresholds, windows and budgets. Keep strategy-specific rules in that project.

Prepare the task from a supplied file or standard input.

```text
fse [--project DIR] prepare --file FILE
fse [--project DIR] prepare --file -
```

Use the task format documented by the installed FSE version. Verify the returned task and job identity with `fse status --task TASK` or MCP `task_get`.

## Handoff

Report the task and job identity, baseline, acceptance gates, and unresolved decisions. Use `$fse-loop` for iteration or `$fse-search` for parameter comparison.

### Optional Discovery Initialization

Discovery initialization is optional. Existing projects and tasks must work without .fse/discovery/ or policy.discovery. When enabled, publish schema version 1 through `fse.discovery.publish(root, task, value)` using one atomic replacement of `.fse/discovery/<task>.json`. Initialize available counters to zero, provide ISO 8601 timestamps, and use null when no next check is scheduled. Fields may be omitted when unavailable. Validate task identifiers against path traversal and reject unsafe destinations. Keep discovery outside frozen configuration, hashes, and reproducibility inputs. Avoid private project names, credentials, and proprietary rules. Read-only inspection uses `fse discovery --task TASK`. Initialization must not initiate research.
