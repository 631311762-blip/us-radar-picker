#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sample_guard 阈值判定单测（离线，不碰网络/行情库）。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sample_guard as sg


def bar(day, o, c, h=None, l=None, v=1e5):
    return {"date": day, "open": o, "close": c,
            "high": h if h is not None else max(o, c),
            "low": l if l is not None else min(o, c), "volume": v}


class EvaluateTest(unittest.TestCase):
    def setUp(self):
        self.g = sg.Guard()
        self.g._idx = {"sh": {}, "cyb": {"2026-01-05": -2.0}, "kc": {}}
        self.base = dict(model="yida", signal_date="2026-01-02", code="000001",
                         name="测试", ref_close=10.0, score=1, tier=2,
                         theme={}, entry_mode="next_open")

    def _run(self, bars):
        self.g._bars = {"000001": bars}
        return self.g.evaluate(dict(self.base))

    def test_three_day_cumulative_loss_triggers(self):
        r = self._run([bar("2026-01-02", 10.0, 10.0),
                       bar("2026-01-05", 10.0, 9.2),   # -8%，单日未破
                       bar("2026-01-06", 9.2, 9.0),
                       bar("2026-01-07", 9.0, 8.8)])   # 3日 -12%
        self.assertEqual(r["status"], "failed")
        self.assertAlmostEqual(r["cum3"], -12.0)
        self.assertAlmostEqual(r["entry"], 10.0)

    def test_single_day_loss_triggers(self):
        r = self._run([bar("2026-01-02", 10.0, 10.0),
                       bar("2026-01-05", 10.0, 10.2),
                       bar("2026-01-06", 10.2, 9.3)])  # 单日 -8.82%
        self.assertEqual(r["status"], "failed")
        self.assertTrue(any("单日" in x for x in r["reasons"]))

    def test_small_loss_is_ok_and_winner_flag(self):
        r = self._run([bar("2026-01-02", 10.0, 10.0),
                       bar("2026-01-05", 10.0, 9.6),
                       bar("2026-01-06", 9.6, 9.5)])
        self.assertEqual(r["status"], "ok")
        self.assertFalse(sg._winner(r))
        r2 = self._run([bar("2026-01-02", 10.0, 10.0),
                        bar("2026-01-05", 10.0, 10.1),
                        bar("2026-01-06", 10.1, 10.5)])
        self.assertTrue(sg._winner(r2))

    def test_fixed_entry_for_powei(self):
        self.g._bars = {"000001": [bar("2026-01-05", 10.0, 10.0),
                                   bar("2026-01-06", 10.0, 9.0)]}
        s = dict(self.base, model="powei", entry_mode="fixed",
                 entry_fixed=10.0, start_date="2026-01-05")
        r = self.g.evaluate(s)
        self.assertEqual(r["status"], "failed")
        self.assertAlmostEqual(r["cum"], -10.0)


if __name__ == "__main__":
    unittest.main()
