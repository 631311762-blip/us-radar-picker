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


# ── 观察池 R4.2 分支（2027-01-02 用户选定 404 条方案落地）──────────────
# 在 R4.1 压力线观察池基础上，只用提示日 T 及之前数据，按「走势 + 量比」分两支：
#   A9 均线刚拐头·贴线突破：
#      v_vs_prev 2~5、ma20_slope5 0~2%、upper≤7%、c_vs_ma5≤9%、
#      ret5_pre≤10%、ret10_pre≤20%、c_vs_ma20≤15%
#   B2 中继整理·标准放量（剔除A9后）：
#      v_vs_prev 2~5、ret5_pre 5~10%、ma10_slope5 0~5%、vr 2.5~5、
#      upper≤9%、c_vs_ma5≤9%、ret10_pre≤20%、c_vs_ma20≤15%
# 回测：2024-06-01~2026-12-18，A9+B2 共 404 条；扣费后胜率 55.7%、
# 净期望 +3.11%、t=5.29、6仓回撤 -11.26%，六条+三项验证全过、评分卡7/8。
# 仅观察非买入；与旧 V1.1 试盘模型独立并存。
R42_VERSION = "R4.2"
OBSERVE_R42_PARAMS = dict(
    v_vs_prev_min=2.0,
    v_vs_prev_max=5.0,
    a9_ma20_slope_min=0.0,
    a9_ma20_slope_max=2.0,
    a9_upper_max=7.0,
    a9_c_vs_ma5_max=9.0,
    a9_ret5_pre_max=10.0,
    a9_ret10_pre_max=20.0,
    a9_c_vs_ma20_max=15.0,
    b2_ret5_pre_min=5.0,
    b2_ret5_pre_max=10.0,
    b2_ma10_slope_min=0.0,
    b2_ma10_slope_max=5.0,
    b2_vr_min=2.5,
    b2_vr_max=5.0,
    b2_upper_max=9.0,
    b2_c_vs_ma5_max=9.0,
    b2_ret10_pre_max=20.0,
    b2_c_vs_ma20_max=15.0,
)
R42_BRANCH_LABELS = {
    "A9": "A9均线刚拐头·贴线突破",
    "B2": "B2中继整理·标准放量",
}


def _r42_features(f, t):
    """由 compute_features 结果计算 R4.2 分支特征（严格 T 日及之前）。"""
    c, v = f["c"], f["v"]
    ma5, ma10, ma20 = f["ma5"], f["ma10"], f["ma20"]
    def _pct(a, b):
        if not (np.isfinite(a) and np.isfinite(b) and b > 0):
            return np.nan
        return (a / b - 1) * 100
    out = dict(
        v_vs_prev=(v[t] / v[t - 1]) if t >= 1 and np.isfinite(v[t - 1]) and v[t - 1] > 0 else np.nan,
        vr=f["vr"][t],
        upper=f["upper"][t],
        ret5_pre=_pct(c[t], c[t - 5]) if t >= 5 else np.nan,
        ret10_pre=_pct(c[t], c[t - 10]) if t >= 10 else np.nan,
        c_vs_ma5=_pct(c[t], ma5[t]),
        c_vs_ma20=_pct(c[t], ma20[t]),
        ma20_slope5=_pct(ma20[t], ma20[t - 5]) if t >= 5 else np.nan,
        ma10_slope5=_pct(ma10[t], ma10[t - 5]) if t >= 5 else np.nan,
    )
    return out


