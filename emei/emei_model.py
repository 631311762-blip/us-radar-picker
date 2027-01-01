#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""峨眉模型 · 试盘日 + 放量突破提示日（T+5 收盘口径）

用户 2026-12-31 定义，源自两只黄金样本（任何规则变更必须保持 2/2 命中）：
  · 峨眉山(000888)：2026-11-11 试盘日（放量长上影、突破20日高但收盘未过前高），
    整理后 2026-12-08 放量突破（提示日）；
  · 英方软件(688435)：2026-12-04 试盘日，2026-12-18 放量突破（提示日）。

模型结构（严格因果，只用提示日 T 及之前已收盘数据）：
  1) 试盘日 B（T 前 3~35 个交易日内的任一天，取最早满足者）：
       · 量比 vr_B = 当日量 / 前5日均量 ≥ 1.8           （放量试盘）
       · 上影线 (high-max(open,close))/前收 ≥ 4.0%      （冲高回落试盘）
       · 当日最高 / 前收 - 1 ≥ 9.0%                    （盘中冲击力）
       · 最高价 > 前 20 日最高                         （向上试探）
       · 收盘价 < 前 60 日最高                         （前高未破，符合"前高未破"）
       · B 之前至少有 60 根K线
  2) 提示日 T（放量突破）：
       · 与试盘日间隔 3~35 个交易日（V1.1 放宽：4~30 → 3~35）
       · 量比 vr_T ≥ 2.5                               （放量）
       · 最高 / 前收 - 1 ≥ 9.0%
       · 0 < 当日涨幅 ≤ 11.0%（V1.1 放宽：10%→11%，容纳双创10~11%突破）
       · 上影线 ≥ 3.0%（V1.1 放宽：3.5%→3.0%，突破日仍有换手，非一字板）
       · 最高价 > 试盘后整理平台压力线 max(high[B+1:T]) （突破压力线）
       · 收盘价 > MA5、MA10、MA20                      （站上支撑均线）
       · 且收盘距 MA5/10/20 不超过 11%/13%/15%         （不追过度乖离）
       · 提示日沪深300近20日收益 > -1.5%                （市场环境过滤，非单边暴跌）

