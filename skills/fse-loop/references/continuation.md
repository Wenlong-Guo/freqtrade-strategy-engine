# Automatic continuation contract

## Enable the worker

Upgrade a built-in FSE store with `fse init` in the strategy workspace. The migration preserves existing job IDs, archive hashes and event cursors. Keep the workspace and profile that own any native claim. A split route runs the native worker on the execution host and the continuation worker beside the project decision program.

Configure the project command in the private `.fse/worker.json`.

```json
{
  "profile": "research",
  "freqtrade_executable": null,
  "analysis": null,
  "continuation": {
    "argv": ["python3", "automation/research_decision.py"],
    "timeout_seconds": 180,
    "require_analysis": false
  }
}
```

Set `analysis` to the existing configured callback if each completed native job requires a separate analysis. `require_analysis` defaults to true. A continuation can also read a manual analysis bound to the job and result hashes. Callbacks run with a restricted environment. Their authentication, configuration and any model prompts belong to the project. The continuation runs with the strategy workspace as its working directory and resolves relative executable paths there. It reads JSON on standard input and writes a single JSON object to standard output. Its request SHA-256 is stable across retries of that decision. Keep external effects idempotent and let FSE submit the native work.

## Authorize a frozen start

For an existing FSE task, bind the most recent jobs for the current candidate in their original iteration order.

```json
{
  "schema_version": 1,
  "task": "entry-review",
  "version": "volume-a",
  "budget": {"jobs": 8, "hyperopt_epochs": 0, "new_candidates": 2},
  "jobs": [
    {"job_id": "<original job UUID>", "input_sha256": "<original frozen spec SHA-256>"}
  ]
}
```

An optional `analysis_id` selects a particular verified analysis. A prepared starting job is queued and charged to the authorization. A job that has already entered its route or completed is prior work. FSE uses the original binding to recover a local claim or let the assigned worker reconcile a queued claim.

For a historical store, replace the top-level `jobs` with `external` and add a local FSE `contract`, `candidate` and `hypothesis`. The contract is the task part of a prepare spec, from `schema_version` through `loop`. Use the same `task` in the contract and the same `version` in the candidate and source. A local task identifier can map to an opaque historical task ID.

| External field | Required contents |
| --- | --- |
| `provider` | Project-chosen historical source name |
| `task_id`, `version` | Original task identity and version |
| `plan` | Reference to the original frozen plan |
| `jobs` | One entry per known terminal job with `job_id`, `input_sha256`, `receipt`, `result`, and `analysis` |
| `verdict` | Original `status` and its `reference` |

Each file reference has a project-relative `path` and the SHA-256 of the original bytes. `result`, `analysis`, and the verdict reference carry JSON metadata. Use `null` for a missing analysis or verdict reference. The project adapter reads its historical source through its read-only interface and verifies the native schema and cross-record bindings before exposing those references. FSE rehashes the bytes and checks the common identities. An already completed first pass retains its original job IDs. Use `fse loop preflight --external SOURCE.json` to verify its references from an uninitialized directory. Leave pending external jobs with the original reconciler until it has sealed their receipts.

```sh
fse loop preflight --file loop.json
fse loop start --file loop.json
fse worker --poll-interval 5
fse loop status --task entry-review
fse loop history --task entry-review
```

The project sets three limits for new work. `jobs` counts admission of native jobs. `hyperopt_epochs` counts admitted epoch capacity. `new_candidates` counts distinct versions proposed by the handler after the start. Controls keep the current version. The immutable task's `loop.max_iterations` also limits the number of registered native iterations. Each native job occupies one iteration. Budget is reserved on admission even if a run subsequently fails or stops early. Check actual work in its receipts.

## Decide and admit work

A version 1 request contains the task, step, candidate, hypothesis, frozen task contract, remaining budget, current verified native results and analyses, prior job references, and the previous decision. A historical start carries the original source and verdict. The project can inspect evidence further using the corresponding read-only status and archive commands.

Return `schema_version` 1, the exact `request_sha256`, a project `verdict`, an `action` and a `reason`.

