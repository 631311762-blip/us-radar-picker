#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""山石模型（研究版）· 2025-2026 全样本回测（v3.1 六条 + 三项验证 + 评分卡）

口径：
  · 样本池：common/state/universe.json 全市场（已剔除 ST/立信/监管/次新）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz（2024-01-02 起预热）
  · 基准：common/state/hs300_daily.json（沪深300，买卖同窗口）
  · 区间：2025-01-02 ~ 2026-12-18（2 年；基准数据截至 12-18）
  · 买卖：提示日 T 次日(T+1)开盘买、T+5 收盘卖（全市场交易日历，停牌不可成交则跳过）
  · 费用：往返 0.16%（spec.FEE）
  · 防前视：逐信号把K线截断到提示日 T 收盘，用生产函数 detect_at 重算并比对
  · 样例回归：山石网科 688030 2026-12-25（提示日；T+5尚未到期，展示截至12-31的4日表现）

运行: python3 shanshi/backtest_shanshi.py
输出: shanshi/backtest_result.json
"""
# 🗄️ 已归档（2027-01-02 用户拍板）：仅历史回测复现，不参与对外买点/诊断/推送。

import glob
import gzip
import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np
import pandas as pd

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "shanshi"))
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, REPO)

import shanshi_model as shanshi       # noqa: E402
import backtest_spec_v3 as spec       # noqa: E402

LOAD_START = "2024-01-02"
START = os.environ.get("SHANSHI_START", "2025-01-02")
END = "2026-12-18"
LOAD_END = "2026-12-31"
YEARS = float(os.environ.get("SHANSHI_YEARS", "2.0"))
# 参数对比入口（2027-01-02）：默认等价于 shanshi.PARAMS，生产不受影响
BT_PARAMS = dict(shanshi.PARAMS)
if os.environ.get("SHANSHI_A_MODE"):
    BT_PARAMS["a_mode"] = os.environ["SHANSHI_A_MODE"]
if os.environ.get("SHANSHI_BC_MAX"):
    BT_PARAMS["gap_bc_max"] = int(os.environ["SHANSHI_BC_MAX"])
if os.environ.get("SHANSHI_SPIKE_CLOSE"):
    BT_PARAMS["a_spike_close_res_min"] = float(os.environ["SHANSHI_SPIKE_CLOSE"])
SLOTS = 6
FEE = spec.FEE
N_TRIALS = 30
N_PARAMS = shanshi.N_PARAMS
GOLDEN = [(g["code"], g["tip_date"], g["name"]) for g in shanshi.GOLDEN_SAMPLES]


def load_data():
    files = []
    for y in ("2024", "2025", "2026"):
        for f in sorted(glob.glob(os.path.join(REPO, "common/state/market_daily", y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if LOAD_START <= d <= LOAD_END:
                files.append(f)
    rows = []
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            rows.append(pd.read_csv(fh, dtype={"code": str},
                                    usecols=["code", "date", "open", "high", "low", "close", "volume"]))
    df = pd.concat(rows, ignore_index=True)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df.drop_duplicates(["code", "date"]).sort_values(["code", "date"])
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    codes = {str(u["code"]).zfill(6): u.get("name", "") for u in uni}
    return df[df["code"].isin(codes)], codes


def load_benchmark():
    data = json.load(open(os.path.join(REPO, "common/state/hs300_daily.json"), encoding="utf-8"))["data"]
    data = sorted(data, key=lambda x: x["date"])
    hs_open = {x["date"]: float(x["open"]) for x in data if x.get("open")}
    hs_close = {x["date"]: float(x["close"]) for x in data if x.get("close")}
    hseq = [(x["date"], float(x["close"])) for x in data if x.get("close")]
    hs20 = {}
    for i, (d, c) in enumerate(hseq):
        if i >= 20 and hseq[i - 20][1] > 0:
            hs20[d] = (c / hseq[i - 20][1] - 1) * 100
    return hs_open, hs_close, hs20


def _to_bars(g):
    return [{"date": r.date, "open": float(r.open), "high": float(r.high),
             "low": float(r.low), "close": float(r.close), "volume": float(r.volume)}
            for r in g.itertuples(index=False)]


def _work(item):
    code, name, bars, cal, cal_idx, hs_open, hs_close = item
    if len(bars) < shanshi.MIN_BARS:
        return []
    f = shanshi.compute_features(bars)
    if not f:
        return []
    sigs = shanshi.find_signals(f, code, name, BT_PARAMS, start=START, end=END)
    d2i = {d: i for i, d in enumerate(f["dates"])}
    out = []
    for sig in sigs:
        T = sig["tip_date"]
        ci = cal_idx.get(T)
        if ci is None or ci + 5 >= len(cal):
            continue
        bd, sd = cal[ci + 1], cal[ci + 5]
        if bd not in d2i or sd not in d2i or bd not in hs_open or sd not in hs_close:
            continue
        bp, sp = f["o"][d2i[bd]], f["c"][d2i[sd]]
        if bp <= 0:
            continue
        ret = float(spec.net_return(bp, sp, FEE))
        bench = (hs_close[sd] / hs_open[bd] - 1) * 100
        # 防前视前缀不变性：截断到 T 收盘，生产 detect_at 必须仍命中同一 T
        t_idx = d2i[T]
        try:
            pre = shanshi.detect_at(bars[:t_idx + 1], code, name)
            prefix_ok = bool(pre and pre.get("tip_date") == T
                             and pre.get("anchor_date") == sig.get("anchor_date")
                             and pre.get("shrink_date") == sig.get("shrink_date"))
        except Exception:
            prefix_ok = False
        rec = dict(sig)
        rec.update({"buy_date": bd, "sell_date": sd,
                    "buy_price": round(float(bp), 2), "sell_price": round(float(sp), 2),
                    "ret": round(ret, 4), "excess": round(float(ret - bench), 4),
                    "prefix_ok": prefix_ok})
        out.append(rec)
    return out


def portfolio_mdd(rows, slots=SLOTS):
    s = sorted(rows, key=lambda r: (r["tip_date"], r["code"]))
    active, trades = [], []
    for r in s:
        active = [a for a in active if a[0] > r["buy_date"]]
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


def _golden(df, hs_open, hs_close):
    cal = sorted(df["date"].unique())
    cal_idx = {d: i for i, d in enumerate(cal)}
    out = []
    for code, T, label in GOLDEN:
        g = df[(df["code"] == code) & (df["date"] <= T)].sort_values("date")
        bars = _to_bars(g)
        hit = shanshi.detect_at(bars, code, label) if bars else None
        rec = {"code": code, "name": label, "tip_date": T, "matched": bool(hit)}
        if hit:
            rec.update(hit)
            ci = cal_idx.get(T)
            allg = df[df["code"] == code].sort_values("date")
            dates = allg["date"].tolist()
            d2i = {d: i for i, d in enumerate(dates)}
            opens = allg["open"].astype(float).tolist()
            closes = allg["close"].astype(float).tolist()
            if ci is not None and ci + 1 < len(cal):
                bd = cal[ci + 1]
                if bd in d2i:
                    rec["buy_date"] = bd
                    rec["buy_price"] = round(opens[d2i[bd]], 2)
                    if ci + 5 < len(cal):
                        sd = cal[ci + 5]
                        if sd in d2i:
                            rec["sell_date"] = sd
                            rec["sell_price"] = round(closes[d2i[sd]], 2)
                            rec["ret5"] = round(float(spec.net_return(
                                opens[d2i[bd]], closes[d2i[sd]], FEE)), 4)
                            if bd in hs_open and sd in hs_close:
                                bench = (hs_close[sd] / hs_open[bd] - 1) * 100
                                rec["excess5"] = round(float(rec["ret5"] - bench), 4)
                            else:
                                rec["excess5"] = None
                    else:
                        rec["status"] = "T+5未到期"
                        if len(cal) > ci + 1:
                            lastd = cal[-1]
                            if lastd in d2i:
                                rec["last_date"] = lastd
                                rec["last_close"] = round(closes[d2i[lastd]], 2)
                                rec["partial_ret_pct"] = round(float(spec.net_return(
                                    opens[d2i[bd]], closes[d2i[lastd]], FEE)), 2)
                                rec["partial_days"] = len(cal) - 1 - ci
        out.append(rec)
    return out


def main():
    t0 = time.time()
    df, codes = load_data()
    hs_open, hs_close, hs20 = load_benchmark()
    cal = sorted(df["date"].unique())
    cal_idx = {d: i for i, d in enumerate(cal)}
    items = [(c, codes.get(c, ""), _to_bars(g), cal, cal_idx, hs_open, hs_close)
             for c, g in df.groupby("code", sort=False)]
    print("prepared %d stocks, universe=%d, %.1fs" % (
        len(items), len(codes), time.time() - t0), flush=True)
    with Pool(2) as p:
        packed = p.map(_work, items, chunksize=30)
    rows = [r for x in packed for r in x]
    rows.sort(key=lambda r: (r["tip_date"], r["code"]))
    print("峨眉式五阶段山石信号=%d | %.1fs" % (len(rows), time.time() - t0), flush=True)

    samples = [{
        "ret": r["ret"], "excess": r["excess"], "signal": r["tip_date"],
        "code": r["code"], "buy_date": r["buy_date"], "sell_date": r["sell_date"],
        "prefix_ok": r.get("prefix_ok"), "branch": r.get("branch"),
    } for r in rows]
    mdd, acc = portfolio_mdd(rows)
    res = spec.evaluate(
        samples, years=YEARS, universe_count=len(codes), signals_per_code=None,
        max_dd_override=mdd, verbose=True, require_validation=True,
        hold_days=5, trade_dates=cal, n_trials=N_TRIALS, n_params=N_PARAMS)
    res["judgments"] = {k: bool(v) for k, v in res["judgments"].items()}
    res["problems"] = list(res["problems"])
    res["mdd_slots"] = SLOTS
    res["mdd_trades"] = acc
    res["mdd"] = mdd

    golden = _golden(df, hs_open, hs_close)
    golden_pass = sum(1 for e in golden if e["matched"])
    prefix_fail = [r for r in rows if not r.get("prefix_ok")]

    out = {
        "model": shanshi.MODEL_NAME,
        "model_key": shanshi.MODEL_KEY,
        "version": shanshi.VERSION,
        "status": "研究版·未达标",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "script": "shanshi/backtest_shanshi.py",
        "spec": "common/BACKTEST_SPEC_v3.md v3.1",
        "data_range": {"warm_start": LOAD_START, "start": START, "end": END,
                       "benchmark": "common/state/hs300_daily.json"},
        "hold": {"buy": "T+1开盘", "sell": "T+5收盘", "fee_pct": FEE * 100},
        "universe_count": len(codes),
        "years": YEARS,
        "n_trials": N_TRIALS,
        "n_params": N_PARAMS,
        "params": shanshi.PARAMS,
        "n_signals": len(rows),
        "prefix_ok_failed": len(prefix_fail),
        "full": res,
        "score_card": res.get("score_card"),
        "score_card_score": res.get("score_card_score"),
        "score_card_level": res.get("score_card_level"),
        "production_qualified": bool(res.get("production_qualified")),
        "tradable": bool(res.get("tradable")),
        "validation": res.get("validation"),
        "golden": golden,
        "golden_all_matched": bool(golden_pass == len(golden)),
        "黄金样本回归": golden,
        "黄金样本通过": "%d/%d" % (golden_pass, len(golden)),
    }
    path = os.path.join(REPO, "shanshi", "backtest_result.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)

    print("\n" + "=" * 68)
    print("黄金样例回归（%d/%d）:" % (golden_pass, len(golden)))
    for e in golden:
        print("  %s %s T=%s 命中=%s %s" % (
            e["code"], e["name"], e["tip_date"], e["matched"],
            ("A=%s B=%s C=%s S=%s ret5=%s %s" % (
                e.get("anchor_date"), e.get("breakout_date"), e.get("up_date"),
                e.get("shrink_date"),
                ("%+.2f%%" % e["ret5"]) if e.get("ret5") is not None else "待满5日",
                ("partial=%+.2f%%(%d日)" % (e["partial_ret_pct"], e["partial_days"]))
                if e.get("partial_ret_pct") is not None else ""))
            if e["matched"] else ""))
    print("前缀不变性失败: %d 条" % len(prefix_fail))
    print("结论: production_qualified=%s tradable=%s score=%s/8 (%s)" % (
        out["production_qualified"], out["tradable"],
        out["score_card_score"], out["score_card_level"]))
    print("结果已保存: %s (%.1fs)" % (path, time.time() - t0))


if __name__ == "__main__":
    main()