def _classify_r42_branch(bf, p):
    """返回 'A9' / 'B2' / None（None=未入主分支，仅留 R4.1 观察池）。"""
    vals = [bf.get(k) for k in ("v_vs_prev", "vr", "upper", "ret5_pre", "ret10_pre",
                                "c_vs_ma5", "c_vs_ma20", "ma20_slope5", "ma10_slope5")]
    if any(x is None or not np.isfinite(x) for x in vals):
        return None
    if not (p["v_vs_prev_min"] <= bf["v_vs_prev"] <= p["v_vs_prev_max"]):
        return None
    # A9：优先判定
    if (p["a9_ma20_slope_min"] <= bf["ma20_slope5"] <= p["a9_ma20_slope_max"]
            and bf["upper"] <= p["a9_upper_max"]
            and bf["c_vs_ma5"] <= p["a9_c_vs_ma5_max"]
            and bf["ret5_pre"] <= p["a9_ret5_pre_max"]
            and bf["ret10_pre"] <= p["a9_ret10_pre_max"]
            and bf["c_vs_ma20"] <= p["a9_c_vs_ma20_max"]):
        return "A9"
    # B2：剔除 A9 后
    if (p["b2_ret5_pre_min"] <= bf["ret5_pre"] <= p["b2_ret5_pre_max"]
            and p["b2_ma10_slope_min"] <= bf["ma10_slope5"] <= p["b2_ma10_slope_max"]
            and p["b2_vr_min"] <= bf["vr"] <= p["b2_vr_max"]
            and bf["upper"] <= p["b2_upper_max"]
            and bf["c_vs_ma5"] <= p["b2_c_vs_ma5_max"]
            and bf["ret10_pre"] <= p["b2_ret10_pre_max"]
            and bf["c_vs_ma20"] <= p["b2_c_vs_ma20_max"]):
        return "B2"
    return None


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
    bf = _r42_features(f, t)
    # 与回测特征表口径一致：分支判定使用保留2位小数的特征值（避免浮点边界抖动）
    bf = {k: (round(float(v), 2) if isinstance(v, (int, float, np.floating)) and np.isfinite(v) else v)
          for k, v in bf.items()}
    p42 = dict(OBSERVE_R42_PARAMS)
    if params:
        p42.update({k: v for k, v in params.items() if k in p42})
    branch = _classify_r42_branch(bf, p42)
    return dict(code=str(code).zfill(6), name=name, tip_date=f["dates"][t],
                pressure=round(pressure, 2), high=round(high, 2), close=round(close, 2),
                high_pct=round((high / pressure - 1) * 100, 2),
                close_pct=round((close / pressure - 1) * 100, 2),
                vr=round(float(vr), 2), upper=round(float(upper), 2),
                h_pct=round(float(h_pct), 2), pressure_window=pressure_window,
                LT=round(float(f["l"][t]), 2),
                v_vs_prev=round(float(bf["v_vs_prev"]), 2),
                ma20_slope5=round(float(bf["ma20_slope5"]), 2),
                ma10_slope5=round(float(bf["ma10_slope5"]), 2),
                ret5_pre=round(float(bf["ret5_pre"]), 2),
                ret10_pre=round(float(bf["ret10_pre"]), 2),
                c_vs_ma5=round(float(bf["c_vs_ma5"]), 2),
                c_vs_ma20=round(float(bf["c_vs_ma20"]), 2),
                r42_branch=branch,
                r42_branch_label=R42_BRANCH_LABELS.get(branch, "未入主分支"),
                observe="R4.1-压力线观察(非买入)")


def detect_observe_r42(bars, code, name="", params=None):
    """R4.2 分支观察样本：仅返回通过 A9/B2 分支的 R4.1 信号（仅观察非买入）。"""
    sig = detect_observe_r4(bars, code, name, params=params)
    if not sig or not sig.get("r42_branch"):
        return None
    sig = dict(sig)
    sig["observe"] = "R4.2-分支观察(A9/B2 404方案,非买入)"
    return sig


def scan_observe_r4(ctx, code, name, target=None, params=None):
    """生产入口：判定 target 日（默认最后一根）是否命中 R4 观察样本。"""
    # 2027-01-02 修复：历史回放必须按 target 截断 K 线。原实现读最新 K 线后
    #   用 bars[-1] != target 直接 return None，导致除最新交易日外全部空池。
    bars = ctx.kline(code, count=KLINE_COUNT, end=target)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target and bars[-1].get("date") != target:
        return None
    return detect_observe_r4(bars, code, name, params=params)


