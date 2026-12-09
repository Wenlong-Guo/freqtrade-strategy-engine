import hashlib
import unittest
import zipfile
from decimal import Decimal
from io import BytesIO

from fse.execution import _gates
from fse.native import result_statistics
from fse.spec import ValidationError


class NativeResultTests(unittest.TestCase):
    def test_primary_zip_member_and_closed_trade_drawdown(self):
        source = b"class Candidate: pass\r\n"
        strategy_sha = hashlib.sha256(source).hexdigest()
        stats = (b'{"strategy":{"Candidate":{"strategy_name":"Candidate","stake_currency":"QUOTE",'
                 b'"total_trades":3,"profit_total_abs":21.1,"profit_total":0.0211,'
                 b'"max_drawdown_account":0.1234567890123456789,"unused":NaN}}}')
        output = BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("run_config.json", "{}")
            archive.writestr("run_Candidate.py", source)
            archive.writestr("run.json", stats)
        parsed = result_statistics(output.getvalue(), "run.zip", "Candidate", strategy_sha)
        self.assertEqual(parsed["max_drawdown_account"], Decimal("0.1234567890123456789"))
        self.assertNotIn("unused", parsed)
        with self.assertRaisesRegex(ValidationError, "different strategy source"):
            result_statistics(output.getvalue(), "run.zip", "Candidate", "0" * 64)
        gate = {"metric": "max_drawdown_account", "op": "<=", "unit": "ratio",
                "threshold": Decimal("0.1234567890123456788")}
        checks = _gates([{**gate, "source": "freqtrade_closed_trades"},
                        {**gate, "source": "hourly_mark_to_market"}], parsed)
        self.assertEqual([check["status"] for check in checks], ["fail", "insufficient_evidence"])
