#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
低位上影模型2 · 合并流水线接入版  low_shadow2_screener.py
=========================================================
模型来源：由「低位上影线模型2(双栏) v2.3」拆出的低位栏（偏多·买入候选），
即云端 /workspace/low_shadow_model 包的同一套口径——config.json + 本文件
detect()/vol_score()/score() 与云端 model_core.py 逐行一致，仅数据入口换成
合并流水线共同前置层（universe + K线共享缓存），并经 kit 出口 gate（立信/ST/
样本池三重校验）写统一推荐台账 common/state/recommendations/low_shadow2/。

与注册表中「low_shadow（严格上影线模型）」是两个独立模型：
    - low_shadow   : 严格版低位上影线（形态更严的独立模型）
    - low_shadow2  : 本模型（低位上影模型2，双栏拆分低位栏口径）
两者各自登记、各自样本文件、各自回溯参数，互不混用。

可选二次过滤层（2026-11-15，config.filter 驱动）：独立于 detect() 核心信号，
    - prior2_cum_max=0.0 : 剔除「前两日累计涨跌 > 0」的净涨形态
    - vol_ratio_min=1.1  : 剔除「当日量/前5日均量 < 1.1」的缩量信号
    - enabled=false 即一键回滚到分栏原口径；量比上限仍由 volume.ma5_cap 控制
    依据：全窗口因子研究 2292 条信号，两步合并后 T+5 胜率 53.2%->66.3%、
          均值 +1.21%->+5.87%；detect()/vol_score()/score() 判定口径零改动。

微信推送层（2026-11-16，config.push 驱动）：独立于选股主流程，
    - 主通道 PushPlus(PUSHPLUS_TOKEN)，失败/未配置时兜底 Server酱(SERVERCHAN_SENDKEY)
    - 空仓也推一条状态通知（避免「没消息=没跑」误判）；异常全吞，绝不影响选股/台账
    - enabled=false 或 --no-push 一键静默；--push-only --date 可只补发台账不重跑
    本模型原为仓库 8 个模型中唯一无推送通道者（只写台账），故补齐。

运行方式（由 common/run_all.py 按 registry.json 调度）：
    python3 low_shadow2/low_shadow2_screener.py --mode review
    python3 low_shadow2/low_shadow2_screener.py --mode review --top 10
    python3 low_shadow2/low_shadow2_screener.py --mode review --no-push   # 本地复跑/回溯
    python3 low_shadow2/low_shadow2_screener.py --push-only --date 2026-11-16  # 补发台账
