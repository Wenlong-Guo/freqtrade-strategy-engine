"""Synthetic child transport that writes a receipt through FSE's native worker."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

from fse import native


def run(argv, **kwargs):
    if "--version" in argv:
        return subprocess.CompletedProcess(argv, 0, stdout=b"Freqtrade Version: freqtrade 2026.10\n")
    if "--backtest-directory" in argv:
        target = Path(argv[argv.index("--backtest-directory") + 1])
        strategy_path = Path(argv[argv.index("--strategy-path") + 1]) / "Candidate.py"
        result = BytesIO()
        with zipfile.ZipFile(result, "w") as archive:
            archive.writestr("run_Candidate.py", strategy_path.read_bytes())
            archive.writestr("run.json", json.dumps({"strategy": {"Candidate": {
                "strategy_name": "Candidate", "stake_currency": "USDT", "total_trades": 18,
                "profit_total": 0.04, "profit_total_abs": 40, "max_drawdown_account": 0.12,
            }}}))
        (target / "run.zip").write_bytes(result.getvalue())
        (target / ".last_result.json").write_text('{"latest_backtest":"run.zip"}', encoding="utf-8")
    else:
        kwargs["stdout"].write(b"Synthetic Freqtrade native execution completed.\n")
    return subprocess.CompletedProcess(argv, 0)


native.subprocess.run = run
action = sys.argv[1]
if action not in {"start", "collect"}:
    raise SystemExit("unknown transport action")
native._run_worker(Path.cwd())
