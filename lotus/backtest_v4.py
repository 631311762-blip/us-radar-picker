#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
莲花模型 V4.0 · 全样本 v3.0 回测
==================================
严格按 common/BACKTEST_SPEC_v3.md 与 common/backtest_spec_v3.py：
  · 样本池：common/state/universe.json 全市场（已剔除 ST/立信/监管/次新）
  · 行情：common/state/market_daily/<年>/<日>.csv.gz
  · 基准：common/state/hs300_daily.json（沪深300，D+1开盘→D+3收盘同窗口）
  · 口径：提示日T次日(D+1)开盘买、D+3收盘卖、扣费0.16%往返
  · 全量信号：每只票区间内所有满足条件的提示日全部计入，不截断
  · 区间：主区间 2024-06-01~2026-12-31；另附 2025-01-01~2026-12-31（2年）
  · 组合回撤：6仓等权组合口径（满仓跳过），其余指标用官方 evaluate()

运行: python3 lotus/backtest_v4.py
输出: lotus/backtest_v4_result.json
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
sys.path.insert(0, os.path.join(REPO, "lotus"))
sys.path.insert(0, os.path.join(REPO, "common"))
sys.path.insert(0, REPO)

import daily_lotus as lt          # noqa: E402
import backtest_spec_v3 as spec   # noqa: E402

WARM_START = "2024-01-02"
START = "2024-06-01"
END = "2026-12-31"
SUB_START = "2025-01-01"
FEE = spec.FEE

GOLDEN = [
    ("603887", "2026-11-23", "城地香江"),
    ("002226", "2026-11-23", "江南化工"),
    ("600186", "2026-11-26", "莲花控股"),
    ("600839", "2026-11-23", "四川长虹"),
    ("002069", "2026-12-02", "獐子岛"),
    ("000521", "2026-11-23", "长虹美菱"),
    ("002197", "2026-11-23", "证通电子"),
    ("002912", "2026-12-28", "中新赛克"),
    # V4.4 确认分支六只（浅踩日次日确认提示）
    ("001298", "2025-02-24", "好上好"),
    ("300606", "2026-01-16", "金太阳"),
    ("600985", "2026-08-14", "淮北矿业"),
    ("301061", "2026-12-04", "匠心家居"),
    ("603897", "2026-12-14", "长城科技"),
    ("002235", "2026-12-25", "安妮股份"),
]


def load_data():
    files = []
    for y in ("2024", "2025", "2026"):
        for f in sorted(glob.glob(os.path.join(REPO, "common/state/market_daily", y, "*.csv.gz"))):
            d = os.path.basename(f)[:10]
            if WARM_START <= d <= END:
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


def _to_bars(g):
    return [{"date": r.date, "open": float(r.open), "high": float(r.high),
             "low": float(r.low), "close": float(r.close), "volume": float(r.volume)}
            for r in g.itertuples(index=False)]


class _TruncCtx:
    """截断K线上下文：用于防前视前缀不变性验证（只给到信号日T）。"""
    def __init__(self, bars):
        self._bars = bars

    def kline(self, code, count=None):
        return self._bars[-count:] if count else list(self._bars)


def _branch(rec, P):
    is_high = (rec["vol_avg_B"] >= P["high_vol_avg_min"]
               and rec["body_tip"] >= P["body_tip_min"]
               and rec["gap_min"] <= P["high_gap_deep_max"]
               and rec["pre10"] <= P["high_pre10_max"])
    is_low = (rec["vol_avg_B"] < P["low_vol_avg_max"]
              and rec["pre10"] <= P["low_pre10_max"]
              and rec["body_tip"] >= P["low_body_tip_min"]
              and rec["pullback"] >= P["low_pullback_min"]
              and rec["lower_pct"] >= P["low_lower_pct_min"]
              and rec["close_loc"] >= P["low_close_loc_min"]
              and rec["rebound_prev"] >= P["low_rebound_prev_min"]
              and rec["gap_n_le1"] >= P["low_gap_n_le1_min"]
              and rec["gap_T"] <= P["low_gap_T_max"]
              and rec["vol_cv"] <= P["low_vol_cv_max"]
              and P["low_vol_T_prevavg_min"] <= rec["vol_T_prevavg"] <= P["low_vol_T_prevavg_max"]
              and rec["gap_min"] <= P["low_gap_deep_max"]
              and rec["depth"] >= P["low_depth_min"])
    return is_high, is_low


