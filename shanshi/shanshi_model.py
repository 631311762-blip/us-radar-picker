#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""山石模型（研究版）· 压力位回踩缩量 + 小量放量提示（T+5 口径）

用户 2026-12-31 定义，源自山石网科(688030) 2026-12 形态：
  1) A 放量触压力位：压力位 R 采用全系统统一口径（common/level_lines.py：A 前 60 日内
     「非冲高回落日」最高价，收盘/最高>0.95；2027-01-02 用户定替换，回测改善）；A 日放量上涨
     （量比≥2、涨幅≥5%），最高价触及压力位 R（0.95R~1.08R）且收盘不远离 R；
  2) 回调后 B 企稳突破：A 后 4~25 个交易日出现回调（自 A 收盘最大回撤≥3%），
     B 日放量上涨（涨幅≥3%、量比≥1.0），收盘站上 R，最高突破 A~B 区间高点；
  3) C 上涨：B 后 1~5 个交易日出现大涨日（涨幅≥4%、量比≥0.9），收盘/最高创新高；
  4) S 缩量回踩支撑：C 后 1~6 个交易日回踩 R（最低 0.92R~1.06R、收盘 0.94R~1.20R），
     自 C 收盘回落，且显著缩量（量比≤0.85、量≤前日*0.85）；
  5) T 小量放量提示日：S 后 1~4 个交易日首次出现小量放量上涨（涨幅≥1.5%、
     量≥前日*1.15、量比 0.9~2.2），收盘站上 MA5/MA10/MA20 且不破 R*0.95。

说明：用户描述的“后续逐步提高量能到主升浪”属于 T 日之后的走势特征，
不能作为 T 日选股条件（否则构成前视），本模型仅使用 T 日及之前已收盘数据。

