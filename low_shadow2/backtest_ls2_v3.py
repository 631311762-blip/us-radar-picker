#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
低位上影线模型2 · V3 前置特征过滤 · 全样本 v3.0 回测
=====================================================
策略：核心 detect()（低位60日+阴线长上影+放量）信号日照常出信号 T，
在 T 日收盘用「提示日之前1-3天」的开盘跳空、上下影线、成交量特征过滤：
  G 高分蓄势（覆盖黄金2样本）：T-1振幅≥5% 且 模型当日评分≥95
  B 前3日急跌反抽：T-3涨跌幅≤-7.3% 且 T-1量比(T-1/T-2)≥0.8 且 T-1上影线≥0.5%
交易口径（common/BACKTEST_SPEC_v3.md）：T+1开盘买、T+3收盘卖、扣费0.16%，
基准沪深300同窗口；全市场全样本不截断；6仓等权组合回撤。

运行: python3 low_shadow2/backtest_ls2_v3.py
输出: low_shadow2/ls2_v3_result.json
"""
import glob
import gzip
import json
import os
import sys
import time
from collections import defaultdict

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, os.path.join(REPO, "stock-v3"))
sys.path.insert(0, REPO)

import low_shadow2_screener as ls   # noqa: E402
import backtest_spec_v3 as spec     # noqa: E402

END = "2026-12-18"
SUB_START = "2025-01-01"
GOLDEN = [("002384", "2026-11-12", "东山精密"), ("300870", "2026-11-12", "欧陆通")]


def load_all():
    rows = []
    for y in ("2024", "2025", "2026"):
        for f in sorted(glob.glob(os.path.join(REPO, "common/state/market_daily", y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if d > END:
                continue
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                df = pd.read_csv(fh, dtype={"code": str},
                                 usecols=["code", "date", "open", "high", "low", "close", "volume"])
            rows.append(df)
    df = pd.concat(rows, ignore_index=True)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df.drop_duplicates(["code", "date"]).sort_values(["code", "date"])
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    names = {str(u["code"]).zfill(6): u.get("name", "") for u in uni}
    return df, names


def portfolio_mdd(rows, slots=6):
    s = sorted(rows, key=lambda r: (r["S"], r["code"]))
    active, trades = [], []
    for r in s:
        b = r["buy_date"]
        active = [a for a in active if a[0] > b]
        if len(active) >= slots:
            continue
        active.append((r["sell_date"], r["ret"]))
        trades.append((r["sell_date"], r["ret"]))
    eq = peak = 1.0
    mdd = 0.0
    for _, ret in sorted(trades, key=lambda x: x[0]):
        eq += eq * (1.0 / slots) * ret / 100.0
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1.0)
    return round(mdd * 100.0, 2), len(trades)


def evaluate(rows, years, universe_count, verbose=False):
    samples = [{"ret": r["ret"], "excess": r["excess"], "signal": r["S"]} for r in rows]
    mdd, acc = portfolio_mdd(rows)
    res = spec.evaluate(samples, years=years, universe_count=universe_count,
                        max_dd_override=mdd, verbose=verbose)
    res["mdd_slots"] = 6
    res["mdd_accepted"] = acc
    return res


def main():
    t0 = time.time()
    df_all, names = load_all()
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    codes = [str(u["code"]).zfill(6) for u in uni]
    df = df_all[df_all["code"].isin(codes)]
    hs = json.load(open(os.path.join(REPO, "common/state/hs300_daily.json"), encoding="utf-8"))["data"]
    hs_o = {x["date"]: x["open"] for x in hs}
    hs_c = {x["date"]: x["close"] for x in hs}
    print("loaded rows=%d universe=%d (%.1fs)" % (len(df), len(codes), time.time() - t0), flush=True)
    rows = []
    core_n = 0
    for code, g in df.groupby("code", sort=False):
        g = g.sort_values("date").reset_index(drop=True)
        if len(g) < 70:
            continue
        dates = g["date"].tolist()
        gd = g.rename(columns={"volume": "vol"})
        d = ls.detect(g[["date", "open", "high", "low", "close", "volume"]].rename(columns={"volume": "vol"}))
        sig_idx = np.where(d["sig"].to_numpy())[0]
        for i in sig_idx:
            core_n += 1
            if i < 5 or i + 3 >= len(g):
                continue
            pf = ls.prior_feats_from_df(gd, int(i))
            r = d.iloc[i]
            if not ls.pass_filter_v3(r, pf):
                continue
            buy_i, sell_i = i + 1, i + 3
            bd, sd = dates[buy_i], dates[sell_i]
            if bd not in hs_o or sd not in hs_c or float(g["open"].iloc[buy_i]) <= 0:
                continue
            ret = (float(g["close"].iloc[sell_i]) / float(g["open"].iloc[buy_i]) - 1) * 100 - spec.FEE * 100
            bench = (hs_c[sd] / hs_o[bd] - 1) * 100
            G = ls.score(r) >= ls.FILTER_V3["score_min"] and pf and pf.get("p_amp1", 0) >= ls.FILTER_V3["amp1_min"]
            B = (pf and pf.get("p_chg3", 0) <= ls.FILTER_V3["chg3_max"]
                 and pf.get("p_vr1", 0) >= ls.FILTER_V3["vr1_min"]
                 and pf.get("p_upper1", 0) >= ls.FILTER_V3["upper1_min"])
            rows.append(dict(
                code=code, name=names.get(code, ""), S=dates[int(i)], buy_date=bd, sell_date=sd,
                ret=round(float(ret), 4), excess=round(float(ret - bench), 4),
                pct=round(float(r["pct"]), 2), score=round(float(ls.score(r)), 1),
                upper_pct=round(float(r["upper_pct"]) * 100, 2),
                pos60=round(float(r["pos60"]) * 100, 1),
                vol_ratio=round(float(r["vol_ratio"]), 2),
                prior2_cum=round(float(r["prior2_cum"]) * 100, 2),
                branch=("G" if G else "") + ("+B" if B else "") if not (G and B) else "G+B",
                branches=[k for k, ok in (("G", G), ("B", B)) if ok],
                pf=pf,
            ))
    rows.sort(key=lambda r: (r["S"], r["code"]))
    print("core=%d confirmed=%d (%.1fs)" % (core_n, len(rows), time.time() - t0), flush=True)

    first_s, last_s = rows[0]["S"], rows[-1]["S"]
    years = round((pd.Timestamp(last_s) - pd.Timestamp(first_s)).days / 365.25, 2)
    full = evaluate(rows, max(2.0, years), len(codes), verbose=True)
    sub = evaluate([r for r in rows if r["S"] >= SUB_START], 2.0, len(codes), verbose=False)
    branch = {}
    for b in ("G", "B"):
        br = [r for r in rows if b in r["branches"]]
        if br:
            e = evaluate(br, max(2.0, years), len(codes), verbose=False)
            branch[b] = {"n": len(br), "win": round(e["win"], 2), "exp": round(e["exp"], 3),
                         "t": round(e["t"], 2), "max_dd": round(e["max_dd"], 2),
                         "qualified": e["qualified"]}
    yearly = {}
    for y in ("2024", "2025", "2026"):
        yr = [r for r in rows if r["S"].startswith(y)]
        if yr:
            arr = np.array([r["ret"] for r in yr])
            yearly[y] = {"n": len(yr), "win": round(float((arr > 0).mean() * 100), 2),
                         "exp": round(float(arr.mean()), 3), "t": round(spec.tstat(arr), 2)}
    monthly = defaultdict(list)
    for r in rows:
        monthly[r["S"][:7]].append(r["ret"])
    worst = sorted(((k, len(v), round(float(np.mean(v)), 2)) for k, v in monthly.items()),
                   key=lambda x: x[2])[:6]

    # 黄金样本回归（直接调用生产 detect + prior_feats_from_df + pass_filter_v3）
    gold = []
    for code, tday, nm in GOLDEN:
        g = df_all[df_all["code"] == code].sort_values("date").reset_index(drop=True)
        gd = g.rename(columns={"volume": "vol"})
        d = ls.detect(g[["date", "open", "high", "low", "close", "volume"]].rename(columns={"volume": "vol"}))
        idxs = [i for i in range(len(d)) if str(d["date"].iloc[i].date()) == tday]
        hit, br, sc, pf = False, None, None, None
        if idxs:
            i = idxs[0]
            r = d.iloc[i]
            pf = ls.prior_feats_from_df(gd, i)
            sc = round(float(ls.score(r)), 1)
            if bool(r["sig"]) and ls.pass_filter_v3(r, pf):
                hit = True
                G = sc >= ls.FILTER_V3["score_min"] and pf.get("p_amp1", 0) >= ls.FILTER_V3["amp1_min"]
                B = (pf.get("p_chg3", 0) <= ls.FILTER_V3["chg3_max"]
                     and pf.get("p_vr1", 0) >= ls.FILTER_V3["vr1_min"]
                     and pf.get("p_upper1", 0) >= ls.FILTER_V3["upper1_min"])
                br = "G" if G else "B"
        match = [r for r in rows if r["code"] == code and r["S"] == tday]
        gold.append({"代码": code, "名称": nm, "提示日T": tday, "规则命中": hit,
                     "分支": br, "评分": sc, "前1日振幅": pf and pf.get("p_amp1"),
                     "前1日上影": pf and pf.get("p_upper1"), "前1日量比": pf and pf.get("p_vr1"),
                     "前3日涨跌": pf and pf.get("p_chg3"),
                     "净收益": match[0]["ret"] if match else None,
                     "买入日": match[0]["buy_date"] if match else None,
                     "卖出日": match[0]["sell_date"] if match else None})

    out = {
        "模型": "低位上影线模型2", "版本": "V3-前1~3日特征过滤（2026-12-19）",
        "脚本": "low_shadow2/backtest_ls2_v3.py",
        "生产函数": "low_shadow2_screener.pass_filter_v3 + prior_feats_from_df",
        "规范": "common/BACKTEST_SPEC_v3.md + common/backtest_spec_v3.py（2026-12-19修正标准）",
        "策略说明": {
            "基础信号": "detect() 低位60日+阴线长上影+放量 核心信号（口径未改）",
            "过滤时点": "提示日T收盘（仅使用T-3~T-1已知行情，无前视）",
            "交易口径": "T+1开盘买、T+3收盘卖、扣费0.16%；基准沪深300同窗口",
            "分支": {
                "G": "T-1振幅≥5% 且 模型评分≥95（覆盖东山精密/欧陆通2黄金样本）",
                "B": "T-3涨跌幅≤-7.3% 且 T-1量比(较T-2)≥0.8 且 T-1上影线≥0.5%",
            },
            "参数": ls.FILTER_V3,
        },
        "数据口径": {
            "样本池": "common/state/universe.json 全市场%d只" % len(codes),
            "核心信号数": core_n,
            "行情": "common/state/market_daily (2024-01~2026-12)",
            "基准": "沪深300 common/state/hs300_daily.json 同窗口",
            "买入": "提示日T后第1个交易日开盘", "卖出": "T+3收盘", "费用": "0.16%往返",
            "回撤口径": "6仓等权组合（满仓跳过，按卖出日结算）",
        },
        "区间": "%s~%s (%.2f年)" % (first_s, last_s, years),
        "全样本": full,
        "子区间_2025-01_2026-12": sub,
        "分支": branch,
        "分年": yearly,
        "最差月前6": [{"月": k, "n": n, "均净收益": m} for k, n, m in worst],
        "黄金样本回归": gold,
        "黄金样本通过": sum(1 for g in gold if g["规则命中"]),
    }
    path = os.path.join(HERE, "ls2_v3_result.json")
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", path, "golden", out["黄金样本通过"], "/", len(GOLDEN), flush=True)


if __name__ == "__main__":
    main()
