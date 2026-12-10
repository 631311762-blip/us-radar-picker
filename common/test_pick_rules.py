#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pick_rules：四模型历史窗口 + 台账收盘后登记门槛。"""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pick_rules as pr


class HistoryDaysTest(unittest.TestCase):
    def test_windows(self):
        self.assertEqual(pr.history_days("powei"), 5)
        self.assertEqual(pr.history_days("zhushanglang"), 5)
        self.assertEqual(pr.history_days("yida"), 3)
        self.assertEqual(pr.history_days("lotus"), 3)
        self.assertIsNone(pr.history_days("unknown"))
        self.assertEqual(pr.history_days("unknown", 7), 7)


class RecordGateTest(unittest.TestCase):
    def test_intraday_rejected(self):
        ok, why = pr.recording_allowed(datetime(2026, 12, 10, 14, 50), quote_date="2026-12-10")
        self.assertFalse(ok)
        self.assertIn("盘中", why)

    def test_after_close_trading_day_allowed(self):
        for hh, mm in ((15, 0), (15, 30), (23, 5)):
            ok, why = pr.recording_allowed(datetime(2026, 12, 10, hh, mm),
                                           quote_date="2026-12-10")
            self.assertTrue(ok, (hh, mm, why))

    def test_non_trading_day_rejected(self):
        # 行情最新日≠今日：非交易日或行情未更新，均不登记
        ok, why = pr.recording_allowed(datetime(2026, 12, 10, 15, 30), quote_date="2026-12-09")
        self.assertFalse(ok)
        self.assertIn("非交易日", why)

    def test_weekend_rejected(self):
        # 2026-12-12 周六 16:00，行情最新日仍为周五 → 不登记
        ok, _ = pr.recording_allowed(datetime(2026, 12, 12, 16, 0), quote_date="2026-12-11")
        self.assertFalse(ok)

    def test_unknown_quote_date_rejected(self):
        ok, _ = pr.recording_allowed(datetime(2026, 12, 10, 15, 30), quote_date="")
        self.assertFalse(ok)

    def test_after_close_helper(self):
        self.assertFalse(pr.after_close(datetime(2026, 12, 10, 9, 30))[0])
        self.assertTrue(pr.after_close(datetime(2026, 12, 10, 15, 0))[0])


if __name__ == "__main__":
    unittest.main()