def _work(item):
    code, name, bars, hs_close, hs_open, hs_dates = item
    n = len(bars)
    if n < lt.MIN_BARS:
        return []
    _, c, o, h, l, v, dates, _, vr = lt._arrays(bars)
    P = lt.P_BASE
    PM = lt.P_MAIN
    didx = {d: i for i, d in enumerate(dates)}
    recs = []
    seen = set()
    for b in range(20, n - 2):
        if not (lt.is_limit_up(c[b], c[b - 1], code) and vr[b] >= P["vr"]):
            continue
        if any(lt.is_limit_up(c[k], c[k - 1], code) for k in range(b - P["pre_big_limit"], b)):
            continue
        w_box = c[b - 20:b]
        if w_box.std() / w_box.mean() > P["cv"]:
            continue
        if (w_box.max() - w_box.min()) / w_box.min() > P["amp"]:
            continue
        body = abs(c[b] - o[b])
        if body <= 0:
            continue
        mid = (o[b] + c[b]) / 2.0
        for t in range(b + P["gap"][0], min(b + P["gap"][1] + 1, n)):
            s = dates[t]
            if not (START <= s <= END):
                continue
            depth = (mid - l[t]) / body * 100
            if c[t] < o[t]:
                continue
            m = v[b + 1:t + 1]
            if len(m) < 3:
                continue
            vcv = m.std() / m.mean() if m.mean() > 0 else 9
            if vcv > P["vcv"]:
                continue
            pull = (1 - c[t] / float(np.max(h[b:t + 1]))) * 100
            if pull < P["pullback_min"]:
                continue
            if t in seen or t + 1 >= n or t + 3 >= n:
                continue
            buy_date, sell_date = dates[t + 1], dates[t + 3]
            base = o[t + 1]
            if base <= 0:
                continue
            if buy_date not in didx or sell_date not in didx:
                continue
            if buy_date not in hs_open or sell_date not in hs_close:
                continue
            seen.add(t)
            rng = max(h[t] - l[t], 1e-9)
            low_body = min(o[t], c[t])
            gaps = [(o[k] / c[k - 1] - 1) * 100 for k in range(b + 1, t + 1)]
            rec = {
                "code": code, "name": name, "B": dates[b], "T": s, "interval": t - b,
                "depth": depth, "body_tip": (c[t] - o[t]) / o[t] * 100,
                "pullback": pull,
                "pre10": (c[t] / c[t - 10] - 1) * 100 if t >= 10 else 0.0,
                "gap_min": min(gaps), "gap_T": gaps[-1],
                "gap_n_le1": sum(1 for g in gaps if g <= -1.0),
                "lower_pct": (low_body - l[t]) / c[t - 1] * 100,
                "close_loc": (c[t] - l[t]) / rng,
                "rebound_prev": (c[t] - l[t]) / c[t - 1] * 100,
                "vol_avg_B": float(m.mean() / v[b]) if v[b] > 0 else None,
                "vol_T_prevavg": float(v[t] / v[b:t].mean()) if v[b:t].mean() > 0 else None,
                "vol_cv": float(vcv),
                "buy_date": buy_date, "sell_date": sell_date,
                "ret": spec.net_return(base, c[t + 3], FEE),
                "excess": spec.net_return(base, c[t + 3], FEE)
                          - (hs_close[sell_date] / hs_open[buy_date] - 1) * 100,
            }
            is_high, is_low = _branch(rec, PM)
            if depth < 0:
                is_high = is_low = False
            # V4.5：期间量能形态闸门（B+1~T，与生产 daily_lotus._path_ok 同源）
            if (is_high or is_low) and not lt._path_ok(v, b, t, is_high, is_low):
                continue
            # ===== V4.4 第三分支：浅踩回踩 + 次日确认（cf=t+1） =====
            if not is_high and not is_low:
                PC = getattr(lt, "P_CONF", None)
                cf = t + 1
                if (PC and cf + 3 < n and cf <= n - 2
                        and START <= dates[cf] <= END
                        and dates[cf + 1] in hs_open and dates[cf + 3] in hs_close):
                    _btip = (c[t] - o[t]) / o[t] * 100.0
                    _avg = float(m.mean() / v[b]) if v[b] > 0 else 0.0
                    _vt = float(v[t] / v[b:t].mean()) if v[b:t].mean() > 0 else 9.0
                    _pre10 = (c[t] / c[t - 10] - 1) * 100.0 if t >= 10 else 0.0
                    _chg = (c[cf] / c[t] - 1) * 100.0
                    _vrp = v[cf] / v[t] if v[t] > 0 else 0.0
                    _brk = c[cf] > float(np.max(h[b:t + 1]))
                    if (PC["depth_min"] <= depth < PC["depth_max"]
                            and PC["pull_min"] <= pull < PC["pull_max"]
                            and gaps[-1] <= PC["gap_T_max"] and _btip >= PC["btip_min"]
                            and _avg < PC["avg_max"] and vcv <= PC["vcv_max"]
                            and PC["vt_min"] <= _vt <= PC["vt_max"]
                            and _pre10 <= PC["pre10_max"]
                            and _chg >= PC["confirm_chg_min"]
                            and _vrp >= PC["confirm_vr_min"] and _brk):
                        rec2 = dict(rec)
                        rec2["T"] = dates[cf]
                        rec2["interval"] = cf - b
                        rec2["buy_date"] = dates[cf + 1]
                        rec2["sell_date"] = dates[cf + 3]
                        rec2["ret"] = spec.net_return(o[cf + 1], c[cf + 3], FEE)
                        rec2["excess"] = rec2["ret"] - (
                            hs_close[rec2["sell_date"]] / hs_open[rec2["buy_date"]] - 1) * 100
                        rec2["branch"] = "确认"
                        try:
                            _pre = lt.scan_one(_TruncCtx(bars[:cf + 1]), code, name)
                            rec2["prefix_ok"] = bool(
                                _pre and _pre.get("tip_date") == dates[cf]
                                and _pre.get("branch") == "确认")
                        except Exception:
                            rec2["prefix_ok"] = False
                        recs.append(rec2)
                continue
            # 同步生产 scan_one 的两道过滤（2026-12-30 修复前缀验证：缺这两道会导致
            # 回测命中而生产返回 None，前缀验证失败 83/253）
            # ① 墓碑线出货确认（V4.1）
            if any(
                ((o[k] / c[k - 1] - 1) * 100 >= 5.0
                 and (c[k] - o[k]) / o[k] * 100 <= -5.0
                 and (h[k] - max(o[k], c[k])) / c[k - 1] * 100 <= 1.0
                 and v[k] >= 1.5 * v[k - 1]
                 and (c[k + 1] / c[k] - 1) * 100 <= -3.0)
                for k in range(b + 1, t)
            ):
                continue
            # ② V4.2 跌停精准过滤：放量分支 + 提示日未低开(跳空>-0.5%) + 前3日有跌停
            gap_t_now = (o[t] / c[t - 1] - 1) * 100
            if is_high and gap_t_now > -0.5 and lt._recent_limit_down(c, t, code) > 0:
                continue
            if is_high:
                rec["branch"] = "放量"
            elif is_low:
                rec["branch"] = "缩量"
            else:
                continue
            # 防前视前缀不变性：截断到提示日T收盘，生产 scan_one 必须仍命中同一分支
            try:
                _pre = lt.scan_one(_TruncCtx(bars[:t + 1]), code, name)
                rec["prefix_ok"] = bool(
                    _pre and _pre.get("tip_date") == s and _pre.get("branch") == rec["branch"])
            except Exception:
                rec["prefix_ok"] = False
            recs.append(rec)
    return recs


