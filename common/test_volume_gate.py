#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成交量量纲前置门禁单元测试（铁律六）。"""
import csv
import gzip
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import volume_gate as vg


def _bars(scale=1.0):
    return [
        {"date": "2026-12-01", "close": 10.0,
         "volume": 10000.0 * scale, "turnover": 10000000.0},
        {"date": "2026-12-02", "close": 10.0,
         "volume": 12000.0 * scale, "turnover": 12000000.0},
    ]


class TestVolumeGate(unittest.TestCase):
    def test_standard_lots_pass(self):
        r = vg.check_bars(_bars())
        self.assertTrue(r["ok"])
        self.assertEqual(r["fixed_rows"], 0)
        self.assertEqual(r["suspect_rows"], 0)

    def test_shares_100x_blocked_then_fixed(self):
        r = vg.check_bars(_bars(100.0))
        self.assertFalse(r["ok"])
        self.assertEqual(r["fixed_rows"], 2)
        fixed = vg.check_bars(_bars(100.0), auto_fix=True)
        self.assertTrue(fixed["ok"])
        self.assertAlmostEqual(fixed["bars"][0]["volume"], 10000.0)

    def test_shrunk_100x_blocked_then_fixed(self):
        r = vg.check_bars(_bars(0.01))
        self.assertFalse(r["ok"])
        self.assertEqual(r["fixed_rows"], 2)
        fixed = vg.check_bars(_bars(0.01), auto_fix=True)
        self.assertTrue(fixed["ok"])
        self.assertAlmostEqual(fixed["bars"][0]["volume"], 10000.0)

    def test_ambiguous_ratio_blocked(self):
        r = vg.check_bars(_bars(5.0))
        self.assertFalse(r["ok"])
        self.assertEqual(r["suspect_rows"], 2)

    def test_store_gate_blocks_bad_shard(self):
        with tempfile.TemporaryDirectory() as td:
            d = os.path.join(td, "2026")
            os.makedirs(d)
            p = os.path.join(d, "2026-12-01.csv.gz")
            with gzip.open(p, "wt", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=[
                    "code", "date", "open", "high", "low",
                    "close", "volume", "turnover"])
                w.writeheader()
                for i in range(60):
                    w.writerow({"code": "%06d" % i, "date": "2026-12-01",
                                "open": 10, "high": 10, "low": 10, "close": 10,
                                "volume": 1000000, "turnover": 10000000})
            r = vg.check_store(days=1, store=td, audit_path=None)
            self.assertFalse(r["ok"])
            self.assertEqual(r["fixed_days"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
