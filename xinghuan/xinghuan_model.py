#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""星环模型 V4a（双黄金·结构版·企稳不破位+严量能）—— 上影锚点 A -> T=A+2 放量确认提示。

两只黄金样本（任何规则/参数变更必须保持 2/2 命中）：
  · 星环科技-U(688031)：A=2026-12-25 长上影，T=2026-12-29 确认提示；
  · 艾融软件(920799)： A=2026-12-25 长上影，T=2026-12-29 确认提示。
共同形态：前期大涨(B) -> 回调至大涨日实体中线附近 -> 放量试盘(S) -> 回调
-> 长上影锚点(A) -> T=A+2 放量确认提示。

规则严格因果（只使用 T 日及之前已收盘数据），全部阈值与 config.json 一致：
  A 日（锚点）：
    · 上影/实体 >= 2.0；上影/全幅 >= 0.5；下影/全幅 <= 0.25；
      上影/收盘 >= 1.5%；量比(当日量/前5日均量) 1.1~2.2；
      前日量比(当日量/前日量) >= 0.5；非跌停(跌幅不深于 -9.5%)；阳阴均可。
    · 位置：收盘 / 前60日最高 <= 0.80；
    · 前两日累计涨跌（收盘A-1 / 收盘A-3 - 1）<= 0。
  B 日（A 前 4~30 交易日内涨幅最大的一天，不设涨幅门槛）：
    · 回调段 B+1..A-1 均量 / B 日量 <= 1.25；
    · 企稳不破位：min(low[A-2..A]) / min(low[B+1..A-1]) - 1 >= -0.5%
      （排除仍在下跌通道、持续创新低的弱势反抽）。
  S 日（A 前 2~6 交易日内涨幅最大的一天）：
    · S 之后到 A-1 的最低价 / S 收盘 - 1 <= -8%。
  A-1 日：
    · 量比 v[A-1]/v[A-2] >= 0.8；上影 (h - max(o,c)) / 前收 <= 3.0%。
  确认 T=A+2：
    · min(v[A], v[A+1], v[T]) / A前30日均量 >= 1.05（三日持续放量，量能硬门槛）；
    · max(h[A+1], h[A+2]) / c[A] - 1 <= 8%。