def portfolio_mdd(rows, slots=6):
    """6仓等权组合：信号按T排序，buy_date买入，满仓跳过，按卖出日结算净值。"""
    s = sorted(rows, key=lambda r: (r["T"], r["code"]))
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


def _eval(rows, years, universe_count, verbose=False, validate=False, trade_dates=None):
    samples = [{"ret": r["ret"], "excess": r["excess"], "signal": r["T"],
                "code": r["code"], "buy_date": r["buy_date"], "sell_date": r["sell_date"],
                "prefix_ok": r.get("prefix_ok"), "branch": r.get("branch")}
               for r in rows]
    mdd, acc = portfolio_mdd(rows)
    res = spec.evaluate(samples, years=years, universe_count=universe_count,
                        max_dd_override=mdd, verbose=verbose,
                        require_validation=validate, hold_days=3, trade_dates=trade_dates)
    res["judgments"] = {k: bool(v) for k, v in res["judgments"].items()}
    res["problems"] = list(res["problems"])
    res = {k: (round(float(v), 4) if isinstance(v, (int, float, np.floating)) and not isinstance(v, bool) else v)
           for k, v in res.items()}
    res["qualified"] = bool(res["qualified"])
    res["full_sample_ok"] = bool(res["full_sample_ok"])
    res["mdd_slots"] = 6
    res["mdd_accepted"] = acc
    return res


