#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""山石模型 V2.1（观察版）· A放量 → A+1内触及0.97压力线 → 缩量稳定 → 放量突破

用户 2027-01-02 定稿的观察口径（A+1 放宽版；用于每日推荐“今日 + 前五个交易日”样本）：
  1) A 放量：A 日量比≥1.5、涨幅≥5%；
  2) 触及压力线：压力线 P = A 日前 60 日「非冲高回落日」最高价（收盘/最高>0.95，
     全系统统一口径 common/level_lines.py；2027-01-02 用户定替换，对照小幅改善）；
     A 或 A+1 两日内最高价 ≥ 0.97P 即算「到压力线」（允许 A 日未到、次日补到）；
  3) 缩量稳定（回调窗口 A+1 ~ T-1）：自 A 日最高回撤≥5%，最低点后至少 2 个交易日
     不再创新低，回调中位量比≤0.9；
  4) T 提示日：A 后 8~12 个交易日，涨幅≥3%、收盘站上 P、最高突破 A 日最高、
     成交量≥前日 1.2 倍且量比≥1.0、收盘站上 MA5/MA10/MA20 且高于 A 日收盘；
  5) 10 日线支撑：回调期间（A+1~T-1）至少一日收盘距 MA10≤3%；
     若收盘跌破 MA10，则跌破后 3 个交易日内（含 T 日）收盘重新站上 MA10。

说明：本版为观察版，2025-2026 全市场回溯（T+1 开盘买→T+3 收盘卖，扣 0.16%）：
  367 条｜胜率 49.05%｜净期望 +1.294%｜t 2.69｜年化超额 +218.2%｜6仓回撤 -13.1%
  2025 年 206 条（+1.233%）、2026 年 161 条（+1.371%）；正期望月 18/24。
  六条标准仅胜率<55% 未过，仍不作为实盘买点，仅用于观察推送，不构成投资建议。
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"))
import level_lines as _ll  # noqa: E402 全系统统一压力线口径

MODEL_NAME = "山石模型"
MODEL_KEY = "shanshi"
VERSION = "V2.2-观察版"

KLINE_COUNT = 260
MIN_BARS = 120

PARAMS = dict(
    pres_win=30,
    a_vr_min=1.5,
    a_pct_min=5.0,
    touch_high_min=0.97,
    touch_lag_max=1,
    gap_min=8,
    gap_max=12,
    pullback_min=5.0,
    after_days_min=2,
    shrink_vr_max=0.9,
    t_pct_min=3.0,
    t_vprev_min=1.2,
    t_vr_min=1.0,
    ma10_near_pct=3.0,
    recover_days=3,
)
N_PARAMS = len(PARAMS)


def merge_params(overrides=None):
    P = dict(PARAMS)
    if overrides:
        P.update(overrides)
    return P


# 📏 支撑/压力线对外统一口径（2027-01-02）：common/level_lines.py::analyze / levels
#    本模型内部压力线已于 2027-01-02 切换为 common/level_lines.py::_pressure
#    （前60日非冲高回落最高价），与山石研究版、个股诊断、买卖策略同源。

