#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""峨眉观察池 R4.2 分支（A9+B2_9，404条方案）· 全样本回测

口径与 backtest_emei.py 一致：
  · 样本池：common/state/universe.json 全市场（剔除 ST/立信/监管/次新）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz（2024-01-02 起预热）
  · 基准：common/state/hs300_daily.json（沪深300，同窗口）
  · 区间：2024-06-01 ~ 2026-12-18（2.55年）
  · 基础：R4.1 压力线观察池（detect_observe_r4）
  · 分支：A9 均线刚拐头·贴线突破 / B2 中继整理·标准放量（剔除A9后）
  · 买卖：T+1 开盘买、T+5 收盘卖，扣费 0.16%
  · 防前视：逐信号截断到 T 日收盘，用生产函数 detect_observe_r4 重算并比对

运行: python3 emei/backtest_r42.py
输出: emei/backtest_r42_result.json
"""
import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np
import pandas as pd

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "emei"))
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, REPO)

import emei_model as emei            # noqa: E402
import backtest_spec_v3 as spec      # noqa: E402
import backtest_emei as bt           # noqa: E402

START = "2024-06-01"
END = "2026-12-18"
YEARS = 2.55
SLOTS = 6
FEE = spec.FEE
N_TRIALS = 5000       # 本轮 R4.1 全特征分支探索的组合量级（保守披露）
N_PARAMS = len(emei.OBSERVE_R42_PARAMS)

CALIBRATION = [
    ("000888", "峨眉山", "2026-12-08"),
    ("688435", "英方软件", "2026-12-18"),
    ("300949", "奥雅股份", "2026-10-21"),
    ("300386", "飞天诚信", "2026-08-18"),
    ("300386", "飞天诚信", "2026-12-04"),
    ("688030", "山石网科", "2026-12-01"),
]


def _work(item):
    code, name, bars, cal, hs_open, hs_close = item
    if len(bars) < 35:
        return {"rows": [], "base": 0, "excluded": 0, "prefix_fail": 0}
    f = emei.compute_features(bars)
    if not f:
        return {"rows": [], "base": 0, "excluded": 0, "prefix_fail": 0}
    n = f["n"]
    dates, c, h, l = f["dates"], f["c"], f["h"], f["l"]
    vr, upper, h_pct = f["vr"], f["upper"], f["h_pct"]
    cs = pd.Series(c)
    p20s = cs.shift(1).rolling(emei.OBSERVE_R4_PARAMS["pressure_lookback"]).max().values
    p30s = cs.shift(1).rolling(emei.OBSERVE_R4_PARAMS["pressure_fallback_lookback"]).max().values
    date_to_i = {d: i for i, d in enumerate(dates)}
    cal_idx = {d: i for i, d in enumerate(cal)}
    rp = emei.OBSERVE_R4_PARAMS
    rows, base_n, excluded_n, prefix_fail = [], 0, 0, 0
    for t in range(30, n):
        T = dates[t]
        if not (START <= T <= END):
            continue
        if not (np.isfinite(vr[t]) and vr[t] >= rp["vr_min"]):
            continue
        if not (np.isfinite(upper[t]) and upper[t] >= rp["upper_min"]):
            continue
        if not (np.isfinite(h_pct[t]) and h_pct[t] >= rp["high_pct_min"]):
            continue
        p20, p30 = float(p20s[t]), float(p30s[t])
        if not (np.isfinite(p20) and np.isfinite(p30)):
            continue
        prev_close = float(c[t - 1])
        P = p20 if p20 > prev_close else p30
        if not (np.isfinite(P) and P > 0):
            continue
        if not (h[t] > P and c[t] < P):
            continue
        # 生产函数在截断K线上重算：同时完成防前视前缀验证 + 分支分类
        res = emei.detect_observe_r4(bars[:t + 1], code, name)
        if not res or res.get("tip_date") != T:
            prefix_fail += 1
            continue
        base_n += 1
        if not res.get("r42_branch"):
            excluded_n += 1
            continue
        ci = cal_idx.get(T)
        if ci is None or ci + 5 >= len(cal):
            continue
        buy_date, sell_date = cal[ci + 1], cal[ci + 5]
        if buy_date not in date_to_i or sell_date not in date_to_i:
            continue
        base = float(f["o"][date_to_i[buy_date]])
        sell = float(f["c"][date_to_i[sell_date]])
        if base <= 0:
            continue
        ret = float(spec.net_return(base, sell, FEE))
        if buy_date in hs_open and sell_date in hs_close:
            bench = (hs_close[sell_date] / hs_open[buy_date] - 1) * 100
            excess = float(ret - bench)
        else:
            excess = None
        rec = dict(res)
        rec.update({
            "branch": res["r42_branch"],
            "buy_date": buy_date, "sell_date": sell_date,
            "buy_price": round(base, 2), "sell_price": round(sell, 2),
            "ret": ret, "excess": excess, "prefix_ok": True,
        })
        rows.append(rec)
    return {"rows": rows, "base": base_n, "excluded": excluded_n,
            "prefix_fail": prefix_fail}


def _stats(rows):
    if not rows:
        return {"n": 0}
    r = np.array([x["ret"] for x in rows], dtype=float)
    tval = float(r.mean() / (r.std(ddof=1) / np.sqrt(len(r)))) if len(r) >= 2 and r.std(ddof=1) > 0 else 0.0
    m = pd.DataFrame({"ym": [x["tip_date"][:7] for x in rows], "ret": r})
    mg = m.groupby("ym").ret.mean()
    return {
        "n": len(rows),
        "win": round(float(100 * (r > 0).mean()), 2),
        "exp": round(float(r.mean()), 3),
        "median": round(float(np.median(r)), 3),
        "t": round(tval, 2),
        "m_pos": int((mg > 0).sum()),
        "m_total": int(len(mg)),
        "worst_month": round(float(mg.min()), 2),
    }


def _calibration(df):
    out = []
    for code, name, T in CALIBRATION:
        g = df[(df["code"] == code) & (df["date"] <= T)]
        bars = bt._to_bars(g.sort_values("date"))
        sig = emei.detect_observe_r4(bars, code, name) if bars else None
        rec = {
            "code": code, "name": name, "tip_date": T,
            "r41_matched": bool(sig),
            "r42_branch": sig.get("r42_branch") if sig else None,
            "in_404": bool(sig and sig.get("r42_branch")),
        }
        if sig:
            rec.update({k: sig.get(k) for k in (
                "pressure", "high", "close", "vr", "upper", "h_pct",
                "v_vs_prev", "ma20_slope5", "ma10_slope5", "ret5_pre",
                "ret10_pre", "c_vs_ma5", "c_vs_ma20")})
        out.append(rec)
    return out


def main():
    t0 = time.time()
    df, codes = bt.load_data()
    hs_open, hs_close, _ = bt.load_benchmark()
    cal = sorted(df["date"].unique())
    items = [(c, codes.get(c, ""), bt._to_bars(g), cal, hs_open, hs_close)
             for c, g in df.groupby("code", sort=False)]
    print("prepared %d stocks, universe=%d, %.1fs" % (
        len(items), len(codes), time.time() - t0), flush=True)
    with Pool(2) as p:
        packed = p.map(_work, items, chunksize=20)
    rows = [r for x in packed for r in x["rows"]]
    rows.sort(key=lambda r: (r["tip_date"], r["code"]))
    base_n = sum(x["base"] for x in packed)
    excluded_n = sum(x["excluded"] for x in packed)
    prefix_fail = sum(x["prefix_fail"] for x in packed)
    print("R4.1 base=%d, R4.2 branch rows=%d, excluded=%d, prefix_fail=%d, %.1fs" % (
        base_n, len(rows), excluded_n, prefix_fail, time.time() - t0), flush=True)

    eval_rows = [r for r in rows if r.get("excess") is not None]
    mdd, acc = bt.portfolio_mdd(rows)
    samples = [{
        "ret": r["ret"], "excess": r["excess"], "signal": r["tip_date"],
        "code": r["code"], "buy_date": r["buy_date"], "sell_date": r["sell_date"],
        "prefix_ok": r.get("prefix_ok"), "branch": r.get("branch"),
    } for r in eval_rows]
    full = spec.evaluate(
        samples, years=YEARS, universe_count=len(codes),
        signals_per_code=None, max_dd_override=mdd, verbose=True,
        require_validation=True, hold_days=5, trade_dates=cal,
        n_trials=N_TRIALS, n_params=N_PARAMS)
    full["judgments"] = {k: bool(v) for k, v in full["judgments"].items()}
    full["problems"] = list(full["problems"])
    full = {k: (round(float(v), 4)
                if isinstance(v, (int, float, np.floating)) and not isinstance(v, bool)
                else v) for k, v in full.items()}
    full["qualified"] = bool(full["qualified"])
    full["production_qualified"] = bool(full["production_qualified"])
    full["mdd_slots"] = SLOTS
    full["mdd_trades"] = acc
    full["mdd"] = mdd

    branch_stats = {}
    for b in ("A9", "B2"):
        branch_stats[b] = _stats([r for r in rows if r["branch"] == b])
    calibration = _calibration(df)
    out = {
        "model": emei.MODEL_NAME,
        "model_key": emei.MODEL_KEY,
        "version": emei.R42_VERSION,
        "base_model": "R4.1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "script": "emei/backtest_r42.py",
        "spec": "common/BACKTEST_SPEC_v3.md v3.1",
        "data_range": {"warm_start": bt.LOAD_START, "start": START, "end": END,
                       "benchmark": "common/state/hs300_daily.json"},
        "hold": {"buy": "T+1开盘", "sell": "T+5收盘", "fee_pct": FEE * 100},
        "universe_count": len(codes),
        "years": YEARS,
        "n_trials": N_TRIALS,
        "n_params": N_PARAMS,
        "params": emei.OBSERVE_R42_PARAMS,
        "n_r41_signals": base_n,
        "n_excluded": excluded_n,
        "n_signals": len(rows),
        "n_eval": len(eval_rows),
        "missing_benchmark": len(rows) - len(eval_rows),
        "prefix_ok_failed": prefix_fail,
        "branch_counts": {b: branch_stats[b]["n"] for b in ("A9", "B2")},
        "branches": branch_stats,
        "full": full,
        "score_card": full.get("score_card"),
        "score_card_score": full.get("score_card_score"),
        "score_card_level": full.get("score_card_level"),
        "production_qualified": full.get("production_qualified"),
        "validation": full.get("validation"),
        "calibration": calibration,
        "calibration_in_404": sum(1 for x in calibration if x["in_404"]),
    }
    out_path = os.path.join(REPO, "emei", "backtest_r42_result.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2, default=str)

    print("\n" + "=" * 68)
    print("R4.2 分支统计:")
    for b in ("A9", "B2"):
        print(" ", b, branch_stats[b])
    print("标定样本覆盖: %d/%d（404方案）" % (out["calibration_in_404"], len(calibration)))
    for x in calibration:
        print("  %s %s T=%s R4.1=%s branch=%s" % (
            x["code"], x["name"], x["tip_date"], x["r41_matched"], x["r42_branch"]))
    print("n_signals=%d n_eval=%d missing_benchmark=%d prefix_fail=%d mdd=%.2f" % (
        len(rows), len(eval_rows), out["missing_benchmark"], prefix_fail, mdd))
    print("production_qualified=%s score=%s/8 (%s)" % (
        full.get("production_qualified"), full.get("score_card_score"),
        full.get("score_card_level")))
    print("结果已保存: %s (%.1fs)" % (out_path, time.time() - t0))
    if not full.get("production_qualified") or prefix_fail or len(rows) != 404:
        print("⚠ 校验未达预期，需检查", flush=True)
        sys.exit(2)


if __name__ == "__main__":
    main()
