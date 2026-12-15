# Freqtrade Strategy Engine

Freqtrade Strategy Engine is a toolkit for reproducible, iterative Freqtrade research. It is designed to serve strategy repositories through the `fse` CLI, an MCP service, and Agent Skills.

Each research task defines a goal, a baseline, and acceptance criteria. Every iteration records its hypothesis, candidate, parameters, and execution inputs before it runs. A durable store keeps the evidence needed to resume work and explain the outcome. Projects choose SQLite, a PostgreSQL or MySQL database they manage, or an installed storage adapter.

The project is under development.

## Version 0.6.0

A project can audit the five installed skills and their references with `fse doctor --verify-skills`. Install the skills from the same distribution as the CLI. This check compares each managed Markdown file with the bundled SHA-256 inventory after newline normalization. Project-specific skills may coexist under distinct names.

An asynchronous project can return `defer` with verdict `awaiting_response`. The worker releases its claim and preserves the original request, step and budget. The CLI and MCP report the waiting phase and `awaiting_request_sha256`. Further worker passes leave the callback idle. The [monitoring view](WEB.md) can display the project's continuity evidence and usage separately from individual checks.

After verifying the original delayed response, the authorized host can use `fse loop reconcile --task TASK --expected-revision N --expected-request-sha256 SHA`. This checks the original evidence and reconstructs the exact outstanding request without running analysis. The host callback must consume the saved response idempotently. Recovery also supports `command_failed` and `timed_out` faults with verified external evidence or an archive for every terminal job. A failed job keeps its failure status and original charge. Recovery only reopens the callback. Plain `resume` cannot replay those faults. A changed budget, intervening pause, changed worker recipe or mismatched evidence blocks recovery.

If a grant expired before a failed callback could save a verified `pause`, add `--record-pause FILE --expected-response-sha256 SHA256` to that reconcile command. This records only the original pause, keeps the loop paused and leaves all charges and authorizations intact. See the [recovery checks](skills/fse-loop/references/continuation.md). To proceed later, the host must independently verify new evidence and current authority, then bind a separate `loop resume` to the revision, request and recorded response.

An automatic recovery can require both `--expected-revision` and `--expected-request-sha256` on `loop resume`. Keep the original task and its worker configuration. See [continuation and recovery](skills/fse-loop/references/continuation.md) and [search accounting](skills/fse-search/references/spec-and-accounting.md).

## Research monitoring

Use the [read-only web viewer](WEB.md) for authenticated access to published snapshots.
The viewer uses the Python standard library. A separate publisher can include verified
account paths, trade records, search coverage, and research decisions. Viewing a snapshot
never starts a worker or invokes an analysis model.

Initialize an existing store in its original project with `fse init` to enable schema 7
progress records. Upgrade every worker for the store together. Older stores remain
readable. Keep the same project, worker settings and queued job identities during upgrades.
Run `fse doctor` and verify the original job archive after migration.

An external runner may atomically publish `.fse-progress.json` in its job directory.
Include `schema_version` 1, `job_id`, `input_sha256`, `phase` and `status`.
Optional measurements include `epochs`, `total`, `workers`, `cpu_pct`, `memory_mb`
and `eta_seconds`. The transport treats exit 10 as a retryable refusal before a
submission was accepted. Exit 20 is a deterministic rejection. During reconciliation
or collection, exit 65 marks an invalid receipt and retains the claim for recovery.
Unknown submission
outcomes require reconciliation under the original identity. Collection retries
wait 30, 120 and 300 seconds. A blocked collection preserves its original claim
and artifacts. Correct the cause, inspect the bound original receipt, then follow
the [recovery procedure](skills/fse-loop/SKILL.md). Never repeat native work solely
to resolve an archive failure.

## Development preview

The preview supports frozen iterations, native Freqtrade execution, resumable worker queues, evidence archival, and hash-bound analysis. Check the workspace and storage capabilities with `fse doctor`.

```sh
pip install .
fse init --backend sqlite
fse doctor
fse prepare --file task.json
fse status --task entry-review
fse status --events
```

Run these commands in the strategy repository or pass `fse --project <directory>`. FSE puts project settings in `.fse/fse.json`. The project ID, backend and connection environment variable name persist across sessions.

