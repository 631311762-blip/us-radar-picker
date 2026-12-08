# -*- coding: utf-8 -*-
"""同花顺题材库回归测试：全部离线，不访问同花顺。"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import theme_store as ts


SAMPLE_HTML = """
<table>
<tr><td class="gnName" clid="885456">互联网金融</td>
<td><a class="gnltg" code="002268">电科网安</a>
<a class="gnltg" code="000158">常山北明</a></td></tr>
<tr><td class="gnName" clid="886074">AI语料&nbsp;</td>
<td><a class="gnltg" code="300369">绿盟科技</a></td></tr>
<tr><td class="gnName" clid="885456">互联网金融</td><td></td></tr>
</table>
"""


def bars(code, closes, start="2026-12-01"):
    out = []
    day = start
    for i, close in enumerate(closes):
        try:
            from datetime import datetime, timedelta
            day = (datetime.strptime(start, "%Y-%m-%d")
                   + timedelta(days=i)).strftime("%Y-%m-%d")
        except Exception:
            pass
        out.append({"date": day, "open": close, "high": close,
                    "low": close, "close": close, "volume": 1000.0,
                    "turnover": 1.0})
    return out


class ThemeStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="theme-test-")
        self._old = (ts.REGISTRY_JSON, ts.MEMBERSHIP_GZ, ts.DAILY_JSON,
                     ts.MARKET_STORE)
        ts.REGISTRY_JSON = os.path.join(self.tmp, "registry.json")
        ts.MEMBERSHIP_GZ = os.path.join(self.tmp, "membership.json.gz")
        ts.DAILY_JSON = os.path.join(self.tmp, "daily.json")
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)

    def tearDown(self):
        ts.REGISTRY_JSON, ts.MEMBERSHIP_GZ, ts.DAILY_JSON, ts.MARKET_STORE = self._old
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_concepts_and_leaders(self):
        rows = ts.parse_concept_html(SAMPLE_HTML)
        self.assertEqual([r["name"] for r in rows], ["互联网金融", "AI语料"])
        self.assertEqual(rows[0]["clid"], "885456")
        self.assertEqual([x["code"] for x in rows[0]["leaders"]],
                         ["002268", "000158"])
        self.assertEqual(rows[1]["leaders"][0]["name"], "绿盟科技")

    def test_rebuild_builds_registry_and_membership(self):
        pages = {
            "000001": [{"clid": "1", "name": "银行",
                        "leaders": [{"code": "000001", "name": "平安银行"}]}],
            "000002": [{"clid": "1", "name": "银行", "leaders": []},
                       {"clid": "2", "name": "房地产", "leaders": []}],
        }
        with mock.patch.object(ts, "fetch_concepts",
                               side_effect=lambda c: pages[c]):
            stats = ts.rebuild(codes=list(pages), workers=2, verbose=False)
        self.assertEqual(stats["themes"], 2)
        self.assertEqual(stats["stocks"], 2)
        reg = ts.load_registry()
        self.assertEqual(reg["themes"]["银行"]["stock_count"], 2)
        self.assertEqual(reg["themes"]["银行"]["leaders"][0]["code"], "000001")
        mem = ts.load_membership()["stock_themes"]
        self.assertEqual(mem["000002"], ["房地产", "银行"])

    def test_rebuild_keeps_old_membership_on_partial_failure(self):
        ts._write_gzip_json(ts.MEMBERSHIP_GZ, {
            "generated_at": "old",
            "stock_themes": {"000001": ["旧题材"]},
        })
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)

        def fake(code):
            if code == "000001":
                raise RuntimeError("blocked")
            return [{"clid": "1", "name": "新题材", "leaders": []}]

        with mock.patch.object(ts, "fetch_concepts", side_effect=fake):
            stats = ts.rebuild(
                codes=["000001", "000002", "000003"], workers=2, verbose=False)
        self.assertEqual(stats["failed"], 1)
        mem = ts.load_membership()["stock_themes"]
        self.assertEqual(mem["000001"], ["旧题材"])
        self.assertEqual(mem["000002"], ["新题材"])

    def _seed(self):
        ts._write_json(ts.REGISTRY_JSON, {
            "themes": {
                "强题材": {"leaders": [{"code": "000001", "name": "甲"}],
                           "stock_count": 2},
                "弱题材": {"leaders": [{"code": "000003", "name": "丙"}],
                           "stock_count": 2},
            },
            "theme_count": 2,
        })
        ts._write_gzip_json(ts.MEMBERSHIP_GZ, {
            "stock_themes": {
                "000001": ["强题材"], "000002": ["强题材"],
                "000003": ["弱题材"], "000004": ["弱题材"],
            },
        })
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)

    def test_compute_daily_metrics_and_leaders(self):
        self._seed()
        data = {
            "000001": bars("000001", [10, 10, 10, 10, 10, 11]),   # +10%
            "000002": bars("000002", [10, 10, 10, 10, 10, 10]),   # 0%
            "000003": bars("000003", [10, 10, 10, 10, 10, 9.8]),  # -2%
            "000004": bars("000004", [10, 10, 10, 10, 10, 9.6]),  # -4%
        }
        fake_store = mock.Mock()
        fake_store.load_many.return_value = data
        ts.MARKET_STORE = fake_store
        stats = ts.compute_daily(date="2026-12-06", verbose=False)
        self.assertEqual(stats["themes"], 2)
        daily = ts.load_daily()
        strong = daily["themes"]["强题材"]
        self.assertAlmostEqual(strong["pct1"], 5.0, places=2)
        self.assertEqual(strong["limit_up"], 1)
        self.assertEqual(strong["leaders"][0]["code"], "000001")
        self.assertEqual(strong["rank"], 1)
        weak = daily["themes"]["弱题材"]
        self.assertLess(weak["pct5"], 0)
        self.assertEqual(ts.theme_trend(1)[0]["theme"], "强题材")

    def test_match_leader_follower_and_weak(self):
        self._seed()
        data = {
            "000001": bars("000001", [10, 10, 10, 10, 10, 11]),
            "000002": bars("000002", [10, 10, 10, 10, 10, 10]),
            "000003": bars("000003", [10, 10, 10, 10, 10, 9.8]),
            "000004": bars("000004", [10, 10, 10, 10, 10, 9.6]),
        }
        fake_store = mock.Mock()
        fake_store.load_many.return_value = data
        ts.MARKET_STORE = fake_store
        ts.compute_daily(date="2026-12-06", verbose=False)

        leader = ts.match("000001", date="2026-12-06")
        self.assertEqual(leader["best_theme"], "强题材")
        self.assertTrue(leader["is_leader"])
        self.assertEqual(leader["style"], "龙头")

        follower = ts.match("000002", date="2026-12-06")
        self.assertEqual(follower["best_theme"], "强题材")
        self.assertFalse(follower["is_leader"])
        self.assertEqual(follower["style"], "跟风")

        weak = ts.match("000004", date="2026-12-06")
        self.assertEqual(weak["best_theme"], "弱题材")
        self.assertEqual(weak["style"], "弱势题材")

        self.assertEqual(ts.match("000001")["code"], "000001")


class LeaderCompareTest(unittest.TestCase):
    """与题材龙头横向比较：同步 / 劣跟风 / 涨少 / 跌多 / 龙头本身 分类。"""

    THEME = "白酒"
    LEADER = "600519"
    STOCK = "000858"
    R = [0.02, 0.03, -0.02, 0.05, 0.02, -0.01, 0.03, 0.025, -0.015, 0.04]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="theme-lc-")
        self._old = (ts.REGISTRY_JSON, ts.MEMBERSHIP_GZ, ts.DAILY_JSON,
                     ts.MARKET_STORE)
        ts.REGISTRY_JSON = os.path.join(self.tmp, "registry.json")
        ts.MEMBERSHIP_GZ = os.path.join(self.tmp, "membership.json.gz")
        ts.DAILY_JSON = os.path.join(self.tmp, "daily.json")
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)

    def tearDown(self):
        ts.REGISTRY_JSON, ts.MEMBERSHIP_GZ, ts.DAILY_JSON, ts.MARKET_STORE = self._old
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _seq(closes, start="2026-10-01"):
        out = []
        for i, c in enumerate(closes):
            d = (datetime.strptime(start, "%Y-%m-%d")
                 + timedelta(days=i)).strftime("%Y-%m-%d")
            out.append({"date": d, "close": float(c)})
        return out

    @staticmethod
    def _from_returns(rets, start=10.0):
        out = [start]
        for x in rets:
            out.append(round(out[-1] * (1 + x), 4))
        return out

    def _seed(self):
        ts._write_json(ts.REGISTRY_JSON, {"themes": {
            self.THEME: {"leaders": [{"code": self.LEADER, "name": "龙"}]}}})
        ts._write_gzip_json(ts.MEMBERSHIP_GZ, {"stock_themes": {
            self.LEADER: [self.THEME], self.STOCK: [self.THEME]}})
        ts._write_json(ts.DAILY_JSON, {"date": "2026-12-06", "themes": {
            self.THEME: {"hot": 5.0, "pct1": 2.0, "pct5": 5.0, "strong": True,
                         "leaders": [{"code": self.LEADER, "name": "龙"}],
                         "ths_leaders": []}}})
        ts._CACHE.clear()
        ts._MEMBERS_CACHE.update(sig=None, data=None)

    def _store(self, stock, leader):
        fake = mock.Mock()
        fake.load_many.return_value = {self.STOCK: self._seq(stock),
                                        self.LEADER: self._seq(leader)}
        ts.MARKET_STORE = fake
        return fake

    def _run(self, stock, leader):
        self._store(stock, leader)
        return ts.leader_compare(self.STOCK, theme=self.THEME, date="2026-12-06")

    def test_max_drawdown(self):
        # 峰值 13 后跌到 9：回撤 4/13
        self.assertAlmostEqual(ts._max_drawdown([10, 12, 11, 13, 9]),
                               4.0 / 13 * 100, places=4)
        self.assertEqual(ts._max_drawdown([10, 11, 12]), 0.0)   # 单调上行无回撤
        self.assertEqual(ts._max_drawdown([]), 0.0)

    def test_pearson(self):
        self.assertAlmostEqual(ts._pearson([1, 2, 3, 4], [2, 4, 6, 8]), 1.0, places=6)
        self.assertAlmostEqual(ts._pearson([1, 2, 3, 4], [4, 3, 2, 1]), -1.0, places=6)
        self.assertIsNone(ts._pearson([1, 1, 1], [1, 2, 3]))   # 常数序列方差为 0
        self.assertIsNone(ts._pearson([1, 2], [3, 4]))          # 样本不足

    def test_sync_when_keeps_up_and_holds_drawdown(self):
        self._seed()
        res = self._run(self._from_returns([x * 0.95 for x in self.R]),
                        self._from_returns(self.R))
        self.assertEqual(res["label"], "同步")
        self.assertFalse(res["bad_follower"])
        self.assertGreaterEqual(res["corr"], ts.LEADER_SYNC_CORR)

    def test_bad_follower_rise_less_and_drop_more(self):
        self._seed()
        res = self._run(self._from_returns([x * 0.3 if x > 0 else x * 1.5
                                            for x in self.R]),
                        self._from_returns(self.R))
        self.assertEqual(res["label"], "劣跟风(涨少跌多)")
        self.assertTrue(res["bad_follower"])
        self.assertLess(res["gain_ratio"], ts.LEADER_GAIN_OK)
        self.assertGreater(res["dd_ratio"], ts.LEADER_DD_OK)

    def test_follower_rise_less_only(self):
        self._seed()
        res = self._run(self._from_returns([x * 0.3 for x in self.R]),
                        self._from_returns(self.R))
        self.assertEqual(res["label"], "跟风(涨少)")
        self.assertTrue(res["bad_follower"])

    def test_follower_drop_more_only(self):
        self._seed()
        res = self._run(self._from_returns([x * 1.0 if x > 0 else x * 1.5
                                            for x in self.R]),
                        self._from_returns(self.R))
        self.assertEqual(res["label"], "跟风(跌多)")
        self.assertTrue(res["bad_follower"])

    def test_resilient_label_in_down_market(self):
        self._seed()
        rd = [-0.01, 0.005, -0.02, -0.02, 0.01, -0.02, -0.02, 0.01, -0.02, -0.01]
        res = self._run(self._from_returns([x * 0.3 for x in rd]),
                        self._from_returns(rd))
        self.assertEqual(res["label"], "同步(抗跌)")
        self.assertFalse(res["bad_follower"])

    def test_leader_itself(self):
        self._seed()
        res = ts.leader_compare(self.LEADER, theme=self.THEME, date="2026-12-06")
        self.assertEqual(res["label"], "龙头本身")
        self.assertFalse(res["bad_follower"])
        self.assertEqual(res["leader_code"], self.LEADER)

    def test_insufficient_common_bars(self):
        self._seed()
        fake = mock.Mock()
        fake.load_many.return_value = {self.STOCK: self._seq([10, 10.5]),
                                        self.LEADER: self._seq([10, 11])}
        ts.MARKET_STORE = fake
        res = ts.leader_compare(self.STOCK, theme=self.THEME, date="2026-12-06")
        self.assertEqual(res["label"], "无法比较")
        self.assertFalse(res["bad_follower"])

    def test_not_in_membership_returns_empty_with_leader_fields(self):
        self._seed()
        info = ts.match("999999", date="2026-12-06")
        self.assertEqual(info["themes"], [])
        self.assertIsNone(info["leader"])
        self.assertFalse(info["bad_follower"])

    def test_match_surfaces_bad_follower_without_overriding_theme_style(self):
        self._seed()
        self._store(self._from_returns([x * 0.3 if x > 0 else x * 1.5
                                        for x in self.R]),
                    self._from_returns(self.R))
        info = ts.match(self.STOCK, date="2026-12-06")
        self.assertTrue(info["bad_follower"])
        self.assertEqual(info["leader"]["label"], "劣跟风(涨少跌多)")
        # style 保留题材层面定位，不被劣跟风标签覆盖
        self.assertIn(info["style"], ("龙头", "跟风", "强相关", "弱势题材", "中性"))
        self.assertFalse(info["style"].startswith("劣跟风"))
        # 龙头本身不被标记为劣跟风
        leader_info = ts.match(self.LEADER, date="2026-12-06")
        self.assertEqual(leader_info["style"], "龙头")
        self.assertFalse(leader_info["bad_follower"])


class ThemeAttrPoolsTest(unittest.TestCase):
    def test_pools_for_prefers_membership(self):
        import theme_attr
        fake = mock.Mock()
        fake.load_membership.return_value = {
            "stock_themes": {"000001": ["T1"]},
        }
        fake.theme_members.return_value = {
            "T1": {"codes": ["000001", "000002"], "count": 2},
            "T2": {"codes": ["000003"], "count": 1},
        }
        with mock.patch.object(theme_attr, "_TS", fake):
            pools = theme_attr._pools_for("000001")
        self.assertEqual(pools, {"T1": ["000001", "000002"]})


class ThemeStyleTest(unittest.TestCase):
    """theme_attr._theme_style：完整输出龙头比较结论，无法比较时回退题材强弱。"""

    def _fake_ts(self, label, is_leader=False, strong=True, pct1=2.0, pct5=5.0):
        fake = mock.Mock()
        fake.load_membership.return_value = {"stock_themes": {"000858": ["白酒"]}}
        fake.theme_members.return_value = {}
        fake.theme_info.return_value = {"strong": strong, "pct1": pct1, "pct5": pct5}
        fake.is_theme_leader.return_value = is_leader
        fake.leader_compare.return_value = {"label": label, "bad_follower": False,
                                            "leader_code": "600519"}
        return fake

    def _style(self, **kw):
        import theme_attr
        fake = self._fake_ts(**kw)
        with mock.patch.object(theme_attr, "_TS", fake):
            return theme_attr._theme_style("000858", "白酒", "2026-12-07",
                                           stock_pct1=1.0)

    def test_leader_comparison_labels_pass_through(self):
        for label in ("同步", "同步(抗跌)", "跟风(涨少)", "跟风(跌多)",
                      "劣跟风(涨少跌多)", "不同步"):
            self.assertEqual(self._style(label=label), label)

    def test_leader_itself_maps_to_leader(self):
        self.assertEqual(self._style(label="龙头本身"), "龙头")

    def test_is_theme_leader_shortcut_wins(self):
        self.assertEqual(self._style(label="同步", is_leader=True), "龙头")

    def test_uncomparable_falls_back_to_follow(self):
        # 无法比较 → 回退：strong 且 stock_pct1(1.0) < theme.pct1(2.0) → 跟风
        self.assertEqual(self._style(label="无法比较", strong=True, pct1=2.0), "跟风")

    def test_uncomparable_falls_back_to_strong(self):
        self.assertEqual(self._style(label="无法比较", strong=True, pct1=0.5), "强相关")

    def test_uncomparable_weak_theme(self):
        self.assertEqual(self._style(label="无法比较", strong=False, pct5=-1.0),
                         "弱势题材")

    def test_display_style_membership(self):
        import theme_attr
        for s in ("龙头", "同步", "同步(抗跌)", "不同步", "跟风(涨少)",
                  "劣跟风(涨少跌多)", "强相关", "弱势题材"):
            self.assertTrue(theme_attr._is_display_style(s), s)
        self.assertFalse(theme_attr._is_display_style(""))
        self.assertFalse(theme_attr._is_display_style("中性"))


if __name__ == "__main__":
    unittest.main()
