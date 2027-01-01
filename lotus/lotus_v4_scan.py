#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lotus_v4_scan.py —— 莲花V4.5「提示日扫描」专用工具（含三分支+期间量能形态）
================================================================================
【为什么有这个工具 / 防错说明】
本工具与 backtest_v4.py 是**两种口径**，绝不能混用：

  · backtest_v4.py（回测结算口径）：
      必须算 T+1开盘买 → T+3收盘卖 的收益，因此有 `if t+3>=n: continue`。
      行情末日（如12-18）当提示日时，T+3 越界 → 被跳过 → 显示"0命中"。
      ⚠️ 这不是"没有信号"，只是"无法结算收益"。

  · lotus_v4_scan.py（本工具，提示日扫描口径）：
      只判断"某日 T 是否出现 V4 提示信号"，**不算 T+3 收益、不要求 T+3 数据存在**。
      用于实盘每日扫描、单票核验"今天/某天是否命中V4"。
      ✅ 行情末日也能作为提示日命中（买点在 T+1，数据还没到）。

  【历史错误】2026-12-19 曾用 backtest_v4._work 去核验华光环能12-18是否命中，
  因 t+3>=n 过滤误判"全历史0命中"，实际是放量型命中。故固化本工具杜绝再犯。

【规则】严格复刻 P_BASE / P_MAIN 双分支（与 daily_lotus.py 一致）：
  大涨日B：涨停(is_limit_up) + 量比≥vr；B前pre_big_limit日无涨停；箱体cv/amp达标
  提示日T：B后gap(3~6)日窗口内；下探depth≥0、收阳(c>=o)、回撤pullback≥5%、量cv≤vcv
  分支：放量型(high) / 缩量回踩型(low)，逐条按 P_MAIN 判定（见 _branch）
  提示日=当日特征，无前视（只用 T 及之前的数据）

用法：
  python3 lotus/lotus_v4_scan.py --code 600475          # 单票核验：命中的提示日
  python3 lotus/lotus_v4_scan.py --start 2026-12-01 --end 2026-12-18   # 全市场扫描
  python3 lotus/lotus_v4_scan.py --code 600475 --as-of 2026-12-18       # 截至某日
