#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
theme_attr.py —— 通用个股题材归属判定（四大模型共用）
=========================================================
给定一批信号票 code，回答：跟谁走（题材池相关系数）、是强是弱（爆发期/退潮期超额）。
产出「每只票一行精简标签」，直接拼进各模型微信推送。

设计原则：
  1. 完全基于共享K线（MarketStore），不访问外网，云端/本地一致。
  2. 按天缓存到 common/state/theme_attr/YYYY-MM-DD.json，四个模型只算一次。
  3. 失败安全：任何异常返回空标签，绝不阻断选股与推送主流程。

接口：
  from theme_attr import tag_codes
  tags = tag_codes(["000628","002077"], date="2026-12-07")   # -> {code: "鸿蒙/华为·r0.69弱势跟随"}
  标签文本 = tags.get(code, "")

独立运行：
  python3 common/theme_attr.py 000628 002077 --date 2026-12-07
"""
import os
import sys
import json
import gzip
import glob
import csv
import argparse
from datetime import datetime

import numpy as np

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO)
sys.path.insert(0, os.path.join(_REPO, "common"))

try:
    import market_store as mstore
    _CM = mstore.MarketStore()
except Exception as _e:
    _CM = None
    print("[theme_attr] MarketStore 初始化失败: %s" % _e, file=sys.stderr)

CACHE_DIR = os.path.join(_REPO, "common", "state", "theme_attr")
MIN_DAYS = 8
LOOKBACK = 30            # 回溯交易日数

# 题材归属门槛（防止"矮子里拔将军"硬套：r 落在噪声区时，最高者也不代表真实题材）
# 1) 相关系数必须在强相关区，否则走势相似 ≠ 题材归属（如安琪酵母→证券 r0.45）
# 2) 第一名必须显著领先第二名，否则多个题材 r 接近，属于挑不出代表的情况
R_MIN = 0.60             # 题材相关性硬门槛，低于此值不显示题材标签
LEAD_MIN = 0.10          # 第一名 r 需领先第二名的幅度，不足视为噪声并列
HIGH_CORR_EXEMPT = 0.75  # r 高于此值直接判定强相关，豁免领先度校验（鸿蒙/算力池共享成分股，高 r 时天然难拉开差距）

# ============ 题材对标池（新浪6位代码，与本地工具一致） ============
POOLS = {
    "算力/AI算力": ["600839", "002261", "000158", "300339", "301236", "000977", "603019"],
    "鸿蒙/华为":  ["300339", "000158", "002261", "688609", "003096"],
    "人工智能":   ["002230", "300418", "601360", "300459", "688787"],
    "功率半导体": ["600460", "688347", "300373", "603290", "605111"],
    "半导体设计": ["688981", "002049", "603501", "300661", "688008"],
    "机器人":     ["300124", "688017", "002747", "002050", "603728"],
    "光伏":       ["601012", "600438", "300274", "002459", "688599"],
    "锂电":       ["300750", "300014", "002460", "002466", "002074"],
    "军工":       ["600760", "002179", "600893", "600150", "000768"],
    "医药/创新药": ["600276", "603259", "600196", "688235", "300760"],
    "白酒消费":   ["600519", "000858", "000568", "002304", "600809"],
    "证券":       ["600030", "300059", "601688", "601211", "002736"],
    "建筑施工":   ["601668", "600039", "000498", "600820", "600502"],
    "数据要素":   ["603881", "300212", "002368", "000032", "002401"],
    "有色资源":   ["601899", "603993", "601600", "600111", "000630"],
    "房地产":     ["000002", "600048", "001979", "601155", "600606"],
}


def _code(x):
    return str(x).strip().zfill(6)


def _cache_path(date):
    return os.path.join(CACHE_DIR, (date or "latest") + ".json")


def _load_cache(date):
    try:
        with open(_cache_path(date), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _save_cache(date, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(date) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _cache_path(date))
    except Exception as e:
        print("[theme_attr] 缓存写入失败(不影响判定): %s" % e, file=sys.stderr)


# 一次性批量加载缓存：避免对题材池每只票逐只调用 load_bars（后者每次全量扫描
# 全部日分片，80只 × 25s 会跑到 workflow 超时）。由 _load_batch() 填充。
_BATCH_CACHE = {}


def _bars_to_series(bars):
    out = []
    for b in bars or []:
        try:
            out.append((str(b.get("date", ""))[:10], float(b["close"])))
        except Exception:
            continue
    return out


def _load_batch(codes, end, count=LOOKBACK):
    """一次性从共享K线批量加载所有票的收盘序列，只扫描一次分片。"""
    global _BATCH_CACHE
    if _CM is None or not codes:
        return
    try:
        many = _CM.load_many([_code(c) for c in codes], end=end, count=count)
    except Exception as e:
        print("[theme_attr] 批量加载失败: %s" % e, file=sys.stderr)
        return
    for c, bars in (many or {}).items():
        _BATCH_CACHE[c] = dict(_bars_to_series(bars))


def _close_series(code, end, count=LOOKBACK):
    """从共享K线取收盘价序列 [(date_str, close)]，优先读批量缓存。"""
    c = _code(code)
    if c in _BATCH_CACHE:
        return list(_BATCH_CACHE[c].items())
    if _CM is None:
        return []
    try:
        bars = _CM.load_bars(code, end=end, count=count)
    except Exception:
        return []
    return _bars_to_series(bars)


def _series_map(codes, end, count=LOOKBACK):
    return {c: dict(_close_series(c, end, count)) for c in codes}


def _corr(da, db):
    """按共同日期对齐算日收益皮尔逊"""
    common = sorted(set(da) & set(db))
    if len(common) < MIN_DAYS:
        return None
    ra, rb = [], []
    for i in range(1, len(common)):
        p0, p1 = common[i - 1], common[i]
        if da[p0] <= 0 or db[p0] <= 0:
            continue
        ra.append(da[p1] / da[p0] - 1)
        rb.append(db[p1] / db[p0] - 1)
    if len(ra) < MIN_DAYS - 1:
        return None
    a, b = np.array(ra), np.array(rb)
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _seg(da, db):
    """分段归因：以题材池累计涨幅峰值为界"""
    common = sorted(set(da) & set(db))
    if len(common) < MIN_DAYS:
        return None
    pa, pb = [da[d] for d in common], [db[d] for d in common]
    cum_b = np.cumsum([pb[i] / pb[i - 1] - 1 for i in range(1, len(pb))])
    peak = int(np.argmax(cum_b)) + 1
    if peak <= 0 or peak >= len(common):
        return None
    pool_up = (pb[peak] / pb[0] - 1) * 100
    stock_up = (pa[peak] / pa[0] - 1) * 100
    pool_dn = (pb[-1] / pb[peak] - 1) * 100
    stock_dn = (pa[-1] / pa[peak] - 1) * 100
    return {"up": stock_up - pool_up, "dn": stock_dn - pool_dn,
            "peak": common[peak]}


def _level(corr, seg):
    if corr is None:
        return "数据不足", ""
    if corr < 0.30:
        return "独立", "r%.2f" % corr
    if corr < 0:
        return "反向", "r%.2f" % corr
    if seg is None:
        return "同步", "r%.2f" % corr
    up, dn = seg["up"], seg["dn"]
    if up > 5 and dn > -3:
        return "领涨", "r%.2f" % corr
    if up > 5:
        return "高弹性", "r%.2f" % corr
    if up < -6 or dn < -5:
        return "弱势", "r%.2f" % corr
    return "同步", "r%.2f" % corr


def _tag_text(theme, level, meta):
    """精简标签：题材·r0.69弱势跟随"""
    return "%s·%s%s" % (theme, meta, level)


def analyze_one(code, end, pool_series):
    """单只票判定，返回 {题材,相关,定位,标签}"""
    da = _close_series(code, end)
    if len(da) < MIN_DAYS:
        return None
    ds = dict(da)
    scored = []
    for theme, members in POOLS.items():
        # 题材池等权价格 = 成员归一化收盘均值
        member_maps = [pool_series.get(m) for m in members]
        member_maps = [m for m in member_maps if m]
        if not member_maps:
            continue
        dates = sorted(set(ds) & set.intersection(*[set(m) for m in member_maps]))
        if len(dates) < MIN_DAYS:
            continue
        eq = {}
        for d in dates:
            vals = [m[d] for m in member_maps if d in m and m[d] > 0]
            if vals:
                eq[d] = float(np.mean(vals))
        if len(eq) < MIN_DAYS:
            continue
        c = _corr(ds, eq)
        if c is None:
            continue
        scored.append((c, theme, eq))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    corr, theme, eq = scored[0]
    # 双门槛：r 低于强相关区、或第一名未显著领先第二名，均视为噪声，不硬套题材
    lead = corr - scored[1][0] if len(scored) > 1 else 1.0
    need_lead = corr < HIGH_CORR_EXEMPT   # 高相关直接豁免领先度校验
    if corr < R_MIN or (need_lead and lead < LEAD_MIN):
        return {"题材": "", "相关": round(corr, 3), "定位": "独立",
                "标签": "", "爆发超额": None, "退潮超额": None,
                "原因": "r低于%.2f或领先不足%.2f" % (R_MIN, LEAD_MIN),
                "全排名": [{"题材": t, "r": round(c, 3)} for c, t, _ in scored]}
    seg = _seg(ds, eq)
    level, meta = _level(corr, seg)
    return {"题材": theme, "相关": round(corr, 3), "定位": level,
            "标签": _tag_text(theme, level, meta),
            "爆发超额": round(seg["up"], 1) if seg else None,
            "退潮超额": round(seg["dn"], 1) if seg else None,
            "全排名": [{"题材": t, "r": round(c, 3)} for c, t, _ in scored]}


def _as_label(v):
    """缓存里存的是完整判定dict，对外主接口只暴露精简标签字符串"""
    if isinstance(v, dict):
        return v.get("标签", "")
    return str(v) if v else ""


def tag_codes(codes, date=None):
    """主接口：{code: 精简标签字符串}。失败安全，任何异常都返回已算出的部分。"""
    codes = [_code(c) for c in codes if str(c).strip()]
    if not codes:
        return {}
    date = date or datetime.now().strftime("%Y-%m-%d")
    cache = _load_cache(date) or {}
    cached = cache.get("tags", {})
    need = [c for c in codes if c not in cached]
    if not need:
        return {c: _as_label(cached[c]) for c in codes if c in cached}

    # 一次性批量加载：待判定票 + 全部题材池成员，只扫描一次分片（性能关键）。
    pool_codes = sorted({m for members in POOLS.values() for m in members})
    all_codes = sorted(set(need) | set(pool_codes))
    _load_batch(all_codes, end=date)
    try:
        pool_series = _series_map(pool_codes, end=date)
    except Exception as e:
        print("[theme_attr] 题材池数据加载失败: %s" % e, file=sys.stderr)
        pool_series = {}

    for c in need:
        try:
            r = analyze_one(c, date, pool_series)
            if r:
                cached[c] = r
        except Exception as e:
            print("[theme_attr] %s 判定异常: %s" % (c, e), file=sys.stderr)

    _save_cache(date, {"date": date, "tags": cached})
    return {c: _as_label(cached[c]) for c in codes if c in cached and cached[c]}


def detail_codes(codes, date=None):
    """返回完整判定明细（供报告用）"""
    codes = [_code(c) for c in codes if str(c).strip()]
    date = date or datetime.now().strftime("%Y-%m-%d")
    cache = _load_cache(date) or {}
    cached = cache.get("tags", {})
    return {c: cached.get(c) for c in codes}


def main():
    ap = argparse.ArgumentParser(description="通用个股题材归属判定（共享K线）")
    ap.add_argument("codes", nargs="+", help="股票代码")
    ap.add_argument("--date", help="截止日期 YYYY-MM-DD，默认今天")
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    tags = tag_codes(args.codes, date=date)
    details = detail_codes(args.codes, date=date)
    for c in args.codes:
        c = _code(c)
        d = details.get(c)
        if d:
            print("%s  %s  | 爆发期超额%s%% 退潮期超额%s%%" %
                  (c, d["标签"], d.get("爆发超额"), d.get("退潮超额")))
        elif c in tags:
            print("%s  %s" % (c, tags[c]))
        else:
            print("%s  数据不足" % c)


if __name__ == "__main__":
    main()
