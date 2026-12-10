#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pullback_strength.py —— 回调抗跌选强势票（通用模块，四模型/行业趋势共用）
==================================================================
用户定义（2026-12-10，源自量子科技11-27大涨后回调研究）：
  真龙头 = 启动涨得猛 + 回调跌得少 + 现价守住高点；
  跟风票 = 涨得猛但回调打回原形（涨少跌多）。
  在三大模型筛出的样本票里跑这套判断，快速识别强势票。

判定基准：个股自身启动后高点（用户2026-12-10选定），看高点之后的最大回撤。

接口：
  from pullback_strength import judge_codes, judge_one
  rows = judge_codes(["603919","000066"], end="2026-12-09")
  # rows = [{code,name,launch,hi_dt,mdd,now_dd,ret5,score,tag}, ...] 按score降序

  r = judge_one("603919", end="2026-12-09")

独立运行：
  python3 common/pullback_strength.py 603919 000066 --date 2026-12-09
"""
import os
import sys
import json
import argparse

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO)
sys.path.insert(0, os.path.join(_REPO, "common"))

import numpy as np

try:
    import market_store as _MS
    _CM = _MS.MarketStore()
except Exception as _e:
    _CM = None
    print("[pullback_strength] MarketStore 初始化失败: %s" % _e, file=sys.stderr)

# 名字来源：台账 picks 里的 name（比 universe 更准）
_NAME_CACHE = None


def _name_map():
    global _NAME_CACHE
    if _NAME_CACHE is not None:
        return _NAME_CACHE
    names = {}
    import glob
    for f in glob.glob(os.path.join(_REPO, "common", "state", "recommendations", "*", "*.json")):
        try:
            for p in json.load(open(f, encoding="utf-8")).get("picks", []):
                if p.get("code") and p.get("name"):
                    names[str(p["code"]).lstrip("shsz")[-6:]] = p["name"]
        except Exception:
            pass
    try:
        d = json.load(open(os.path.join(_REPO, "stock-v3", "今日推荐.json"), encoding="utf-8"))
        for p in d.get("PICKS", []):
            c = str(p.get("code", "")).lstrip("shsz")[-6:]
            if c and p.get("name"):
                names[c] = p["name"]
    except Exception:
        pass
    _NAME_CACHE = names
    return names


def _norm(code):
    return str(code).strip().lower().lstrip("shsz")[-6:]


def analyze(codes, end=None, lookback=30):
    """检测每只票最近启动高点→回调质量。end=None 取最新交易日。"""
    if _CM is None:
        return []
    names = _name_map()
    rows = []
    for raw in codes:
        c = _norm(raw)
        if not c or not c.isdigit():
            continue
        bars = _CM.load_bars(c, end=end, count=lookback) if end else _CM.load_bars(c, count=lookback)
        if not bars or len(bars) < 15:
            continue
        d = {str(x["date"])[:10]: x for x in bars}
        dates = sorted(d)
        closes = [float(d[dt]["close"]) for dt in dates]
        # 最近高点：排除最后2日（保证有回调观察期）
        seg = dates[:-2] if len(dates) > 6 else dates
        if not seg:
            continue
        hi_dt = max(seg, key=lambda x: float(d[x]["close"]))
        hi = float(d[hi_dt]["close"])
        hi_i = dates.index(hi_dt)
        if hi <= 0:
            continue
        cur = closes[-1]
        # 启动强度：高点前20日涨幅
        pre_i = max(0, hi_i - 20)
        launch = (hi / closes[pre_i] - 1) * 100 if closes[pre_i] > 0 else 0.0
        # 高点后最大回撤 + 当前回撤
        after = closes[hi_i:]
        mdd = (min(after) / hi - 1) * 100
        now_dd = (cur / hi - 1) * 100
        days_after = len(after) - 1
        ret5 = (cur / closes[-6] - 1) * 100 if len(closes) > 6 else 0.0
        rows.append({"code": c, "name": names.get(c, c), "hi": round(hi, 2),
                     "hi_dt": hi_dt, "launch": round(launch, 1),
                     "mdd": round(mdd, 1), "now_dd": round(now_dd, 1),
                     "days": days_after, "ret5": round(ret5, 1)})
    return rows


def judge(rows):
    """评分打标：启动强 + 回调浅(抗跌) + 现价守高点 + 近5日强。"""
    for r in rows:
        s = 0
        s += 2 if r["launch"] >= 25 else (1 if r["launch"] >= 12 else 0)
        s += 2 if r["mdd"] >= -5 else (1 if r["mdd"] >= -12 else (-1 if r["mdd"] <= -20 else 0))
        s += 2 if r["now_dd"] >= -3 else (1 if r["now_dd"] >= -8 else (-1 if r["now_dd"] <= -15 else 0))
        s += 1 if r["ret5"] >= 3 else (0 if r["ret5"] >= -3 else -1)
        r["score"] = s
        r["tag"] = "★强势" if s >= 5 else ("准强势" if s >= 3 else ("观察" if s >= 1 else "×弱势"))
    rows.sort(key=lambda x: (-x["score"], x["now_dd"]))
    return rows


def judge_codes(codes, end=None, lookback=30):
    return judge(analyze(codes, end=end, lookback=lookback))


def judge_one(code, end=None, lookback=30):
    rows = judge_codes([code], end=end, lookback=lookback)
    return rows[0] if rows else None


def short_tag(code, end=None, lookback=30):
    """给推送用的极简标注：★强势/准强势/×弱势（无则返回空）。"""
    r = judge_one(code, end=end, lookback=lookback)
    if not r:
        return ""
    return {"★强势": "↗强势", "准强势": "↗偏强", "×弱势": "↘弱势"}.get(r["tag"], "")


def tag_codes_with_strength(codes, date=None, lookback=30):
    """四模型统一标签入口：theme_attr题材标签 + 回调抗跌强势标注。
    返回 {code: "题材·R数值·涨段·跌段·↗强势"}；theme_attr 失败时退回纯强势标注；
    两者都失败返回空。供四模型当日段与历史跟踪段共用。"""
    out = {}
    base_tags = {}
    try:
        import theme_attr as _ta
        base_tags = _ta.tag_codes(list(codes), date=date) or {}
    except Exception:
        base_tags = {}
    strength = {}
    try:
        for r in judge_codes(codes, end=date, lookback=lookback):
            st = {"★强势": "↗强势", "准强势": "↗偏强", "×弱势": "↘弱势"}.get(r.get("tag"), "")
            if st:
                strength[r["code"]] = st
    except Exception:
        strength = {}
    for raw in codes:
        c = _norm(raw)
        base = base_tags.get(c, "")
        st = strength.get(c, "")
        if base and st:
            out[c] = base + "·" + st
        elif base:
            out[c] = base
        elif st:
            out[c] = st
    return out


def main():
    ap = argparse.ArgumentParser(description="回调抗跌选强势票")
    ap.add_argument("codes", nargs="*", help="股票代码")
    ap.add_argument("--date", default=None, help="截止日期 YYYY-MM-DD")
    a = ap.parse_args()
    rows = judge_codes(a.codes, end=a.date)
    print("%-11s %-7s %7s %6s %8s %8s %7s %4s %s" % (
        "股票", "代码", "启动%", "高点日", "最大回撤", "现回撤", "近5日%", "评分", "判定"))
    print("-" * 74)
    for r in rows:
        print("%-11s %-7s %+7.1f %6s %+8.1f %+8.1f %+7.1f %4d %s" % (
            r["name"][:10], r["code"], r["launch"], r["hi_dt"][5:],
            r["mdd"], r["now_dd"], r["ret5"], r["score"], r["tag"]))


if __name__ == "__main__":
    main()