买卖口径：T+1 开盘买，T+3 收盘卖，扣费 0.16%；6仓等权。
"""
import numpy as np

MODEL_NAME = "星环模型"
MODEL_KEY = "xinghuan"
VERSION = "V4a"

GOLDEN_SAMPLES = [
    {"code": "688031", "name": "星环科技-U", "anchor": "2026-12-25", "signal": "2026-12-29"},
    {"code": "920799", "name": "艾融软件", "anchor": "2026-12-25", "signal": "2026-12-29"},
]

# 与 xinghuan/config.json 保持一致（全精度比较，展示时才四舍五入）
PARAMS = dict(
    min_index=65,              # A 日之前至少 65 根K线（覆盖60日高/30日均量等窗口）
    upper_body_min=2.0,        # 上影 / 实体 下限
    upper_range_min=0.5,       # 上影 / 全幅 下限
    lower_range_max=0.25,      # 下影 / 全幅 上限
    upper_pct_min=1.5,         # 上影 / 收盘 (%) 下限
    vol_ratio_min=1.1,         # A日量比(前5日均量)下限
    vol_ratio_max=2.2,         # A日量比上限
    vol_ratio_prev_min=0.5,    # A日量 / A-1日量 下限
    limit_down_pct=-9.5,       # A日跌幅不深于此(%)视为非跌停
    pos60_max=0.80,            # 收盘 / 前60日最高 上限
    prior2_cum_max=0.0,        # 前两日累计涨跌 (c[A-1]/c[A-3]-1) 上限
    big_lookback_min=4,        # B：A前 4~30 日内涨幅最大
    big_lookback_max=30,
    pull_vr_max=1.25,          # 回调段均量 / B日量 上限
    stabilize_min=-0.5,        # 企稳不破位：min(l[A-2..A])/min(l[B+1..A-1])-1 (%) 下限
    trial_lookback_min=2,      # S：A前 2~6 日内涨幅最大
    trial_lookback_max=6,
    s_pull_min=-8.0,           # S后最低 / S收 - 1 (%) 上限
    prev_vr_min=0.8,           # v[A-1]/v[A-2] 下限
    prev_upper_max=3.0,        # A-1上影 / 前收 (%) 上限
    min_vol_ratio30=1.05,      # min(v[A],v[A+1],v[T]) / A前30日均量 下限
    period_high_max=8.0,       # max(h[A+1],h[A+2]) / c[A] - 1 (%) 上限
)

KLINE_COUNT = 260
MIN_BARS = 68


def merge_params(overrides=None):
    p = dict(PARAMS)
    if overrides:
        p.update(overrides)
    return p


def _arrays(bars):
    o = np.array([float(b["open"]) for b in bars], dtype=float)
    h = np.array([float(b["high"]) for b in bars], dtype=float)
    l = np.array([float(b["low"]) for b in bars], dtype=float)
    c = np.array([float(b["close"]) for b in bars], dtype=float)
    v = np.array([float(b.get("volume", 0) or 0) for b in bars], dtype=float)
    return o, h, l, c, v


def _check_anchor(o, h, l, c, v, dates, i, code, name, P):
    """在锚点 A 的下标 i 上做全部条件判定；命中返回信号 dict，否则 None。"""
    n = len(c)
    if i < P["min_index"] or i + 2 >= n or i < 65:
        return None
    if not (np.isfinite(c[i]) and c[i] > 0):
        return None
    # ---- A 日（锚点）形态 ----
    prev_c = c[i - 1]
    if prev_c <= 0 or v[i - 1] <= 0 or v[i] <= 0:
        return None
    body = abs(o[i] - c[i])
    upper = h[i] - max(o[i], c[i])
    lower = min(o[i], c[i]) - l[i]
    rng = h[i] - l[i]
    if body <= 0 or rng <= 0:
        return None
    # 与回溯口径一致：判定量先按8位小数归一，消除浮点边界误杀
    ub = round(float(upper / body), 8)
    ur = round(float(upper / rng), 8)
    lr = round(float(lower / rng), 8)
    up = round(float(upper / c[i] * 100.0), 8)
    if not (ub >= P["upper_body_min"] and ur >= P["upper_range_min"]
            and lr <= P["lower_range_max"] and up >= P["upper_pct_min"]):
        return None
    if (c[i] / prev_c - 1.0) * 100.0 <= P["limit_down_pct"]:
        return None
    # ---- 量能与位置 ----
    base5 = float(np.mean(v[i - 5:i]))
    if not (np.isfinite(base5) and base5 > 0):
        return None
    vr = round(float(v[i] / base5), 8)
    vrp = round(float(v[i] / v[i - 1]), 8)
    if not (P["vol_ratio_min"] <= vr <= P["vol_ratio_max"]):
        return None
    if vrp < P["vol_ratio_prev_min"]:
        return None
    hh60 = float(np.max(h[i - 60:i]))
    if hh60 <= 0:
        return None
    pos60 = round(float(c[i] / hh60), 8)
    if pos60 > P["pos60_max"]:
        return None
    if i < 3 or c[i - 3] <= 0:
        return None
    prior2_cum = round(float(c[i - 1] / c[i - 3] - 1.0), 8)
    if prior2_cum > P["prior2_cum_max"]:
        return None
    # ---- A-1 日：量比与前日上影 ----
    if v[i - 2] <= 0 or c[i - 2] <= 0:
        return None
    vr1 = round(float(v[i - 1] / v[i - 2]), 8)
    upper1 = round(float((h[i - 1] - max(o[i - 1], c[i - 1])) / c[i - 2] * 100.0), 8)
    if vr1 < P["prev_vr_min"] or upper1 > P["prev_upper_max"]:
        return None
    # ---- S 日（试盘）：A前 2~6 日涨幅最大的一天，其后回调 ----
    s_lo = i - P["trial_lookback_max"]
    s_hi = i - P["trial_lookback_min"]
    if s_lo < 1 or s_hi < s_lo:
        return None
    s_pcts = np.array([(c[j] / c[j - 1] - 1.0) if c[j - 1] > 0 else -1e18
                       for j in range(s_lo, s_hi + 1)])
    if not np.any(np.isfinite(s_pcts)):
        return None
    ks = s_lo + int(np.nanargmax(s_pcts))
    if c[ks] <= 0:
        return None
    s_pull = round(float((float(np.min(l[ks + 1:i])) / c[ks] - 1.0) * 100.0), 8)
    if s_pull > P["s_pull_min"]:
        return None
    # ---- B 日（大涨）：A前 4~30 日涨幅最大的一天，回调段缩量 ----
    b_lo = i - P["big_lookback_max"]
    b_hi = i - P["big_lookback_min"]
    if b_lo < 1 or b_hi < b_lo:
        return None
    b_pcts = np.array([(c[j] / c[j - 1] - 1.0) if c[j - 1] > 0 else -1e18
                       for j in range(b_lo, b_hi + 1)])
    if not np.any(np.isfinite(b_pcts)):
        return None
    kb = b_lo + int(np.nanargmax(b_pcts))
    if v[kb] <= 0:
        return None
    pull_vr = round(float(np.mean(v[kb + 1:i])) / v[kb], 8)
    if pull_vr > P["pull_vr_max"]:
        return None
    pull_low = float(np.min(l[kb + 1:i]))
    if pull_low <= 0:
        return None
    stabilize = round(float((float(np.min(l[i - 2:i + 1])) / pull_low - 1.0) * 100.0), 8)
    if stabilize < P["stabilize_min"]:
        return None
    # ---- 确认 T=A+2：三日最低量能 + 期间涨幅不失控 ----
    base30 = float(np.mean(v[i - 30:i]))
    if not (np.isfinite(base30) and base30 > 0):
        return None
    min_v1230 = round(float(min(v[i], v[i + 1], v[i + 2]) / base30), 8)
    if min_v1230 < P["min_vol_ratio30"]:
        return None
    hi_rel = round(float((max(h[i + 1], h[i + 2]) / c[i] - 1.0) * 100.0), 8)
    if hi_rel > P["period_high_max"]:
        return None
    # ---- 组装信号 ----
    T = i + 2
    big_day = dates[kb]
    big_pct = (c[kb] / c[kb - 1] - 1.0) * 100.0 if kb > 0 else 0.0
    trial_day = dates[ks]
    s_chg = (c[ks] / c[ks - 1] - 1.0) * 100.0 if ks > 0 else 0.0
    trial_vr = float(v[ks] / np.mean(v[ks - 5:ks])) if ks >= 5 and np.mean(v[ks - 5:ks]) > 0 else 0.0
    midB = float((o[kb] + c[kb]) / 2.0)
    touch = float(np.min(l[kb + 1:i]) / midB) if midB > 0 and kb + 1 < i else 0.0
    return dict(
        code=code, name=name, model=MODEL_NAME, version=VERSION,
        anchor=dates[i], signal=dates[T], close=round(float(c[T]), 2),
        score=round(float(min_v1230), 2),
        # A 日形态
        upper_body=round(float(ub), 3), upper_range=round(float(ur), 3),
        lower_range=round(float(lr), 3), upper_pct=round(float(up), 2),
        vol_ratio=round(float(vr), 3), vol_ratio_prev=round(float(vrp), 3),
        pos60=round(float(pos60), 3), prior2_cum=round(float(prior2_cum) * 100, 2),
        prev_vr=round(float(vr1), 3), prev_upper=round(float(upper1), 2),
        # 结构
        big_day=big_day, big_pct=round(float(big_pct), 2), big_dist=int(i - kb),
        pull_vr=round(float(pull_vr), 3), stabilize=round(float(stabilize), 2),
        trial_day=trial_day, trial_chg=round(float(s_chg), 2),
        trial_vr=round(float(trial_vr), 2),
        s_pull=round(float(s_pull), 2), s_dist=int(i - ks),
        touch=round(float(touch), 3), a_vs_mid=round(float(c[i] / midB), 3) if midB > 0 else 0.0,
        # 确认
        min_vol_ratio30=round(float(min_v1230), 3),
        period_high=round(float(hi_rel), 2),
        # 供统一回溯的日期（T=信号日，按 T+1开盘买/T+3收盘卖）
        buy_date=None, sell_date=None,
    )


def find_signals(bars, code="", name="", params=None):
    """在按日期升序的K线序列中找出所有提示日信号（每个锚点 A 对应 T=A+2）。"""
    if not bars or len(bars) < MIN_BARS:
        return []
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    o, h, l, c, v = _arrays(bars)
    dates = [str(b["date"]) for b in bars]
    P = merge_params(params)
    out = []
    n = len(bars)
    for i in range(max(P["min_index"], 65), n - 2):
        sig = _check_anchor(o, h, l, c, v, dates, i, code, name, P)
        if sig:
            out.append(sig)
    return out


def detect_at(bars, code="", name="", target=None, params=None):
    """因果判定：bars 最后一根为提示日 T（若给 target 则要求末日==target），返回命中 dict 或 None。"""
    if not bars or len(bars) < MIN_BARS:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if target is not None and str(bars[-1].get("date", "")) != str(target):
        return None
    o, h, l, c, v = _arrays(bars)
    dates = [str(b["date"]) for b in bars]
    P = merge_params(params)
    i = len(bars) - 3          # T = A+2 => A = T-2
    return _check_anchor(o, h, l, c, v, dates, i, code, name, P)


def scan_one(ctx, code, name, target=None, params=None):
    """生产入口：从共享K线读该票，判定 target 日是否出现提示信号。"""
    bars = ctx.kline(code, count=KLINE_COUNT)
    if not bars:
        return None
    bars = sorted(bars, key=lambda b: b.get("date", ""))
    if len(bars) < MIN_BARS:
        return None
    if target is not None and str(bars[-1].get("date", "")) != str(target):
        return None
    return detect_at(bars, code=code, name=name, target=target, params=params)
