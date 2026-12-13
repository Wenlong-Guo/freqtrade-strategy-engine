# Search spec and accounting contract

`plan_search` accepts a JSON-compatible object with schema `fse-indicator-search/1`:

```json
{
  "schema": "fse-indicator-search/1",
  "slots": {"momentum": {"optional": true, "options": {
    "rsi": {"indicator": "rsi", "timeframe": "1h", "form": "lt",
      "domains": {"period": [7, 14], "threshold": [30, 40]}}
  }}},
  "connectives": ["AND"],
  "constraints": {"requires": [], "excludes": []},
  "folds": ["train-a"], "fold_windows": {"train-a": "20200101-20220101"},
  "seeds": [42], "coverage": "selected",
  "rationale": "Compare coarse momentum thresholds",
  "runs": [{"choices": {"momentum": "rsi"}, "combine": "AND",
    "fold": "train-a", "seed": 42, "epochs": 0, "rationale": "Four-point grid"}],
  "evidence": {"positive_examples": 4, "negative_examples": 3,
    "training_only": true, "input_hashes": {"strategy": "<64 lowercase hex>", "data": "<64 lowercase hex>"}},
  "validation": {"holdout_accessed": false}
}
```

Each slot contains named mutually exclusive options and an `optional` boolean. `requires` rows have `if` and `then` choice references; selecting the first requires selecting the second. `excludes` rows have `left` and `right` references and prohibit selecting both. An atom accepts `lt`, `le`, `gt`, `ge`, `cross_up`, `cross_down`, `sustained_lt`, `sustained_gt`, `interval`, or `outside`. Use `domains` for independent axes and `points` for explicitly registered correlated parameter tuples. Intervals carry two booleans in `endpoints` and enumerate only lower < upper pairs. Exact duplicate atoms and parameter tuples are deduplicated.

Run identity is derived from canonical structure identity plus fold and seed. A run cannot be budgeted twice. `epochs: 0` means the complete number of distinct legal parameter tuples is the planned ordinary grid. Positive `epochs` means Hyperopt epoch capacity and cannot exceed the legal point count. Alternatively, a run can provide `budget: {"ordinary_backtests": N, "hyperopt_epochs": M}`; this may allocate grid only, Hyperopt only, or both. Top-level `budget` values cap aggregate ordinary backtests and Hyperopt epochs across all run identities. Prior verified and in-flight evaluations consume the frozen per-run allocation.

Hyperopt additionally freezes `freqtrade_version`, `sampler`, `loss`, `seed`, `startup_trials`, `workers`, `stopping_rule`, and optional `spaces` (a nonempty unique list of native Freqtrade space names). The startup count plus `minimum_feedback_batches * workers` must fit the epoch allocation. Optional `budget.suggest_hyperopt: true` returns a 500–1,000 epoch starting heuristic for larger spaces, capped by effective legal points and remaining aggregate Hyperopt capacity. Optional startup, worker and minimum feedback values further cap the recommendation. Suggestions do not alter explicit run budgets. The host verifies sampler, spaces, loss and effective strategy parameters against the installed Freqtrade runtime before admission.

Optional `fold_windows` maps registered training folds to timerange strings. When a run's fold has a mapping, the frozen run includes that value as `timerange`; the host verifies it against its data and task contract.

`coverage: all` is freeze-ready only if every valid structure × fold × seed is present. `selected` allows an explicit subset and reports how many possibilities were omitted. Before freezing, provide an `omissions` list with `choices`, `combine`, `fold`, `seed` and a nonempty `rationale` for every omitted identity. The catalog count, total grid points and Hyperopt epochs are separate accounting quantities. Conditional constraints can reduce the set of valid structures before run budgeting.

`freeze_search_budget(spec, input_hashes)` requires both positive and negative training examples, `training_only: true`, matching input hashes and a complete or explicitly selected budget. It returns:

```json
{"manifest": {"schema": "fse-indicator-search-freeze/1", "plan": {}, "input_hashes": {}},
 "manifest_sha256": "<SHA-256 of canonical manifest JSON>"}
```

The host must retain that digest in trusted state. The pure module does not write files or claim an input hash is authentic; the host must hash the actual frozen bytes and independently authorize/admit work.