回测口径：T+1 开盘买入、T+5 收盘卖出、扣费 0.16% 往返；基准为沪深300同窗口。
"""
import numpy as np
import pandas as pd

MODEL_NAME = "峨眉模型"
MODEL_KEY = "emei"
VERSION = "V1.1"

# 黄金样本（标定基准）：任何规则/参数变更必须保证 2/2 继续命中
GOLDEN_SAMPLES = [
    {"code": "000888", "name": "峨眉山", "trial_date": "2026-11-11", "tip_date": "2026-12-08"},
    {"code": "688435", "name": "英方软件", "trial_date": "2026-12-04", "tip_date": "2026-12-18"},
]

# 参数（与 emei/config.json 保持一致）
# V1.1(2026-12-31)：放宽整理间隔4~30→3~35、提示日涨幅上限10→11%、上影下限3.5→3.0%，
# 全样本202→262条，胜率55.73%、净期望+2.634%、t3.75、6仓回撤-13.73%，三项验证全过。
PARAMS = dict(
    trial_vr_min=1.8,          # 试盘日量比下限（前5日均量口径）
    trial_shadow_min=4.0,      # 试盘日上影线/前收下限(%)
    trial_high_pct_min=9.0,    # 试盘日最高/前收-1 下限(%)
    trial_break_lookback=20,   # 试盘日突破前高观察窗口
    trial_unbroken_lookback=60,  # 前高未破观察窗口（收盘基准）
    min_prior_bars=60,         # 试盘日之前最少K线数
    gap_min=3,                 # 试盘日→提示日最小间隔(交易日)（V1.1: 4→3）
    gap_max=35,                # 试盘日→提示日最大间隔(交易日)（V1.1: 30→35）
    tip_vr_min=2.5,            # 提示日量比下限
    tip_high_pct_min=9.0,      # 提示日最高/前收-1 下限(%)
    tip_pct_max=11.0,          # 提示日涨幅上限(%)(V1.1: 10→11)
    tip_upper_min=3.0,         # 提示日上影线下限(%)(V1.1: 3.5→3.0)
    max_dist_ma5=11.0,         # 收盘距 MA5 上限(%)
    max_dist_ma10=13.0,        # 收盘距 MA10 上限(%)
    max_dist_ma20=15.0,        # 收盘距 MA20 上限(%)
    mkt_ret20_min=-1.5,        # 沪深300近20日收益下限(%)
)
N_PARAMS = len(PARAMS)
KLINE_COUNT = 200
MIN_BARS = 80


def merge_params(overrides=None):
    p = dict(PARAMS)
    if overrides:
        p.update(overrides)
    return p


def compute_features(bars):
    """由按日期升序的K线计算因果特征（只使用当日及之前数据）。"""
    n = len(bars)
    if n < 6:
        return None
    dates = [b["date"] for b in bars]
    o = np.array([float(b["open"]) for b in bars], dtype=float)
    h = np.array([float(b["high"]) for b in bars], dtype=float)
    l = np.array([float(b["low"]) for b in bars], dtype=float)
    c = np.array([float(b["close"]) for b in bars], dtype=float)
    v = np.array([float(b.get("volume", 0) or 0) for b in bars], dtype=float)
    sv = pd.Series(v)
    v5prev = sv.shift(1).rolling(5).mean().values
    with np.errstate(divide="ignore", invalid="ignore"):
        vr = v / v5prev
    prev_c = np.concatenate(([np.nan], c[:-1]))
    with np.errstate(divide="ignore", invalid="ignore"):
        pct = (c / prev_c - 1) * 100
        h_pct = (h / prev_c - 1) * 100
        upper = (h - np.maximum(o, c)) / prev_c * 100
    prior20h = pd.Series(h).shift(1).rolling(20).max().values
    prior60h = pd.Series(h).shift(1).rolling(60).max().values
    ma5 = pd.Series(c).rolling(5).mean().values
    ma10 = pd.Series(c).rolling(10).mean().values
    ma20 = pd.Series(c).rolling(20).mean().values
    return dict(n=n, dates=dates, o=o, h=h, l=l, c=c, v=v, vr=vr, pct=pct,
                h_pct=h_pct, upper=upper, prior20h=prior20h, prior60h=prior60h,
                ma5=ma5, ma10=ma10, ma20=ma20)


def _trial_ok(f, b, P):
    """试盘日 B 条件（全部只用 B 日及之前数据）。"""
    if b < P["min_prior_bars"]:
        return False
    if not np.isfinite(f["vr"][b]) or f["vr"][b] < P["trial_vr_min"]:
        return False
    if not np.isfinite(f["upper"][b]) or f["upper"][b] < P["trial_shadow_min"]:
        return False
    if not np.isfinite(f["h_pct"][b]) or f["h_pct"][b] < P["trial_high_pct_min"]:
        return False
    if not np.isfinite(f["prior20h"][b]) or not (f["h"][b] > f["prior20h"][b]):
        return False
    if not np.isfinite(f["prior60h"][b]) or not (f["c"][b] < f["prior60h"][b]):
        return False
    return True


def _tip_ok(f, t, P):
    """提示日 T 自身条件（不依赖 B，全部只用 T 日及之前数据）。"""
    if t < P["min_prior_bars"] + P["gap_min"]:
        return False
    if not np.isfinite(f["vr"][t]) or f["vr"][t] < P["tip_vr_min"]:
        return False
    if not np.isfinite(f["h_pct"][t]) or f["h_pct"][t] < P["tip_high_pct_min"]:
        return False
    if not np.isfinite(f["pct"][t]) or not (0 < f["pct"][t] <= P["tip_pct_max"]):
        return False
    if not np.isfinite(f["upper"][t]) or f["upper"][t] < P["tip_upper_min"]:
        return False
    for label, ma_key, cap_key in (("ma5", "ma5", "max_dist_ma5"),
                                   ("ma10", "ma10", "max_dist_ma10"),
                                   ("ma20", "ma20", "max_dist_ma20")):
        ma = f[ma_key][t]
        if not np.isfinite(ma) or ma <= 0:
            return False
        if f["c"][t] <= ma:
            return False
        if (f["c"][t] / ma - 1) * 100 > P[cap_key]:
            return False
    return True


def _pair_ok(f, t, b, P):
    if not (P["gap_min"] <= t - b <= P["gap_max"]):
        return False
    if not _trial_ok(f, b, P):
        return False
    cons_high = float(np.max(f["h"][b + 1:t]))
    if not (f["h"][t] > cons_high):
        return False
    return True


def _signal_record(f, t, b, code, name, P, hs_ret20):
    cons_high = float(np.max(f["h"][b + 1:t]))
    ma5, ma10, ma20 = f["ma5"][t], f["ma10"][t], f["ma20"][t]
    return dict(
        code=code, name=name, model=MODEL_NAME, version=VERSION,
        trial_date=f["dates"][b], tip_date=f["dates"][t],
        gap=int(t - b),
        trial_vr=round(float(f["vr"][b]), 2),
        trial_shadow=round(float(f["upper"][b]), 2),
        trial_high_pct=round(float(f["h_pct"][b]), 2),
        trial_prior20h=round(float(f["prior20h"][b]), 2),
        trial_prior60h=round(float(f["prior60h"][b]), 2),
        tip_vr=round(float(f["vr"][t]), 2),
        tip_pct=round(float(f["pct"][t]), 2),
        tip_high_pct=round(float(f["h_pct"][t]), 2),
        tip_upper=round(float(f["upper"][t]), 2),
        cons_high=round(cons_high, 2),
        tip_high=round(float(f["h"][t]), 2),
        tip_close=round(float(f["c"][t]), 2),
        ma5=round(float(ma5), 2), ma10=round(float(ma10), 2),
        ma20=round(float(ma20), 2),
        dist_ma5=round(float((f["c"][t] / ma5 - 1) * 100), 2),
        dist_ma10=round(float((f["c"][t] / ma10 - 1) * 100), 2),
        dist_ma20=round(float((f["c"][t] / ma20 - 1) * 100), 2),
        mkt_ret20=round(float(hs_ret20), 2) if hs_ret20 is not None else None,
        close=round(float(f["c"][t]), 2),
        score=round(float(f["vr"][t]), 2),
        branch="试盘突破",
    )


def find_signals(f, code, name, P, hs_ret20_map=None, hs_ret20_at=None,
                 start=None, end=None):
    """在特征序列中找出所有提示日 T 的信号（每个 T 取最早满足的试盘日 B）。"""
    if not f:
        return []
    out = []
    n = f["n"]
    t0 = P["min_prior_bars"] + P["gap_min"]
    for t in range(t0, n):
        T = f["dates"][t]
        if start and T < start:
            continue
        if end and T > end:
            continue
        hs = hs_ret20_at if hs_ret20_at is not None else (hs_ret20_map or {}).get(T)
        if hs is None or not np.isfinite(hs) or hs <= P["mkt_ret20_min"]:
            continue
        if not _tip_ok(f, t, P):
            continue
        b_start = max(P["min_prior_bars"], t - P["gap_max"])
        b_end = t - P["gap_min"]
        for b in range(b_start, b_end + 1):
            if _pair_ok(f, t, b, P):
                out.append(_signal_record(f, t, b, code, name, P, hs))
                break
    return out


def detect_at(bars, code, name, hs_ret20, params=None):
    """因果判定：bars 最后一根为提示日 T，返回命中信号 dict 或 None。"""
    if not bars or len(bars) < MIN_BARS:
        return None
    P = merge_params(params)
    f = compute_features(bars)
    if not f:
        return None
    t = f["n"] - 1
    if hs_ret20 is None or not np.isfinite(hs_ret20) or hs_ret20 <= P["mkt_ret20_min"]:
        return None
    if not _tip_ok(f, t, P):
        return None
    b_start = max(P["min_prior_bars"], t - P["gap_max"])
    b_end = t - P["gap_min"]
    for b in range(b_start, b_end + 1):
        if _pair_ok(f, t, b, P):
            return _signal_record(f, t, b, code, name, P, hs_ret20)
    return None


# ── 观察样本 R4（2027-01-01 用户确认落地，仅观察非买入，全市场含主板）────────
# 不用试盘日，只用「压力线」：压力线 = 提示日前20日最高收盘价(不含当日，
# 避免单根长上影抬高压力线，如英方软件12-04的30.89 vs 真实压力27.00=12-03收盘)。
# 提示日盘中上破压力线、收盘尚未站上 + 放量冲高带长上影 = 「准备突破」。
OBSERVE_R4_PARAMS = dict(
    pressure_lookback=20,          # 压力线：近端前20日最高收盘价
    pressure_fallback_lookback=30, # R4.1：近端20日无高于昨收的压力时回看前30日
    vr_min=2.5,                    # 量比下限（当日量/前5日均量）
    upper_min=3.0,                 # 上影线/前收下限(%)
    high_pct_min=9.0,              # 盘中冲高/前收下限(%)
)


def detect_observe_r4(bars, code, name="", params=None):
    """R4.1 自适应压力线观察样本（仅观察、非买入，全市场含主板；严格因果无前视）。
    压力线P：近端20日最高收盘价若高于昨收则取之；否则（近端无压力、刚从底部反弹）
    回看前30日最高收盘价。避免20日窗口退化成昨收（飞天诚信12-04：P20=昨收11.50，
    P30=12.62）或30日窗口纳入过远高点（山石网科12-01：P20=14.76，P30=18.56）。
    提示日条件：量比≥2.5、上影≥3%、盘中冲高≥9%、最高价>P 且 收盘价<P
    （盘中放量冲关、收盘未站稳）。
    标定样本6/6命中：峨眉山000888(12-08,P=10.95)、英方软件688435(12-18,P=27.00)、
    奥雅股份300949(10-21,P=24.84)、飞天诚信300386(08-18,P=12.56;12-04,P=12.62)、
    山石网科688030(12-01,P=14.76)。
    2026全市场897条，牛股率(10日内最高收盘≥30%)4.7% vs 基准2.2%，亏>10% 14.7%。
    """
    p = dict(OBSERVE_R4_PARAMS)
    if params:
        p.update(params)
    if not bars or len(bars) < p["pressure_lookback"] + 10:
        return None
    f = compute_features(bars)
    if not f:
        return None
    t = f["n"] - 1
    c = pd.Series(f["c"])
    p20 = float(c.shift(1).rolling(p["pressure_lookback"]).max().values[t])
    p30 = float(c.shift(1).rolling(p["pressure_fallback_lookback"]).max().values[t])
    prev_close = float(f["c"][t - 1]) if t >= 1 else 0.0
    if not (np.isfinite(p20) and np.isfinite(p30)):
        return None
    pressure_window = p["pressure_lookback"] if (np.isfinite(prev_close) and p20 > prev_close) else p["pressure_fallback_lookback"]
    pressure = p20 if pressure_window == p["pressure_lookback"] else p30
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
    return dict(code=str(code).zfill(6), name=name, tip_date=f["dates"][t],
                pressure=round(pressure, 2), high=round(high, 2), close=round(close, 2),
                high_pct=round((high / pressure - 1) * 100, 2),
                close_pct=round((close / pressure - 1) * 100, 2),
                vr=round(float(vr), 2), upper=round(float(upper), 2),
                h_pct=round(float(h_pct), 2), pressure_window=pressure_window,
                observe="R4.1-压力线观察(非买入)")


def scan_observe_r4(ctx, code, name, target=None, params=None):
    """生产入口：判定 target 日（默认最后一根）是否命中 R4 观察样本。"""
    bars = ctx.kline(code, count=KLINE_COUNT)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target and bars[-1].get("date") != target:
        return None
    return detect_observe_r4(bars, code, name, params=params)


def scan_one(ctx, code, name, target=None, hs_ret20=None, params=None):
    """生产入口：从共享K线读该票，判定 target 日（默认最后一根）是否命中。"""
    bars = ctx.kline(code, count=KLINE_COUNT)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if len(bars) < MIN_BARS:
        return None
    if target and bars[-1].get("date") != target:
        return None
    return detect_at(bars, code, name, hs_ret20, params=params)