def compute_features(bars):
    if not bars or len(bars) < MIN_BARS:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    n = len(bars)
    dates = [str(b["date"]) for b in bars]
    o = np.array([float(b["open"]) for b in bars], dtype=float)
    h = np.array([float(b["high"]) for b in bars], dtype=float)
    l = np.array([float(b["low"]) for b in bars], dtype=float)
    c = np.array([float(b["close"]) for b in bars], dtype=float)
    v = np.array([float(b["volume"]) for b in bars], dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        pct = np.concatenate(([0.0], (c[1:] / c[:-1] - 1) * 100))
        vr = np.full(n, np.nan)
        for i in range(5, n):
            m = v[i - 5:i].mean()
            if m > 0:
                vr[i] = v[i] / m
        ma5 = pd.Series(c).rolling(5).mean().values
        ma10 = pd.Series(c).rolling(10).mean().values
        ma20 = pd.Series(c).rolling(20).mean().values
    return dict(n=n, dates=dates, o=o, h=h, l=l, c=c, v=v,
                pct=pct, vr=vr, ma5=ma5, ma10=ma10, ma20=ma20)


def _anchor_res(f, a, P):
    """压力线 P = A 日前 60 日非冲高回落最高价（严格因果·全系统统一口径）。"""
    if a < 60:
        return None
    res = float(_ll._pressure(f["h"], f["c"], a, 60))
    return res if res > 0 else None


def _check_signal(f, a, t, P):
    """检查 (A=a, T=t) 是否满足完整观察口径；满足返回特征 dict。"""
    if t <= a or t - a < P["gap_min"] or t - a > P["gap_max"]:
        return None
    if t < 20:
        return None
    vr, pct, h, l, c, v = f["vr"], f["pct"], f["h"], f["l"], f["c"], f["v"]
    ma5, ma10, ma20 = f["ma5"], f["ma10"], f["ma20"]

    res = _anchor_res(f, a, P)
    if res is None:
        return None
    if not (np.isfinite(vr[a]) and vr[a] >= P["a_vr_min"] and pct[a] >= P["a_pct_min"]):
        return None

    # A 日或 A+1 日内触及 0.97P（允许 A 日未到、次日补到）
    tend = min(a + P["touch_lag_max"], f["n"] - 1)
    if tend >= t:
        return None
    hs = h[a:tend + 1]
    if float(np.max(hs)) < res * P["touch_high_min"]:
        return None
    touch_lag = int(np.argmax(hs))
    H_touch = float(np.max(hs))

    # 回调窗口 A+1 .. T-1（缩量稳定 + 止跌 + 10 日线支撑）
    lo, hi = a + 1, t - 1
    if hi < lo:
        return None
    lowmin = float(np.min(l[lo:hi + 1]))
    low_idx = lo + int(np.argmin(l[lo:hi + 1]))
    depth = (float(h[a]) - lowmin) / float(h[a]) * 100.0
    if depth < P["pullback_min"]:
        return None
    after_days = t - low_idx - 1
    if after_days < P["after_days_min"]:
        return None
    if float(np.min(l[low_idx + 1:t + 1])) < lowmin * 0.999:
        return None
    mid_vr = vr[lo:hi + 1]
    mid_vr = mid_vr[np.isfinite(mid_vr)]
    if len(mid_vr) == 0 or float(np.median(mid_vr)) > P["shrink_vr_max"]:
        return None

    near_close = float(np.min(np.abs(c[lo:hi + 1] / ma10[lo:hi + 1] - 1.0)) * 100.0)
    if near_close > P["ma10_near_pct"]:
        return None
    below = [k for k in range(lo, t + 1) if np.isfinite(ma10[k]) and c[k] < ma10[k]]
    for k in below:
        end = min(k + P["recover_days"], t)
        if not any(np.isfinite(ma10[j]) and c[j] > ma10[j] for j in range(k + 1, end + 1)):
            return None

    # T 提示日：放量站上压力线并突破 A 日最高
    if not (pct[t] >= P["t_pct_min"] and c[t] > res and c[t] > c[a] and h[t] > h[a]):
        return None
    if not (v[t] >= v[t - 1] * P["t_vprev_min"]):
        return None
    if not (np.isfinite(vr[t]) and vr[t] >= P["t_vr_min"]):
        return None
    if not (c[t] > ma5[t] and c[t] > ma10[t] and c[t] > ma20[t]):
        return None

    return dict(
        gap=t - a,
        resistance=round(res, 3),
        touch_date=f["dates"][a + touch_lag],
        touch_lag=touch_lag,
        touch_high=round(H_touch, 3),
        pullback_depth=round(depth, 2),
        after_days=int(after_days),
        shrink_vr=round(float(np.median(mid_vr)), 2),
        anchor_vr=round(float(vr[a]), 2),
        anchor_pct=round(float(pct[a]), 2),
        tip_pct=round(float(pct[t]), 2),
        tip_vr=round(float(vr[t]), 2),
        tip_vprev=round(float(v[t] / v[t - 1]), 2),
        tip_close=round(float(c[t]), 2),
        tip_high=round(float(h[t]), 2),
        tip_low=round(float(l[t]), 2),
        near_close=round(near_close, 2),
        below_days=len(below),
        tip_dist_ma5=round(float((c[t] / ma5[t] - 1) * 100), 2),
        tip_dist_ma10=round(float((c[t] / ma10[t] - 1) * 100), 2),
        tip_dist_ma20=round(float((c[t] / ma20[t] - 1) * 100), 2),
    )


def _record(f, a, t, feat, code, name):
    rec = dict(feat)
    rec.update({
        "code": code,
        "name": name,
        "anchor_date": f["dates"][a],
        "tip_date": f["dates"][t],
        "close": round(float(f["c"][t]), 2),
        "score": round(float(f["vr"][t] or 0), 2),
    })
    return rec


def scan_recent(bars, code, name, recent_dates, params=None):
    """扫描指定最近交易日窗口内的山石模型提示信号（严格因果）。

    同一锚定形态只保留最早提示日；同一提示日只保留最早锚定日。
    """
    if not bars or len(bars) < MIN_BARS or not recent_dates:
        return []
    P = merge_params(params)
    f = compute_features(bars)
    if not f:
        return []
    dates = f["dates"]
    recent = set(str(d) for d in recent_dates)
    idx = [i for i, d in enumerate(dates) if d in recent]
    if not idx:
        return []
    min_t, max_t = min(idx), max(idx)
    a_start = max(P["pres_win"], min_t - P["gap_max"])
    a_end = min(max_t - P["gap_min"], f["n"] - 1 - P["gap_min"])
    out, seen_t = [], set()
    for a in range(a_start, a_end + 1):
        res = _anchor_res(f, a, P)
        if res is None:
            continue
        if not (np.isfinite(f["vr"][a]) and f["vr"][a] >= P["a_vr_min"]
                and f["pct"][a] >= P["a_pct_min"]):
            continue
        tend = min(a + P["touch_lag_max"], f["n"] - 1)
        if float(np.max(f["h"][a:tend + 1])) < res * P["touch_high_min"]:
            continue
        # 同一 A 只取最早满足条件的 T；若最早 T 不在窗口内则跳过该 A
        for t in range(a + P["gap_min"], min(a + P["gap_max"], f["n"] - 1) + 1):
            feat = _check_signal(f, a, t, P)
            if not feat:
                continue
            T = dates[t]
            if T in recent and T not in seen_t:
                seen_t.add(T)
                out.append(_record(f, a, t, feat, code, name))
            break
    out.sort(key=lambda r: (r["tip_date"], r["code"]))
    return out


def detect_at(bars, code, name, target=None, params=None):
    """因果判定：bars 最后一根为提示日 T，返回命中信号或 None。"""
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    last = str(bars[-1].get("date", ""))
    if target and last != str(target):
        return None
    sigs = scan_recent(bars, code, name, [last], params=params)
    return sigs[0] if sigs else None


def scan_one(ctx, code, name, target=None, params=None):
    bars = ctx.kline(code, count=KLINE_COUNT)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if len(bars) < MIN_BARS:
        return None
    if target and str(bars[-1].get("date")) != str(target):
        return None
    return detect_at(bars, code, name, target=target, params=params)


# 双黄金样本（2027-01-02 用户定稿：山石网科 + 奇安信，同源形态 A=12-03→触达12-04→T放量突破）
GOLDEN_SAMPLES = [
    {"code": "688030", "name": "山石网科", "anchor_date": "2026-12-03", "touch_date": "2026-12-04",
     "tip_date": "2026-12-17", "resistance": 20.31, "tip_close": 20.59, "tip_pct": 10.11,
     "gap": 10, "shrink_vr": 0.76, "anchor_vr": 4.16, "tip_vr": 1.30},
    {"code": "688561", "name": "奇安信", "anchor_date": "2026-12-03", "touch_date": "2026-12-04",
     "tip_date": "2026-12-21", "resistance": 31.37, "tip_close": 32.85, "tip_pct": 13.04,
     "gap": 12, "shrink_vr": 0.83, "anchor_vr": 1.88, "tip_vr": 2.53},
]


def verify_golden(ctx=None):
    """山石双黄金样本回归：2/2 必须命中，且 tip_date / resistance 与标定一致。"""
    if ctx is None:
        import os
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from common.kit import ModelContext
        ctx = ModelContext("powei")
    out = []
    for g in GOLDEN_SAMPLES:
        bars = sorted(ctx.kline(g["code"], count=KLINE_COUNT), key=lambda b: b["date"])
        sigs = scan_recent(bars, g["code"], g["name"], [g["tip_date"]])
        got = sigs[0] if sigs else None
        ok = bool(got) and got.get("anchor_date") == g["anchor_date"]             and got.get("tip_date") == g["tip_date"]             and abs(float(got.get("resistance", 0)) - g["resistance"]) <= 0.02
        out.append({**g, "hit": bool(got), "pass": bool(ok), "got": got})
    return out


if __name__ == "__main__":
    if "--golden" in sys.argv:
        res = verify_golden()
        for x in res:
            print("%s %s T=%s A=%s 压力%.2f → %s" % (
                x["code"], x["name"], x["tip_date"], x["anchor_date"],
                x["resistance"], "✅PASS" if x["pass"] else "❌FAIL"))
        print("黄金样本回归: %d/%d" % (sum(1 for x in res if x["pass"]), len(res)))
        sys.exit(0 if all(x["pass"] for x in res) else 2)
