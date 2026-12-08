# -*- coding: utf-8 -*-
"""同花顺题材库回归测试：全部离线，不访问同花顺。"""
import os
import shutil
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