Each normalized receipt requires `run_key`, stable `native_job_id`, `method` (`ordinary_grid` or `hyperopt`), `state` (`pending`, `running`, `completed`, `failed`, or `not_run`), boolean `admitted`, and the exact frozen `input_hashes`. A completed grid receipt must identify one normalized point and `ordinary_backtests_completed: 1`. A completed Hyperopt receipt identifies `epochs_completed`; normalized `parameters` are checked against the frozen logical space. Raw-only Hyperopt parameters must be marked `parameter_status: "raw_unmapped"` and are counted as epochs but remain an explicit validation gap. Completed receipts require `evidence_verified: true` and `evidence_scope: "training"`. Hyperopt feedback batches are checked against completed epochs after startup divided into full worker batches. A frozen Hyperopt budget must fit the declared minimum feedback batches. The native receipt verifier remains responsible for proving the native result and unique parameters.

## Installed CLI and native bridge

The CLI surface is:

```text
fse search plan --file SPEC
fse search freeze --file FREEZE_REQUEST
fse search grid --file FROZEN --run KEY
fse search reconcile --file RECONCILE_REQUEST
```

`plan --file` reads the search spec above. `freeze --file` accepts an envelope with `spec` and either `input_hashes` or `inputs` project-relative paths to hash. `grid --file --run` emits deterministic entries in this normalized form:

```json
{"run_key":"<frozen run key>","point_id":"<SHA-256 of canonical parameters>",
 "parameters":{"momentum":{"period":14,"threshold":30}}}
```

Each entry is one legal ordinary backtest. Frozen verified and in-flight inventory points are omitted; output is bounded by the remaining ordinary-grid allocation.

`reconcile --file` accepts `{ "frozen": ..., "jobs": ["<FSE UUID>"] }` or `{ "frozen": ..., "receipts": [ ... ] }`. The CLI resolves FSE UUIDs to receipts; the Python function accepts normalized receipts. A normalized grid receipt requires `run_key`, `native_job_id`, `method: "ordinary_grid"`, `state`, `admitted`, exact `input_hashes`, `ordinary_backtests_completed: 1`, one normalized `parameters` point, `evidence_verified: true`, and `evidence_scope: "training"`. Optional `trade_path_hashes` are SHA-256 identities for canonicalized trade-path evidence.

A Hyperopt receipt uses `method: "hyperopt"`, `epochs_completed`, and may include `feedback_batches`, `trade_path_hashes`, and normalized `parameters` points in the same slot/parameter shape. The native bridge maps raw Freqtrade parameter names through the frozen `parameter_map` and submits normalized points. If mapping is unavailable, set `parameter_status: "raw_unmapped"` and provide `raw_parameters`; reconciliation counts actual epochs but reports parameter coverage as unverified. It never treats raw strategy parameter names as logical indicator parameters. `reserved_evaluations` records pending/running capacity; ordinary grid jobs reserve exactly one point.

The worker's frozen `search` role binding is:

```json
{"schema_version":1,"frozen":{},"run_key":"<frozen run key>",
 "input_paths":{"strategy":"strategies/example.py"},
 "parameter_map":{"momentum":{"period":"buy.rsi_period","threshold":"buy.rsi_threshold"}}}
```

`input_paths` names identify files inside the FSE project and must match frozen input identities. `parameter_map` binds logical slot parameters to native strategy parameter names; the host verifies that mapping and effective Freqtrade spaces before admission. The `research` role may archive source artifacts named by structured evidence references (`baseline_source`, `effective_parameters`, `positive_trade`, `negative_trade`) with their SHA-256 and training fold. Missing structured references remain explicit `evidence_gaps`, preserving the lighter count-based evidence form while showing what the host should attach.

`reconcile_search` deduplicates receipt snapshots by stable native job identity and rejects conflicting records or aggregate budget overrun. It reports ordinary backtests separately from Hyperopt epochs, prior verified and in-flight work, remaining allocations, normalized unique parameters, distinct trade-path identities, and counts lacking path identity. Hyperopt receipts with raw-only parameters appear in `parameter_validation_gaps`. Hyperopt gaps are epochs; grid gaps are distinct points. It does not infer profitability, choose a candidate, validate a production path or authorize a holdout.

## Evidence-based allocation

A run can bind an explicit epoch budget to a verified host decision with the optional `allocation` object. Provide positive integer fields `minimum`, `maximum`, `effective_points`, `uncovered_paths`, `authorized` and `time_capacity`. Derive these independently from the training space, evidence ledger, current grant and time left after reserving validation. The selected budget is the smallest of the maximum, effective points, authorized epochs, time capacity and the larger of the minimum and uncovered paths. Zero uncovered paths require a new hypothesis. The explicit epochs must equal this result and meet the minimum. The manifest and reconciliation retain the limiting factors. Keep any engine verification run on its own receipt.

The host verifies the evidence and the worker rechecks the grant at admission. A planning suggestion alone cannot change a frozen job. Preserve the original manifest when resuming legacy searches.