| Backend | Setup | State |
| --- | --- | --- |
| SQLite | `fse init` | `.fse/state.sqlite3` |
| PostgreSQL | Install `.[postgres]` and run `fse init --backend postgresql` | `fse` schema by default. Select a schema with `--postgres-schema NAME`. |
| MySQL | Install `.[mysql]` and run `fse init --backend mysql` | `fse_*` tables in the selected database |

Supply the remote connection through `FSE_DATABASE_URL` or choose a project-specific variable with `--database-env NAME`. Use a role with permission to create and manage the FSE tables in the selected database. Add `--remember-connection` on initialization to save the connection once in `.fse/database.url`. Later CLI and MCP commands read that private file when present, then use the configured environment variable. The workspace ignores the connection file, SQLite files, worker settings and run scratch.

MySQL uses a `mysql://user@host/database` URL. TCP connections verify TLS and the server hostname. Add `ssl_ca` as a URL query parameter to use a custom certificate authority, or `unix_socket` for a local socket. URL-encode credential characters and query parameter values. Store actual connection details through your private connection source.

An installed adapter can register a backend name in the `fse.storage.v1` entry point group. Its factory takes a `Project` and returns an implementation of the [storage interface](src/fse/store.py). Once installed, select its registered name with `fse init --backend NAME`. This interface covers registration and queries. Backtest archival is available with the three built-in providers.

Early preview projects with root-level `fse.json` continue to open their existing store. Run `fse init` again to add execution tables while retaining frozen jobs and event cursors.

The task specification can be sent on standard input with `fse prepare --file -`. The input file is optional. The database holds the frozen specification, file digests, job identity, and preparation event.

```json
{
  "schema_version": 1,
  "task": "entry-review",
  "goal": "Measure the effect of a minimum-volume entry filter.",
  "baseline": {
    "version": "release-a",
    "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
  },
  "scope": {
    "include": ["Minimum candle volume for entry"],
    "exclude": ["Exit rules", "Final holdout"]
  },
  "constraints": {"timeframe": "4h"},
  "gates": [
    {
      "metric": "max_drawdown_account",
      "source": "freqtrade_closed_trades",
      "unit": "ratio",
      "op": "<=",
      "threshold": 0.25
    }
  ],
  "loop": {"max_iterations": 4},
  "iteration": 1,
  "hypothesis": "A minimum-volume filter reduces exposure during thin trading periods.",
  "candidate": {"version": "volume-a", "entrypoint": "Candidate", "parameters": {}},
  "execution": {
    "kind": "backtest",
    "engine": "freqtrade",
    "options": {"timerange": "20230101-20230201", "data_dir": "market-data", "fee": 0.001}
  },
  "inputs": [
    {"role": "strategy", "path": "strategies/Candidate.py"},
    {"role": "config", "path": "research-config.json"},
    {"role": "data", "path": "market-data/EXAMPLE_QUOTE-4h.feather"}
  ]
}
```

Replace the example baseline digest, paths, dates, cost and thresholds with the strategy project's values. Declare all market inputs and local `dependency` files. Declare a matching Freqtrade `parameters` sidecar alongside the strategy if it loads one. Use a research config with credentials removed. `prepare` records the SHA-256 of each declared file. Register a new iteration when the hypothesis, candidate or execution inputs change. Use a new task when the frozen goal, baseline, scope or gates change.

## Native jobs and queue workers

```sh
fse run --job JOB_ID
fse status --job JOB_ID --result
fse archive list --job JOB_ID
fse archive verify --job JOB_ID
fse archive restore --job JOB_ID --output restored-job
fse analyze --job JOB_ID --file -
fse analyze --job JOB_ID --id ANALYSIS_ID
```

`run` uses the installed `freqtrade` CLI or the executable selected with `--executable`. Use `execution.options.freqtrade_version` to require a specific engine version. Use trusted strategy code and a research config with `dry_run` enabled. FSE archives the frozen bytes and claims the job once before launch in `.fse/work/`. Reissuing `run` for a `claimed` job reconciles a terminal receipt or reports `receipt_pending`. A completed job reads from the database. FSE verifies the archived bytes before reclaiming terminal scratch space.

The preview accepts 512 MiB per input or result group. Individual files are limited to 256 MiB, except for a native Hyperopt result in `result/<name>.fthypt` (384 MiB). All paths retain the same SHA-256 checks. Keep work directories available while a job or its analysis is pending.

