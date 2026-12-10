"""Optional offline smoke against an installed Freqtrade 2026.10 runtime.

Run with FSE_REAL_FREQTRADE_PYTHON set to the Python in a Freqtrade environment
with the Hyperopt extra. All project state, candles and receipts are temporary.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "src"
FREQTRADE_PYTHON = os.environ.get("FSE_REAL_FREQTRADE_PYTHON")


def _json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cli(root: Path, *args: str) -> object:
    code = "import sys; sys.path.insert(0, sys.argv.pop(1)); from fse.cli import main; raise SystemExit(main())"
    completed = subprocess.run(
        [sys.executable, "-c", code, str(SRC), "--project", str(root), *args],
        cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", check=False,
    )
    if completed.returncode:
        raise RuntimeError(f"fse {' '.join(args)} failed ({completed.returncode}):\n{completed.stdout}")
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1]) if lines else None


def _write_synthetic_inputs(root: Path) -> tuple[Path, Path, Path]:
    import numpy as np
    import pandas as pd

    strategy = root / "strategies" / "Candidate.py"
    strategy.parent.mkdir(parents=True, exist_ok=True)
    strategy.write_text(
        """from pandas import DataFrame
from freqtrade.strategy import IStrategy, IntParameter


class Candidate(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = '1h'
    startup_candle_count = 8
    minimal_roi = {'0': 0.01}
    stoploss = -0.10
    process_only_new_candles = True
    can_short = False
    buy_window = IntParameter(2, 250, default=3, space='buy')

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        reference = dataframe['close'].rolling(self.buy_window.value).mean().shift(1)
        signal = (dataframe['close'] > dataframe['open']) & (dataframe['close'] > reference) & (dataframe['volume'] > 0)
        dataframe.loc[signal.fillna(False), ['enter_long', 'enter_tag']] = (1, 'closed_candle_entry')
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        signal = (dataframe['close'] < dataframe['open']) & (dataframe['volume'] > 0)
        dataframe.loc[signal.fillna(False), ['exit_long', 'exit_tag']] = (1, 'closed_candle_exit')
        return dataframe
""",
        encoding="utf-8",
    )
    config = root / "config.json"
    _json(config, {
        "dry_run": True, "trading_mode": "spot", "timeframe": "1h", "stake_currency": "USDT",
        "stake_amount": 100, "max_open_trades": 1,
        "entry_pricing": {"price_side": "other", "use_order_book": False, "order_book_top": 1},
        "exit_pricing": {"price_side": "other", "use_order_book": False, "order_book_top": 1},
        "order_types": {"entry": "market", "exit": "market", "stoploss": "market",
                        "stoploss_on_exchange": False},
        "order_time_in_force": {"entry": "GTC", "exit": "GTC"},
        "exchange": {"name": "binance", "key": "", "secret": "", "pair_whitelist": ["ETH/USDT"],
                     "pair_blacklist": [], "ccxt_config": {}, "ccxt_async_config": {}},
        "pairlists": [{"method": "StaticPairList"}],
    })
    data = root / "data" / "binance" / "spot" / "ETH_USDT-1h.feather"
    data.parent.mkdir(parents=True, exist_ok=True)
    count = 600
    t = np.arange(count, dtype=float)
    close = 200 + 0.03 * t + 5.0 * np.sin(t / 9)
    open_ = np.concatenate((close[:1], close[:-1]))
    frame = pd.DataFrame({
        "date": pd.date_range("2025-01-01", periods=count, freq="h", tz="UTC"),
        "open": open_, "high": np.maximum(open_, close) + 0.4,
        "low": np.minimum(open_, close) - 0.4, "close": close,
        "volume": np.full(count, 100.0),
    })
    frame.to_feather(data)
    sidecar = root / "strategies" / "Candidate.json"
    _json(sidecar, {"strategy_name": "Candidate", "ft_stratparam_v": 1, "params": {"buy": {"buy_window": 3}}})
    return strategy, config, data


def _draft(hashes: dict[str, str]) -> dict:
    base = {"timeframe": "1h", "form": "gt"}
    return {
        "schema": "fse-indicator-search/1",
        "slots": {"trend": {"optional": False, "options": {
            "grid": {**base, "indicator": "sma", "domains": {"period": [3]}},
            "expanded": {**base, "indicator": "sma", "domains": {"period": list(range(2, 251))}},
        }}},
        "connectives": ["AND"], "constraints": {"requires": [], "excludes": []},
        "folds": ["train"], "seeds": [17], "coverage": "selected",
        "rationale": "Offline smoke only; one synthetic training fold.",
        "runs": [
            {"choices": {"trend": "grid"}, "combine": "AND", "fold": "train", "seed": 17,
             "epochs": 0, "rationale": "One hand-counted ordinary grid backtest."},
            {"choices": {"trend": "expanded"}, "combine": "AND", "fold": "train", "seed": 17,
             "epochs": 33, "rationale": "Bounded real Hyperopt startup and feedback smoke.",
             "hyperopt": {"freqtrade_version": "2026.10", "sampler": "NSGAIIISampler",
                          "loss": "SharpeHyperOptLossDaily", "seed": 17, "startup_trials": 30,
                          "workers": 1, "stopping_rule": "33 epochs"}},
        ],
        "evidence": {"positive_examples": 1, "negative_examples": 1, "training_only": True,
                     "input_hashes": hashes},
        "validation": {"holdout_accessed": False},
    }


def _transport() -> None:
    sys.path.insert(0, str(SRC))
    from fse import native

    script = Path(__file__).resolve()
    original_arguments = native._native_arguments

    def routed_arguments(job_work, binary, details):
        args = original_arguments(job_work, binary, details)
        return [sys.executable, str(script), "engine", *args[1:]]

    native._native_arguments = routed_arguments
    native._run_worker(Path.cwd())


def _offline_engine(args: list[str]) -> None:
    from freqtrade.exchange.exchange import Exchange
    from freqtrade.main import main as freqtrade_main

    if args[0] not in {"backtesting", "hyperopt"}:
        raise RuntimeError("The isolated engine accepts backtesting and hyperopt only")
    market = {"id": "ETHUSDT", "symbol": "ETH/USDT", "base": "ETH", "quote": "USDT",
              "baseId": "ETH", "quoteId": "USDT", "active": True, "spot": True,
              "precision": {"amount": 0.0001, "price": 0.01},
              "limits": {"amount": {"min": 0.0001, "max": 1000},
                         "price": {"min": 0.01, "max": 100000},
                         "cost": {"min": 5, "max": None}}, "info": {}}

    def local_markets(exchange, force=False, *, load_leverage_tiers=True):
        exchange._markets = {"ETH/USDT": market}
        exchange._api.set_markets([market])
        exchange._api_async.set_markets([market])
        exchange._last_markets_refresh = int(time.time() * 1000)

    Exchange.reload_markets = local_markets
    freqtrade_main(args)


def _run() -> dict:
    if not FREQTRADE_PYTHON:
        print("SKIP: set FSE_REAL_FREQTRADE_PYTHON to the Python in a Freqtrade environment")
        return {"skipped": True}
    python = Path(FREQTRADE_PYTHON).resolve(strict=True)
    if Path(sys.executable).resolve() != python:
        raise RuntimeError("Run this script with FSE_REAL_FREQTRADE_PYTHON so its installed Freqtrade dependencies are active")
    default_executable = Path(FREQTRADE_PYTHON).absolute().with_name("freqtrade.exe" if os.name == "nt" else "freqtrade")
    executable = Path(os.environ.get("FSE_REAL_FREQTRADE_EXECUTABLE", str(default_executable))).resolve(strict=True)

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="fse-real-search-") as directory:
        root = Path(directory).resolve()
        _cli(root, "init", "--backend", "sqlite")
        strategy, _, data = _write_synthetic_inputs(root)
        worker_settings = root / ".fse" / "worker.json"
        _json(worker_settings, {
            "profile": "real-smoke", "freqtrade_executable": str(executable),
            "analysis": None,
            "native_runner": [str(python), str(Path(__file__).resolve())],
        })

        hashes = {"strategy": _sha(strategy), "data": _sha(data)}
        draft = _draft(hashes)
        draft_path = root / "search-draft.json"
        _json(draft_path, draft)
        freeze_input = root / "search-freeze-input.json"
        _json(freeze_input, {"spec": draft, "inputs": {
            "strategy": "strategies/Candidate.py", "data": "data/binance/spot/ETH_USDT-1h.feather",
        }})
        frozen = _cli(root, "search", "freeze", "--file", str(freeze_input))
        frozen_path = root / "search-frozen.json"
        _json(frozen_path, frozen)
        plan = _cli(root, "search", "plan", "--file", str(draft_path))

        run_keys = sorted(frozen["manifest"]["plan"]["runs"],
                          key=lambda key: frozen["manifest"]["plan"]["runs"][key]["method"] != "ordinary_grid")
        jobs = []
        kinds = []
        for index, key in enumerate(run_keys):
            run = frozen["manifest"]["plan"]["runs"][key]
            kind = "backtest" if run["method"] == "ordinary_grid" else "hyperopt"
            input_paths = {
                "strategy": "strategies/Candidate.py",
                "data": "data/binance/spot/ETH_USDT-1h.feather",
            }
            binding_path = root / "search" / f"binding-{index}.json"
            _json(binding_path, {"schema_version": 1, "frozen": frozen, "run_key": key,
                                "input_paths": input_paths, "parameter_map": {"trend": {"period": "buy.buy_window"}}})
            inputs = [
                {"role": "strategy", "path": "strategies/Candidate.py"},
                {"role": "parameters", "path": "strategies/Candidate.json"},
                {"role": "config", "path": "config.json"},
                {"role": "data", "path": input_paths["data"]},
            ]
            options = ({"hyperopt_loss": "SharpeHyperOptLossDaily", "spaces": ["buy"], "epochs": 33,
                        "job_workers": 1, "random_state": 17, "min_trades": 1,
                        "freqtrade_version": "2026.10"} if kind == "hyperopt" else {})
            spec = {
                "schema_version": 1, "task": f"real_search_{index}",
                "goal": "Exercise FSE real Freqtrade search receipts.",
                "baseline": {"version": "synthetic", "sha256": "0" * 64},
                "scope": {"include": ["synthetic training only"], "exclude": ["network", "live trading"]},
                "constraints": {"data": "synthetic only"},
                "gates": [{"metric": "total_trades", "source": "freqtrade_closed_trades", "unit": "count",
                            "op": ">=", "threshold": 1}],
                "loop": {"max_iterations": 1}, "iteration": 1,
                "hypothesis": f"Run the selected {kind} search smoke.",
                "candidate": {"version": "smoke", "entrypoint": "Candidate", "parameters": {"buy": {"buy_window": 3}}},
                "execution": {"kind": kind, "engine": "freqtrade", "options": options},
                "inputs": [*inputs, {"role": "search", "path": binding_path.relative_to(root).as_posix()}],
            }
            spec_path = root / f"job-{index}.json"
            _json(spec_path, spec)
            prepared = _cli(root, "prepare", "--file", str(spec_path))
            job_id = prepared["job_id"]
            _cli(root, "submit", "--job", job_id, "--profile", "real-smoke")
            result = _cli(root, "worker", "--native-only")
            saved = _cli(root, "status", "--job", job_id, "--result")
            if saved.get("state") not in {"completed", "failed"}:
                raise RuntimeError(f"Native {kind} did not reach a terminal receipt: {saved}; "
                                   f"worker={result}; workspace={root}")
            if saved.get("state") == "failed":
                restored = root / "diagnostics" / job_id
                restored.parent.mkdir(parents=True, exist_ok=True)
                _cli(root, "archive", "restore", "--job", job_id, "--output", str(restored))
                log = restored / "result" / "freqtrade.log"
                saved["raw_freqtrade_log"] = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else None
            jobs.append(job_id)
            kinds.append({"kind": kind, "job_id": job_id, "state": saved["state"],
                          "validated": saved.get("validated"),
                          "native_exit_code": saved.get("native", {}).get("native_exit_code"),
                          "raw_freqtrade_log": saved.get("raw_freqtrade_log"),
                          "workers": saved.get("native", {}).get("coverage", {}).get("effective_workers"),
                          "epochs": saved.get("native", {}).get("coverage", {}).get("saved_epochs"),
                          "trades": saved.get("native", {}).get("statistics", {}).get("total_trades")})

        _json(root / "reconcile.json", {"frozen": frozen, "jobs": jobs})
        reconciled = _cli(root, "search", "reconcile", "--file", str(root / "reconcile.json"))
        counts = reconciled["summary"]
        complete = (counts["completed_runs"] == 2 and counts["actual_ordinary_backtests"] == 1
                    and counts["actual_hyperopt_epochs"] > 30 and (kinds[0]["trades"] or 0) > 0)
        summary = {"freqtrade_version": "2026.10", "ok": complete, "jobs": kinds,
                "search_summary": reconciled["summary"], "raw_reconcile_cli_output": reconciled,
                "elapsed_seconds": round(time.monotonic() - started, 1),
                "temp_project_removed": True,
                "plan": {"possible_structures": plan["possible_structures"],
                         "total_hyperopt_epochs": plan["total_hyperopt_epochs"]}}
        return summary


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {"start", "collect"}:
        _transport()
    elif len(sys.argv) > 1 and sys.argv[1] == "engine":
        _offline_engine(sys.argv[2:])
    else:
        result = _run()
        print(json.dumps(result, indent=2, sort_keys=True))
        raise SystemExit(0 if result.get("ok") or result.get("skipped") else 1)