"""
import argparse
import glob
import json
import os
import sys
from datetime import date as _date_cls

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(BASE_DIR)
COMMON_DIR = os.path.join(REPO, "common")
CFG = json.load(open(os.path.join(BASE_DIR, "config.json"), encoding="utf-8"))
SH, POS, VOL, SC = CFG["shape"], CFG["position"], CFG["volume"], CFG["score"]
FLT = CFG.get("filter", {})   # 可选二次过滤层；旧版 config 缺该段时为空 dict，向后兼容
PSH = CFG.get("push", {})     # 可选微信推送层；旧版 config 缺该段时为空 dict，自动静默
SETTLE = CFG.get("settle", {}) or {}
KLINE_COUNT = 160          # 共享K线缓存单只读取根数（低位判定需 >= 61）
RECO_DIR = os.path.join(REPO, "common", "state", "recommendations", "low_shadow2")

# 四模型统一推送口径（2026-12-18 起对齐破位模型格式）
TOP_PUSH_N = int(PSH.get("top_n") or 6)                       # 当日最多推送 6 只
HISTORY_DAYS = int(PSH.get("history_days") or SETTLE.get("n") or 10)
DEDUP_DAYS = int(PSH.get("dedup_days") or HISTORY_DAYS)       # 近N个交易日已推过的不再当新推荐
STOP_LOSS_PCT = float(SETTLE.get("stop_loss") or -5.0)
ORIGINAL_SAMPLES = ("📌 **模型原始样本**（建模标尺，供回忆对照，2只）："
                    "东山精密 002384(提示2026-11-12)、欧陆通 300870(提示2026-11-12)。")
_TRADE_DATES_CACHE = None

# 统一推送闸门（2026-12-16）：非工作日 16:00–17:30 / 静默时只算不发。
try:
    sys.path.insert(0, os.path.join(BASE_DIR, "..", "common"))
    import push_guard as _PG
except Exception:              # noqa: BLE001
    _PG = None

# ----------------------------------------------------------------------------
# 数据入口（会被 adapter.install 强制替换为共同前置层版本；未就绪则用下方兜底）
# ----------------------------------------------------------------------------
def get_universe():
    """兜底样本池（生产环境由共同前置层接管，本函数不会被调用）。"""
    import akshare as ak
    df = ak.stock_zh_a_spot_em()
    df["代码"] = df["代码"].astype(str).str.zfill(6)
    out = []
    for _, r in df.iterrows():
        nm = str(r.get("名称", ""))
        if "ST" in nm.upper() or nm.startswith("*"):
            continue
        out.append({"symbol": r["代码"], "name": nm, "pct": float(r.get("涨跌幅") or 0)})
    return out


def kline(code, count=None):
    """兜底K线（生产环境由共同前置层接管）。"""
    import akshare as ak
    import time as _t
    for i in range(3):
        try:
            df = ak.stock_zh_a_hist(symbol=code, period="daily", start_date="20240101",
                                    end_date=_t.strftime("%Y%m%d"), adjust="qfq")
            df = df.rename(columns={"日期": "date", "开盘": "open", "收盘": "close",
                                    "最高": "high", "最低": "low", "成交量": "volume"})
            return df[["date", "open", "high", "low", "close", "volume"]].to_dict("records")
        except Exception:
            pass
    return None


def _to_df(bars, code):
    df = pd.DataFrame(bars).rename(columns={"volume": "vol"})
    df["代码"] = code
    return df


# ----------------------------------------------------------------------------
# 模型核心（与云端 model_core.py 一致，config 驱动）
# ----------------------------------------------------------------------------
def detect(df):
    df = df.rename(columns={"date": "date", "open": "open", "close": "close",
                            "high": "high", "low": "low", "vol": "vol"})
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    o, h, l, c, v = df["open"], df["high"], df["low"], df["close"], df["vol"]
    body = (o - c).abs(); upper = h - np.maximum(o, c)
    lower = np.minimum(o, c) - l; rng = h - l
    upper_pct = upper / c
    vol_ma5 = v.shift(1).rolling(VOL["ma5_window"]).mean()
    hh60 = h.rolling(POS["window"]).max().shift(1)
    ll60 = l.rolling(POS["window"]).min().shift(1)
    vol_prev = v.shift(1); vol_ratio_prev = v / vol_prev
    prec = c.shift(1)
    limit_down = (c / prec - 1) <= SH["limit_down_pct"]
    is_yin = c < o
    long_upper = ((upper >= SH["upper_body_min"] * body)
                  & (upper / rng >= SH["upper_range_min"])
                  & (lower / rng <= SH["lower_range_max"])
                  & (body > 0) & (upper_pct >= SH["upper_pct_min"]))
    den = (hh60 - ll60).where(lambda s: s > 0)
    pos_quant = (c - ll60) / den
    common = (is_yin & long_upper & (~limit_down) & (v > 0)
              & vol_ma5.notna() & hh60.notna() & vol_ratio_prev.notna())
    if POS["rule"] == "low_hh60_ratio":
        pos_ok = c <= POS["max_ratio"] * hh60
    else:
        pos_ok = c >= POS["min_ratio"] * hh60
    vol_ok = ((v / vol_ma5) <= VOL["ma5_cap"]) & (vol_ratio_prev >= VOL["prev_min"])
    sig = common & pos_ok & vol_ok
    # 前两日累计涨跌 = 信号日前1日收盘 / 前3日收盘 - 1（即信号之前两根K线的累计涨跌）。
    # 仅作为特征列输出给可选过滤层使用，不参与 sig 判定 —— 核心口径逐行不变。
    prior2_cum = c.shift(1) / c.shift(3).where(lambda s: s > 0) - 1
    out = pd.DataFrame({
        "date": df["date"], "open": o, "close": c, "high": h, "low": l,
        "pct": (c / prec - 1) * 100,
        "upper_body": upper / body, "upper_range": upper / rng,
        "lower_range": lower / rng, "vol_ratio": v / vol_ma5,
        "vol_ratio_prev": vol_ratio_prev, "pos60": c / hh60,
        "upper_pct": upper_pct, "prior2_cum": prior2_cum, "sig": sig})
    return out


def vol_score(vr, vrp):
    t = SC["vol_tiers"]
    if vr > t["cap"]: return t["cap_score"]
    if vr >= t["flat_micro_vr"] and vrp >= t["flat_micro_vrp"]: return t["flat_micro"]
    if vrp >= t["prev_up_vrp"]: return t["prev_up"]
    if t["flat_slight_vr_lo"] <= vr < 1.0: return t["flat_slight"]
    if vr < t["dry_vr"]: return t["dry"]
    return t["other"]


def score(row):
    s = min(row["upper_pct"], SC["upper_cap"]) / SC["upper_cap"] * SC["upper_weight"]
    s += vol_score(row["vol_ratio"], row["vol_ratio_prev"])
    s += min(abs(row["pos60"] - SC["position_target"]) / SC["position_span"], 1.0) * SC["position_weight"]
    return round(float(s), 1)


# ── 低位上影线模型2 · V3（提示日前1-3日特征过滤，2026-12-19）─────────────
# 旧生产口径(filter_on)在v3.0(提示日T收→T+1开盘买→T+3收盘卖、扣费0.16%)下：
# n=577、胜率61.70%、净期望+2.364%、t=7.19、正期望月19/30、年化超额+374.9%，
# 但6仓最大回撤-25.32%不达标。
# 新规则用 T-3/T-1 开盘、上下影线、量能与模型评分二分支OR：
#   G 高分蓄势(覆盖黄金2样本)：T-1振幅≥5% 且 提示日评分≥95
#   B 前3日急跌反抽：T-3涨跌幅≤-7.3% 且 T-1量比(较T-2)≥0.8 且 T-1上影线≥0.5%
# 全市场2024-2026：n=304，胜率65.13%、净期望+3.86%、t=6.87、
# 正期望月21/27、年化超额+348.42%、6仓组合回撤-17.00%，六项全达标；
# 子区间2025-2026：n=271、胜率66.11%、六项全达标；黄金2/2全部命中。
FILTER_V3 = dict(
    score_min=95.0, amp1_min=5.0,
    chg3_max=-7.3, vr1_min=0.8, upper1_min=0.5,
)
FILTER_V3.update(CFG.get("filter_v3", {}) or {})


def prior_feats_from_df(df, i):
    """计算提示日T之前1~3天(T-1/T-2/T-3)的开盘跳空、上下影线、量能、振幅。
    df 必须按 date 升序且列含 open/high/low/close/vol；返回 dict 或 None。"""
    if i < 4 or i >= len(df) or not all(k in df.columns for k in ("open", "high", "low", "close", "vol")):
        return None
    out = {}
    for d in (1, 2, 3):
        j = i - d
        prev_c = float(df["close"].iloc[j - 1]); pv = float(df["vol"].iloc[j - 1])
        o, h, l, c, v = (float(df["open"].iloc[j]), float(df["high"].iloc[j]),
                         float(df["low"].iloc[j]), float(df["close"].iloc[j]), float(df["vol"].iloc[j]))
        if prev_c <= 0 or pv <= 0:
            return None
        rng = max(h - l, 1e-9)
        out["p_gap%d" % d] = (o / prev_c - 1) * 100
        out["p_body%d" % d] = (c - o) / o * 100 if o > 0 else 0.0
        out["p_upper%d" % d] = (h - max(o, c)) / prev_c * 100
        out["p_lower%d" % d] = (min(o, c) - l) / prev_c * 100
        out["p_cl%d" % d] = (c - l) / rng if (h - l) > 1e-9 else (1.0 if c >= h else 0.0)
        out["p_amp%d" % d] = (h - l) / prev_c * 100
        out["p_vr%d" % d] = v / pv
        out["p_chg%d" % d] = (c / prev_c - 1) * 100
    return {k: round(float(v), 3) for k, v in out.items()}


def pass_filter_v3(row, pf):
    """V3 二分支OR过滤（提示日前1-3日特征，均已知于T日收盘）。"""
    if not pf:
        return False
    G = (score(row) >= FILTER_V3["score_min"]) and (pf.get("p_amp1", 0) >= FILTER_V3["amp1_min"])
    B = (pf.get("p_chg3", 0) <= FILTER_V3["chg3_max"]
         and pf.get("p_vr1", 0) >= FILTER_V3["vr1_min"]
         and pf.get("p_upper1", 0) >= FILTER_V3["upper1_min"])
    return bool(G or B)


def pass_filter(row):
    """可选二次过滤层（config.filter 驱动）—— 独立于 detect() 核心信号。

    enabled=false 时恒通过，等价于分栏原口径，可一键回滚。
    prior2_cum_max : 前两日累计涨跌上限，0.0 表示剔除「前两日净涨」；
    vol_ratio_min  : 当日量/前5日均量下限，1.1 表示剔除缩量信号。
    研究依据：2026-11-15 全窗口因子研究（160 交易日 x 4570 只，2292 条信号，
    T+3/5/10 按全市场交易日历对齐，剔除窗口内疑似除权与长期停牌）。
    """
    if not FLT.get("enabled", False):
        return True
    cap = FLT.get("prior2_cum_max")
    if cap is not None:
        try:
            if not (np.isfinite(float(row["prior2_cum"])) and float(row["prior2_cum"]) <= cap):
                return False
        except (TypeError, ValueError, KeyError):
            return False
    lo = FLT.get("vol_ratio_min")
    if lo is not None:
        try:
            if not (np.isfinite(float(row["vol_ratio"])) and float(row["vol_ratio"]) >= lo):
                return False
        except (TypeError, ValueError, KeyError):
            return False
    return True


# ----------------------------------------------------------------------------
# 微信推送层（2026-11-16，config.push 驱动）—— 独立于选股核心，异常全吞
# ----------------------------------------------------------------------------
def _digits(code):
    return "".join(ch for ch in str(code) if ch.isdigit())[-6:]


def _trade_dates():
    global _TRADE_DATES_CACHE
    if _TRADE_DATES_CACHE is not None:
        return _TRADE_DATES_CACHE
    try:
        cm = _load_cm()
        _TRADE_DATES_CACHE = list(cm.MARKET_STORE._dates()) if cm is not None else []
    except Exception:
        _TRADE_DATES_CACHE = []
    return _TRADE_DATES_CACHE


def _trade_day_count(start_date, end_date):
    """首推日到当天的交易日数（含首推日=第1天）；无交易日历则按工作日近似。"""
    if not start_date:
        return None
    dates = [d for d in _trade_dates() if start_date <= d <= end_date]
    if dates:
        return len(dates)
    try:
        return len(pd.bdate_range(pd.Timestamp(start_date), pd.Timestamp(end_date)))
    except Exception:
        return None


def _load_cm():
    try:
        if COMMON_DIR not in sys.path:
            sys.path.insert(0, COMMON_DIR)
        import common_lib as cm
        return cm
    except Exception:
        return None


def _latest_close(code, today):
    """读共享行情库取 <=today 的最新收盘；失败返回 None。"""
    bars = None
    cm = _load_cm()
    if cm is not None:
        try:
            bars = cm.load_kline(code, count=KLINE_COUNT, offline=True)
        except Exception:
            bars = None
    if not bars:
        try:
            bars = kline(code, count=KLINE_COUNT)
        except Exception:
            bars = None
    if not bars:
        return None
    valid = [b for b in bars if str(b.get("date", ""))[:10] <= today]
    if not valid:
        return None
    last = max(valid, key=lambda b: str(b.get("date", ""))[:10])
    try:
        return float(last.get("close") or 0) or None
    except Exception:
        return None


def _resonance_mark(code):
    """行业共振标签：读 industry_trend/state/strong_codes.json，失败静默为空。"""
    try:
        p = os.path.join(REPO, "industry_trend", "state", "strong_codes.json")
        d = json.load(open(p, encoding="utf-8"))
        m = (d.get("code2theme") or {}).get(_digits(code))
        return " 🔥行业共振(%s)" % m["theme"] if m and m.get("theme") else ""
    except Exception:
        return ""


def _tag_codes(codes, date):
    """四模型统一题材/强势标签（与破位模型同源），失败返回空 dict。"""
    codes = [_digits(c) for c in codes if str(c).strip()]
    if not codes:
        return {}
    try:
        if COMMON_DIR not in sys.path:
            sys.path.insert(0, COMMON_DIR)
        import pullback_strength as _PBS
        tags = _PBS.tag_codes_with_strength(codes, date=date)
        if tags:
            return tags
    except Exception:
        pass
    try:
        import theme_attr
        return theme_attr.tag_codes(codes, date=date) or {}
    except Exception:
        return {}


def _follow_tags(codes, date):
    """历史跟踪段主线/退潮标签（与四模型共用）。"""
    codes = [_digits(c) for c in codes if str(c).strip()]
    if not codes:
        return {}
    try:
        if COMMON_DIR not in sys.path:
            sys.path.insert(0, COMMON_DIR)
        import theme_attr
        return theme_attr.follow_tags(codes, date=date) or {}
    except Exception:
        return {}


def _prior_push_records(today):
    """读取历史台账，返回 [(date, 当日实际推送TopN)]，按日期升序。"""
    out = []
    try:
        files = sorted(glob.glob(os.path.join(RECO_DIR, "*.json")))
    except Exception:
        files = []
    for f in files:
        d = os.path.basename(f)[:10]
        if d >= today:
            continue
        try:
            j = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        ps = sorted(j.get("picks") or [],
                    key=lambda p: float(p.get("score") or 0), reverse=True)[:TOP_PUSH_N]
        if ps:
            out.append((d, ps))
    return out


def _dedup_recent_codes(today):
    """近 DEDUP_DAYS 个交易日已推荐过的代码集合（不含今日）。"""
    dates = [d for d in _trade_dates() if d < today]
    prior_dates = set(dates[-DEDUP_DAYS:]) if dates else set()
    recent = set()
    for d, ps in _prior_push_records(today):
        hit = d in prior_dates if prior_dates else False
        if not prior_dates:
            try:
                delta = (_date_cls.fromisoformat(today) - _date_cls.fromisoformat(d)).days
                hit = 1 <= delta <= DEDUP_DAYS + 2
            except Exception:
                hit = True
        if hit:
            recent.update(_digits(p.get("code")) for p in ps if p.get("code"))
    return recent


def select_push_picks(today, picks):
    """当日推送选股：评分倒序去重（近 DEDUP_DAYS 交易日推荐过的不算新推荐）→ Top6。

    返回 (top_picks, skipped)。只影响推送名单，不改模型选股核心与台账落盘。
    """
    recent = _dedup_recent_codes(today)
    kept, skipped = [], 0
    for p in sorted(picks, key=lambda x: float(x.get("score") or 0), reverse=True):
        c = _digits(p.get("code"))
        if c in recent:
            skipped += 1
            continue
        kept.append(p)
    return kept[:TOP_PUSH_N], skipped


def _history_rows(today):
    """历史跟踪：近 HISTORY_DAYS 个交易日真实推荐，剔除已破位止损(-5%)与到期样本。"""
    rows = []
    for d, ps in _prior_push_records(today):
        day_n = _trade_day_count(d, today)
        if not day_n or day_n > HISTORY_DAYS:
            continue
        for p in ps:
            c = _digits(p.get("code"))
            try:
                base = float(p.get("close") or 0)
            except Exception:
                base = 0
            if not c or base <= 0:
                continue
            cur = _latest_close(c, today)
            if not cur:
                continue
            ret = (cur / base - 1.0) * 100.0
            if cur <= base * (1.0 + STOP_LOSS_PCT / 100.0):
                continue
            rows.append({
                "code": c, "name": p.get("name", ""), "date": d, "day_n": day_n,
                "base": base, "cur": cur, "ret": ret,
                "stop": round(base * (1.0 + STOP_LOSS_PCT / 100.0), 2),
                "score": float(p.get("score") or 0),
            })
    rows.sort(key=lambda r: (r["date"], r["score"]), reverse=True)
    return rows


def build_title(date, n):
    tpl = PSH.get("title_template") or "低位上影模型2（低位栏） {date}（精选{n}只）"
    return tpl.format(date=date, n=n)


def build_markdown(date, picks, stats=None, replay=False, skipped=0):
    """构造推送正文：格式/标识对齐破位模型（无表格，逐只一行 + 持仓跟进 + 原始样本 + 策略）。"""
    n = len(picks)
    codes = [_digits(p.get("code")) for p in picks]
    tags = _tag_codes(codes, date) if codes else {}
    _dup = ("（已剔除近%d日推荐过的%d只）" % (DEDUP_DAYS, skipped)) if skipped else ""
    _lack = ("（当日信号不足%d只，已如实全列）" % TOP_PUSH_N) if 0 < n < TOP_PUSH_N else ""
    lines = ["### 低位上影线2 · %s" % date,
             "原始模型：低位上影模型2（低位栏·长上影阴线试盘）",
             "口径：仅提示日当天新信号%s" % ("（无当日新信号，空仓等待）" if not picks else "")]
    if replay:
        lines.append("> 本条为**补发**，非实时盘中提示。")
    lines.append("当日提示 %d 只%s%s：" % (n, _dup, _lack))
    for p in picks:
        c = _digits(p.get("code"))
        raw = p.get("raw") or {}
        tt = ("｜" + tags[c]) if tags.get(c) else ""
        seg = ["- %s %s%s%s" % (c, p.get("name", ""), _resonance_mark(c), tt),
               "提示日%s" % date[5:]]
        if p.get("score") not in (None, ""):
            seg.append("评分%s" % p.get("score"))
        try:
            close = float(p.get("close"))
            seg.append("收%.2f" % close)
        except Exception:
            pass
        if raw.get("upper_pct") is not None:
            try:
                seg.append("上影/股价%.2f%%" % float(raw["upper_pct"]))
            except Exception:
                pass
        if raw.get("vol_ratio") is not None:
            seg.append("量比%s" % raw["vol_ratio"])
        if raw.get("prior2_cum") is not None:
            try:
                seg.append("前两日%.2f%%" % float(raw["prior2_cum"]))
            except Exception:
                pass
        if raw.get("pos60") is not None:
            try:
                seg.append("60日位置%.1f%%" % float(raw["pos60"]))
            except Exception:
                pass
        lines.append(" ｜ ".join(seg))

    lines += ["", "【持仓跟进】"]
    try:
        rows = _history_rows(date)
    except Exception as e:
        print("[WARN] 历史跟踪生成失败(已忽略)：%s" % e)
        rows = []
    if rows:
        hcodes = [r["code"] for r in rows]
        htags = _tag_codes(hcodes, date)
        hfollow = _follow_tags(hcodes, date)
        for r in rows:
            c = r["code"]
            parts = [x for x in (htags.get(c), hfollow.get(c)) if x]
            tag_s = ("｜" + "｜".join(parts)) if parts else ""
            sign = "+" if r["ret"] > 0 else ""
            lines.append("- %s %s%s ｜ 首推%s(第%d天) ｜ 基准%.2f→现%.2f ｜ %s%.2f%% ｜ 止损%.2f" % (
                c, r["name"], tag_s, r["date"][5:], r["day_n"],
                r["base"], r["cur"], sign, r["ret"], r["stop"]))
    else:
        lines.append("- 无")

    lines += ["", ORIGINAL_SAMPLES,
              "**操作策略（本模型「次日高开确认」，每次推荐必附）**",
              "- 提示日 = 低位长上影阴线+60日低位+放量试盘当日收盘；次日(T+1)高开才确认买入，低开放弃。",
              "- T+10 结算，止损 -5% / 止盈 +20%。",
              "- 最优策略(v2口径)：D+1开盘买、当天不卖，持有至5日(D+6)卖出——最高价卖胜率48.74%/均+3.4%，收盘价卖胜率38.84%/均+0.2%（2026回溯，胜率=收益>3%）；跌破买入价-5%止损（控制回撤）。",
              "退出规则：收盘跌破止损价即结束跟踪；持有满%d个交易日自然到期。非投资建议。" % HISTORY_DAYS]
    return "\n".join(lines)


def _post_json(url, payload, as_form=False, timeout=15):
    """极简 POST，返回 (ok, detail)。不引入新依赖，异常由调用方统一吞。"""
    import requests
    if as_form:
        r = requests.post(url, data=payload, timeout=timeout)
    else:
        r = requests.post(url, json=payload, timeout=timeout)
    try:
        j = r.json()
    except Exception:
        j = {}
    return j


def push_wechat(title, content, force=False, mark=True):
    """把正文推送到微信。返回 (ok, channel)。

    主通道由 config.push.channel 指定（默认 PushPlus），失败/未配置且
    fallback_on_failure=true 时兜底 Server酱；两者都失败只打印、不抛异常。
    """
    if not force and not PSH.get("enabled", False):
        print("[push] 推送层未启用(config.push.enabled=false)，跳过")
        return False, "disabled"
    token = (os.environ.get("PUSHPLUS_TOKEN") or "").strip()
    sckey = (os.environ.get("SERVERCHAN_SENDKEY") or os.environ.get("FTQQ_KEY") or "").strip()
    template = PSH.get("template", "markdown")
    # 统一推送闸门（2026-12-16）：非工作日 16:00–17:30 / 静默 / 当日已推只算不发。
    # force=None 时读取环境变量 PUSH_FORCE=1（与其它四大模型一致，workflow 透传）；
    # force=True 为 --push-only 手工补发绕过。
    if _PG and not _PG.guard("low_shadow2", force=(True if force else None)):
        return False, "推送已拦截（不在规定时间/已静默/当日已推）"
    channel = (PSH.get("channel") or "pushplus").lower()
    fallback = bool(PSH.get("fallback_on_failure", True))
    order = ["pushplus", "serverchan"] if channel == "pushplus" else ["serverchan", "pushplus"]
    tried = []
    for ch in order:
        if ch == "pushplus":
            if not token:
                tried.append("pushplus(未配置)")
                continue
            try:
                j = _post_json("https://www.pushplus.plus/send", {
                    "token": token, "title": title, "content": content, "template": template})
                ok = j.get("code") == 200
                print("[push] PushPlus code=%s msg=%s" % (j.get("code"), j.get("msg")))
                tried.append("pushplus(%s)" % ("OK" if ok else "code=%s" % j.get("code")))
                if ok:
                    _mark_pushed(ok, mark, title)
                    return True, "pushplus"
            except Exception as e:
                print("[push] PushPlus 异常: %s" % e)
                tried.append("pushplus(异常)")
        else:
            if not sckey:
                tried.append("serverchan(未配置)")
                continue
            try:
                j = _post_json("https://sctapi.ftqq.com/%s.send" % sckey,
                               {"title": title, "desp": content}, as_form=True)
                ok = j.get("code") == 0
                print("[push] Server酱 code=%s" % j.get("code"))
                tried.append("serverchan(%s)" % ("OK" if ok else "code=%s" % j.get("code")))
                if ok:
                    _mark_pushed(ok, mark, title)
                    return True, "serverchan"
            except Exception as e:
                print("[push] Server酱 异常: %s" % e)
                tried.append("serverchan(异常)")
        if not fallback:
            break
    print("[push] 未送达：%s；正文已打印如下（不影响选股）" % "; ".join(tried))
    print("---- %s ----" % title)
    print(content)
    return False, ";".join(tried)


def _mark_pushed(ok, mark, title):
    """发送成功后写当日去重标记（与 push_guard 契约一致，补发/回放不写）。"""
    if ok and mark and _PG is not None:
        try:
            _PG.mark_pushed("low_shadow2", note=(title or "低位上影线2")[:80])
        except Exception:
            pass


def push_report(date, picks, stats=None, replay=False, force=False):
    """主流程末尾调用：空仓是否通知由 config.push.empty_notice 控制。"""
    if not force and not PSH.get("enabled", False):
        return False, "disabled"
    top, skipped = select_push_picks(date, picks)
    if not top and not PSH.get("empty_notice", True):
        print("[push] 空仓且 empty_notice=false，跳过")
        return False, "empty_skipped"
    title = build_title(date, len(top))
    content = build_markdown(date, top, stats=stats, replay=replay, skipped=skipped)
    # replay=True 为 --push-only 手工补发：不写当日去重标记，避免影响当日正常推送
    return push_wechat(title, content, force=force, mark=not replay)


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="低位上影模型2 收盘后选股（合并流水线版）")
    ap.add_argument("--mode", default="review", choices=["review"],
                    help="review（回溯结算由 run_all.py 统一执行）")
    ap.add_argument("--top", type=int, default=10, help="写入统一推荐台账的前N只")
    ap.add_argument("--no-push", action="store_true",
                    help="本次不推送微信（本地复跑/回溯用，不影响选股与台账）")
    ap.add_argument("--push-only", action="store_true",
                    help="不重跑选股，只读取指定日期台账并补发微信")
    ap.add_argument("--date", default=None,
                    help="配合 --push-only：台账日期 YYYY-MM-DD（默认取当日）")
    args = ap.parse_args()

    # ---- 补发模式：只读台账、只推送，不触碰前置层/选股/台账 ----
    if args.push_only:
        d = args.date or pd.Timestamp.now().strftime("%Y-%m-%d")
        path = os.path.join(RECO_DIR, "%s.json" % d)
        if not os.path.exists(path):
            print("[push] 台账不存在：%s，无法补发" % path)
            return 1
        try:
            ledger = json.load(open(path, encoding="utf-8"))
        except Exception as e:
            print("[push] 台账读取失败：%s" % e)
            return 1
        lp = ledger.get("picks", [])
        st = {"picks": ledger.get("count", len(lp))}
        # force=True：即使用户关闭了每日自动推送(push.enabled=false)，
        # 手动 --push-only 补发仍应可用（排障/补发能力与每日推送开关解耦）
        ok, ch = push_report(d, lp, stats=st, replay=True, force=True)
        print("[push] 补发 %s：%s（channel=%s, %d 只）" % (d, "成功" if ok else "未送达", ch, len(lp)))
        return 0 if ok else 2

    # 共同前置层接入（强制）：样本池/K线入口切到共享层；未就绪则回退兜底并告警
    _ad = None
    try:
        _s = os.path.join(BASE_DIR, "..", "common")
        sys.path.insert(0, _s)
        import adapter as _ad
        _ad.install("low_shadow2", globals())
    except Exception as e:
        print("[WARN] 共同前置层未接入(%s)，使用兜底数据源" % e)
        _ad = None

    uni = get_universe()
    target = pd.Timestamp.now().normalize()
    picks, scanned, kmiss, filtered = [], 0, 0, 0
    for x in uni:
        code = str(x.get("symbol") or x.get("code") or "").zfill(6)
        nm = x.get("name", "")
        if "ST" in nm.upper() or nm.startswith("*"):
            continue
        bars = kline(code, count=KLINE_COUNT)
        if not bars or len(bars) < POS["window"] + 2:
            kmiss += 1
            continue
        scanned += 1
        df = _to_df(bars, code)
        df = df.sort_values("date").reset_index(drop=True)
        d = detect(df)
        day = d[d["date"] == target]
        if len(day) == 0 or not bool(day["sig"].iloc[0]):
            continue
        r = day.iloc[0]
        _idx = int(d.index[d["date"] == target][0])
        pf = prior_feats_from_df(df, _idx)
        # 2026-12-19 主过滤层切换为 V3（提示日前1-3日开盘/影线/量能），旧 filter 仅作对照
        if not pass_filter_v3(r, pf):
            filtered += 1
            continue
        picks.append({
            "code": code, "name": nm, "close": round(float(r["close"]), 2),
            "score": score(r), "board": "",
            "raw": {
                "pct_chg": round(float(r["pct"]), 2),
                "upper_pct": round(float(r["upper_pct"]) * 100, 2),
                "upper_range": round(float(r["upper_range"]) * 100, 1),
                "vol_ratio": round(float(r["vol_ratio"]), 2),
                "vol_ratio_prev": round(float(r["vol_ratio_prev"]), 2),
                "prior2_cum": round(float(r["prior2_cum"]) * 100, 2),
                "pos60": round(float(r["pos60"]) * 100, 1),
                "v3_branch": "G" if (score(r) >= FILTER_V3["score_min"] and pf and pf.get("p_amp1", 0) >= FILTER_V3["amp1_min"]) else "B",
                "p_amp1": (pf or {}).get("p_amp1"), "p_upper1": (pf or {}).get("p_upper1"),
                "p_vr1": (pf or {}).get("p_vr1"), "p_chg3": (pf or {}).get("p_chg3"),
                "filter": "v20261219_prior3",
                "source": "low_shadow2",
            }})
    picks.sort(key=lambda p: p.get("score") or 0, reverse=True)

    if _ad:
        try:
            _ad.record("low_shadow2", picks[:args.top])
        except Exception as e:
            print("[WARN] 统一台账写入失败：%s" % e)
    else:
        print("[WARN] 无共同前置层，仅打印不写台账（独立调试模式）")

    print("==== 低位上影模型2 · %s · 样本池%d 有效K线%d K线缺失%d 核心信号%d 过滤剔除%d 候选%d (filter=%s) ===="
          % (target.strftime("%Y-%m-%d"), len(uni), scanned, kmiss,
             len(picks) + filtered, filtered, len(picks),
             "on" if FLT.get("enabled", False) else "off"))
    for i, p in enumerate(picks[:args.top], 1):
        print("%d. %s %s 收%s 评分%s 上影/股价%.2f%% 量比(较上日)%s 60日位置%.1f%%"
              % (i, p["code"], p["name"], p["close"], p["score"],
                 p["raw"]["upper_pct"], p["raw"]["vol_ratio_prev"], p["raw"]["pos60"]))
    if not picks:
        print("本日无候选。次日高开才确认买入，低开放弃。")

    # ---- 微信推送层（独立附加，异常全吞，绝不影响选股/台账结果）----
    if not args.no_push:
        stats = {"universe": len(uni), "scanned": scanned, "core": len(picks) + filtered,
                 "filtered": filtered, "picks": len(picks)}
        try:
            ok, ch = push_report(target.strftime("%Y-%m-%d"), picks[:args.top], stats=stats)
            print("[push] %s channel=%s" % ("成功" if ok else "未送达/已跳过", ch))
        except Exception as e:
            print("[push] 推送层异常（已忽略，不影响选股）：%s" % e)
    else:
        print("[push] --no-push：本次跳过微信推送")
    return 0


if __name__ == "__main__":
    sys.exit(main())