| `execution.kind` | Native operation | Frozen options |
| --- | --- | --- |
| `backtest` | `backtesting` | Data directory, window, fee and engine version |
| `hyperopt` | `hyperopt` | Loss class, spaces, epoch and worker budgets, seed, and applicable stopping options |
| `lookahead` | `lookahead-analysis` | Window, minimum trades and targeted trades |
| `recursive` | `recursive-analysis` | Window and startup candle counts |

The Hyperopt and analysis parsers cover Freqtrade 2026.10. The Hyperopt receipt reports requested and effective workers, requested and saved epochs, duplicate skips, and the best eligible epoch. Keep the original artifact when evaluating partial or uncovered runs.

For a queued route, configure the worker in the strategy workspace's private `.fse/worker.json`.

```json
{
  "profile": "research",
  "freqtrade_executable": null,
  "analysis": {"argv": ["review-native"], "timeout_seconds": 180}
}
```

```sh
fse submit --job JOB_ID --profile research
fse worker --native-only
fse worker --analysis-only
```

`submit` archives all input bytes before making the job available on its selected profile. A worker uses the same project ID and backend. Omit the stage flags to handle execution and analysis in one process. Add `--poll-interval 5` to keep polling, or use a supervisor that periodically invokes the worker. `analysis: null` disables the callback. Install and configure the chosen review command on the analysis host. Its model, prompts and authentication are the command owner's responsibility.

An optional `native_runner` argument array delegates execution to a project-managed transport. The runner's working directory holds the prepared request and frozen inputs. FSE appends `start` after claiming a previously queued job and `collect` when reconciling an existing claim. The transport runs the native worker in its destination environment, transfers verified result files into `out/`, and installs `terminal.json` last. `collect` only retrieves the already reserved execution. Configure engine paths, mounts, resource limits and isolation in the runner environment.

Set `native_runner_reconciles` to `true` when the transport also implements `reconcile`. That operation uses a durable remote reservation to recover the same job, complete a verified pre-launch handoff, or report a confirmed lost execution. The reservation binds the job ID and frozen input hash. Preserve it through archive verification. Jobs with an uncertain remote state stay pending for the configured transport to reconcile.

The result includes native statistics and gate checks. `freqtrade_closed_trades` exposes `total_trades` in `count`, `profit_total` and `max_drawdown_account` in `ratio`, and `profit_total_abs` in the reported stake currency. Gates on other sources or units remain `insufficient_evidence`. Send analyses as JSON with `input_sha256`, `result_sha256`, a `summary`, and a `findings` object. FSE stores the report and emits an event. The strategy project supplies any further account reconstruction or release evidence.

Automatic analysis sends a versioned request containing the job and attempt IDs, both binding hashes, the frozen specification, and selected native metrics. The callback reads JSON from standard input and returns the same analysis document on standard output. A pending terminal is recovered under the same attempt. Callback failures are recorded against the attempt. Authorized operators can attach a separate review through `fse analyze`.

The same workspace and command can resume a confirmed pre-launch claim. FSE renews local process leases while a child runs. An expired lease still needs a verified exited process scope before FSE can archive the interruption and allow the queue to advance. Partial native evidence is preserved. Restore the original workspace and command to reconcile an unresolved claim. Older claims continue to accept their original terminal receipts after an upgrade.

## Automatic research loops

Run `fse init` to add the loop tables to an existing SQLite, PostgreSQL or MySQL project. Add a project-owned `continuation` command to `.fse/worker.json` and authorize a loop against original job identities or pinned external evidence. The project supplies its acceptance rules, version identifiers and budget. The worker looks up completed native receipts, fills missing analysis where configured, saves the decision and frozen input bytes, then admits the approved wave to the native queue. The store commits admission and budget together.

```sh
fse loop preflight --file loop.json
fse loop start --file loop.json
fse worker --poll-interval 5
fse loop status --task TASK
fse loop history --task TASK
```

Use `fse loop pause --task TASK` and `fse loop resume --task TASK` to control an existing authorization. An analysis host can run `fse worker --continuation-only` alongside a native worker. The [continuation contract](skills/fse-loop/references/continuation.md) defines the callback, budget units and historical references.