"""
import argparse
import json
import os
import sys
from collections import defaultdict

import numpy as np

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "lotus"))
sys.path.insert(0, os.path.join(REPO, "common"))

import daily_lotus as lt
import market_store as ms


def _branch(rec, P):
    """双分支判定，与 backtest_v4._branch / daily_lotus 完全一致。"""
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


def scan_bars(code, name, bars, start, end, as_of=None):
    """对单只票扫描提示日。区别于 backtest_v4._work：不要求 t+3 存在，不算收益。"""
    n = len(bars)
    if n < lt.MIN_BARS:
        return []
    _, c, o, h, l, v, dates, _, vr = lt._arrays(bars)
    P = lt.P_BASE
    PM = lt.P_MAIN
    hard_end = as_of or end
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
            if not (start <= s <= hard_end):
                continue
            if t >= n:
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
            if t in seen:
                continue
            seen.add(t)
            rng = max(h[t] - l[t], 1e-9)
            low_body = min(o[t], c[t])
            gaps = [(o[k] / c[k - 1] - 1) * 100 for k in range(b + 1, t + 1)]
            rec = {
                "code": code, "name": name, "B": dates[b], "T": s,
                "interval": t - b, "depth": round(float(depth), 1),
                "body_tip": round((c[t] - o[t]) / o[t] * 100, 2),
                "pullback": round(float(pull), 2),
                "pre10": round((c[t] / c[t - 10] - 1) * 100, 2) if t >= 10 else 0.0,
                "gap_min": round(min(gaps), 2), "gap_T": round(gaps[-1], 2),
                "gap_n_le1": sum(1 for g in gaps if g <= -1.0),
                "lower_pct": round((low_body - l[t]) / c[t - 1] * 100, 2),
                "close_loc": round((c[t] - l[t]) / rng, 2),
                "rebound_prev": round((c[t] - l[t]) / c[t - 1] * 100, 2),
                "vol_avg_B": round(float(m.mean() / v[b]) if v[b] > 0 else 0, 2),
                "vol_cv": round(float(vcv), 2),
                "vol_T_prevavg": round(float(v[t] / v[b:t].mean()) if v[b:t].mean() > 0 else 0, 2),
                "buy_day": "T+1开盘(未结算)", "sell_day": "T+3收盘(未结算)",
            }
            is_high, is_low = _branch(rec, PM)
            if depth < 0:
                is_high = is_low = False
            # V4.5：期间量能形态闸门（B+1~T，与 daily_lotus._path_ok 同源）
            if (is_high or is_low) and not lt._path_ok(v, b, t, is_high, is_low):
                continue
            if is_high:
                rec["branch"] = "放量"
            elif is_low:
                rec["branch"] = "缩量"
            else:
                # V4.4 第三分支：浅踩 + 次日确认（与 daily_lotus.scan_one 一致）
                cf = t + 1
                PC = getattr(lt, "P_CONF", None)
                if PC and cf < n and start <= dates[cf] <= hard_end:
                    d_raw = depth
                    pull_raw = pull
                    btip_raw = (c[t] - o[t]) / o[t] * 100.0
                    avg_raw = float(m.mean() / v[b]) if v[b] > 0 else 0.0
                    vt_raw = float(v[t] / v[b:t].mean()) if v[b:t].mean() > 0 else 9.0
                    pre10_raw = (c[t] / c[t - 10] - 1) * 100.0 if t >= 10 else 0.0
                    gapT_raw = gaps[-1]
                    chg_cf = (c[cf] / c[t] - 1) * 100.0
                    vrp_cf = v[cf] / v[t] if v[t] > 0 else 0.0
                    brk_cf = c[cf] > float(np.max(h[b:t + 1]))
                    if (PC["depth_min"] <= d_raw < PC["depth_max"]
                            and PC["pull_min"] <= pull_raw < PC["pull_max"]
                            and gapT_raw <= PC["gap_T_max"] and btip_raw >= PC["btip_min"]
                            and avg_raw < PC["avg_max"] and vcv <= PC["vcv_max"]
                            and PC["vt_min"] <= vt_raw <= PC["vt_max"]
                            and pre10_raw <= PC["pre10_max"]
                            and chg_cf >= PC["confirm_chg_min"]
                            and vrp_cf >= PC["confirm_vr_min"] and brk_cf):
                        rec2 = dict(rec)
                        rec2["T"] = dates[cf]
                        rec2["branch"] = "确认"
                        recs.append(rec2)
                continue
            # V4.2：前3日含跌停 且 放量分支 且 提示日跳空>-0.5% → 精准拦截（与 daily_lotus.scan_one 一致）
            gap_t_now = (o[t] / c[t - 1] - 1) * 100
            if rec["branch"] == "放量" and gap_t_now > -0.5 and lt._recent_limit_down(c, t, code) > 0:
                continue
            recs.append(rec)
    return recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", help="单票代码（核验模式）")
    ap.add_argument("--start", default="2026-12-01", help="扫描起始日")
    ap.add_argument("--end", default=None, help="扫描截止日（默认行情库末日）")
    ap.add_argument("--as-of", default=None, help="严格截止（同end，语义更明确）")
    args = ap.parse_args()

    s = ms.MarketStore()
    cov = s.coverage()
    data_end = cov.get("last_date", "")
    end = args.end or args.as_of or data_end

    print("=" * 70)
    print("莲花V4.0 提示日扫描（提示日=当日/无前视/不算T+3收益）")
    print("数据末日: %s | 扫描窗口: %s ~ %s" % (data_end, args.start, end))
    if end > data_end:
        print("⚠️ 截止日 %s 晚于数据末日 %s，实际按数据末日截断" % (end, data_end))
    print("=" * 70)

    if args.code:
        code = str(args.code).zfill(6)
        bars = s.load_bars(code, start=None, end=end)
        # 单票核验：起始日放宽（要看完整历史确保前置条件），只输出窗口内命中
        recs = scan_bars(code, code, bars, args.start, end, as_of=args.as_of)
        print("单票 %s 在 %s~%s 命中 %d 个V4提示:" % (code, args.start, end, len(recs)))
        for r in recs:
            print("  T=%s [%s型] B=%s | vol_avg_B=%.2f body=%.2f depth=%.0f pull=%.2f gap=%.2f pre10=%.2f"
                  % (r["T"], r["branch"], r["B"], r["vol_avg_B"], r["body_tip"],
                     r["depth"], r["pullback"], r["gap_min"], r["pre10"]))
        return 0

    # 全市场扫描
    uni = json.load(open(os.path.join(REPO, "common/state/universe.json"), encoding="utf-8"))
    codes = {str(u["code"]).zfill(6): u.get("name", "") for u in uni}
    all_bars = s.load_many(codes=list(codes.keys()), start=None, end=end)
    hits = []
    for code, bars in all_bars.items():
        recs = scan_bars(code, codes.get(code, ""), bars, args.start, end, as_of=args.as_of)
        for r in recs:
            hits.append(r)
    print("全市场 %d 只，%s~%s 命中 %d 个V4提示:" % (len(codes), args.start, end, len(hits)))
    by_day = defaultdict(list)
    for r in hits:
        by_day[r["T"]].append(r)
    for day in sorted(by_day):
        print("\n【%s】%d 只" % (day, len(by_day[day])))
        for r in by_day[day]:
            print("  %s %s [%s型] B=%s | vol_avg_B=%.2f body=%.2f depth=%.0f"
                  % (r["code"], r["name"], r["branch"], r["B"],
                     r["vol_avg_B"], r["body_tip"], r["depth"]))
    return 0


if __name__ == "__main__":
    main()
