#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""峨眉模型 · 全样本回测（common/BACKTEST_SPEC_v3.md 六条 + 三项验证 + 八项评分卡）

口径：
  · 样本池：common/state/universe.json 全市场（已剔除 ST/立信/监管/次新）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz（2024-01-02 起，含预热）
  · 基准：common/state/hs300_daily.json（沪深300，买卖同窗口）
  · 区间：2024-06-01 ~ 2026-12-18（2.55年）
  · 买卖：提示日 T 次日(T+1)开盘买、T+5 收盘卖（全市场交易日历，停牌不可成交则跳过）
  · 费用：往返 0.16%（spec.FEE）
  · 防前视：逐信号把K线截断到提示日 T 收盘，用生产函数 detect_at 重算并比对
  · 参数扰动：4 个核心阈值 ±10% 共 8 组，随结果一并输出
  · 黄金样本：峨眉山(000888 T=2026-12-08)、英方软件(688435 T=2026-12-18)，必须 2/2 命中

运行: python3 emei/backtest_emei.py
输出: emei/backtest_result.json
"""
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
sys.path.insert(0, os.path.join(REPO, "emei"))
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, REPO)

import emei_model as emei            # noqa: E402
import backtest_spec_v3 as spec      # noqa: E402
import backtest_validation as bv     # noqa: E402

LOAD_START = "2024-01-02"
START = "2024-06-01"
END = "2026-12-18"
LOAD_END = "2026-12-30"
YEARS = 2.55
SLOTS = 6
FEE = spec.FEE
N_TRIALS = 38          # 本轮放宽试验对比的阈值组合数（多重检验校正披露）
N_PARAMS = emei.N_PARAMS

GOLDEN = [(g["code"], g["tip_date"], g["name"]) for g in emei.GOLDEN_SAMPLES]

# 参数扰动（至少 3 个核心参数 ±10%，防过拟合要求）
PERTURB = []
for _key in ("trial_vr_min", "trial_shadow_min", "tip_vr_min", "tip_upper_min"):
    _base = emei.PARAMS[_key]
    PERTURB.append(("%s-10%%" % _key, {_key: round(_base * 0.9, 4)}))
    PERTURB.append(("%s+10%%" % _key, {_key: round(_base * 1.1, 4)}))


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
            df = pd.read_csv(fh, dtype={"code": str},
                             usecols=["code", "date", "open", "high", "low", "close", "volume"])
            rows.append(df)
    df = pd.concat(rows, ignore_index=True)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df.drop_duplicates(["code", "date"]).sort_values(["code", "date"])
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    codes = {str(u["code"]).zfill(6): u.get("name", "") for u in uni}
    return df[df["code"].isin(codes)], codes


def load_benchmark():
    hs = json.load(open(os.path.join(REPO, "common/state/hs300_daily.json"), encoding="utf-8"))["data"]
    hs = sorted(hs, key=lambda x: x["date"])
    hs_open = {x["date"]: float(x["open"]) for x in hs if x.get("open")}
    hs_close = {x["date"]: float(x["close"]) for x in hs if x.get("close")}
    hseq = [(x["date"], float(x["close"])) for x in hs if x.get("close")]
    hs20 = {}
    for i, (d, c) in enumerate(hseq):
        if i >= 20 and hseq[i - 20][1] > 0:
            hs20[d] = (c / hseq[i - 20][1] - 1) * 100
    return hs_open, hs_close, hs20


def _to_bars(g):
    return [{"date": r.date, "open": float(r.open), "high": float(r.high),
             "low": float(r.low), "close": float(r.close), "volume": float(r.volume)}
            for r in g.itertuples(index=False)]


def _rows_from_signals(signals, f, code, bars, cal, cal_idx,
                       hs_open, hs_close, hs20, P, check_prefix=False):
    rows = []
    date_to_i = {d: i for i, d in enumerate(f["dates"])}
    for s in signals:
        T = s["tip_date"]
        i = date_to_i.get(T)
        if i is None:
            continue
        ci = cal_idx.get(T)
        if ci is None or ci + 5 >= len(cal):
            continue
        buy_date, sell_date = cal[ci + 1], cal[ci + 5]
        if buy_date not in date_to_i or sell_date not in date_to_i:
            continue  # 停牌不可成交
        if buy_date not in hs_open or sell_date not in hs_close:
            continue
        base = f["o"][date_to_i[buy_date]]
        sell = f["c"][date_to_i[sell_date]]
        if base <= 0:
            continue
        ret = spec.net_return(base, sell, FEE)
        bench = (hs_close[sell_date] / hs_open[buy_date] - 1) * 100
        rec = dict(s)
        rec.update({
            "buy_date": buy_date, "sell_date": sell_date,
            "buy_price": round(float(base), 2), "sell_price": round(float(sell), 2),
            "ret": float(ret), "excess": float(ret - bench),
        })
        if check_prefix:
            try:
                pre = emei.detect_at(bars[:i + 1], code, s.get("name", ""),
                                     hs20.get(T), params=P)
                rec["prefix_ok"] = bool(
                    pre and pre.get("tip_date") == T
                    and pre.get("trial_date") == s.get("trial_date"))
            except Exception:
                rec["prefix_ok"] = False
        rows.append(rec)
    return rows


def _work(item):
    code, name, bars, cal, hs_open, hs_close, hs20 = item
    if len(bars) < emei.MIN_BARS:
        return {"base": [], "variants": {}}
    P = emei.PARAMS
    f = emei.compute_features(bars)
    if not f:
        return {"base": [], "variants": {}}
    cal_idx = {d: i for i, d in enumerate(cal)}
    sigs = emei.find_signals(f, code, name, P, hs_ret20_map=hs20, start=START, end=END)
    base_rows = _rows_from_signals(sigs, f, code, bars, cal, cal_idx,
                                   hs_open, hs_close, hs20, P, check_prefix=True)
    variants = {}
    for vname, over in PERTURB:
        Pv = emei.merge_params(over)
        vs = emei.find_signals(f, code, name, Pv, hs_ret20_map=hs20, start=START, end=END)
        variants[vname] = _rows_from_signals(vs, f, code, bars, cal, cal_idx,
                                             hs_open, hs_close, hs20, Pv, check_prefix=False)
    return {"base": base_rows, "variants": variants}


def portfolio_mdd(rows, slots=SLOTS):
    """6仓等权组合：按提示日排序，买入日占用仓位，满仓跳过，按卖出日结算。"""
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


def _eval(rows, years, universe_count, verbose=False, validate=False,
          trade_dates=None, n_trials=N_TRIALS, n_params=N_PARAMS):
    samples = [{
        "ret": r["ret"], "excess": r["excess"], "signal": r["tip_date"],
        "code": r["code"], "buy_date": r["buy_date"], "sell_date": r["sell_date"],
        "prefix_ok": r.get("prefix_ok"), "branch": r.get("branch"),
    } for r in rows]
    mdd, acc = portfolio_mdd(rows)
    res = spec.evaluate(
        samples, years=years, universe_count=universe_count,
        signals_per_code=None, max_dd_override=mdd, verbose=verbose,
        require_validation=validate, hold_days=5, trade_dates=trade_dates,
        n_trials=n_trials, n_params=n_params)
    res["judgments"] = {k: bool(v) for k, v in res["judgments"].items()}
    res["problems"] = list(res["problems"])
    res = {k: (round(float(v), 4)
               if isinstance(v, (int, float, np.floating)) and not isinstance(v, bool)
               else v) for k, v in res.items()}
    res["qualified"] = bool(res["qualified"])
    res["full_sample_ok"] = bool(res["full_sample_ok"])
    res["production_qualified"] = bool(res["production_qualified"])
    res["mdd_slots"] = SLOTS
    res["mdd_trades"] = acc
    res["mdd"] = mdd
    return res


def _golden_regression(df, hs_open, hs_close, hs20):
    cal = sorted(df["date"].unique())
    cal_idx = {d: i for i, d in enumerate(cal)}
    out = []
    for code, T, label in GOLDEN:
        g = df[(df["code"] == code) & (df["date"] <= T)]
        bars = _to_bars(g.sort_values("date"))
        hit = emei.detect_at(bars, code, label, hs20.get(T)) if bars else None
        rec = {"code": code, "name": label, "tip_date": T, "matched": bool(hit)}
        if hit:
            rec.update({k: hit[k] for k in (
                "trial_date", "gap", "trial_vr", "trial_shadow", "trial_high_pct",
                "trial_prior20h", "trial_prior60h", "tip_vr", "tip_pct",
                "tip_high_pct", "tip_upper", "cons_high", "tip_high", "tip_close",
                "ma5", "ma10", "ma20", "dist_ma5", "dist_ma10", "dist_ma20",
                "mkt_ret20")})
            ci = cal_idx.get(T)
            if ci is not None and ci + 5 < len(cal):
                bd, sd = cal[ci + 1], cal[ci + 5]
                allb = {r.date: (float(r.open), float(r.close))
                        for r in df[df["code"] == code].itertuples(index=False)}
                if bd in allb and sd in allb:
                    ret = spec.net_return(allb[bd][0], allb[sd][1], FEE)
                    rec["buy_date"], rec["sell_date"] = bd, sd
                    rec["buy_price"], rec["sell_price"] = round(allb[bd][0], 2), round(allb[sd][1], 2)
                    rec["ret5"] = round(float(ret), 4)
                    if bd in hs_open and sd in hs_close:
                        bench = (hs_close[sd] / hs_open[bd] - 1) * 100
                        rec["excess5"] = round(float(ret - bench), 4)
                    else:
                        rec["excess5"] = None
                        rec["excess_note"] = "沪深300基准数据未覆盖该卖出日，仅计个股5日收益"
        out.append(rec)
    return out


def main():
    t0 = time.time()
    df, codes = load_data()
    hs_open, hs_close, hs20 = load_benchmark()
    cal = sorted(df["date"].unique())
    items = [(c, codes.get(c, ""), _to_bars(g), cal, hs_open, hs_close, hs20)
             for c, g in df.groupby("code", sort=False)]
    print("prepared %d stocks, universe=%d, %.1fs" % (
        len(items), len(codes), time.time() - t0), flush=True)

    with Pool(2) as p:
        packed = p.map(_work, items, chunksize=30)

    base_rows = [r for x in packed for r in x["base"]]
    base_rows.sort(key=lambda r: (r["tip_date"], r["code"]))
    print("loaded rows=%d | 峨眉信号=%d | %.1fs" % (
        len(df), len(base_rows), time.time() - t0), flush=True)

    trade_dates = cal
    full = _eval(base_rows, YEARS, len(codes), verbose=True, validate=True,
                 trade_dates=trade_dates)

    # 参数扰动（±10%）稳定性
    variant_metrics = []
    for vname, _ in PERTURB:
        vrows = [r for x in packed for r in x["variants"].get(vname, [])]
        vrows.sort(key=lambda r: (r["tip_date"], r["code"]))
        if not vrows:
            continue
        rets = np.array([r["ret"] for r in vrows], dtype=float)
        tval = float(rets.mean() / (rets.std(ddof=1) / np.sqrt(len(rets)))) if len(rets) >= 2 and rets.std(ddof=1) > 0 else 0.0
        variant_metrics.append({
            "param": vname, "n": len(vrows),
            "win": round(float(100 * (rets > 0).mean()), 2),
            "exp": round(float(rets.mean()), 3),
            "t": round(tval, 2),
            "mdd": portfolio_mdd(vrows)[0],
        })
    perturb = bv.validate_param_perturbation(variant_metrics, min_pass_ratio=0.75)

    golden = _golden_regression(df, hs_open, hs_close, hs20)
    golden_ok = all(e["matched"] for e in golden)
    golden_pass = sum(1 for e in golden if e["matched"])

    prefix_fail = [r for r in base_rows if not r.get("prefix_ok")]
    result = {
        "model": emei.MODEL_NAME,
        "model_key": emei.MODEL_KEY,
        "version": emei.VERSION,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "script": "emei/backtest_emei.py",
        "spec": "common/BACKTEST_SPEC_v3.md v3.1",
        "data_range": {"warm_start": LOAD_START, "start": START, "end": END,
                       "benchmark": "common/state/hs300_daily.json"},
        "hold": {"buy": "T+1开盘", "sell": "T+5收盘", "fee_pct": FEE * 100},
        "universe_count": len(codes),
        "years": YEARS,
        "n_trials": N_TRIALS,
        "n_params": N_PARAMS,
        "params": emei.PARAMS,
        "n_signals": len(base_rows),
        "prefix_ok_failed": len(prefix_fail),
        "full": full,
        "score_card": full.get("score_card"),
        "score_card_score": full.get("score_card_score"),
        "score_card_level": full.get("score_card_level"),
        "tradable": bool(full.get("tradable")),
        "validation": full.get("validation"),
        "param_perturbation": perturb,
        "golden": golden,
        "golden_all_matched": bool(golden_ok),
        "黄金样本回归": golden,
        "黄金样本通过": "%d/%d" % (golden_pass, len(golden)),
    }
    out_path = os.path.join(REPO, "emei", "backtest_result.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)

    print("\n" + "=" * 68)
    print("黄金样本回归（%d/%d 必须全部命中）:" % (golden_pass, len(golden)))
    for e in golden:
        print("  %s %s T=%s 命中=%s %s" % (
            e["code"], e["name"], e["tip_date"], e["matched"],
            ("B=%s ret5=%+.2f%% excess5=%s" % (
                e.get("trial_date"), e.get("ret5", 0),
                "%.2f%%" % e["excess5"] if e.get("excess5") is not None else "N/A"))
            if e["matched"] else ""))
    print("参数扰动: %s (%d/%d 通过)" % (
        "✓" if perturb["ok"] else "✗",
        perturb["checks"].get("passed", 0), perturb["checks"].get("n", 0)))
    for p in perturb.get("problems", []):
        print("   ✗", p)
    print("前缀不变性失败: %d 条" % len(prefix_fail))
    print("最终 production_qualified=%s tradable=%s score=%s/8 (%s)" % (
        full.get("production_qualified"), result["tradable"],
        result.get("score_card_score"), result.get("score_card_level")))
    print("结果已保存: %s (%.1fs)" % (out_path, time.time() - t0))

    if not full.get("production_qualified") or not golden_ok or prefix_fail:
        print("⚠ 未全部通过，需检查后再落地", flush=True)
        sys.exit(2)


if __name__ == "__main__":
    main()
