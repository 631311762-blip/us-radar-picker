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

    def test_pct_boundary_warn_not_block_for_few(self):
        # 次新股/除权造成的个别越界：只 warn，不阻断
        bars = [{"date": "2026-01-%02d" % i, "close": 10.0,
                 "volume": 10000.0, "turnover": 10000000.0}
                for i in range(1, 11)]
        r = vg.check_bars(bars)
        self.assertTrue(r["ok"])

    def test_pct_boundary_blocks_massive_bad_rows(self):
        # 缺日/坏行造成大面积假超边界：必须判失败
        bars = [{"date": "2026-01-%02d" % i, "close": 10.0,
                 "volume": 10000.0, "turnover": 10000000.0}
                for i in range(1, 11)]
        for b in bars[7:]:
            b["close"] = 7.0  # 连续假跳变 -30%
        r = vg.check_bars(bars)
        self.assertFalse(r["ok"])
        self.assertTrue(r["pct_warn"])

    def test_bse_920_limit_is_30(self):
        self.assertEqual(vg.limit_pct("920001"), 30.0)
        self.assertEqual(vg.limit_pct("300044"), 20.0)
        self.assertEqual(vg.limit_pct("002912"), 10.0)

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
