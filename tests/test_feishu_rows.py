"""Offline CLI regression tests; no browser or Feishu calls."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from openpyxl import Workbook


SCRIPT = Path(__file__).resolve().parents[1] / "skills/ziniao-temu-daily-reports/feishu_rows.py"
DAY = "2026-12-10"


class ReconcileTests(unittest.TestCase):
    def run_cli(self, current="", duplicate=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "originals").mkdir()
            book = Workbook()
            head = ["SPU ID", "当前区域", "曝光（全域）", "点击（全域）", "净子订单数（全域）",
                    "净花费", "净申报价销售额（全域）", "子订单数（全域）", "花费"]
            book.active.append(head + (["净花费"] if duplicate else []))
            book.active.append(["共1项"])
            book.active.append(["111", "美国", 20, 1, 0, 2, 0, 0, 2] + ([99] if duplicate else []))
            path = root / "originals" / f"mock_123_US_{DAY}.xlsx"
            book.save(path)
            book.close()
            meta = {"path": path.relative_to(root).as_posix(), "dataRows": 1,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            record = {"shop": {"code": "123"}, "date": DAY, "region": "美国",
                      "runId": root.name, "status": "downloaded", "file": meta}
            manifest = {"reportDate": DAY, "runId": root.name, "kind": "daily",
                        "businessComplete": True, "scopeIssues": [], "results": [record]}
            (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (root / "active.txt").write_text("123 111", encoding="utf-8")
            (root / "before.txt").write_text(current, encoding="utf-8")
            return subprocess.run([sys.executable, str(SCRIPT), str(root), DAY, str(root / "active.txt"),
                                   str(root / "before.txt")], capture_output=True, text=True)

    def test_duplicate_financial_header_is_ambiguous(self):
        result = self.run_cli(duplicate=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("净花费", result.stderr)
        self.assertFalse(result.stdout)

    def test_unidentified_existing_row_cannot_authorize_an_insert(self):
        result = self.run_cli("2026/12/10 123 - 20 1 0 2 0 0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SPUID", result.stderr)
        self.assertFalse(result.stdout)

    def test_zero_values_and_replays(self):
        new = json.loads(self.run_cli().stdout)
        self.assertEqual(new["new"][0][2:], ["20", "1", "0", "2.00", "0", "0.00"])
        same = json.loads(self.run_cli("2026/12/10 123 111 20 1 0 2 0 0").stdout)
        self.assertEqual(same["same"], [["123", "111"]])
        self.assertFalse(same["new"])
        partial = json.loads(self.run_cli("2026/12/10 123 111 20 1 0 - 0 0").stdout)
        self.assertEqual(partial["review"], [["123", "111"]])
        self.assertFalse(partial["new"])