| Action | Additional fields | Effect |
| --- | --- | --- |
| `controls` | `jobs` | Run further checks for the current candidate version and hypothesis |
| `next` | `candidate`, `hypothesis`, `jobs` | Archive the current decision and advance to a new version and hypothesis |
| `complete` | | Record project acceptance and close the loop |
| `pause` | | Save the reason and wait for an operator to resume |
| `defer` | | Require verdict `awaiting_response` and wait for the host to verify a delayed reply |

Each `jobs` entry contains a native `execution` object and `inputs` list in the same format as `fse prepare`. It may include `parameters` for a fixed-parameter control with its matching Freqtrade sidecar. References may include the `search` binding used by `$fse-search`. FSE assigns the next ordered iteration, verifies the files and saves each prepared job and its input bytes together with the decision. A later worker pass admits the whole wave and debits its budget in one transaction. Two workers reading the same phase can commit it once. Each native job uses the normal queue and receipt recovery.

`loop status` shows the current phase, last verdict, pending job identities, next action, pause reason and remaining budget. Use `fse loop pause --task TASK --reason TEXT` to stop new claims and admissions. In-flight native claims keep their identity and may finish. Fix a reported failure and run `fse loop resume --task TASK` with the original configuration. A completed or budget-exhausted authorization remains in history. Attach any missing verified analysis through `fse analyze` before resuming a loop that requires analysis.

## Additional Hyperopt epochs

Use `fse loop grant-hyperopt --task TASK --file grant.json` for an explicitly approved increase. Obtain the original `anchor_sha256` from `fse loop status` and the project ID from the initialized project. Apply the grant between callbacks, before the next request is frozen. A pending request must settle first. A grant does not change an existing job or create a new job.

The JSON object requires `schema_version` (1), `project_id`, `task`, `anchor_sha256`, `idempotency_key`, `hyperopt_epochs` (positive integer increment), `expires_at` (UTC Unix seconds, up to 366 days ahead) and `evidence`. The evidence object contains a project-relative `path` and the lowercase `sha256` of the original approval file. That file contains the same first seven fields and may include a nonempty `justification`. Archive the original bytes. The project controls who can issue approvals. FSE checks integrity and scope, and does not authenticate an approver.

Retry with the same key and identical bytes. Conflicting reuse fails. The original budget and spending stay separate from the `grants` ledger. In `loop status`, `budget_remaining` tracks the original budget, `granted_budget_remaining` tracks the unexpired supplement, and `authorized_budget_remaining` shows the combined balance. The callback receives that combined balance in `budget_remaining`. FSE checks coverage again when admitting a wave. Expiry leaves previously admitted work and its receipts intact.

For `budget_exhausted`, pass `--resume` only when the approved increase covers the shortfall and all other limits still fit. An operator pause remains in effect until an explicit `loop resume`.

## Undelivered callbacks

Ordinary reconciliation reopens the original request. For a deferred callback that the transport conclusively proves was never sent, a trusted host may use `fse.loop.handoff_undelivered(store, task, settings, stage=..., expected_revision=..., expected_request_sha256=..., guard=...)`. No CLI or MCP write operation exposes this interface. A missing reply, timeout or new destination establishes neither non-delivery nor eligibility.

1. Read the current revision and deferred request digest. At `stage="seal"` retain the original bytes and transport proof. The store enters `awaiting_event` with `retired_request_sha256` and no active request. A user pause overrides this wait. Resuming the operator pause restores only the wait.
2. Use a fresh revision with the same original digest for `stage="activate"`. Require the same proof and authority, an independent eligible event and a compatible receiver. Activation saves the successor before dispatch. Its optional `callback_origin` binds the retired request digest, proof digest and event digest to the same step. Include that object when checking the new request digest. Resolve the event against the protected host record. Never treat the digest as authorization.

The host supplies a context manager factory `guard(stage, revision, canonical_request_bytes)`. Before yielding, authenticate the original immutable transport record and the current authority. Durably fence the original sender and reject attempts, consumption, outstanding work, late replies and conflicting evidence. Keep transport exclusion through the conditional store write. Use a separate transport lock that does not block the store transaction. The guard must raise on uncertainty. Never implement it by relaying untrusted JSON.

