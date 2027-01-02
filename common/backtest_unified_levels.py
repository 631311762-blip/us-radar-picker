#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backtest_unified_levels.py —— 「把峨眉/山石模型内部压力线换成统一口径」对照回测
================================================================================
只做对照、不改模型生产文件、不覆盖生产结果 JSON（跑完自动恢复备份）。
  · 基线：emei/backtest_r42_result.json、shanshi/backtest_result.json
  · 替换：压力线 P/res 改用 common/level_lines.py::_pressure
          （前60日「非冲高回落日」最高价，收盘/最高>0.95）
  · 对比：信号数、胜率、净期望、t、正期望月、6仓回撤、评分卡、生产合格
"""
import json
import os
import shutil
import sys
import time

import numpy as np
import pandas as pd

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _d in ["", "common", "emei", "shanshi"]:
    sys.path.insert(0, os.path.join(REPO, _d))

import level_lines as ll          # noqa: E402
import emei_model as emei         # noqa: E402
import backtest_emei as bt        # noqa: E402
import backtest_r42 as bt42       # noqa: E402
import backtest_spec_v3 as spec   # noqa: E402
import shanshi_model as sm        # noqa: E402
import backtest_shanshi as bss    # noqa: E402

BACKUP = "/tmp/unified_levels_baseline"
os.makedirs(BACKUP, exist_ok=True)
EME_RESULT = os.path.join(REPO, "emei", "backtest_r42_result.json")
SS_RESULT = os.path.join(REPO, "shanshi", "backtest_result.json")


# ---------------- 峨眉：统一口径 detect_observe_r4 ----------------
def patched_emei_detect_observe_r4(bars, code, name="", params=None):
    p = dict(emei.OBSERVE_R4_PARAMS)
    if params:
        p.update(params)
    if not bars or len(bars) < p["pressure_lookback"] + 10:
        return None
    f = emei.compute_features(bars)
    if not f:
        return None
    t = f["n"] - 1
    pressure = ll._pressure(f["h"], f["c"], t, 60)
    if not np.isfinite(pressure) or pressure <= 0:
        return None
    vr, upper, h_pct = f["vr"][t], f["upper"][t], f["h_pct"][t]
    high, close = float(f["h"][t]), float(f["c"][t])
    if not (np.isfinite(vr) and np.isfinite(upper) and np.isfinite(h_pct)):
        return None
    if vr < p["vr_min"] or upper < p["upper_min"] or h_pct < p["high_pct_min"]:
        return None
    if not (high > pressure and close < pressure):
        return None
    bf = emei._r42_features(f, t)
    bf = {k: (round(float(v), 2) if isinstance(v, (int, float, np.floating)) and np.isfinite(v) else v)
          for k, v in bf.items()}
    p42 = dict(emei.OBSERVE_R42_PARAMS)
    if params:
        p42.update({k: v for k, v in params.items() if k in p42})
    branch = emei._classify_r42_branch(bf, p42)
    return dict(code=str(code).zfill(6), name=name, tip_date=f["dates"][t],
                pressure=round(pressure, 2), high=round(high, 2), close=round(close, 2),
                high_pct=round((high / pressure - 1) * 100, 2),
                close_pct=round((close / pressure - 1) * 100, 2),
                vr=round(float(vr), 2), upper=round(float(upper), 2),
                h_pct=round(float(h_pct), 2), pressure_window=60,
                LT=round(float(f["l"][t]), 2),
                v_vs_prev=round(float(bf["v_vs_prev"]), 2),
                ma20_slope5=round(float(bf["ma20_slope5"]), 2),
                ma10_slope5=round(float(bf["ma10_slope5"]), 2),
                ret5_pre=round(float(bf["ret5_pre"]), 2),
                ret10_pre=round(float(bf["ret10_pre"]), 2),
                c_vs_ma5=round(float(bf["c_vs_ma5"]), 2),
                c_vs_ma20=round(float(bf["c_vs_ma20"]), 2),
                r42_branch=branch,
                r42_branch_label=emei.R42_BRANCH_LABELS.get(branch, "未入主分支"),
                observe="R4.1-压力线观察(非买入)")


def patched_emei_work(item):
    code, name, bars, cal, hs_open, hs_close = item
    if len(bars) < 35:
        return {"rows": [], "base": 0, "excluded": 0, "prefix_fail": 0}
    f = emei.compute_features(bars)
    if not f:
        return {"rows": [], "base": 0, "excluded": 0, "prefix_fail": 0}
    n = f["n"]
    dates, c, h = f["dates"], f["c"], f["h"]
    vr, upper, h_pct = f["vr"], f["upper"], f["h_pct"]
    date_to_i = {d: i for i, d in enumerate(dates)}
    cal_idx = {d: i for i, d in enumerate(cal)}
    rp = emei.OBSERVE_R4_PARAMS
    rows, base_n, excluded_n, prefix_fail = [], 0, 0, 0
    for t in range(30, n):
        T = dates[t]
        if not (bt42.START <= T <= bt42.END):
            continue
        if not (np.isfinite(vr[t]) and vr[t] >= rp["vr_min"]):
            continue
        if not (np.isfinite(upper[t]) and upper[t] >= rp["upper_min"]):
            continue
        if not (np.isfinite(h_pct[t]) and h_pct[t] >= rp["high_pct_min"]):
            continue
        P = float(ll._pressure(h, c, t, 60))
        if not (np.isfinite(P) and P > 0):
            continue
        if not (h[t] > P and c[t] < P):
            continue
        res = patched_emei_detect_observe_r4(bars[:t + 1], code, name)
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
        ret = float(spec.net_return(base, sell, spec.FEE))
        if buy_date in hs_open and sell_date in hs_close:
            bench = (hs_close[sell_date] / hs_open[buy_date] - 1) * 100
            excess = float(ret - bench)
        else:
            excess = None
        rec = dict(res)
        rec.update({"branch": res["r42_branch"], "buy_date": buy_date, "sell_date": sell_date,
                    "buy_price": round(base, 2), "sell_price": round(sell, 2),
                    "ret": ret, "excess": excess, "prefix_ok": True})
        rows.append(rec)
    return {"rows": rows, "base": base_n, "excluded": excluded_n, "prefix_fail": prefix_fail}


# ---------------- 山石研究版：统一口径 _scan_pairs ----------------
def patched_shanshi_scan_pairs(f, P):
    """复制 _scan_pairs，仅将压力位 res 换为统一口径 _pressure(h,c,a,60)。"""
    n = f["n"]
    h, l, c, v = f["h"], f["l"], f["c"], f["v"]
    pct, vr = f["pct"], f["vr"]
    ma5, ma10, ma20 = f["ma5"], f["ma10"], f["ma20"]
    L = P["res_lookback"]
    AGE = P["res_min_age"]
    for a in range(L, n - 1):
        if not np.isfinite(vr[a]):
            continue
        up_touch = (vr[a] >= P["a_vr_min"] and pct[a] >= P["a_pct_min"])
        spike_touch = (P.get("a_mode", "up") == "both" and vr[a] >= P.get("a_spike_vr_min", 1.2))
        if not (up_touch or spike_touch):
            continue
        res = float(ll._pressure(h, c, a, 60))   # ← 唯一改动：统一口径压力线
        if res <= 0:
            continue
        if spike_touch and not up_touch:
            if not (P["a_high_res_lo"] <= h[a] / res <= P["a_high_res_hi"]
                    and c[a] >= res * P.get("a_spike_close_res_min", 0.86)):
                continue
        elif not (P["a_high_res_lo"] <= h[a] / res <= P["a_high_res_hi"]
                  and c[a] >= res * P["a_close_res_min"]):
            continue
        for b in range(a + P["gap_ab_min"], min(a + P["gap_ab_max"] + 1, n - 2)):
            if not (pct[b] >= P["b_pct_min"] and np.isfinite(vr[b]) and vr[b] >= P["b_vr_min"]):
                continue
            if not (c[b] >= res * 0.99 and h[b] >= res * 1.0 and c[b] > c[b - 1]):
                continue
            if h[b] <= float(np.max(h[a:b])):
                continue
            if b > a + 1 and c[b] <= float(np.max(c[a + 1:b])):
                continue
            depth = (1.0 - float(np.min(l[a + 1:b])) / c[a]) * 100
            if depth < P["b_depth_min"]:
                continue
            for ci in range(b + P["gap_bc_min"], min(b + P["gap_bc_max"] + 1, n - 1)):
                if not (pct[ci] >= P["c_pct_min"] and c[ci] > c[b] and h[ci] > h[b]):
                    continue
                if not (np.isfinite(vr[ci]) and vr[ci] >= P["c_vr_min"]):
                    continue
                for s in range(ci + P["gap_cs_min"], min(ci + P["gap_cs_max"] + 1, n - 1)):
                    if not (res * P["s_low_res_lo"] <= l[s] <= res * P["s_low_res_hi"]):
                        continue
                    if not (res * P["s_close_res_lo"] <= c[s] <= res * P["s_close_res_hi"]):
                        continue
                    if c[s] > c[ci] * P["s_pull_c_max"]:
                        continue
                    if not (np.isfinite(vr[s]) and vr[s] <= P["s_vr_max"]
                            and v[s] <= v[s - 1] * P["s_vprev_max"]):
                        continue
                    for t in range(s + P["gap_st_min"], min(s + P["gap_st_max"] + 1, n)):
                        if not (pct[t] >= P["t_pct_min"] and c[t] > c[t - 1] and c[t] > c[s]):
                            continue
                        if not (v[t] >= v[t - 1] * P["t_vprev_min"]):
                            continue
                        if not (np.isfinite(vr[t]) and P["t_vr_min"] <= vr[t] <= P["t_vr_max"]):
                            continue
                        if not (c[t] > ma5[t] and c[t] > ma10[t] and c[t] > ma20[t]):
                            continue
                        if l[t] < res * P["t_low_res_min"]:
                            continue
                        first = True
                        for u in range(s + 1, t):
                            if (v[u] >= v[u - 1] * P["t_vprev_min"]
                                    and pct[u] >= P["t_pct_min"]):
                                first = False
                                break
                        if P.get("require_first", 1) and not first:
                            continue
                        yield a, b, ci, s, t, res, depth


def _snapshot():
    for src, dst in [(EME_RESULT, "emei_r42.json"), (SS_RESULT, "shanshi.json")]:
        shutil.copy2(src, os.path.join(BACKUP, dst))


def _restore():
    for src, dst in [(EME_RESULT, "emei_r42.json"), (SS_RESULT, "shanshi.json")]:
        shutil.copy2(os.path.join(BACKUP, dst), src)


def _pick(d):
    f = d.get("full") or {}
    return {
        "n_signals": d.get("n_signals"), "n_eval": d.get("n_eval"),
        "win": round(f.get("win", 0), 2), "exp": round(f.get("exp", 0), 3),
        "t": round(f.get("t", 0), 3), "m_pos": f.get("m_pos"), "m_total": f.get("m_total"),
        "mdd": round(f.get("max_dd", d.get("mdd", 0)), 2),
        "score": d.get("score_card_score"), "level": d.get("score_card_level"),
        "production_qualified": d.get("production_qualified"),
        "tradable": d.get("tradable"),
    }


def main():
    t0 = time.time()
    base_emei = json.load(open(EME_RESULT, encoding="utf-8"))
    base_ss = json.load(open(SS_RESULT, encoding="utf-8"))
    _snapshot()
    try:
        print("\n" + "#" * 72 + "\n# [1/2] 峨眉 R4.2 统一压力线对照回测\n" + "#" * 72, flush=True)
        emei.detect_observe_r4 = patched_emei_detect_observe_r4
        bt42._work = patched_emei_work
        try:
            bt42.main()
        except SystemExit as e:
            print("  (峨眉脚本退出码 %s，属结果变动提示，继续)" % e.code, flush=True)
        new_emei = json.load(open(EME_RESULT, encoding="utf-8"))

        print("\n" + "#" * 72 + "\n# [2/2] 山石研究版 统一压力线对照回测\n" + "#" * 72, flush=True)
        sm._scan_pairs = patched_shanshi_scan_pairs
        try:
            bss.main()
        except SystemExit as e:
            print("  (山石脚本退出码 %s)" % e.code, flush=True)
        new_ss = json.load(open(SS_RESULT, encoding="utf-8"))
    finally:
        _restore()

    cmp = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "unified_definition": "common/level_lines.py::_pressure（前60日非冲高回落最高价，收盘/最高>0.95）",
        "emei_r42": {"baseline": _pick(base_emei), "unified": _pick(new_emei)},
        "shanshi_research": {"baseline": _pick(base_ss), "unified": _pick(new_ss)},
    }
    out_path = os.path.join(REPO, "common", "state", "unified_levels_backtest.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(cmp, fh, ensure_ascii=False, indent=2)
    print("\n" + "=" * 72)
    print("统一口径替换 · 对照回测结果（%.1fs）" % (time.time() - t0))
    for name, blk in [("峨眉 R4.2（实盘）", cmp["emei_r42"]),
                      ("山石研究版（观察）", cmp["shanshi_research"])]:
        print("\n--", name)
        print("  基线   :", blk["baseline"])
        print("  统一后 :", blk["unified"])
    print("\n结果存档:", out_path, "｜生产结果 JSON 已原样恢复")
    return 0


if __name__ == "__main__":
    sys.exit(main())