def main():
    t0 = time.time()
    df, codes = load_data()
    hs = json.load(open(os.path.join(REPO, "common/state/hs300_daily.json"), encoding="utf-8"))["data"]
    hs_open = {x["date"]: x["open"] for x in hs}
    hs_close = {x["date"]: x["close"] for x in hs}
    hs_dates = [x["date"] for x in hs]
    items = [(c, codes.get(c, ""), _to_bars(g), hs_close, hs_open, hs_dates)
             for c, g in df.groupby("code", sort=False)]
    with Pool(2) as p:
        res = p.map(_work, items, chunksize=30)
    rows = [r for rr in res for r in rr]
    rows.sort(key=lambda r: (r["T"], r["code"]))
    print("loaded %d rows, universe=%d, signals V4.0=%d (%.1fs)" % (
        len(df), len(codes), len(rows), time.time() - t0), flush=True)

    trade_dates = sorted(df["date"].unique())
    full = _eval(rows, 2.55, len(codes), verbose=True,
                 validate=True, trade_dates=trade_dates)
    sub_rows = [r for r in rows if r["T"] >= SUB_START]
    sub = _eval(sub_rows, 2.0, len(codes), verbose=True)
    by_branch = {}
    for b in ("放量", "缩量"):
        br = [r for r in rows if r["branch"] == b]
        by_branch[b] = _eval(br, 2.55, len(codes))
    yearly = {}
    for y in ("2024", "2025", "2026"):
        yr = [r for r in rows if r["T"].startswith(y)]
        if yr:
            arr = np.array([r["ret"] for r in yr])
            yearly[y] = {"n": len(yr), "win": round(float((arr > 0).mean() * 100), 2),
                         "exp": round(float(arr.mean()), 3), "t": round(spec.tstat(arr), 2)}
    got = {(r["code"], r["T"]) for r in rows}
    gold_ok = [(code, day, nm, (code, day) in got) for code, day, nm in GOLDEN]
    monthly = {}
    for r in rows:
        monthly.setdefault(r["T"][:7], []).append(r["ret"])
    worst = sorted(((k, len(v), round(float(np.mean(v)), 2)) for k, v in monthly.items()),
                   key=lambda x: x[2])[:8]

    out = {
        "模型": "莲花模型", "版本": lt.load_cfg().get("版本", "V4.0"),
        "脚本": "lotus/backtest_v4.py",
        "规范": "common/BACKTEST_SPEC_v3.md + common/backtest_spec_v3.py",
        "数据口径": {"样本池": "common/state/universe.json 全市场%d只" % len(codes),
                     "行情": "common/state/market_daily (2024-01~2026-12)",
                     "基准": "沪深300 common/state/hs300_daily.json 同窗口(D+1开盘→D+3收盘)",
                     "买入": "T+1开盘", "卖出": "T+3收盘", "费用": "0.16%往返",
                     "回撤口径": "6仓等权组合（满仓跳过，按卖出日结算）"},
        "全样本_2024-06_2026-12": full,
        "子区间_2025-01_2026-12": sub,
        "分支": by_branch,
        "分年": yearly,
        "最差月前8": [{"月": k, "n": n, "均净收益": m} for k, n, m in worst],
        "黄金样本回归": [{"代码": c, "提示日": d, "名称": nm, "命中": ok} for c, d, nm, ok in gold_ok],
        "黄金样本通过": sum(1 for x in gold_ok if x[3]),
    }
    path = os.path.join(REPO, "lotus/backtest_v4_result.json")
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", path, "golden", out["黄金样本通过"], "/", len(GOLDEN))


if __name__ == "__main__":
    main()
