#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
level_lines.py —— 全系统唯一「支撑线/压力线」界定与转支撑判断（2027-01-02 统一定稿）
================================================================================
同时统一两大黄金案例 + 峨眉/山石/买卖策略口径：
  · 山石网科 688030：R=20.31（起涨前60日非冲高回落最高价≈20元）、S=17.25
    （12-03 低17.25、12-08 低17.26 双触及不破）；12-03 起涨 → 12-17 放量突破
    → 12-23 缩量 0.51 倍回踩 20.14/收20.49 → 压力转支撑【型A·缩量回踩确认】
  · 奇安信 688561：R≈31.06（10-09 收31.06 / 前高密集区）、S=27.30
    （12-08 低27.30、12-15 低27.33、12-16 低27.27 三次不破）；
    12-21 从支撑启动放量上破 R（收32.85/+13.04%）→ 12-22/23 回落洗盘低28.50守住27.30
    → 12-25 收31.29 放量重新站上 R → 压力转支撑【型B·洗盘后收复确认】

【统一界定（严格只用目标日及之前数据，无前视）】
  1. 压力线 R = 起涨日 START 之前 60 日内「非冲高回落日」的最高价
     （冲高回落日：收盘/最高 ≤0.95，排除长上影/高开低走假高点）；压力带 R×[0.98,1.02]。
     START = 近 90 日内首根「放量站上前60日压力、涨幅≥9%」大阳。
     ★ R 取自起涨之前且固定，不随起涨后的新高漂移。
  2. 支撑线 S = 有效突破日 B 之前 10 个交易日内「至少 2 次触及（±1.5%）不破」的最低低点簇中位
     （突破前最后一个回踩平台；山石17.25 / 奇安信27.30；若突破失败则取近20日最低低点，润和32.15）。
  3. 压力转支撑（两型独立扫描，取最先成立者，统一判断）：
     【型A·山石型】先找有效突破 B（收盘≥R×0.995、量≥前5均量1.3倍或前日1.5倍、
       涨幅≥2%，随后5日站稳 R×0.99 ≥70%）；B 后 10 日内缩量回踩：
       最低≤R×1.02、收盘≥R×0.99、量≤B量×0.65 且≤前5均量×0.85，回踩后站稳≥80%；
     【型B·奇安信型】放量上破 R 后 5 日内曾回落至 R×0.995 下方但守住支撑 S，
       且随后 5 日内再次放量站上 R（收盘≥R×0.995、量≥前5均量×1.1），
       收复后站稳 R×0.99 ≥80%（不要求首次突破后立刻站稳，允许洗盘）。
     确认后：新支撑 = R，总止损 = S。
  4. 失守：目标日收盘 < R×0.99（超1%容差）→「突破失败/压力转支撑后失守」，R 重回压力。
  5. 近5日缩量扫描：最近5日最小量 / 其前5日均量（≤0.70 为显著缩量）。