Yield exactly `stage`, `project_id`, `task`, `step`, `revision`, `request_sha256`, `status="verified_no_send"`, `proof_sha256` and `authorization_sha256`. On activation also yield `event_sha256`. These identify verified records kept by the host. FSE verifies the bindings, original evidence and revision. It cannot verify host transport logs. Keep the original sender fenced across restarts and rollback. Recheck conflicts at actual dispatch. Reject older writers until compatibility is proved. If acknowledgement is lost, read the store and transport journal before acting. Neither transition dispatches work, records a decision, advances the step or grants budget.

## Conditional recovery

Persist a dispatch intent keyed by the original request hash before contacting an asynchronous handler. If the outcome is unknown, reconcile that intent with the original transport. Return `defer` only for verified external evidence or a verified terminal receipt for every job. Both `completed` and `failed` are terminal. A failure receipt documents the failure and cannot substitute for a successful result. The worker releases its claim, keeps the request active in phase `awaiting_response`, and skips the callback until reconciliation. This records no verdict, advances no step and spends no budget. An operator pause still takes precedence. An explicit resume from that pause restores the wait.

After verifying one saved reply against the original identity, current authority and expiry, call `fse loop reconcile --task TASK --expected-revision REV --expected-request-sha256 SHA` with the same status snapshot's revision and `awaiting_request_sha256`. The project owns reply validation. FSE checks the worker recipe, current request and evidence before committing against the exact database revision. External files remain outside that transaction. Keep them immutable. The worker verifies saved requests again before invoking the callback. The callback must read the saved reply idempotently, including after a crash. Keep conflicting or absent replies pending. Upgrade all continuation workers before enabling deferral. Drain deferred requests with a compatible worker before downgrading. Older workers cannot honor an outstanding wait.

For a verified recoverable planner pause, pass both `--expected-revision REV` and `--expected-request-sha256 SHA` to `fse loop resume --task TASK`. Resolve them from the same loop status and decision. A mismatch requires another read and authorization check. Never remove the conditions to retry an automated recovery. A user pause overrides an automatic recovery. A paused job may still have a receipt in flight.

For a callback with `fault_code` equal to `command_failed` or `timed_out`, require the same terminal receipts or verified external evidence. Verify the late host response, the live grant, and its exact link to `fault_request_sha256`. Never use the previous decision's hash for this fault. Plain `resume` cannot replay these callbacks. The authorized host may request the same reconcile operation once. The store reconstructs the original request from verified archives without executing analysis or resubmitting jobs. A missing response, changed evidence, other fault, or operator pause requires separate review.

If the only difference is expired grant capacity and the original reply was a pure `pause`, the authorized host may add `--record-pause FILE --expected-response-sha256 HASH` to the same fault reconciliation command. First apply all project checks to the original reply, including identity, provenance and the authority to record it. Supply the exact standard five-field callback JSON as a file or `-` for stdin. Pin its bytes, including any final newline, from the verified result. A hash alone cannot authenticate a response.

FSE checks the revision, request digest, terminal receipts, worker settings and grant history. Only a decrease explained by whole groups of grants expiring together is eligible. A waiting callback, an operator pause, extra fields, a different action or any other request change blocks the write. One transaction saves the decision and its `recorded_response_sha256`, advances the step once and clears the request. No callback runs, jobs are never staged and balances stay unchanged. Confirm `state=paused`, `pause_origin=recorded`, `pause_kind=recorded_pause` and `resume_condition=verify_authorization` in status. Keep this checkpoint out of planner recovery. Any future work requires a separate authorization check.

After confirming that the original reply was consumed, the host must independently verify new qualifying evidence and current authority for the next step. If those checks pass, use `fse loop resume --task TASK --expected-revision REV --expected-request-sha256 REQUEST --expected-recorded-response-sha256 RESPONSE` from one fresh status snapshot. Use `decision.request_sha256` and `decision.recorded_response_sha256`. These hashes bind the checkpoint. Only the host can decide whether new evidence qualifies and authorization permits proceeding. FSE checks the last saved decision, recipe, original evidence and revision. A plain resume, planner recovery or intervening operator pause cannot satisfy this operation. A conflict requires a fresh review. The next step retains the original charges, expired balances and decision history.

Status separates original budget remaining, granted budget remaining and authorized budget remaining. The decision request carries the effective capacity at its creation. Before admission, the store rechecks the actual capacity and expiration. Reservation is distinct from verified execution. Recover the original job and preserve its charge on interrupted or partial runs.
