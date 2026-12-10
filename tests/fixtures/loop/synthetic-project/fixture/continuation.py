"""Synthetic project callback for the public loop continuation protocol."""

import json
import sys
from pathlib import Path

from fse.search import plan_search


request = json.load(sys.stdin)
policy = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
common = {
    "schema_version": 1,
    "request_sha256": request["request_sha256"],
    "reason": "Synthetic fixture decision",
}


if policy["use_analysis"]:
    passed = request["evidence"][0]["analysis"]["report"]["findings"]["passed"]
    decision = {"verdict": "accepted", "action": "complete"} if passed else {"verdict": "review_failed", "action": "pause"}
elif request["historical_verdict"] is not None:
    assert request["historical_verdict"]["status"] == "controls_required"
    assert len(request["evidence"]) == 2
    spec = {"schema": "fse-indicator-search/1", "slots": {"volatility": {
        "optional": False, "options": {"atr": {"indicator": "atr", "timeframe": "1h", "form": "lt",
            "domains": {"period": [7, 14], "threshold": [1, 2]}}}}},
        "connectives": ["AND"], "folds": ["train"], "seeds": [5], "coverage": "all",
        "rationale": "Compare volatility filters using the shared planner", "runs": []}
    points = next(iter(plan_search(spec)["catalog"].values()))["parameter_points"]
    decision = {"verdict": "controls_required", "action": "controls", "jobs": [policy["job"]],
                "reason": f"Original fee evidence requires a control. The shared planner counted {points} legal search points."}
else:
    trades = request["evidence"][0]["native"]["statistics"]["total_trades"]
    if request["previous_decision"]["action"] == "controls" and trades < policy["control_min_trades"]:
        decision = {"verdict": "rejected", "action": "next", "jobs": [policy["job"]],
                    "candidate": policy["next_candidate"],
                    "hypothesis": f"The control produced {trades} trades. Test a wider entry band."}
    elif trades >= policy["acceptance_min_trades"]:
        decision = {"verdict": "pass", "action": "complete", "reason": "The project's synthetic final gate passed"}
    else:
        decision = {"verdict": "review_failed", "action": "pause", "reason": "The project's synthetic final gate failed"}

print(json.dumps({**common, **decision}, separators=(",", ":")))