定位：峨眉、山石、买卖策略、诊断卡共用此唯一口径；为买点优选/加仓/止损锚定的辅助判断，
不替代六模型 + 行业趋势的准入判定。
"""
import argparse
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "common"))

PRESSURE_WIN = 60
SPIKE_CLOSE_RATIO = 0.95   # 收盘/最高 ≤0.95 视为冲高回落，不计入压力
SUPPORT_WIN = 30
SUPPORT_TOUCH_TOL = 0.015  # 支撑密集区 ±1.5%
BREAK_VR = 1.3
BREAK_PREV_VR = 1.5
START_CHG = 9.0
BREAK_CHG = 2.0
STAND_RATIO = 0.70
SHRINK_VS_BREAK = 0.65
SHRINK_VS_MA5 = 0.85
RECENT_SHRINK = 0.70
RECOVER_VR = 1.1


def _ma(v, i, n):
    seg = v[max(0, i - n):i]
    return sum(seg) / len(seg) if seg else 0.0


def _pressure(h, c, end, window=PRESSURE_WIN):
    """压力线：end 之前 window 日内非冲高回落日的最高价（无前视）。"""
    lo = max(0, end - window)
    cand = [h[i] for i in range(lo, end) if c[i] > 0 and c[i] / h[i] > SPIKE_CLOSE_RATIO]
    if cand:
        return max(cand)
    return max(h[lo:end]) if end > lo else (max(h[max(0, end - 20):end]) if end > 0 else h[0])


def _support(l, b, start=0, window=10):
    """支撑线 S = 有效突破日 B 之前 window 日内「回踩平台」低点：
    至少2次触及(±1.5%)不破的最低低点簇中位；无双触则取该区间最低价。
    ★ 取 B 前最后一段蓄势/回踩平台（山石12-17前10日→17.25；奇安信12-21前10日→27.30），
      避免把更早的底部（如奇安信11-26的21.00、山石11-23的11.34）误当当前支撑。"""
    lo = max(0, start or 0, b - window)
    lows = sorted(l[lo:b]) if b > lo else sorted(l[max(0, b - 20):b])
    if not lows:
        return min(l[max(0, b - 20):b]) if b > 0 else l[0]
    clusters = []
    for x in lows:
        grp = [y for y in lows if abs(y / x - 1) <= SUPPORT_TOUCH_TOL]
        if len(grp) >= 2:
            clusters.append((len(grp), sorted(grp)[len(grp) // 2]))
    if clusters:
        clusters.sort(key=lambda z: z[1])
        return clusters[0][1]
    return lows[0]


def _break_stat(v, c, i, res):
    ma5 = _ma(v, i, 5)
    vr = v[i] / ma5 if ma5 > 0 else 0
    prev_vr = v[i] / v[i - 1] if v[i - 1] > 0 else 0
    chg = (c[i] / c[i - 1] - 1) * 100 if c[i - 1] > 0 else 0
    vol_ok = vr >= BREAK_VR or prev_vr >= BREAK_PREV_VR
    return (c[i] >= res * 0.995 and vol_ok), vr, prev_vr, chg


def _recent_shrink(ds, v):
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


def analyze(bars, date=None):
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
    shrink = _recent_shrink(ds, v)

    # 1) 锚定起涨日 START（正序首根放量站上前60日压力的大阳），压力 R 固定取起涨之前
    start = None
    for i in range(max(60, n - 90), n):
        res_i = _pressure(h, c, i)
        ok, _, _, chg = _break_stat(v, c, i, res_i)
        if ok and chg >= START_CHG:
            start = i
            break
    if start is None:
        res = _pressure(h, c, n)
        sup = _support(l, n, None, 30)
        return {"ok": True, "date": ds[-1], "close": round(c[-1], 3),
                "resistance": round(res, 3), "resistance_band": [round(res * 0.98, 3), round(res * 1.02, 3)],
                "start_support": round(sup, 3), "start_date": None, "break_date": None,
                "retest_date": None, "level_shift": False, "new_support": None,
                "state": "箱体未突破", "recent_shrink": shrink,
                "definition": "统一口径 common/level_lines.py",
                "note": "压力 %.2f / 支撑 %.2f，尚未出现放量站上前高的起涨大阳" % (res, sup)}

    res = _pressure(h, c, start)
    # 找 START 之后所有「放量上破 R」候选日
    breaks = []
    for i in range(start, n):
        ok, vr, pv, chg = _break_stat(v, c, i, res)
        if ok and chg >= BREAK_CHG:
            breaks.append((i, vr, pv, chg))
    if not breaks:
        sup = _support(l, n, start, 30)
        return {"ok": True, "date": ds[-1], "close": round(c[-1], 3),
                "resistance": round(res, 3), "resistance_band": [round(res * 0.98, 3), round(res * 1.02, 3)],
                "start_date": ds[start], "start_support": round(sup, 3),
                "recent_shrink": shrink, "definition": "统一口径 common/level_lines.py",
                "state": "起涨后回落·未有效站稳压力", "level_shift": False,
                "new_support": None, "break_date": None, "retest_date": None,
                "note": "%s 起涨（支撑 %.2f），但尚未放量站稳压力 %.2f" % (ds[start], sup, res)}
    sup = _support(l, breaks[0][0], start, 10)
    out = {
        "ok": True, "date": ds[-1], "close": round(c[-1], 3),
        "resistance": round(res, 3), "resistance_band": [round(res * 0.98, 3), round(res * 1.02, 3)],
        "start_date": ds[start], "start_support": round(sup, 3),
        "recent_shrink": shrink, "definition": "统一口径 common/level_lines.py",
    }

    # 2) 型A（山石型）：有效突破（随后5日站稳≥70%）→ 10日内缩量回踩确认
    a_confirm = None
    for b, b_vr, b_pv, b_chg in breaks:
        w = c[b + 1:b + 6] if b + 1 < n else c[b:]
        st = (sum(1 for x in w if x >= res * 0.99) / len(w)) if w else 1.0
        if st < STAND_RATIO:
            continue
        for j in range(b + 1, min(n, b + 11)):
            ma5 = _ma(v, j, 5)
            rb = v[j] / v[b] if v[b] > 0 else 9
            rma = v[j] / ma5 if ma5 > 0 else 9
            after = c[j + 1:]
            hold = (sum(1 for x in after if x >= res * 0.99) / len(after)) if after else 1.0
            if l[j] <= res * 1.02 and c[j] >= res * 0.99 and hold >= 0.80 \
                    and rb <= SHRINK_VS_BREAK and rma <= SHRINK_VS_MA5:
                a_confirm = (b, b_vr, b_pv, b_chg, st,
                             {"type": "A", "date": ds[j], "low": round(l[j], 3), "close": round(c[j], 3),
                              "vol": int(v[j]), "vol_vs_break": round(rb, 3), "vol_vs_ma5": round(rma, 3),
                              "hold_after": round(hold, 3)})
                break
        if a_confirm:
            break

    # 3) 型B（奇安信型）：放量上破 → 回落守住支撑 S → 5日内放量收复 R → 站稳≥80%
    b_confirm = None
    for b, b_vr, b_pv, b_chg in breaks[-12:]:
        for j in range(b + 1, min(n, b + 6)):
            if c[j] >= res * 0.995:
                continue
            dip_low = min(l[b + 1:j + 1])
            if dip_low < sup * 0.99:
                continue
            for k in range(j + 1, min(n, j + 6)):
                ma5 = _ma(v, k, 5)
                kr = v[k] / ma5 if ma5 > 0 else 0
                if c[k] >= res * 0.995 and kr >= RECOVER_VR:
                    after = c[k + 1:]
                    hold = (sum(1 for x in after if x >= res * 0.99) / len(after)) if after else 1.0
                    if hold >= 0.80:
                        b_confirm = (b, b_vr, b_pv, b_chg, 0.0,
                                     {"type": "B", "dip_date": ds[j], "dip_low": round(dip_low, 3),
                                      "date": ds[k], "close": round(c[k], 3), "vol": int(v[k]),
                                      "vol_vs_ma5": round(kr, 3), "hold_after": round(hold, 3)})
                        break
            if b_confirm:
                break
        if b_confirm:
            break

    # 型A（缩量回踩）确认强度优先；无型A时才用型B（洗盘后收复）
    chosen = a_confirm or b_confirm
    b, b_vr, b_pv, b_chg, st, confirmed = chosen if chosen else (breaks[-1][0], breaks[-1][1],
                                                                breaks[-1][2], breaks[-1][3], 0.0, None)
    b_sup = (ds.index(confirmed["date"]) if confirmed and confirmed["type"] == "B" else b)
    sup = _support(l, b_sup, start, 10)
    if c[-1] < res * 0.99:
        sup = min(l[-20:])
    out["start_support"] = round(sup, 3)
    out.update({"break_date": ds[b], "break_close": round(c[b], 3),
                "break_chg": round(b_chg, 2), "break_vol_ratio": round(b_vr, 3),
                "break_vol_vs_prev": round(b_pv, 3), "stand_ratio": round(st, 3)})

    if confirmed and c[-1] >= res * 0.99:
        detail = (
            ("%s 缩量回踩 低%.2f/收%.2f 量仅%.2f倍" % (confirmed["date"], confirmed["low"],
                                                 confirmed["close"], confirmed["vol_vs_break"]))
            if confirmed["type"] == "A" else
            ("%s 洗盘低%.2f守住支撑%.2f → %s 放量收复 收%.2f(量比%.2f)"
             % (confirmed["dip_date"], confirmed["dip_low"], sup,
                confirmed["date"], confirmed["close"], confirmed["vol_vs_ma5"]))
        )
        out.update({
            "state": ("缩量回踩确认·压力转支撑" if confirmed["type"] == "A"
                      else "洗盘后收复确认·压力转支撑"),
            "pattern": "A" if confirmed["type"] == "A" else "B",
            "level_shift": True, "new_support": round(res, 3),
            "retest_date": confirmed["date"], "retest": confirmed,
            "note": ("%s 起涨、%s 放量上破压力 %.2f（量比%.2f/前日%.2f）→ %s → "
                     "压力转支撑 %.2f，总止损 %.2f"
                     % (ds[start], ds[b], res, b_vr, b_pv, detail, res, sup)),
        })
        return out

    low20 = min(l[-20:])
    out.update({
        "state": "压力转支撑后失守" if confirmed else (
            "放量突破·待回踩确认" if c[-1] >= res * 0.99 else "突破失败·跌回原箱体"),
        "level_shift": False, "new_support": None,
        "retest_date": confirmed["date"] if confirmed else None,
        "retest": confirmed, "box_support": round(low20, 3),
        "note": ("%s 曾放量上破 %.2f，但当前收 %.2f 已跌破该线（>1%%容差），"
                 "压力未转支撑、%.2f 重回压力；下方近20日支撑 %.2f，总支撑参照 %.2f"
                 % (ds[b], res, c[-1], res, low20, sup))
                if c[-1] < res * 0.99 else
                ("%s 放量上破压力 %.2f（收%.2f，量比%.2f），尚未出现缩量回踩或洗盘收复确认；"
                 "支撑 %.2f" % (ds[b], res, c[b], b_vr, sup)),
    })
    return out


def levels(bars, date=None):
    """统一口径对外接口：{resistance, support, resistance_band, state, level_shift, new_support}。"""
    r = analyze(bars, date)
    return {k: r.get(k) for k in ("date", "resistance", "resistance_band",
                                  "start_support", "state", "level_shift", "new_support")}


def format_line(r):
    if not r.get("ok"):
        return "📏 支撑/压力线：%s" % r.get("note", "数据不足")
    s = "📏 支撑/压力线：%s ｜ 压力 %.2f" % (r["state"], r["resistance"])
    if r.get("break_date"):
        s += "（%s 放量突破 量比%.2f/前日%.2f）" % (r["break_date"], r["break_vol_ratio"], r["break_vol_vs_prev"])
    if r.get("retest_date"):
        rt = r["retest"]
        if rt["type"] == "A":
            s += " → %s 缩量回踩 低%.2f/收%.2f 量仅%.2f倍" % (
                r["retest_date"], rt["low"], rt["close"], rt["vol_vs_break"])
        else:
            s += " → %s 洗盘低%.2f → %s 放量收复 收%.2f" % (
                rt["dip_date"], rt["dip_low"], rt["date"], rt["close"])
        s += (" → 压力转支撑 %.2f" % r["new_support"]) if r.get("level_shift") else "（已失守）"
    s += " ｜ 支撑线 %.2f" % r["start_support"]
    rs = r.get("recent_shrink") or {}
    if rs.get("min_ratio") is not None:
        s += " ｜ 近5日缩量：%s %.2f倍(%s)" % (
            "🟢显著" if rs.get("shrink") else "⚪无", rs["min_ratio"], rs["date"])
    return s


def main():
    ap = argparse.ArgumentParser(description="统一口径：支撑线/压力线与压力转支撑判断")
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