def scan_observe_r42(ctx, code, name, target=None, params=None):
    """生产入口：R4.2 分支观察样本（仅 A9/B2，命中才返回）。"""
    # 2027-01-02 修复：历史回放必须按 target 截断 K 线。原实现读最新 K 线后
    #   用 bars[-1] != target 直接 return None，导致除最新交易日外全部空池。
    bars = ctx.kline(code, count=KLINE_COUNT, end=target)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target and bars[-1].get("date") != target:
        return None
    return detect_observe_r42(bars, code, name, params=params)


def scan_one(ctx, code, name, target=None, hs_ret20=None, params=None):
    """生产入口：从共享K线读该票，判定 target 日（默认最后一根）是否命中。"""
    # 2027-01-02 修复：历史回放必须按 target 截断 K 线。原实现读最新 K 线后
    #   用 bars[-1] != target 直接 return None，导致除最新交易日外全部空池。
    bars = ctx.kline(code, count=KLINE_COUNT, end=target)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if len(bars) < MIN_BARS:
        return None
    if target and bars[-1].get("date") != target:
        return None
    return detect_at(bars, code, name, hs_ret20, params=params)


# ── 观察池动态分层（2027-01-02 用户确认上线，仅标注非买入，不进主榜/台账）────
# 无状态确定性重算：在给定K线中找最近一次 R4.1 命中日 T，T 后任一收盘跌破
# 提示日最低价 LT 即视为 L3 破位剔除（已移出观察池）；否则按 T+3 量能 vx3、
# 满10日未破 P×0.97 等实时可判条件定级 S / L1 / L2 / L0。
OBSERVE_POOL_PARAMS = dict(
    confirm_days=3,         # T+3 初次定级
    vx3_min=0.7,            # L1 强势承接：V(T+3)/V(T) 下限
    p_floor_ratio=0.97,     # S 级压力线参照线 P×0.97
    s_min_days=10,          # S 级：存续满 10 个交易日
    weak_vol_ratio=0.7,     # L1→L2：连续缩量阈值（相对 VT）
    weak_days=3,            # L1→L2：连续缩量天数
    strong_vol_ratio=1.2,   # L2→L1：近3日单日放量升级阈值
)
TIER_LABELS = {
    "S": "S 蓄势升级", "L1": "L1 强势承接", "L2": "L2 缩量守位",
    "L0": "L0 待确认", "L3": "L3 破位剔除",
}
TIER_ORDER = {"S": 0, "L1": 1, "L2": 2, "L0": 3}


