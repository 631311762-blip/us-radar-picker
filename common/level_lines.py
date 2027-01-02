#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
level_lines.py —— 支撑线/压力线界定 + 显著缩量回踩确认（2027-01-02 用户定稿）
================================================================================
来源案例：山石网科 688030（2026-12）
  · 压力线 ≈ 20 元：9月底前高 20.31（10月 20.08~20.30 多次密集触及）
  · 支撑线 17.25：12-03 放量涨停起涨日低点/开盘 17.25，12-08 低 17.26 二次确认不破
  · 12-17 放量突破：收 20.59(+10.11%)，量 193042（前日 1.76 倍），收盘站上前高
  · 12-23 显著缩量回踩：低 20.14 / 收 20.49，量 99306（仅突破日 0.51 倍、前5均量 0.60 倍）
    → 压力线 20 转为新支撑线，随后 12-31 收 28.34（相对回踩收盘 +38.3%）

核心口径（严格只用目标日及之前数据，无前视）：
  1. 压力线 R = 最近有效突破日 B 之前 60 个交易日的最高价（前高密集区上沿），
     并计算其 ±2% 的「压力/支撑带」；有效突破需满足：收盘 ≥ R×0.995、
     成交量 ≥ 前5日均量×1.3、当日涨幅 ≥ 2%、且突破后至目标日收盘站稳
     R×0.99 的比例 ≥ 60%（过滤 12-03 那种一日游假突破）。
  2. 起涨支撑 S = B 之前最近一次放量涨停/大阳日（涨幅≥9%、量比≥1.5）的低点，
     且其后至 B 前一日最低价未跌破 S×0.995（即「回落到支撑不破」）。
  3. 显著缩量回踩确认：B 之后 10 个交易日内，出现某日 j 同时满足
     · 最低价 ≤ R×1.02（触及/接近原压力带）
     · 收盘价 ≥ R×0.99（未有效跌破，容差 1%）
     · 量 j ≤ 突破日量 × 0.65 且 ≤ 前5日均量 × 0.85（显著缩量）
     → 判定「压力转支撑 ✅」，新支撑 = R，原起涨支撑 S 升级为总止损线。
  4. 近5日缩量扫描：输出最近 5 日内最小量 / 其前5日均量，回答「当日前几日
     是否有显著缩量」（≤0.70 为显著缩量）。

