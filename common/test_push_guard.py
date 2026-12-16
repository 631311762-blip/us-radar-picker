#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推送闸门单测（common/push_guard.py）。

覆盖 2026-12-16 用户定下的规则：每日只在收盘后 16:00–17:30（北京）推送一条，
窗口外 / 静默开关下任何模型都不得发微信。

运行：
    python3 common/test_push_guard.py
"""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import push_guard  # noqa: E402


def bj(day, hour, minute):
    """北京时间 naive datetime（周四=2026-12-17，周六=2026-12-19）。"""
    return datetime.datetime(2026, 12, day, hour, minute)


class WindowTest(unittest.TestCase):
    def test_boundaries(self):
        self.assertFalse(push_guard.window_open(bj(16, 15, 59)))
        self.assertTrue(push_guard.window_open(bj(16, 16, 0)))
        self.assertTrue(push_guard.window_open(bj(16, 17, 30)))
        self.assertFalse(push_guard.window_open(bj(16, 17, 31)))

    def test_weekend_closed(self):
        self.assertFalse(push_guard.window_open(bj(19, 16, 30)))   # 周六
        self.assertFalse(push_guard.window_open(bj(20, 16, 30)))   # 周日

    def test_aware_datetime_converted(self):
        # UTC 08:00 = 北京 16:00，应判为窗口内
        utc = datetime.datetime(2026, 12, 16, 8, 0,
                                tzinfo=datetime.timezone.utc)
        self.assertTrue(push_guard.window_open(utc))


class AllowTest(unittest.TestCase):
    _CLEAN = {"PUSH_SILENT": "", "PUSH_DIGEST_ONLY": "", "PUSH_FORCE": ""}

    def test_outside_window_blocked(self):
        with mock.patch.dict(os.environ, self._CLEAN, clear=False):
            with mock.patch.object(push_guard, "window_open", return_value=False):
                ok, reason = push_guard.allow("unit_test_outside", force=False)
        self.assertFalse(ok)
        self.assertEqual(reason, "outside_window")

    def test_inside_window_allowed(self):
        with mock.patch.dict(os.environ, self._CLEAN, clear=False):
            with mock.patch.object(push_guard, "window_open", return_value=True):
                ok, reason = push_guard.allow("unit_test_inside", force=False)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_silent_flag_blocks(self):
        with mock.patch.dict(os.environ, {"PUSH_SILENT": "1", "PUSH_FORCE": ""},
                             clear=False):
            ok, reason = push_guard.allow("unit_test_silent", force=False)
        self.assertFalse(ok)
        self.assertEqual(reason, "silent")

    def test_digest_only_blocks(self):
        with mock.patch.dict(os.environ, {"PUSH_DIGEST_ONLY": "1", "PUSH_FORCE": ""},
                             clear=False):
            ok, reason = push_guard.allow("unit_test_digest", force=False)
        self.assertFalse(ok)
        self.assertEqual(reason, "silent")

    def test_force_bypasses(self):
        with mock.patch.dict(os.environ, {"PUSH_SILENT": "1", "PUSH_FORCE": ""},
                             clear=False):
            ok, reason = push_guard.allow("unit_test_force", force=True)
        self.assertTrue(ok)
        self.assertEqual(reason, "forced")

    def test_env_force(self):
        with mock.patch.dict(os.environ, {"PUSH_SILENT": "1", "PUSH_FORCE": "1"},
                             clear=False):
            ok, reason = push_guard.allow("unit_test_env_force")
        self.assertTrue(ok)
        self.assertEqual(reason, "forced")


if __name__ == "__main__":
    unittest.main(verbosity=2)