def classify_observe_pool(bars, code, name="", target=None, params=None):
    """R4.1 观察池分层（严格无前视、仅观察非买入）。
    返回 None 表示已破 LT 移出观察池（L3），否则返回含 tier/tier_label/LT/vx3 的字典。
    历史验证：全样本2620条，L1(vx3>0.7) 549条 B+C 39.2% 牛≥30% 34.4%；
    L3(3日内破LT) 953条 A 63.9%；2026存续满10日未破LT且未破P×0.97的48条 A 0%、牛68.8%。
    """
    pp = dict(OBSERVE_POOL_PARAMS)
    rp = dict(OBSERVE_R4_PARAMS)
    if params:
        for k, v in params.items():
            if k in pp:
                pp[k] = v
            if k in rp:
                rp[k] = v
    if not bars or len(bars) < 35:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target and bars[-1].get("date") != target:
        return None
    f = compute_features(bars)
    if not f:
        return None
    n = f["n"]
    c, l, v = f["c"], f["l"], f["v"]
    vr, upper, h_pct = f["vr"], f["upper"], f["h_pct"]
    dates = f["dates"]
    # 从最近往前找最近一次 R4.1 命中日 T（预筛 + 生产函数确认，避免全量重算）
    T = None
    sig = None
    for i in range(n - 1, 29, -1):
        if not (np.isfinite(vr[i]) and vr[i] >= rp["vr_min"]):
            continue
        if not (np.isfinite(upper[i]) and upper[i] >= rp["upper_min"]):
            continue
        if not (np.isfinite(h_pct[i]) and h_pct[i] >= rp["high_pct_min"]):
            continue
        cand = detect_observe_r4(bars[:i + 1], code, name, params=rp)
        if cand:
            T, sig = i, cand
            break
    if T is None:
        return None
    LT = float(l[T])
    VT = float(v[T])
    P = float(sig["pressure"])
    # 存续硬剔除线：T+1 起任一收盘 < LT → L3 破位剔除
    for j in range(T + 1, n):
        if c[j] < LT:
            return None
    after = n - 1 - T
    vx = [(v[T + k] / VT if VT > 0 and T + k < n else 0.0) for k in (1, 2, 3)]
    vx3 = vx[2]
    p_floor = P * pp["p_floor_ratio"]
    broke_pfloor = any(c[j] < p_floor for j in range(T + 1, n))
    if after < pp["confirm_days"]:
        tier = "L0"
    elif after >= pp["s_min_days"] and not broke_pfloor:
        tier = "S"
    else:
        tier = "L1" if vx3 > pp["vx3_min"] else "L2"
        if after > pp["confirm_days"]:
            # 存续期升降级：L1 连续3日缩量降 L2；L2 近3日单日放量升 L1
            if tier == "L1":
                w0 = max(T + pp["confirm_days"] + 1, n - pp["weak_days"])
                if n - w0 >= pp["weak_days"] and all(v[j] < VT * pp["weak_vol_ratio"] for j in range(w0, n)):
                    tier = "L2"
            elif tier == "L2":
                s0 = max(T + pp["confirm_days"] + 1, n - 3)
                if any(v[j] >= VT * pp["strong_vol_ratio"] for j in range(s0, n)):
                    tier = "L1"
    return dict(code=str(code).zfill(6), name=name, tier=tier, tier_label=TIER_LABELS[tier],
                tip_date=dates[T], pool_days=after, pressure=round(P, 2),
                pressure_window=sig["pressure_window"], LT=round(LT, 2),
                vx1=round(vx[0], 2), vx2=round(vx[1], 2), vx3=round(vx3, 2),
                vr=sig["vr"], upper=sig["upper"], h_pct=sig["h_pct"],
                high=sig["high"], close=sig["close"], high_pct=sig["high_pct"],
                close_pct=sig["close_pct"], broke_pfloor=bool(broke_pfloor),
                observe="R4.1观察池分层(非买入)")


def scan_observe_pool(ctx, code, name, target=None, params=None):
    """生产入口：判定 target 日该股是否仍在 R4.1 观察池及其层级。"""
    # 2027-01-02 修复：历史回放必须按 target 截断 K 线。原实现读最新 K 线后
    #   用 bars[-1] != target 直接 return None，导致除最新交易日外全部空池。
    bars = ctx.kline(code, count=KLINE_COUNT, end=target)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target and bars[-1].get("date") != target:
        return None
    return classify_observe_pool(bars, code, name, params=params)

# ── 实盘生产入口（2027-01-02 用户定：R4.2 升为峨眉实盘模型，与五模型一致）────
PROD_VERSION = "R4.2"


def detect_r42(bars, code, name="", params=None):
    """峨眉实盘生产函数（R4.2，A9+B2_9 404 条方案）：命中返回信号，否则 None。
    严格因果（只用提示日 T 及之前数据）。买卖口径：T+1 开盘买、T+5 收盘卖。
    """
    sig = detect_observe_r42(bars, code, name, params=params)
    if not sig:
        return None
    sig = dict(sig)
    sig["observe"] = "R4.2-实盘(A9/B2 404方案)"
    return sig


def scan_r42(ctx, code, name, target=None, params=None):
    """生产入口：从共享K线读该票，判定 target 日是否命中 R4.2 实盘信号。"""
    # 2027-01-02 修复：历史回放必须按 target 截断 K 线。原实现读最新 K 线后
    #   用 bars[-1] != target 直接 return None，导致除最新交易日外全部空池。
    bars = ctx.kline(code, count=KLINE_COUNT, end=target)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target and bars[-1].get("date") != target:
        return None
    return detect_r42(bars, code, name, params=params)
