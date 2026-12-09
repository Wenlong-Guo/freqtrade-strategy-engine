"""Local synthetic receipts for the frozen native Freqtrade 2026.10 modes."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fse.native import (
    _run_worker,
    _worker_environment,
    collect_backtest,
    freeze_backtest,
    prepare_workspace,
)
from fse.spec import ValidationError, digest, encode_json


class NativeModesTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve() / "project"
        self.root.mkdir()
        self.work = self.root / ".fse" / "work" / "job-test"
        self.work.mkdir(parents=True)
        self.work = self.work.resolve()
        self.binary = Path(scratch.name) / "freqtrade-test.exe"
        self.binary.write_bytes(b"synthetic native executable")
        self.sources = {
            "strategies/Candidate.py": b"class Candidate: pass\n",
            "config.json": b'{"dry_run":true,"exchange":{"name":"binance"}}',
            "market/candles.feather": b"synthetic candles",
        }
        self.commands = []
        for path, content in self.sources.items():
            destination = self.root / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)

    def spec(self, kind, **options):
        inputs = [{"role": "strategy" if path.endswith(".py") else "config" if path.endswith(".json")
                   else "data", "path": path, "sha256": hashlib.sha256(raw).hexdigest()}
                  for path, raw in self.sources.items()]
        return {"execution": {"kind": kind, "engine": "freqtrade", "options": options},
                "candidate": {"entrypoint": "Candidate", "parameters": {}}, "inputs": inputs}

    def hyperopt_options(self):
        return {"hyperopt_loss": "SharpeHyperOptLossDaily", "spaces": ["buy", "sell"],
                "epochs": 4, "job_workers": 3, "random_state": 17, "min_trades": 2,
                "timerange": "20240101-20240201", "fee": Decimal("0.001")}

    def lookahead_options(self):
        return {"timerange": "20240101-20240201", "minimum_trade_amount": 10,
                "targeted_trade_amount": 20, "allow_limit_orders": False}

    def run_native(self, spec, writer=None, version=b"Freqtrade Version: freqtrade 2026.10\n"):
        files = freeze_backtest(self.root, spec)
        sha = digest(encode_json(spec))
        prepare_workspace(self.work, spec, files, "job-test", sha, str(self.binary))
        (self.work / "out" / "freqtrade.log").touch()  # start_worker creates this file

        def native(argv, **kwargs):
            if "--version" in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=version)
            self.commands.append(argv)
            if writer is not None:
                writer(argv, kwargs["stdout"])
            return subprocess.CompletedProcess(argv, 0)

        with patch("fse.native.subprocess.run", side_effect=native):
            _run_worker(self.work)
        return collect_backtest(self.work, "job-test", sha)

    @staticmethod
    def write_hyperopt(argv, log):
        target = Path(argv[argv.index("--userdir") + 1]) / "hyperopt_results"
        target.mkdir(parents=True)
        name = "strategy_Candidate_2026-12-09_01-00-00.fthypt"
        (target / ".last_result.json").write_text(json.dumps({"latest_hyperopt": name}), encoding="utf-8")
        epochs = [
            ('{"fthypt_fileversion":2,"current_epoch":1,"is_best":true,'
            '"loss":-0.1234567890123456789,"params_dict":{"buy_window":10},'
            '"results_metrics":{"profit_total":0.021,"total_trades":30,"unused":NaN}}'),
            ('{"fthypt_fileversion":2,"current_epoch":2,"is_best":false,'
            '"loss":0.1,"params_dict":{"buy_window":11},"results_metrics":{}}'),
        ]
        (target / name).write_text("\n".join(epochs) + "\n", encoding="utf-8")
        log.write(b"Effective number of parallel workers used: 2\n")
        log.write(f"2 epochs saved to \n'{target / name}'.\n".encode())
        log.write(b"2 epochs skipped due to duplicate parameters.\n")

    @staticmethod
    def write_lookahead(argv, log):
        path = Path(argv[argv.index("--lookahead-analysis-exportfilename") + 1])
        path.write_text(
            "filename,strategy,has_bias,total_signals,biased_entry_signals,biased_exit_signals,biased_indicators\n"
            'Candidate.py,Candidate,True,23,2,1,"close,future"\n',
            encoding="utf-8",
        )

    @staticmethod
    def write_recursive(argv, log):
        log.write(b"Recursive test of Candidate.py started.\n")
        log.write(b"Using pair BTC/USDT only for recursive analysis. Replacing whitelist.\n")
        log.write(b"Calculating indicators using startup candle of 199.\n")
        log.write(b"Calculating indicators using startup candle of 499.\n")
        log.write(b"=> found lookahead in indicator future_column\n")
        log.write(b"Checking recursive and indicator-only lookahead bias of indicators of Candidate.py took 3 seconds.\n")

    def test_hyperopt_argv_receipt_jsonl_and_archive(self):
        outcome = self.run_native(self.spec("hyperopt", **self.hyperopt_options()), self.write_hyperopt)
        self.assertTrue(outcome.success)
        argv = self.commands[0]
        self.assertEqual(argv[1], "hyperopt")
        self.assertEqual(argv[argv.index("--hyperopt-loss") + 1], "SharpeHyperOptLossDaily")
        self.assertEqual(argv[argv.index("--spaces") + 1:argv.index("--epochs")], ["buy", "sell"])
        for flag, value in (("--epochs", "4"), ("--job-workers", "3"), ("--random-state", "17"),
                            ("--min-trades", "2"), ("--fee", "0.001")):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertIn("--disable-param-export", argv)
        self.assertNotIn("--early-stop", argv)
        self.assertNotIn("--backtest-directory", argv)
        self.assertNotIn("--hyperopt-path", argv)
        self.assertEqual(outcome.metadata["frozen_options"]["freqtrade_version"], "2026.10")
        self.assertEqual(outcome.metadata["coverage"]["requested_epochs"], 4)
        self.assertEqual(outcome.metadata["coverage"]["saved_epochs"], 2)
        self.assertEqual(outcome.metadata["coverage"]["effective_workers"], 2)
        self.assertEqual(outcome.metadata["coverage"]["skipped_duplicate_epochs"], 2)
        self.assertEqual(outcome.metadata["coverage"]["status"], "partial")
        self.assertEqual(outcome.metadata["result"]["best_epoch"]["loss"], Decimal("-0.1234567890123456789"))
        self.assertEqual(outcome.metadata["result"]["best_epoch"]["parameters"], {"buy_window": 10})
        self.assertEqual(outcome.metadata["result"]["best_epoch"]["statistics"]["total_trades"], 30)
        self.assertTrue(outcome.metadata["result_archive"].endswith(".fthypt"))
        self.assertIn("result/launch.json", outcome.files)
        self.assertIn("result/.last_result.json", outcome.files)
        self.assertNotIn("result/hyperopt_tickerdata.pkl", outcome.files)

    def test_hyperopt_explicit_zero_early_stop_omits_cli_flag(self):
        options = {**self.hyperopt_options(), "early_stop": 0}
        outcome = self.run_native(self.spec("hyperopt", **options), self.write_hyperopt)
        self.assertTrue(outcome.success)
        self.assertNotIn("--early-stop", self.commands[0])
        self.assertEqual(outcome.metadata["frozen_options"]["early_stop"], 0)

    def test_hyperopt_positive_early_stop_passes_cli_flag(self):
        options = {**self.hyperopt_options(), "early_stop": 2}
        outcome = self.run_native(self.spec("hyperopt", **options), self.write_hyperopt)
        self.assertTrue(outcome.success)
        argv = self.commands[0]
        self.assertEqual(argv[argv.index("--early-stop") + 1], "2")
        self.assertEqual(outcome.metadata["frozen_options"]["early_stop"], 2)

    def test_worker_resolves_bare_executable_inside_target(self):
        spec = self.spec("hyperopt", **self.hyperopt_options())
        sha = digest(encode_json(spec))
        prepare_workspace(self.work, spec, freeze_backtest(self.root, spec), "job-test", sha, "freqtrade")
        (self.work / "out" / "freqtrade.log").touch()
        invoked = []

        def native(argv, **kwargs):
            invoked.append(argv)
            if "--version" in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=b"Freqtrade Version: freqtrade 2026.10\n")
            self.write_hyperopt(argv, kwargs["stdout"])
            return subprocess.CompletedProcess(argv, 0)

        with (patch("fse.native.shutil.which", return_value=str(self.binary)) as lookup,
              patch("fse.native.subprocess.run", side_effect=native)):
            _run_worker(self.work)

        lookup.assert_called_once_with("freqtrade", path=_worker_environment().get("PATH"))
        self.assertEqual(invoked[0], [str(self.binary.resolve()), "--version"])
        self.assertEqual(invoked[1][0], str(self.binary.resolve()))
        launch = json.loads((self.work / "out" / "launch.json").read_text(encoding="ascii"))
        self.assertEqual(launch["argv"], invoked[1])
        self.assertEqual(launch["executable_sha256"], hashlib.sha256(self.binary.read_bytes()).hexdigest())
        self.assertTrue(collect_backtest(self.work, "job-test", sha).success)

    def test_native_subprocess_preserves_user_site_without_leaking_other_environment(self):
        supplied = {"PATH": "native-bin", "HOME": "native-home", "USERPROFILE": "native-profile",
                    "PYTHONUSERBASE": "user-base", "PYTHONPATH": "external-code",
                    "PYTHONNOUSERSITE": "1", "FSE_UNRELATED_TEST_VALUE": "do-not-forward"}
        with patch.dict(os.environ, supplied, clear=True):
            worker = _worker_environment(worker=True)
            native = _worker_environment()

        for key in ("HOME", "USERPROFILE", "PYTHONUSERBASE", "PATH"):
            self.assertEqual(worker[key], supplied[key])
            self.assertEqual(native[key], supplied[key])
        self.assertEqual(worker["PYTHONNOUSERSITE"], "1")
        self.assertNotEqual(worker["PYTHONPATH"], supplied["PYTHONPATH"])
        self.assertNotIn("PYTHONNOUSERSITE", native)
        self.assertNotIn("PYTHONPATH", native)
        self.assertNotIn("FSE_UNRELATED_TEST_VALUE", worker)
        self.assertNotIn("FSE_UNRELATED_TEST_VALUE", native)

    def test_hyperopt_worker_receipt_and_result_must_agree(self):
        def bad_report(argv, log):
            self.write_hyperopt(argv, log)
            log.write(b"3 epochs saved to 'other.fthypt'.\n")

        outcome = self.run_native(self.spec("hyperopt", **self.hyperopt_options()), bad_report)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.metadata["error"], "invalid_native_result")

    def test_hyperopt_nonfinite_parameter_is_rejected_without_execution(self):
        def unsafe_epoch(argv, log):
            self.write_hyperopt(argv, log)
            result = next((self.work / "userdir" / "hyperopt_results").glob("*.fthypt"))
            result.write_text(result.read_text(encoding="utf-8").replace('"buy_window":10',
                                                                          '"buy_window":NaN'), encoding="utf-8")

        outcome = self.run_native(self.spec("hyperopt", **self.hyperopt_options()), unsafe_epoch)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.metadata["error"], "invalid_native_result")

    def test_hyperopt_boolean_flags_are_forwarded_as_native_flags(self):
        options = {**self.hyperopt_options(), "analyze_per_epoch": True, "ignore_missing_spaces": True}
        outcome = self.run_native(self.spec("hyperopt", **options), self.write_hyperopt)
        self.assertTrue(outcome.success)
        self.assertIn("--analyze-per-epoch", self.commands[0])
        self.assertIn("--ignore-missing-spaces", self.commands[0])

    def test_hyperopt_manifest_rejects_tampered_epoch(self):
        spec = self.spec("hyperopt", **self.hyperopt_options())
        self.run_native(spec, self.write_hyperopt)
        target = next(self.work.joinpath("out").glob("*.fthypt"))
        target.write_bytes(target.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValidationError, "artifacts do not match"):
            collect_backtest(self.work, "job-test", digest(encode_json(spec)))

    def test_lookahead_argv_csv_and_coverage(self):
        outcome = self.run_native(self.spec("lookahead", **self.lookahead_options()), self.write_lookahead)
        self.assertTrue(outcome.success)
        argv = self.commands[0]
        self.assertEqual(argv[1], "lookahead-analysis")
        self.assertIn("--lookahead-analysis-exportfilename", argv)
        self.assertEqual(argv[argv.index("--minimum-trade-amount") + 1], "10")
        self.assertEqual(argv[argv.index("--targeted-trade-amount") + 1], "20")
        self.assertNotIn("--allow-limit-orders", argv)
        self.assertEqual(outcome.metadata["coverage"]["total_signals"], 23)
        self.assertEqual(outcome.metadata["coverage"]["status"], "evaluated")
        self.assertTrue(outcome.metadata["result"]["has_bias"])
        self.assertEqual(outcome.metadata["result"]["biased_entry_signals"], 2)
        self.assertEqual(outcome.metadata["result"]["biased_indicators"], ["close", "future"])

    def test_lookahead_missing_result_is_invalid_and_empty_csv_is_uncovered(self):
        missing = self.run_native(self.spec("lookahead", **self.lookahead_options()))
        self.assertFalse(missing.success)
        self.assertEqual(missing.metadata["error"], "invalid_native_result")

    def test_lookahead_empty_export_is_insufficient(self):
        def empty(argv, log):
            Path(argv[argv.index("--lookahead-analysis-exportfilename") + 1]).write_text(
                "filename,strategy,has_bias,total_signals,biased_entry_signals,biased_exit_signals,biased_indicators\n",
                encoding="utf-8",
            )

        outcome = self.run_native(self.spec("lookahead", **self.lookahead_options()), empty)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.metadata["coverage"]["status"], "insufficient_evidence")
        self.assertIsNone(outcome.metadata["result"]["has_bias"])

    def test_lookahead_partial_target_is_recorded(self):
        def partial(argv, log):
            self.write_lookahead(argv, log)
            csv_path = Path(argv[argv.index("--lookahead-analysis-exportfilename") + 1])
            csv_path.write_text(csv_path.read_text(encoding="utf-8").replace(",23,", ",15,"),
                                encoding="utf-8")

        outcome = self.run_native(self.spec("lookahead", **self.lookahead_options()), partial)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.metadata["coverage"]["status"], "partial")

    def test_recursive_argv_and_actual_coverage(self):
        options = {"timerange": "20240101-20240201", "startup_candle": [199, 499]}
        outcome = self.run_native(self.spec("recursive", **options), self.write_recursive)
        self.assertTrue(outcome.success)
        argv = self.commands[0]
        self.assertEqual(argv[1], "recursive-analysis")
        self.assertEqual(argv[argv.index("--startup-candle") + 1:], ["199", "499"])
        self.assertNotIn("--fee", argv)
        self.assertEqual(outcome.metadata["coverage"]["status"], "evaluated")
        self.assertEqual(outcome.metadata["coverage"]["startup_candles_checked"], [199, 499])
        self.assertEqual(outcome.metadata["coverage"]["pair_checked"], "BTC/USDT")
        self.assertEqual(outcome.metadata["result"]["lookahead_indicators"], ["future_column"])
        self.assertEqual(outcome.metadata["result_archive"], "result/freqtrade.log")

    def test_recursive_no_native_analysis_is_invalid(self):
        outcome = self.run_native(self.spec("recursive", timerange="20240101-20240201"))
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.metadata["error"], "invalid_native_result")

    def test_backtest_argv_and_existing_statistics_remain_unchanged(self):
        def backtest(argv, log):
            target = Path(argv[argv.index("--backtest-directory") + 1])
            result = BytesIO()
            with zipfile.ZipFile(result, "w") as archive:
                archive.writestr("run_Candidate.py", self.sources["strategies/Candidate.py"])
                archive.writestr("run.json", json.dumps({"strategy": {"Candidate": {
                    "strategy_name": "Candidate", "stake_currency": "USDT", "total_trades": 4,
                    "profit_total": 0.1, "profit_total_abs": 100, "max_drawdown_account": 0.2}}}))
            (target / "run.zip").write_bytes(result.getvalue())
            (target / ".last_result.json").write_text('{"latest_backtest":"run.zip"}', encoding="utf-8")

        spec = self.spec("backtest", timerange="20240101-20240201", fee=Decimal("0.001"))
        outcome = self.run_native(spec, backtest)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.metadata["statistics"]["total_trades"], 4)
        self.assertNotIn("kind", outcome.metadata)
        self.assertEqual(self.commands[0], [
            str(self.binary), "backtesting", "--config", str(self.work / "inputs" / "config.json"),
            "--userdir", str(self.work / "userdir"), "--datadir", str(self.work / "inputs" / "market"),
            "--strategy-path", str(self.work / "inputs" / "strategies"), "--strategy", "Candidate",
            "--cache", "none", "--export", "trades", "--backtest-directory", str(self.work / "out"),
            "--timerange", "20240101-20240201", "--fee", "0.001",
        ])

    def test_invalid_typed_options_rejected_before_launch(self):
        options = self.hyperopt_options()
        examples = [
            {**options, "job_workers": -1}, {**options, "epochs": True},
            {**options, "random_state": 0}, {**options, "spaces": ["buy", "--evil"]},
            {**options, "hyperopt_loss": "Class;rm"},
            {key: value for key, value in options.items() if key != "random_state"},
            {**options, "freqtrade_version": "2026.9"},
        ]
        for bad in examples:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                freeze_backtest(self.root, self.spec("hyperopt", **bad))
        with self.assertRaisesRegex(ValueError, "does not support --fee"):
            freeze_backtest(self.root, self.spec("recursive", timerange="20240101-20240201", fee=Decimal("0.001")))
        with self.assertRaisesRegex(ValueError, "timerange"):
            freeze_backtest(self.root, self.spec("recursive", startup_candle=[199]))
        with self.assertRaisesRegex(ValueError, "trade counts"):
            freeze_backtest(self.root, self.spec("lookahead", timerange="20240101-20240201"))

    def test_mismatched_executable_version_yields_failed_receipt(self):
        outcome = self.run_native(self.spec("hyperopt", **self.hyperopt_options()),
                                  version=b"Freqtrade Version: freqtrade 2026.9\n")
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.metadata["native_exit_code"], None)
        self.assertEqual(outcome.metadata["freqtrade_version"], "2026.9")
        self.assertIn("version differs", outcome.metadata["error"])
        self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()