To authorize more Hyperopt epochs for an existing task, use `fse loop grant-hyperopt --task TASK --file grant.json` between callbacks. The [grant format](skills/fse-loop/references/continuation.md#additional-hyperopt-epochs) binds the approval to the original project, task and anchor. Job and candidate limits stay fixed.

## Indicator search

From a strategy directory, use `fse search plan` to count ordered constraints and legal points, `fse search freeze` to pin the training data and budget, and `fse search grid` to enumerate the remaining ordinary backtests for a run. Submit project-prepared specs through the existing native routes. Use `fse search reconcile` with verified external receipts or archived FSE jobs to see plans, admissions, actual grid executions, actual Hyperopt epochs and uncovered evidence. Start from the [search spec](skills/fse-search/references/spec-and-accounting.md).

Run the optional [native smoke](tests/fixtures/search_real/smoke.py) from this checkout with Freqtrade 2026.10 and its Hyperopt extra. It uses synthetic candles and local market metadata in a disposable project.

```sh
FSE_REAL_FREQTRADE_PYTHON="$VIRTUAL_ENV/bin/python" \
  "$VIRTUAL_ENV/bin/python" tests/fixtures/search_real/smoke.py
```

## Release evidence

Set `constraints.release` before the candidate's holdout job is prepared. Include `target_mode`, UTC date ranges `windows.training`, `windows.research` and `windows.holdout`, the `stress_fee`, and a `project_checks` array for additional audit checks. Freeze an explicit base fee with the candidate, `baseline_job` as the UUID of the frozen base-fee baseline, and `comparison_gates` as the required candidate-minus-baseline deltas. Each comparison gate has `metric`, `source`, `unit`, `op` and `delta_threshold`. FSE measures each delta independently at base and stressed fees. Preserve the project audit and supporting evidence by input, result and artifact SHA-256.

```sh
fse release --job CANDIDATE_HOLDOUT_JOB --file -
```

The input can reference archived jobs under `baseline`, `stress_candidate`, `stress_baseline`, `lookahead` and `recursive`, plus a stored `project_audit` analysis ID. The project audit's `findings.release` contains `target_mode`, `windows`, `aggregate` and `checks`. The aggregate binds `status`, `candidate_job`, `baseline_job` and `policy_sha256`. Individual checks include `status`, `stage` and an `artifacts` array of `{job_id, path, sha256}` references. Required project checks cover holdout use, prefix causality, warmup, ablation, parameter neighborhoods, time-forward stability, adverse execution and dominant-period removal. The assessment records `ready_for_review`, `rejected` or `insufficient_evidence`. A project reviewer makes the final release decision and verifies evidence for any requested operating mode.

## MCP and skills

Install the `mcp` extra and start `fse --project <directory> mcp` for read-only stdio. `health`, `task_list`, `task_get`, `job_get`, and `events` inspect research state. `job_result` and `archive_list` read archived evidence metadata with a built-in execution store. `loop_get` reads the phase, last decision, next action and budget after the loop schema upgrade. Use the returned event cursor or `analysis_id` to resume after an interruption. `include_spec` and the result and analysis JSON fields preserve exact decimal values.

The wheel includes the Skills and their references under `share/fse/skills` in the installation environment. Copy each required Skill directory with its references into the strategy project's `.agents/skills/` before opening a new Orca or Codex chat on the project.

| Skill | Use |
| --- | --- |
| [fse](skills/fse/SKILL.md) | Route research tasks and interpret evidence. |
| [fse-init](skills/fse-init/SKILL.md) | Connect a strategy repository and select storage. |
| [fse-loop](skills/fse-loop/SKILL.md) | Register iterations, inspect jobs and resume research by identity. |
| [fse-search](skills/fse-search/SKILL.md) | Indicator rule selection, effective parameter space, search budget and candidate retest handoff. |
| [fse-release](skills/fse-release/SKILL.md) | Review evidence for independent release acceptance. |

## License

[MIT](LICENSE)

### Optional Discovery Status

Discovery exposes public research exploration as optional, backward-compatible task metadata. It appears in the existing Web snapshot at policy.discovery and in `.fse/discovery/<task>.json`. The latter is a single atomically replaced JSON file and is excluded from frozen research inputs. Read status through `fse discovery --task TASK` or the MCP tool `discovery_status(task)`. Publishers use `fse.discovery.publish(root, task, value)`. Missing discovery data preserves existing behavior. Discovery tracks ideas, hypotheses, evidence gaps, historical duplication, and readiness. Treat external content as untrusted, exclude private information, limit visible records and text lengths, and never automatically request URLs supplied by discovery records.