定位：买点辅助/优选与止损锚定，**不替代六模型与行业趋势的准入判定**
（2027-01-02 用户定：买卖策略日补充策略，先作辅助展示，是否升级为硬条件待确认）。
"""
import argparse
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "common"))

BREAK_VR = 1.3          # 突破日放量门槛（相对前5日均量，或相对前日量≥1.5）
BREAK_PREV_VR = 1.5     # 突破日相对前一日量门槛（二选一）
BREAK_CHG = 2.0         # 突破日最小涨幅 %
STAND_RATIO = 0.70      # 突破后5个交易日内收盘站稳 R*0.99 的最低占比
SHRINK_VS_BREAK = 0.65  # 缩量回踩：量/突破日量
SHRINK_VS_MA5 = 0.85    # 缩量回踩：量/回踩前5日均量
RECENT_SHRINK = 0.70    # 近5日显著缩量阈值


def _ma(v, i, n):
    seg = v[max(0, i - n):i]
    return sum(seg) / len(seg) if seg else 0.0


def analyze(bars, date=None, break_vr=BREAK_VR, shrink_vs_break=SHRINK_VS_BREAK):
    """输入日线列表（任意顺序），返回支撑/压力与缩量回踩判定。"""
    rows = sorted(
        [b for b in bars if date is None or str(b["date"])[:10] <= str(date)[:10]],
        key=lambda b: str(b["date"]),
    )
    n = len(rows)
    if n < 35:
        return {"ok": False, "note": "K线不足35根，无法界定支撑/压力线"}
    ds = [str(b["date"])[:10] for b in rows]
    o = [float(b["open"]) for b in rows]
    h = [float(b["high"]) for b in rows]
    l = [float(b["low"]) for b in rows]
    c = [float(b["close"]) for b in rows]
    v = [float(b["volume"]) for b in rows]

    # 1) 锚定本轮启动日 start：最近90日内第一根「放量站上前60日箱体顶」的大阳/涨停
    #    压力线 R = start 之前 60 日最高价（前期箱体顶，如山石9月底 20.31）；
    #    起涨支撑 S = start 当日低点（如 17.25），其后回踩不破。
    #    关键：R 只用起涨之前的高点，绝不能把起涨后自己创的新高算成压力线。
    start = None
    for i in range(max(60, n - 90), n):
        res_i = max(h[i - 60:i])
        vr_i = v[i] / _ma(v, i, 5) if _ma(v, i, 5) > 0 else 0
        chg_i = (c[i] / c[i - 1] - 1) * 100 if c[i - 1] > 0 else 0
        if c[i] >= res_i * 0.995 and vr_i >= break_vr and chg_i >= 9.0:
            start = i
            break
    if start is None:
        # 未启动：给当前箱体压力（近60日高）与近20日低支撑
        res = max(h[-60:])
        sup = min(l[-20:])
        shrink = _recent_shrink(ds, v)
        return {"ok": True, "state": "箱体未启动", "resistance": round(res, 3),
                "support": round(sup, 3), "start_date": None, "break_date": None,
                "start_support": round(sup, 3), "start_support_hold": False,
                "retest_date": None, "recent_shrink": shrink,
                "note": "未出现放量站上前高的启动大阳；箱体压力 %.2f / 支撑 %.2f" % (res, sup)}

    res = max(h[start - 60:start])
    # 起涨支撑：未跳空越过压力时取起涨日低点（山石 17.25）；
    # 跳空越过压力时取起涨前一日收盘（跳空缺口下沿，如润和 11-30 跳空，前收 34.69）
    if l[start] < res:
        sup, sup_date, gap = l[start], ds[start], False
    else:
        sup, sup_date, gap = c[start - 1], ds[start - 1], True
    sup_ok = (min(l[start + 1:n]) >= sup * 0.995) if n > start + 1 else True

    # 2) 有效突破日 B：start 之后第一根放量站稳 R 且「随后5日收盘站稳占比≥70%」的日
    #    （过滤 start 后一日游假突破，如 12-03 冲 20.40 后连续多日跌回 20 下方）
    best = None
    for i in range(start, n):
        vr_i = v[i] / _ma(v, i, 5) if _ma(v, i, 5) > 0 else 0
        prev_vr_i = v[i] / v[i - 1] if v[i - 1] > 0 else 0
        chg_i = (c[i] / c[i - 1] - 1) * 100 if c[i - 1] > 0 else 0
        if not (c[i] >= res * 0.995 and (vr_i >= break_vr or prev_vr_i >= BREAK_PREV_VR)
                and chg_i >= BREAK_CHG):
            continue
        window = c[i + 1:i + 6] if i + 1 < n else c[i:]
        stand = sum(1 for x in window if x >= res * 0.99) / len(window)
        if stand < STAND_RATIO:
            continue
        best = (i, vr_i, chg_i, stand)
        break
    if best is None:
        shrink = _recent_shrink(ds, v)
        return {"ok": True, "state": "启动后回落·未有效站稳压力", "resistance": round(res, 3),
                "support": round(sup, 3), "start_date": sup_date, "break_date": None,
                "start_support": round(sup, 3), "start_support_hold": sup_ok,
                "recent_shrink": shrink, "retest_date": None,
                "note": "%s 起涨（支撑 %.2f），但尚未放量站稳压力 %.2f" % (sup_date, sup, res)}

    b, break_vr_val, break_chg, stand = best

    # 3) 突破后 10 个交易日内找显著缩量回踩确认（压力转支撑）
    #    要求回踩之后至目标日收盘仍站稳原压力带≥80%，否则属「回踩失败」（如润和 12-14）
    retest = None
    for j in range(b + 1, min(n, b + 11)):
        ma5 = _ma(v, j, 5)
        ratio_b = v[j] / v[b] if v[b] > 0 else 9
        ratio_ma = v[j] / ma5 if ma5 > 0 else 9
        after = c[j + 1:]
        hold = (sum(1 for x in after if x >= res * 0.99) / len(after)) if after else 1.0
        if l[j] <= res * 1.02 and c[j] >= res * 0.99 and hold >= 0.80 \
                and ratio_b <= shrink_vs_break and ratio_ma <= SHRINK_VS_MA5:
            retest = {"date": ds[j], "low": round(l[j], 3), "close": round(c[j], 3),
                      "vol": int(v[j]), "vol_vs_break": round(ratio_b, 3),
                      "vol_vs_ma5": round(ratio_ma, 3), "hold_after": round(hold, 3)}
            break

    shrink = _recent_shrink(ds, v)
    out = {
        "ok": True,
        "date": ds[-1],
        "resistance": round(res, 3),
        "resistance_band": [round(res * 0.98, 3), round(res * 1.02, 3)],
        "start_date": sup_date,
        "gap_start": gap,
        "break_date": ds[b],
        "break_close": round(c[b], 3),
        "break_chg": round(break_chg, 2),
        "break_vol_ratio": round(break_vr_val, 3),
        "break_vol_vs_prev": round(v[b] / v[b - 1], 3) if v[b - 1] > 0 else None,
        "stand_ratio": round(stand, 3),
        "start_support": round(sup, 3),
        "start_support_date": sup_date,
        "start_support_hold": sup_ok,
        "recent_shrink": shrink,
    }
    if c[-1] < res * 0.99:
        low20 = min(l[-20:])
        out.update({
            "state": "突破失败·跌回原箱体" if not retest else "压力转支撑后失守",
            "level_shift": False,
            "new_support": None,
            "retest_date": retest["date"] if retest else None,
            "retest": retest,
            "box_support": round(low20, 3),
            "note": ("%s 曾放量突破 %.2f%s，但当前收 %.2f 已跌破该线（>1%%容差），"
                     "压力未转支撑，%.2f 重新构成上方压力；下方近20日支撑 %.2f，起涨支撑 %.2f"
                     % (ds[b], res, ("且 %s 缩量回踩过" % retest["date"]) if retest else "",
                        c[-1], res, low20, sup)),
        })
        return out
    if retest:
        out.update({
            "state": "缩量回踩确认·压力转支撑",
            "level_shift": True,
            "new_support": round(res, 3),
            "retest_date": retest["date"],
            "retest": retest,
            "note": ("压力 %.2f（%s 放量突破，量比%.2f）→ %s 缩量回踩低%.2f/收%.2f，"
                     "量仅突破日%.2f倍 → 转为新支撑；起涨支撑 %.2f 为总止损线"
                     % (res, ds[b], break_vr_val, retest["date"], retest["low"], retest["close"],
                        retest["vol_vs_break"], sup)),
        })
    else:
        out.update({
            "state": "放量突破·待缩量回踩",
            "level_shift": False,
            "new_support": None,
            "retest_date": None,
            "note": ("%s 放量突破压力 %.2f（收%.2f，量比%.2f），尚未出现缩量回踩确认；"
                     "等回踩 %.2f 附近缩量不破再认压力转支撑，起涨支撑 %.2f"
                     % (ds[b], res, c[b], break_vr_val, res, sup)),
        })
    return out


def _recent_shrink(ds, v):
    """最近5日内是否出现显著缩量（最小量 / 该日前5日均量）。"""
    n = len(v)
    best = None
    for j in range(max(5, n - 5), n):
        ma5 = _ma(v, j, 5)
        if ma5 <= 0:
            continue
        r = v[j] / ma5
        if best is None or r < best["ratio"]:
            best = {"date": ds[j], "ratio": round(r, 3), "vol": int(v[j])}
    if best is None:
        return {"shrink": False, "min_ratio": None}
    best["shrink"] = best["ratio"] <= RECENT_SHRINK
    return best


def format_line(r):
    if not r.get("ok"):
        return "📏 支撑/压力线：%s" % r.get("note", "数据不足")
    s = "📏 支撑/压力线：%s ｜ 压力 %.2f" % (r["state"], r["resistance"])
    if r.get("break_date"):
        s += "（%s 放量突破 量比%.2f）" % (r["break_date"], r["break_vol_ratio"])
    if r.get("retest_date"):
        rt = r["retest"]
        s += " → %s 缩量回踩 低%.2f/收%.2f 量仅%.2f倍" % (
            r["retest_date"], rt["low"], rt["close"], rt["vol_vs_break"])
        if r.get("level_shift"):
            s += " → 压力转新支撑 %.2f" % r["new_support"]
        else:
            s += "（已失守）"
    s += " ｜ 起涨支撑 %.2f" % r["start_support"]
    rs = r.get("recent_shrink") or {}
    if rs.get("min_ratio") is not None:
        s += " ｜ 近5日缩量：%s %.2f倍(%s)" % (
            "🟢显著" if rs.get("shrink") else "⚪无", rs["min_ratio"], rs["date"])
    return s


def main():
    ap = argparse.ArgumentParser(description="支撑线/压力线界定与显著缩量回踩确认")
    ap.add_argument("code")
    ap.add_argument("date", nargs="?", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    sys.path.insert(0, REPO)
    from common.kit import ModelContext
    ctx = ModelContext("powei")
    bars = ctx.kline(str(args.code).zfill(6), count=260)
    r = analyze(bars, args.date)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(format_line(r))
        if r.get("note"):
            print("   ", r["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