回测口径：T+1 开盘买入、T+5 收盘卖出、扣费 0.16% 往返；基准沪深300同窗口。
"""
# 🗄️ 已归档（2027-01-02 用户拍板）：本五阶段研究版仅保留用于历史回测复现，
#    不参与任何对外诊断卡/推送/台账；山石唯一对外口径为 shanshi_obs_model V2.2。

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"))
import level_lines as _ll  # noqa: E402 全系统统一压力线口径

MODEL_NAME = "山石模型"
MODEL_KEY = "shanshi"
VERSION = "V0.2-研究版"
ARCHIVED = True   # 2027-01-02 用户拍板归档，仅历史回测复现

GOLDEN_SAMPLES = [
    {"code": "688030", "name": "山石网科", "anchor_date": "2026-12-03",
     "breakout_date": "2026-12-17", "up_date": "2026-12-21",
     "shrink_date": "2026-12-23", "tip_date": "2026-12-25"},
]

PARAMS = dict(
    res_lookback=60, res_min_age=15,
    a_vr_min=2.0, a_pct_min=5.0,
    a_high_res_lo=0.95, a_high_res_hi=1.08, a_close_res_min=0.92,
    gap_ab_min=4, gap_ab_max=25,
    b_pct_min=3.0, b_vr_min=1.0, b_depth_min=3.0,
    gap_bc_min=1, gap_bc_max=5,
    c_pct_min=4.0, c_vr_min=0.9,
    gap_cs_min=1, gap_cs_max=6,
    s_low_res_lo=0.92, s_low_res_hi=1.06,
    s_close_res_lo=0.94, s_close_res_hi=1.20,
    s_pull_c_max=0.97, s_vr_max=0.85, s_vprev_max=0.85,
    gap_st_min=1, gap_st_max=4,
    t_pct_min=1.5, t_vprev_min=1.15,
    t_vr_min=0.9, t_vr_max=2.2, t_low_res_min=0.95,
    require_first=1,
)
N_PARAMS = len(PARAMS)
KLINE_COUNT = 220
MIN_BARS = 120


def merge_params(overrides=None):
    P = dict(PARAMS)
    if overrides:
        P.update(overrides)
    return P


# 📏 支撑/压力线对外统一口径（2027-01-02）：common/level_lines.py::analyze / levels
#    本模型内部压力线已于 2027-01-02 切换为 common/level_lines.py::_pressure
#    （前60日非冲高回落最高价），与个股诊断、买卖策略、奇安信型B完全同源。

def compute_features(bars):
    if not bars or len(bars) < MIN_BARS:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    n = len(bars)
    dates = [b["date"] for b in bars]
    o = np.array([float(b["open"]) for b in bars])
    h = np.array([float(b["high"]) for b in bars])
    l = np.array([float(b["low"]) for b in bars])
    c = np.array([float(b["close"]) for b in bars])
    v = np.array([float(b["volume"]) for b in bars])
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


def _scan_pairs(f, P):
    """按五阶段顺序枚举 (A,B,C,S,T)，每个 T 取最早满足的 A/B/C/S 组合。"""
    n = f["n"]
    dates = f["dates"]
    h, l, c, v = f["h"], f["l"], f["c"], f["v"]
    pct, vr = f["pct"], f["vr"]
    ma5, ma10, ma20 = f["ma5"], f["ma10"], f["ma20"]
    L = P["res_lookback"]
    AGE = P["res_min_age"]
    for a in range(L, n - 1):
        # A 段两种形态（2027-01-02 用户提出：奇安信与山石网科走势接近但未命中）
        #   up   ：放量长阳直接打到压力位并收在高位（山石网科 12-03 +20% 收=R）
        #   spike：盘中冲高触及压力后回落（奇安信 12-04 高 31.10≈R、收 28.26=0.886R），
        #          当日可以是阴线；用 a_mode="both" 才启用，默认 "up" 保持生产不变
        if not np.isfinite(vr[a]):
            continue
        up_touch = (vr[a] >= P["a_vr_min"] and pct[a] >= P["a_pct_min"])
        spike_touch = (P.get("a_mode", "up") == "both"
                       and vr[a] >= P.get("a_spike_vr_min", 1.2))
        if not (up_touch or spike_touch):
            continue
        res = float(_ll._pressure(h, c, a, 60))  # 统一口径：前60日非冲高回落最高价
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


def _record(f, a, b, ci, s, t, res, depth, code, name, P):
    return {
        "code": code, "name": name,
        "anchor_date": f["dates"][a], "breakout_date": f["dates"][b],
        "up_date": f["dates"][ci], "shrink_date": f["dates"][s],
        "tip_date": f["dates"][t],
        "gap_ab": b - a, "gap_bc": ci - b, "gap_cs": s - ci, "gap_st": t - s,
        "resistance": round(res, 3),
        "anchor_vr": round(float(f["vr"][a]), 2),
        "anchor_pct": round(float(f["pct"][a]), 2),
        "pullback_depth": round(float(depth), 2),
        "breakout_pct": round(float(f["pct"][b]), 2),
        "breakout_vr": round(float(f["vr"][b]), 2),
        "up_pct": round(float(f["pct"][ci]), 2),
        "shrink_vr": round(float(f["vr"][s]), 2),
        "shrink_vprev": round(float(f["v"][s] / f["v"][s - 1]), 2),
        "tip_pct": round(float(f["pct"][t]), 2),
        "tip_vr": round(float(f["vr"][t]), 2),
        "tip_vprev": round(float(f["v"][t] / f["v"][t - 1]), 2),
        "tip_close": round(float(f["c"][t]), 2),
        "tip_low": round(float(f["l"][t]), 2),
        "tip_dist_ma5": round(float((f["c"][t] / f["ma5"][t] - 1) * 100), 2),
        "tip_dist_ma20": round(float((f["c"][t] / f["ma20"][t] - 1) * 100), 2),
        "branch": "压力位回踩缩量启动",
    }


def find_signals(f, code, name, P, start=None, end=None):
    if not f:
        return []
    out = []
    seen_t = set()
    for a, b, ci, s, t, res, depth in _scan_pairs(f, P):
        T = f["dates"][t]
        if start and T < start:
            continue
        if end and T > end:
            continue
        if T in seen_t:
            continue
        seen_t.add(T)
        out.append(_record(f, a, b, ci, s, t, res, depth, code, name, P))
    out.sort(key=lambda r: r["tip_date"])
    return out


def detect_at(bars, code, name, hs_ret20=None, params=None):
    """因果判定：bars 最后一根为提示日 T，返回命中信号 dict 或 None。"""
    if not bars or len(bars) < MIN_BARS:
        return None
    P = merge_params(params)
    f = compute_features(bars)
    if not f:
        return None
    last_date = f["dates"][-1]
    sigs = find_signals(f, code, name, P, start=last_date, end=last_date)
    return sigs[0] if sigs else None


def scan_one(ctx, code, name, target=None, hs_ret20=None, params=None):
    bars = ctx.kline(code, count=KLINE_COUNT)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if len(bars) < MIN_BARS:
        return None
    if target and bars[-1].get("date") != target:
        return None
    return detect_at(bars, code, name, hs_ret20, params=params)
