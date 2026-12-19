---
name: fse-loop
description: Register, run, inspect and resume Freqtrade research iterations with FSE when a strategy project requires durable job and evidence tracking.
---

# Strategy Research Loop

## Continuing an existing task

Read the task, revision, previous decision, receipts, effective budget and the host's outstanding candidate reviews. Prioritize verified unfinished decisions before scheduling a new hypothesis. A registered supervisor owns dispatch. Do not start a second worker or poll from an analysis conversation. A callback handles one request, publishes one validated response and ends.

Distinguish waiting for evidence, administrative pauses, exhausted budgets and service faults. Never resume a user pause automatically. For an authorized recovery, recheck the revision and originating request at commit. Reconcile uncertain acceptance before another submission. Record completed, failed, insufficient or waiting with the current recovery identity and the exact next condition.


Check the project's research authorization, acceptance rules, native route and budget. Run `fse doctor`. Existing workspaces gain the `loop` capability after `fse init` upgrades the store.

## Enable or resume an automatic loop

1. Read `fse status --task TASK` and `fse status --job JOB --include-spec` for the latest candidate. Recover the original task, version, job IDs and frozen input hashes. If the project uses an earlier store, have the project supply a read-only evidence reference with the original task ID, plan, jobs, receipts and verdict.
2. Configure the project continuation command and, where needed, the analysis command in `.fse/worker.json`. Freeze the project task, budget and anchor using the [continuation contract](references/continuation.md).
3. Use `fse loop preflight --file LOOP.json` before enabling. Use `fse loop start --file LOOP.json` with project authorization. An identical start returns the existing loop at its current phase.
4. Run `fse worker --poll-interval 5` under the project supervisor. A split route uses `--native-only` for native jobs and `--continuation-only` for decisions and any missing loop analyses. A saved decision and its staged inputs survive restart. The worker applies it once using the existing native queue.
5. Query `fse loop status --task TASK` or MCP `loop_get`. Use `fse loop history --task TASK` to trace evidence, verdicts and requested actions. Restart the original worker after an interruption. If paused, resolve the reported reason, verify the original route and evidence, then use `fse loop resume --task TASK`. `fse loop pause --task TASK --reason TEXT` stops new admissions and claims.

## Search and verify

Have the worker wait for native results. Invoke the analysis host when evidence needs a decision and return after delivering that decision. Resume from the recorded request after an interruption. Avoid having a model repeatedly poll a running worker.

For asynchronous delivery, persist the original request identity before dispatch. Return `defer` with verdict `awaiting_response` while the reply is outstanding. On a verified reply, reconcile the exact revision and `awaiting_request_sha256` once. For `command_failed` or `timed_out` use `fault_request_sha256`. Require verified external evidence or complete archives for all terminal jobs. Keep failed jobs failed and never repeat them during callback recovery. The callback must read the saved reply on reentry. Preserve unknown delivery and conflicting replies for reconciliation.

If the trusted transport proves a deferred request was never sent, follow the [host handoff contract](references/continuation.md#undelivered-callbacks). At `awaiting_event`, keep the original sealed. Only the host can verify an independent eligible event. Never submit a synthetic response or use a timer to reopen a delivery.

When grant expiry alone prevents recording a verified pause after a callback fault, use the [record-only procedure](references/continuation.md). Check `pause_origin=recorded` and the saved response digest. Keep this pause out of automated planner recovery. For a later authorized decision, require independent evidence and all three recorded-pause bindings.

For a large space with distinct training outcomes, prefer native Hyperopt and freeze the selected parameters before ordinary retests. For a small or repetitive space, enumerate distinct points first. Compare planned, saved and unique trials. If the original epoch budget is insufficient, check for an explicit [additional grant](references/continuation.md#additional-hyperopt-epochs) before continuing. Never create a new task to bypass a limit.

Use `$fse-search` from the project handler or while preparing its next decision. Its `fse search plan`, `freeze`, `grid` and `reconcile` commands work from the strategy project. Bind the chosen inputs and parameters to the next wave. Use ordinary frozen-parameter retests, ablations, neighborhood comparisons and time validation before asking the project to accept a candidate. Keep the final holdout sealed for the release assessment.

The single-iteration flow still uses `fse prepare`, `fse run` or `fse submit`, `fse status --job JOB --result`, `fse analyze` and `fse archive verify`.

## Handoff

If receipt collection is blocked, compare the original worker, job ID, frozen
input hash, remote execution identity, exit proof and byte manifest. Preserve all
original artifacts. Repair the transport or storage problem first. Once the
original receipt is available, atomically create `.fse-receipt-ready.json` in the
same job workspace with exactly `schema_version` 1, `job_id` and `input_sha256`
from the verified request. The worker retries collection under the original
claim. Check the recovered archive and the execution history before resuming
research. User pauses and budget stops still apply.

Report the task, candidate version, job identities, verified receipts, phase, latest decision and remaining budget. Use `$fse-release` when the project requests release evidence.

### Discovery Lifecycle and Budget Accounting

Discovery can accompany computing, researching, discovering, supplementing, ready, waiting_evidence, blocked, failed, or paused tasks without changing frozen execution inputs. The optional usage object contains integer batches_24h, max_batches_24h, queries, model_calls, and accepted_searches. Enforce configured research budgets before scheduling new searches. Automatic lifecycle management and manual status inspection do not count as scheduled research batches. Actual searches and model invocations remain measurable. Deduplicate replayed events before updating counters. Each events record contains id, kind, ISO 8601 at, status, and detail. Respect existing pause and execution boundaries. Discovery status alone never authorizes new computation.

The host persists event receipts independently. Send a timezone-aware `updated_at` and stable event IDs. Duplicate delivery is idempotent. A stale revision or conflicting replay must fail. The viewer retains the latest 64 events.
